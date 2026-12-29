import io
import json
import os
import tempfile
import unittest
import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import docx
import httpx
import openpyxl
from sqlalchemy import select

from app.analyzer.advisor import analyze
from app.analyzer.llm import explain
from app.analyzer.models import Block, Source
from app.analyzer.positions import lots_in
from app.analyzer.readers import InputFile, Reader, inputs
from app.analyzer.report import render
from app.analyzer.rules import findings
from app.analyzer.service import AnalysisService
from app.archiver.manager import TenderArchiver
from app.core.config import AIProvider, ArchiveMode, Settings
from app.core.monitor_service import TenderMonitorService
from app.database import repository as repo
from app.database.connection import Database
from app.database.models import Tender
from app.database.types import Portal
from app.parsers.base import ParsedDocLink, ParsedLot, ParsedTender


def material(*phrases: str, name: str = "Требования.docx") -> Source:
    return Source(
        name=name,
        parent=name,
        blocks=[Block(text=p, location=f"абз. {i}") for i, p in enumerate(phrases, 1)],
    )


def document() -> bytes:
    stream = io.BytesIO()
    d = docx.Document()
    d.add_paragraph("Отсрочка платежа — 30 банковских дней.")
    table = d.add_table(rows=2, cols=5)
    for row, values in enumerate(
        [
            ["Лот", "Наименование", "Количество", "Ед. изм.", "ОКРБ"],
            ["3", "Кабель", "1 200,50", "м", "27.32.13.100"],
        ]
    ):
        for c, txt in enumerate(values):
            table.cell(row, c).text = txt
    d.save(stream)
    return stream.getvalue()


class RuleTests(unittest.TestCase):
    def test_requirements(self) -> None:
        s = material(
            "Лот № 3",
            "Обеспечение заявки — 2,5%.",
            "Обеспечение исполнения договора 8%.",
            "Отсрочка платежа 30 банковских дней.",
            "Предоплата — 20 процентов.",
            "Через казначейство.",
            "Место доставки — Минск.",
            "Срок поставки 7 рабочих дней.",
            "Монтаж и пусконаладка включены.",
            "Лицензия обязательна.",
            "Сертификаты СТБ и ТР ТС.",
            "Преференциальная поправка 15% для товаров ЕАЭС.",
            "Опыт работы не менее 3 лет.",
            "Отсутствие в реестре недобросовестных поставщиков.",
        )
        data = {e.kind: e for e in findings(s)}
        self.assertEqual(data["delay"].days, 30)
        self.assertEqual(data["bid"].value, "2,5%")
        self.assertEqual(data["performance"].value, "8%")
        self.assertEqual(data["preference"].value, "15%")
        self.assertEqual(data["advance"].value, "20%")
        self.assertEqual(data["delivery"].value, "7 рабочих дней")
        self.assertTrue(
            {
                "treasury",
                "place",
                "installation",
                "license",
                "certificate",
                "experience",
                "registry",
            }
            <= data.keys()
        )
        self.assertTrue(all(f.lots == ("3",) for f in data.values()))

    def test_negative_and_scopes(self) -> None:
        data = material(
            "Лицензия не требуется.",
            "Аукционное обеспечение, % | 0",
            "Обеспечение исполнения договора | нет",
            "В отношении лотов 1-3, 10: монтаж обязателен.",
            "Преференциальная поправка:",
            "в размере 25 процентов для товаров собственного производства",
        )
        rows = {f.kind: f for f in findings(data)}
        self.assertTrue(all(rows[k].negated for k in ("license", "bid", "performance")))
        self.assertEqual(rows["installation"].lots, ("1", "2", "3", "10"))
        self.assertEqual(rows["preference"].value, "25%")
        self.assertEqual(lots_in("Лоты 5–7 и 9"), ("5", "6", "7", "9"))
        self.assertFalse(any("лиценз" in x for x in analyze([data]).actions))

    def test_supplier_and_operator(self) -> None:
        supply = material(
            "Срок поставки 90 дней с оплатой в виде отсрочки платежа не позднее «120» календарных дней."
        )
        fee = material(
            "Предоплата 100%.", "Отсрочка платежа 180 дней.", name="contract_organizer_42.docx"
        )
        scan = material("Отсрочка платежа 240 дней.")
        scan.blocks[0].ocr = True
        r = analyze([supply, fee, scan])
        self.assertEqual(r.factors[3].points, -20)
        self.assertIn("120 календарных дней", r.recommendation)
        self.assertNotIn("180", r.recommendation)
        self.assertIn("услуги организатора", " ".join(r.actions))

    def test_score(self) -> None:
        s = material("Отсрочка платежа 30 банковских дней.")
        result = analyze(
            [s], title="КАБЕЛЬ", keywords=["кабель"], budget=Decimal("100000"), competitors=2
        )
        self.assertEqual(result.score, 86)
        self.assertEqual(result.score, sum(f.points for f in result.factors))
        self.assertEqual(analyze([s]).factors[-1].points, 0)
        self.assertLess(analyze([s], competitors=12).score, analyze([s], competitors=2).score)
        self.assertEqual(
            analyze(
                [material("Отсрочка платежа 150 дней.")],
                title="Цемент",
                keywords=["стекло"],
                low=Decimal("300"),
                budget=Decimal("10"),
                competitors=20,
            ).score,
            1,
        )
        self.assertIn(
            "истёк", analyze([s], deadline=datetime(2020, 1, 1, tzinfo=UTC)).recommendation
        )

    def test_escape_report(self) -> None:
        rep = analyze(
            [material("Лицензия <img src=x onerror=alert()>")], title="<script>alert(1)</script>"
        )
        rep.ai_note = "<script>alert(2)</script>"
        page = render(rep)
        self.assertNotIn("<script>alert", page)
        self.assertNotIn("<img src=", page)
        self.assertIn("<mark>Лицензия</mark>", page)

    def test_office_and_bad_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "docs.zip"
            book = openpyxl.Workbook()
            sheet = book.active
            assert sheet
            for row in [
                ["Лот № 4"],
                ["Краткое наименование предмета закупки", "Насос"],
                ["Количество (объем) закупки", "2 000 шт."],
                ["Код ОКРБ 007-2012", "11.22.33.400"],
            ]:
                sheet.append(row)
            stream = io.BytesIO()
            book.save(stream)
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("ТЗ.docx", document())
                z.writestr("приложение.xlsx", stream.getvalue())
                z.writestr("ошибка.pdf", b"bad")
                z.writestr("PASSPORT_TENDERA.txt", "Отсрочка платежа 199 дней")
            sources = Reader().load(inputs(archive))
            self.assertEqual(len(sources), 3)
            self.assertTrue(sources[-1].issues)
            r = analyze(sources)
            self.assertEqual(len(r.positions), 2)
            self.assertEqual(
                (r.positions[0].quantity, r.positions[0].unit), (Decimal("1200.50"), "м")
            )
            self.assertEqual(r.positions[1].quantity, 2000)
            self.assertEqual(r.positions[1].okrb, "11.22.33.400")
            self.assertIn("30 банковских дней", r.recommendation)
            self.assertTrue(
                Reader().load([InputFile("docs.zip", archive, digest="0" * 64)])[0].issues
            )


