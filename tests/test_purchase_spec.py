import asyncio
import io
import json
import socket
import unittest
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from ipaddress import ip_address
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile

import httpx
from docx import Document

from app.core.market import MarketStudy
from app.core.product_card import parse_product_page
from app.core.product_http import (
    MAX_PAGE,
    ProductPage,
    download_product_page,
    public_addresses,
    read_at_address,
    read_response,
)
from app.core.purchase_spec import (
    PurchaseSpec,
    SpecRow,
    docx_bytes,
    listing_source,
    pasted_requirements,
    prepare_purchase_spec,
)

NOW = datetime(2026, 12, 30, 11, 0, tzinfo=UTC)
URL = "https://shop.example.com/products/review?pack=1"
PUBLIC = ip_address("93.184.216.34")
CATALOG = {
    "@type": "Product",
    "name": "Образец Brand U-84",
    "sku": "U-84",
    "brand": {"@type": "Brand", "name": "Brand"},
    "category": "Бумага офисная",
    "offers": {"@type": "Offer", "price": "13.2500", "priceCurrency": "BYN"},
    "additionalProperty": [
        {"name": "Формат", "value": "A4"},
        {"name": "Плотность", "value": "80 г/м²"},
        {"name": "Бренд", "value": "Brand"},
        {"name": "Совместимость", "value": "версия U-84"},
    ],
}


def markup(body: str, url: str = URL) -> ProductPage:
    return ProductPage(url, body.encode("utf-8"), "utf-8")


def data(node: object) -> ProductPage:
    return markup(f'<script type="application/ld+json">{json.dumps(node)}</script>')


class FixtureStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            yield chunk


class ProductHttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_pins_address_and_uses_original_host_for_tls(self) -> None:
        transport = httpx.MockTransport(self.assert_pinned_request)
        client = httpx.AsyncClient(transport=transport)
        with patch("app.core.product_http.httpx.AsyncClient", return_value=client) as factory:
            result = await read_at_address(URL, PUBLIC)
        self.assertFalse(factory.call_args.kwargs["trust_env"])
        self.assertIsInstance(result, ProductPage)
        assert isinstance(result, ProductPage)
        self.assertEqual(result.url, URL)
        self.assertEqual(result.encoding, "windows-1251")

    def assert_pinned_request(self, request: httpx.Request) -> httpx.Response:
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.url.host, str(PUBLIC))
        self.assertEqual(request.url.raw_path, b"/products/review?pack=1")
        self.assertEqual(request.headers["Host"], "shop.example.com")
        self.assertEqual(request.extensions["sni_hostname"], "shop.example.com")
        self.assertNotIn("Cookie", request.headers)
        return httpx.Response(
            200, headers={"content-type": "text/html; charset=windows-1251"},
            stream=FixtureStream([b"<html>fixture</html>"]),
        )

    async def test_redirect_is_resolved_and_rechecked(self) -> None:
        redirect = "https://new.example.com/item"
        result = ProductPage(redirect, b"example")
        with (
            patch("app.core.product_http.public_addresses", new_callable=AsyncMock) as resolve,
            patch("app.core.product_http.read_at_address", new_callable=AsyncMock) as read,
        ):
            resolve.return_value = [PUBLIC]
            read.side_effect = [redirect, result]
            self.assertEqual(await download_product_page(URL), result)
            self.assertEqual([call.args for call in resolve.await_args_list], [(URL,), (redirect,)])
            self.assertEqual([call.args[0] for call in read.await_args_list], [URL, redirect])

    async def test_dns_blocks_mixed_local_results(self) -> None:
        endpoints = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (str(address), 443))
            for address in (PUBLIC, ip_address("192.168.10.11"))
        ]
        loop = asyncio.get_running_loop()
        with patch.object(loop, "getaddrinfo", new=AsyncMock(return_value=endpoints)):
            with self.assertRaisesRegex(ValueError, "публичного импорта"):
                await public_addresses(URL)

    async def test_redirect_errors_and_bounded_stream(self) -> None:
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            await read_response(httpx.Response(302, headers={"location": "http://example.org/"}), URL)
        with self.assertRaisesRegex(ValueError, "HTML"):
            await read_response(httpx.Response(200, headers={"content-type": "image/png"}), URL)
        response = httpx.Response(
            200, headers={"content-type": "text/html"},
            stream=FixtureStream([b"a" * MAX_PAGE, b"b"]),
        )
        try:
            with self.assertRaisesRegex(ValueError, "велика"):
                await read_response(response, URL)
        finally:
            await response.aclose()


