"""Предварительные заключения. Контроль оснований, цен и границ позиций."""

import asyncio
import unittest
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document
from openpyxl import Workbook, load_workbook

from app.analyzer.models import Block, Source
from app.analyzer.readers import InputFile
from app.core.expert import (
    Criterion,
    ItemReview,
    Offer,
    Result,
    Review,
    assess,
    compare,
    new_review,
    verdict,
)
from app.core.expert_import import extract, pasted, read_documents
from app.core.expert_report import expert_docx, expert_xlsx
from app.database.models import LotItem, Tender
from app.database.types import Portal


def fact(value: str, name: str = "Плотность") -> Criterion:
    return Criterion(name=name, value=value)


ITEM = ItemReview(lot="2", position=1, title="Бумага", requirements=(fact("не менее 80 г/м²"),))


class ExpertTests(unittest.TestCase):
    def test_numeric(self) -> None:
        for expected, proposed, result in (
            ("не менее 80 г/м²", "75 г/м2", Result.MISMATCH),
            ("не ниже 80 г/м²", "80 г/м2", Result.MATCH),
            ("от 50 до 100 см", "1 м", Result.MATCH),
            ("1,5–2 кг", "1200 г", Result.MISMATCH),
            ("не выше 35 °C", "36 °C", Result.MISMATCH),
            ("не более 1,5 м", "1500 мм", Result.MATCH),
            ("12 штук", "12 шт.", Result.MATCH),
            ("от 3 лет", "35 мес.", Result.MISMATCH),
            ("≤ 4,75 кг", "4750 г", Result.MATCH),
            ("< 5 л", "5 л", Result.MISMATCH),
            ("не менее 1 200 Вт", "1,5 кВт", Result.MATCH),
            ("500 мл", "500", Result.CHECK),
            ("500 мг", "500 мл", Result.CHECK),
            ("20 кг", "более 5 кг", Result.CHECK),
            ("10-5 см", "7 см", Result.CHECK),
            ("белый или серый", "серый", Result.CHECK),
            ("А4", "A4", Result.MATCH),
            ("А4", "А3", Result.MISMATCH),
        ):
            with self.subTest(expected=expected, proposed=proposed):
                self.assertEqual(assess(fact(expected), [fact(proposed)]).result, result)
        self.assertIn("на 5 г/м²", assess(fact("≥80 г/м²"), [fact("75 г/м²")]).reason)
        self.assertIn("на 1 мес", assess(fact("от 3 лет"), [fact("35 мес.")]).reason)

    def test_no_assumption_on_missing_or_ambiguous_values(self) -> None:
        self.assertEqual(verdict([]), Result.CHECK)
        for offers in (
            [],
            [fact("—")],
            [fact("80"), fact("85")],
            [fact("80").model_copy(update={"ocr": True})],
        ):
            self.assertEqual(assess(fact("80"), offers).result, Result.CHECK)
        findings = compare(ITEM, Offer(supplier="Б", price="120 BYN", facts=(fact("80", "Длина"),)))
        self.assertEqual(verdict(findings), Result.CHECK)
        self.assertFalse(findings[0].offered)

    def test_reason_and_reference(self) -> None:
        item = ITEM.model_copy(update={"requirements": (fact("Натуральная кожа", "2. Материал"),)})
        data = pasted("Материал: Синтетическая кожа", item, True)
        (row,) = compare(item, Offer(supplier="А", facts=tuple(data.facts)))
        self.assertEqual(row.result, Result.MISMATCH)
        for text in ("Натуральная кожа", "Синтетическая кожа", "2. Материал"):
            self.assertIn(text, row.reason)
        self.assertIn("строка 1", row.source)

    def test_offer_isolated_by_lot_and_position(self) -> None:
        content = (
            "Участник: Организация Б\n"
            "Лот\tПозиция\tПараметр\tТребование\tПредложено\tЦена, BYN\n"
            "1\t1\tМасса\t100\t400\t15\n"
            "2\t1\tПлотность\t80\t75\t25\n"
            "2\t2\tМасса\t100\t200\t45"
        )
        offered = pasted(content, ITEM, True)
        self.assertEqual(offered.supplier, "Организация Б")
        self.assertEqual([x.value for x in offered.facts], ["75"])
        self.assertEqual(list(offered.prices), ["Цена, BYN — 25"])
        task = pasted(content, ITEM, False)
        self.assertEqual([x.value for x in task.facts], ["80"])
        self.assertEqual(task.prices, {})

    def test_multiple_candidates_are_not_one_bid(self) -> None:
        rows = pasted("Участник: Первый\nЦвет: Белый\nУчастник: Второй\nЦвет: Серый", ITEM, True)
        self.assertTrue(rows.mixed)

    def test_dont_take_budget_or_expected_as_actual(self) -> None:
        content = "Бюджет: 100 BYN\nПредельная стоимость: 50 BYN\nПараметр\tТребование\nЦвет\tБелый"
        data = pasted(content, ITEM, True)
        self.assertEqual(data.prices, {})
        self.assertEqual(data.facts, [])
        self.assertTrue(data.issues)

    def test_unit_price_and_total(self) -> None:
        data = pasted(
            "Товар\tКол-во\tЕд. изм.\tМощность, Вт\tЦена за шт.\tСумма, BYN\nФен\t2\tшт.\t1500\t12\t24",
            ITEM,
            True,
        )
        self.assertEqual(len(data.prices), 2)
        self.assertEqual([f.value for f in data.facts], ["2 шт.", "1500 Вт"])
        self.assertEqual(data.product, "Фен")
        self.assertEqual(list(pasted("Итого 3 499,20 BYN", ITEM, True).prices), ["3 499,20 BYN"])

    def test_ocr(self) -> None:
        src = Source(
            name="Скан.pdf",
            parent="",
            blocks=[Block(location="стр. 1", text="Плотность: 80 г/м²", ocr=True)],
        )
        data = extract([src], ITEM, True)
        self.assertTrue(data.issues)
        self.assertEqual(
            verdict(compare(ITEM, Offer(supplier="А", facts=tuple(data.facts)))), Result.CHECK
        )

    def test_card_prefill_excludes_metadata_and_amount(self) -> None:
        lot = LotItem(
            lot_number="2",
            position=1,
            name="Бумага",
            quantity=Decimal("3.000000"),
            unit="уп.",
            amount=Decimal("199.99"),
            requirements={"version": "3.0", "revision": 1},
        )
        row = Tender(
            external_id="1",
            revision=2,
            portal=Portal.GIAS,
            buyer_name="Заказчик",
            title="Заказ",
            lots=[lot],
        )
        draft = new_review(row)
        self.assertEqual([f.value for f in draft.items[0].requirements], ["3 уп."])
        self.assertNotIn("199.99", draft.model_dump_json())
        self.assertEqual(draft, Review.model_validate_json(draft.model_dump_json()))

    def test_import_office_and_export(self) -> None:
        with TemporaryDirectory() as work:
            folder = Path(work)
            spec = Document()
            table = spec.add_table(rows=2, cols=2)
            for cell, value in zip(
                table._cells, ["Параметр", "Требование", "Плотность", "≥ 80 г/м²"], strict=True
            ):
                cell.text = value
            spec.save(str(folder / "Задание.docx"))
            book = Workbook()
            sheet = book.active
            assert sheet is not None
            sheet.append(["Цена предложения", "350 BYN"])
            sheet.append(["Плотность бумаги", "75 г/м²"])
            book.save(folder / "Б.xlsx")
            task = asyncio.run(
                read_documents(
                    [InputFile("Задание.docx", folder / "Задание.docx")], ITEM, False, False
                )
            )
            bid = asyncio.run(
                read_documents([InputFile("Б.xlsx", folder / "Б.xlsx")], ITEM, True, False)
            )
        self.assertEqual(len(task.facts), 1)
        self.assertEqual(len(bid.facts), 1)
        (price,) = bid.prices
        first = Offer(
            supplier="=1+1", price=price, price_source=bid.prices[price], facts=tuple(bid.facts)
        )
        item = ITEM.model_copy(
            update={"offers": (first, Offer(supplier="В")), "requirements": tuple(task.facts)}
        )
        draft = Review(
            number="101", revision=2, buyer="Заказчик", title="Тест", portal="gias", items=(item,)
        )
        report = Document(BytesIO(expert_docx(draft)))
        self.assertEqual(len(report.tables), 2)
        self.assertIn("5 г/м²", report.tables[0].cell(1, 4).text)
        self.assertIn("Задание.docx", report.tables[0].cell(1, 1).text)
        sheet = load_workbook(BytesIO(expert_xlsx(draft)))["Сверка"]
        self.assertEqual(sheet.max_row, 3)
        self.assertEqual(sheet["C2"].data_type, "s")
        self.assertEqual(sheet["E2"].value, "350 BYN")
        self.assertEqual(sheet["E3"].value, "Не указана")
        self.assertIn("Б.xlsx", sheet["M2"].value)
        self.assertEqual(sheet["I3"].value, Result.CHECK.value)