class AnalysisTests(unittest.IsolatedAsyncioTestCase):
    async def test_ai_providers(self) -> None:
        calls = []

        def answer(request: httpx.Request) -> httpx.Response:
            data = json.loads(request.content)
            self.assertNotIn("mock-key", str(data))
            self.assertTrue(data["messages"])
            calls.append(request.url.host)
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "Проверить [1]"}}]}
            )

        with patch.dict(os.environ, {"OPENAI_API_KEY": "mock-key", "DEEPSEEK_API_KEY": "mock-key"}):
            async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
                for p in AIProvider:
                    result = analyze([material("Сертификат СТБ")])
                    await explain(
                        result,
                        Settings(archive_root=Path.cwd(), ai_provider=p, ai_model="test"),
                        client,
                    )
                    self.assertEqual(result.ai_note, "" if p == AIProvider.OFF else "Проверить [1]")
        self.assertEqual(calls, ["api.openai.com", "api.deepseek.com", "127.0.0.1"])

    async def test_failed_ai_retains_local(self) -> None:
        report = analyze([material("Срок поставки 4 дня")])
        original = report.score
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(503))
        ) as client:
            await explain(
                report,
                Settings(archive_root=Path.cwd(), ai_provider=AIProvider.OLLAMA, ai_model="test"),
                client,
            )
        self.assertEqual(report.score, original)
        self.assertIn("ИИ недоступен", report.warnings[-1])

    async def test_pipeline_and_cache(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Database(Path(tmp.name))
        await db.initialize()
        self.addAsyncCleanup(db.close)
        card = ParsedTender(
            portal=Portal.GIAS,
            external_id="100",
            title="Кабель",
            url="https://gias.by/gias/#/purchase/current/1",
            buyer_name="Покупатель",
            portal_status="Прием предложений",
            lots=(ParsedLot(lot_number="3", name="Кабель", quantity=Decimal("1200.50")),),
            documents=(
                ParsedDocLink(
                    filename="ТЗ.docx", source_id="1", url="https://gias.by/documents/file"
                ),
            ),
        )
        data = document()
        settings = Settings(
            archive_root=db.directory / "out",
            min_delay=0,
            max_delay=0,
            archive_mode=ArchiveMode.ONLY_ZIP,
        )
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=data))
        ) as client:
            service = TenderMonitorService(db)
            archiver = TenderArchiver(settings, client)
            self.assertTrue(await service._process(card, set(), archiver))
            self.assertFalse(service.errors)
            self.assertFalse(await service._process(card, set(), archiver))
        async with db.read() as session:
            key = await session.scalar(select(Tender.id))
            assert key
            row = await repo.get_tender(session, key)
            self.assertIn("Кабель", row.documents[0].extracted_text or "")
            self.assertTrue(row.lots[0].requirements)
            self.assertIsNotNone(row.score)
            self.assertTrue(row.analysis)
        with patch("app.analyzer.service._local", side_effect=AssertionError("лишний анализ")):
            cached = await AnalysisService(db).process(key)
            self.assertEqual(cached.score, row.score)
        async with db.write() as session:
            changed = await repo.save_tender(session, card.model_copy(update={"title": "Изменено"}))
            self.assertIsNone(changed.tender.analysis)
        with self.assertRaises(ValueError):
            await AnalysisService(db).process(key)