class PurchaseSpecTests(unittest.TestCase):
    def test_selects_page_product_and_keeps_source_facts_separate(self) -> None:
        candidates = {"@graph": [
            {"@type": "Product", "name": "Другая карточка", "@id": "#other", "url": "https://[broken"},
            {"@type": "WebPage", "mainEntity": {"@id": "#main"}},
            {**CATALOG, "@id": "#main"},
        ]}
        card, = parse_product_page(data(candidates), NOW)
        draft = prepare_purchase_spec(card, PurchaseSpec(quantity="3,50", unit="уп."))
        self.assertEqual([row.parameter for row in draft.selected], ["Формат", "Плотность"])
        self.assertEqual(draft.require_export_data(), Decimal("3.5"))
        self.assertEqual(draft.source, card)
        self.assertEqual(draft.source.price.amount if draft.source and draft.source.price else None, Decimal("13.25"))

    def test_competing_products_do_not_share_page_table(self) -> None:
        document = markup(
            f'<script type="application/ld+json">{json.dumps([CATALOG, {**CATALOG, "name": "Вариант 2"}])}</script>'
            '<h2>Характеристики</h2><table><tr><td>Общая таблица</td><td>500</td></tr></table>',
        )
        cards = parse_product_page(document, NOW)
        self.assertEqual(len(cards), 2)
        self.assertTrue(all(fact.name != "Общая таблица" for card in cards for fact in card.facts))

    def test_imports_microdata_and_ignores_nested_product_properties(self) -> None:
        card, = parse_product_page(markup("""
            <section itemscope itemtype="https://schema.org/Product">
              <span itemprop="name">Товар</span>
              <div itemscope itemtype="https://schema.org/Product">
                <meta itemprop="color" content="зелёный">
              </div>
              <meta itemprop="color" content="белый">
              <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
                <meta itemprop="price" content="14.95">
                <meta itemprop="priceCurrency" content="BYN">
              </div>
            </section>
        """), NOW)
        self.assertEqual([(item.name, item.value) for item in card.facts], [("Цвет", "белый")])
        self.assertEqual(card.price.amount if card.price else None, Decimal("14.95"))

    def test_microdata_multiple_prices_require_manual_selection(self) -> None:
        card, = parse_product_page(markup("""
            <section itemscope itemtype="https://schema.org/Product">
              <span itemprop="name">Товар</span>
              <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
                <meta itemprop="price" content="14.95"><meta itemprop="priceCurrency" content="BYN">
              </div>
              <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
                <meta itemprop="price" content="15.95"><meta itemprop="priceCurrency" content="BYN">
              </div>
            </section>
        """), NOW)
        self.assertIsNone(card.price)

    def test_unrelated_page_is_not_a_product(self) -> None:
        with self.assertRaisesRegex(ValueError, "карточки"):
            parse_product_page(markup("<h1>Поставщики</h1><p>Описание сайта</p>"), NOW)

    def test_exports_working_docx_without_prices_or_brand_by_default(self) -> None:
        card, = parse_product_page(data(CATALOG), NOW)
        draft = prepare_purchase_spec(card, PurchaseSpec(
            subject="Офисная бумага", quantity="14", unit="пачка", acceptance="Проверить маркировку упаковки",
        ))
        result = docx_bytes(draft)
        document = Document(io.BytesIO(result))
        self.assertEqual([tuple(cell.text for cell in row.cells) for row in document.tables[0].rows], [
            ("Параметр", "Требование"), ("Формат", "A4"), ("Плотность", "80 г/м²"),
        ])
        for include in (False, True):
            with ZipFile(io.BytesIO(docx_bytes(draft, include))) as bundle:
                body = bundle.read("word/document.xml").decode("utf-8")
            self.assertEqual("Brand" in body, include)
            self.assertEqual("13.25 BYN" in body, include)
            self.assertIn("Проверить маркировку упаковки", body)

    def test_price_needs_review_and_keeps_its_own_calculation_group(self) -> None:
        card, = parse_product_page(data(CATALOG), NOW)
        price = listing_source(card, Decimal(5), "пачка")
        self.assertEqual(MarketStudy(sources=(price,)).estimates(), [])
        approved = price.model_copy(update={"included": True})
        self.assertEqual(MarketStudy(sources=(approved,)).estimates(), [
            ("Цена из каталога", "пачка", 1, Decimal("2.65"), Decimal("2.65"), Decimal("2.65")),
        ])

    def test_manual_rows_and_conflicting_selection(self) -> None:
        rows = pasted_requirements("Формат:\tA4\nПлотность: 80 г/м²\nтекст без значения\nФормат: A4")
        self.assertEqual(len(rows), 2)
        spec = PurchaseSpec(
            subject="Бумага", quantity="10", unit="уп.", requirements=(
                *rows, SpecRow(parameter="формат", requirement="A3"),
            ),
        )
        with self.assertRaisesRegex(ValueError, "согласованное требование"):
            docx_bytes(spec)
