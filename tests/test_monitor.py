import json
import tempfile
import unittest
import zipfile
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup
from playwright.async_api import Route
from sqlalchemy import func, select

from app.archiver.manager import ArchiveError, TenderArchiver, original_name, safe_name
from app.core.config import ArchiveMode, Settings
from app.core.monitor_service import TenderMonitorService
from app.database import repository as repo
from app.database.connection import Database
from app.database.models import TenderMatch
from app.database.schemas import BuyerData, ProfileData
from app.database.types import Portal
from app.parsers.base import ChallengeError, IncompleteCard, PortalError, public_url
from app.parsers.gias_parser import REGISTRY, gias_card
from app.parsers.goszakupki_parser import GoszakupkiParser, search_url
from app.parsers.html import html_card

FORM = """<form method=get><input name="filter[subject]"><input name="filter[customer]">
<input name="filter[unp]"><select name="filter[status]"><option value="7">Приём предложений</option></select></form>"""
CARD = """<html><h1>Просмотр аукциона auc001</h1>
<table>
<tr><th>Название процедуры закупки</th><td>Поставка &lt;кабелей&gt;</td></tr>
<tr><th>УНП заказчика</th><td>000012345</td></tr>
<tr><th>Наименование заказчика</th><td>ООО "Связь/Минск"</td></tr>
<tr><th>Контактное лицо</th><td>Иван +375 000</td></tr>
<tr><th>Вид процедуры</th><td>Электронный аукцион</td></tr>
<tr><th>Статус</th><td>Прием предложений</td></tr>
<tr><th>Дата публикации</th><td>28.12.2026 10:11</td></tr>
<tr><th>Ориентировочная стоимость</th><td>12 345,67 BYN</td></tr>
<tr><th>Дата окончания приема предложений</th><td>31.01.2099 18:20:30</td></tr>
<tr><th>Дата проведения аукциона</th><td>01.02.2099 12:00</td></tr>
</table>
<table><tr><th>№ лота</th><th>Предмет закупки</th><th>Код ОКРБ</th><th>Количество</th>
<th>Ед. изм.</th><th>Стоимость</th><th>Место поставки</th><th>Срок поставки</th></tr>
<tr><td>1</td><td>Кабель</td><td>01.23</td><td>1 000,5</td><td>м</td>
<td>12 345,67 BYN</td><td>Минск</td><td>5 дней</td></tr></table>
<a href="/request/get-file/1?f=0">ТЗ.pdf</a>
<a download href="/request/get-file/1?f=1">Копия.pdf</a></html>"""
URL = "https://goszakupki.by/request/view/1"


def markup(body: str) -> BeautifulSoup:
    return BeautifulSoup(body, "lxml")


class ParserTests(unittest.TestCase):
    def test_json_and_currency(self) -> None:
        payload = {
            "publicPurchaseNumber": 123,
            "title": "Закупка",
            "organizator": {"name": "Банк", "unp": "123456789"},
            "stateName": "Подача предложений",
            "codeCurrencyToEtp": 840,
            "sumLot": {"sumLot": 1500.23},
            "requestDate": 4070908800000,
            "lots": [
                {
                    "lotNumber": 2,
                    "titleLot": "Сейф",
                    "price": 1500.23,
                    "volume": 3,
                    "codeOKPB": ["04.03"],
                    "unit": {"name": "шт."},
                    "tradeDateTime": 4070908800000,
                }
            ],
            "links": [{"link": "https://zakupki.butb.by/auctions/files/?id=1", "name": "ТЗ.docx"}],
        }
        card = gias_card(payload, REGISTRY + "/x", markup(""))
        self.assertEqual(card.amount, Decimal("1500.23"))
        self.assertIsNone(card.budget_byn)
        self.assertEqual(card.currency, "USD")
        self.assertEqual(card.lots[0].okrb_code, "04.03")
        self.assertIsNotNone(card.auction_at)
        self.assertEqual(len(card.documents), 1)
        del payload["links"]
        with self.assertRaises(IncompleteCard):
            gias_card(payload, REGISTRY + "/x", markup(""))

    def test_dom_fallback(self) -> None:
        body = CARD.replace("auc001", "").replace(
            "<table>",
            """<table>
            <tr><td>Идентификационный номер закупки на сайте</td><td>41</td></tr>""",
            1,
        )
        card = html_card(markup(body), Portal.GIAS, REGISTRY + "/test")
        self.assertEqual(card.external_id, "41")
        self.assertEqual(card.lots[0].quantity, Decimal("1000.5"))
        self.assertEqual(card.lots[0].delivery_place, "Минск")
        self.assertEqual(card.budget_byn, Decimal("12345.67"))
        self.assertEqual(card.buyer_unp, "000012345")
        self.assertEqual(len(card.documents), 2)
        assert card.submission_deadline
        self.assertEqual(card.submission_deadline.hour, 15)
        with self.assertRaises(IncompleteCard):
            html_card(markup(body.split("<a href")[0]), Portal.GIAS, REGISTRY + "/test")

    def test_forms_and_names(self) -> None:
        for kind, name in [("unp", "unp"), ("buyer", "customer"), ("text", "subject")]:
            url = httpx.URL(search_url(markup(FORM), kind, "123", True))
            self.assertEqual(url.params[f"filter[{name}]"], "123")
            self.assertEqual(url.params["filter[status]"], "7")
        self.assertEqual(safe_name("CON.txt"), "_CON.txt")
        self.assertNotIn("/", safe_name("../План:2026.pdf"))
        self.assertEqual(
            original_name(
                httpx.Headers(
                    [(b"Content-Disposition", 'attachment; filename="Счёт.pdf"'.encode("cp1251"))]
                ),
                "",
            ),
            "Счёт.pdf",
        )
        for unsafe in [
            "https://gias.by.evil.test/file",
            "http://127.0.0.1/test",
            "file:///c:/temp",
        ]:
            with self.assertRaises(PortalError):
                public_url(unsafe)


class MonitorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.settings = Settings(
            archive_root=self.root / "архив", min_delay=0, max_delay=0, retries=0
        )
        self.calls: list[httpx.URL] = []
        self.broken = False
        self.body = CARD
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.response))
        self.addAsyncCleanup(self.http.aclose)

    def response(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        self.calls.append(url)
        if url.path == "/tenders/posted":
            if not url.query:
                return httpx.Response(200, text=FORM)
            if "page" in url.params:
                return httpx.Response(200, text='<a href="/auc/view/2">Карточка 2</a>')
            return httpx.Response(
                200,
                text='<a href="/request/view/1">Карточка 1</a><a rel="next" href="?page=2">Далее</a>',
            )
        if url.path == "/request/view/1":
            return httpx.Response(200, text=self.body)
        if url.path == "/auc/view/2":
            return httpx.Response(
                200,
                text=self.body.replace("auc001", "auc002").replace(
                    "Прием предложений", "Завершена"
                ),
            )
        if url.path == "/request/get-file/1":
            if self.broken and url.params["f"] == "1":
                return httpx.Response(200, text="<html>Войдите</html>")
            return httpx.Response(
                200,
                headers={
                    "Content-Disposition": "attachment; filename*=UTF-8''" + quote("ТЗ: №1.pdf")
                },
                content=b"%PDF-" + url.query,
            )
        raise AssertionError(str(url))

    async def test_pagination(self) -> None:
        async with GoszakupkiParser(self.settings, client=self.http) as p:
            records = await p.search_tenders(["кабель"], ["000012345"], [])
            self.assertEqual([x.external_id for x in records], ["auc001"])
            self.assertEqual(self.calls[2].params["page"], "2")
            self.assertEqual(self.calls[2].params["filter[subject]"], "кабель")
            self.assertEqual(len(await p.search_tenders([], [], ["связь"], False)), 2)

    async def test_retry(self) -> None:
        async with GoszakupkiParser(
            self.settings.model_copy(update={"retries": 1}), client=self.http
        ) as p:
            action = AsyncMock(side_effect=[httpx.ConnectError("test"), "ok"])
            with patch("app.parsers.base.asyncio.sleep", new_callable=AsyncMock):
                self.assertEqual(await p.retry(action), "ok")
            self.assertEqual(action.await_count, 2)

    async def test_render_on_challenge(self) -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(403, text="CAPTCHA"))
        ) as http:
            async with GoszakupkiParser(self.settings, client=http) as parser:
                with patch.object(
                    parser, "_render", new_callable=AsyncMock, return_value=markup(CARD)
                ) as render:
                    self.assertEqual((await parser.fetch_tender_details(URL)).external_id, "auc001")
                    render.assert_awaited_once_with(URL)

    async def test_real_chromium_fallback(self) -> None:
        # Реальный Chromium, оба HTTP-ответа локальны. Не зависит от доступа к ЭТП.
        challenge = False

        async def route(req: Route) -> None:
            body = (
                "<table><tr><td>CAPTCHA</td></tr></table>"
                if challenge
                else (
                    "<body><script>setTimeout(()=>document.body.innerHTML="
                    + json.dumps(CARD)
                    + ",100)</script></body>"
                )
            )
            await req.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, text="<script>load()</script>")
            )
        ) as http:
            async with GoszakupkiParser(self.settings, client=http) as parser:
                page = await parser.new_page()
                await page.context.route("**/*", route)
                await page.close()
                card = await parser.fetch_tender_details(URL)
                self.assertEqual(card.external_id, "auc001")
                challenge = True
                with self.assertRaises(ChallengeError):
                    await parser.fetch_tender_details(URL)

    async def test_modes(self) -> None:
        card = html_card(markup(CARD), Portal.GOSZAKUPKI, URL)
        for mode in ArchiveMode:
            result = await TenderArchiver(
                self.settings.model_copy(update={"archive_mode": mode}), self.http
            ).archive(card)
            self.assertEqual(result.folder is not None, mode != ArchiveMode.ONLY_ZIP)
            self.assertEqual(result.archive is not None, mode != ArchiveMode.ONLY_FOLDER)
            if result.archive:
                with zipfile.ZipFile(result.archive) as z:
                    self.assertIsNone(z.testzip())
                    self.assertEqual(len(z.namelist()), 4)
                    self.assertIn("ТЗ_ №1 (2).pdf", z.namelist())
                    self.assertTrue(
                        all(i.compress_type == zipfile.ZIP_DEFLATED for i in z.infolist())
                    )
                    self.assertIn("&lt;кабелей&gt;", z.read("PASSPORT_TENDERA.html").decode())
            if result.folder:
                self.assertTrue((result.folder / "PASSPORT_TENDERA.txt").exists())
            else:
                assert result.archive
                self.assertFalse(result.archive.with_suffix("").exists())

    async def test_cannot_publish_error_page(self) -> None:
        self.broken = True
        card = html_card(markup(CARD), Portal.GOSZAKUPKI, URL)
        with self.assertRaises(ArchiveError):
            await TenderArchiver(self.settings, self.http).archive(card)
        self.assertFalse(list(self.root.rglob("*.zip")))
        self.assertFalse(list(self.root.rglob("*.pdf")))

    async def test_cycle(self) -> None:
        db = Database(self.root)
        await db.initialize()
        self.addAsyncCleanup(db.close)
        async with db.write() as session:
            await repo.save_settings(
                session, self.settings.model_copy(update={"archive_mode": ArchiveMode.ONLY_ZIP})
            )
            for name in ("А", "Б"):
                await repo.save_profile(
                    session,
                    ProfileData(
                        name=name,
                        keywords=("кабель",),
                        buyers_only=True,
                        buyers=(BuyerData(buyer_unp="000012345"),),
                        min_budget=Decimal("1000"),
                    ),
                )
            await repo.save_profile(
                session, ProfileData(name="Стоп", keywords=("кабель",), stop_words=("кабель",))
            )
        service = TenderMonitorService(
            db, factories={Portal.GOSZAKUPKI: lambda s: GoszakupkiParser(s, client=self.http)}
        )
        self.broken = True
        self.assertFalse(await service.run_cycle())
        self.assertTrue(service.errors)
        self.broken = False
        self.assertEqual(len(await service.run_cycle()), 1)
        self.calls.clear()
        self.assertFalse(await service.run_cycle())
        self.body = CARD.replace("31.01.2099", "30.01.2099")
        self.assertFalse(await service.run_cycle())
        self.assertFalse(service.errors)
        self.assertFalse(any("get-file" in u.path for u in self.calls))
        async with db.read() as session:
            rows = await repo.list_tenders(session)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].processed_revision, 2)
            self.assertEqual(await session.scalar(select(func.count()).select_from(TenderMatch)), 2)
            self.assertIsNotNone(rows[0].zip_path)
            self.assertIsNone(rows[0].folder_path)
