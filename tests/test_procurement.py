import unittest
from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from docx import Document

from app.core.market import MarketSource
from app.core.procurement import (
    PriceEvidence,
    ProcurementDraft,
    ProcurementLine,
    calculate_line,
    load_procurement,
    match_item,
    merge_evidence,
    product_links,
)
from app.core.procurement_report import procurement_docx
from app.core.procurement_search import catalog_links, find_comparisons, import_batch
from app.core.product_card import ListedPrice, ProductCard, ProductFact
from app.core.product_http import ProductPage
from app.core.purchase_spec import PurchaseSpec, SpecRow
from app.database.connection import Database

INKOM = "https://inkomservis.by"
PAPER = "https://www.inksystem.com.by/photopaper/office-paper/product.html"
NOW = datetime(2026, 12, 30, 11, 0, tzinfo=UTC)
SPEC = PurchaseSpec(
    subject="Бумага офисная A4", quantity="3", unit="уп.",
    requirements=(SpecRow(parameter="Формат", requirement="A4"),),
)


def product(url: str, title: str = "Офисная бумага А4") -> ProductCard:
    return ProductCard(
        title=title, url=url, observed_at=NOW,
        facts=(ProductFact(name="Формат", value="А4", origin="table"),),
        price=ListedPrice(amount=Decimal(17), currency="BYN"),
    )


def evidence(
    value: str, units: str, url: str, unit: str = "пачка", currency: str = "BYN", included: bool = True,
) -> PriceEvidence:
    return PriceEvidence(source=MarketSource(
        kind="listing", title="Бумага", origin="Поставщик", amount=Decimal(value),
        quantity=Decimal(units), unit=unit, url=url, currency=currency, included=included,
    ))


class ProcurementTests(unittest.TestCase):
    def test_links_keep_order_and_remove_tracking_duplicates(self) -> None:
        self.assertEqual(product_links(f"{PAPER}\n{PAPER}?utm_source=mail\n{INKOM}/a"), (PAPER, f"{INKOM}/a"))
        with self.assertRaises(ValueError):
            product_links(PAPER + "\nfile:///local")

    def test_old_draft_opens_as_single_position_and_round_trips(self) -> None:
        old = load_procurement(SPEC.model_dump_json().encode())
        self.assertEqual(old.lines[0].spec, SPEC)
        self.assertEqual(load_procurement(old.model_dump_json().encode()), old)

    def test_price_validates_currency_volume_unit_and_deduplicates(self) -> None:
        line = ProcurementLine(spec=SPEC, evidence=(
            evidence("1", "3", PAPER),
            evidence("100", "3", f"{PAPER}?utm_source=site"),
            evidence("2", "3", f"{INKOM}/2"),
            evidence("8", "1", f"{INKOM}/3", unit="лист"),
            evidence("8", "1", f"{INKOM}/4", currency="USD"),
            evidence("8", "1", f"{INKOM}/5", included=False),
        ))
        result = calculate_line(line)
        self.assertEqual(result.total, Decimal("1.50"))
        self.assertEqual(result.unit_price, Decimal("0.5"))
        self.assertEqual([index for index, _ in result.accepted], [1, 3])
        self.assertEqual(merge_evidence(line.evidence[:1], line.evidence[1:2]), line.evidence[:1])

    def test_price_rounds_once_per_position(self) -> None:
        fraction = ProcurementLine(spec=SPEC, evidence=(evidence("1", "6", PAPER),))
        self.assertEqual(calculate_line(fraction).total, Decimal("0.50"))
        large = ProcurementLine(
            spec=SPEC.model_copy(update={"quantity": "9223372036854"}),
            evidence=(evidence("92233720368547758.07", "0.000001", PAPER),),
        )
        self.assertGreater(calculate_line(large).total, Decimal("1e35"))

    def test_docx_has_two_positions_and_explains_exclusions(self) -> None:
        first = ProcurementLine(spec=SPEC, evidence=(
            evidence("17", "1", PAPER),
            evidence("12.6", "1", f"{INKOM}/1"),
            evidence("17", "1", f"{INKOM}/other", currency="GBP"),
        ))
        second = ProcurementLine(
            spec=SPEC.model_copy(update={"subject": "Архивная бумага", "quantity": "2"}),
            evidence=(evidence("29.09", "1", f"{INKOM}/3"),),
        )
        doc = Document(BytesIO(procurement_docx(ProcurementDraft(lines=(first, second)))))
        self.assertIn("Итого — 102,58 BYN", [paragraph.text for paragraph in doc.paragraphs])
        self.assertEqual(len(doc.tables), 4)
        self.assertIn("Валюта отлична от BYN", doc.tables[2].rows[-1].cells[2].text)
        self.assertIn(PAPER, doc.tables[2].rows[1].cells[0].text)
        with self.assertRaisesRegex(ValueError, "Позиция 2"):
            procurement_docx(ProcurementDraft(lines=(first, second.model_copy(update={"evidence": ()}))))

    def test_match_displays_conflicting_formats(self) -> None:
        initial = product(PAPER)
        other = product(f"{INKOM}/a3").model_copy(update={
            "facts": (ProductFact(name="Размер бумаги", value="А3", origin="table"),),
        })
        self.assertIsNone(match_item(SPEC, "Степлер канцелярский"))
        self.assertIn("формат", match_item(SPEC.model_copy(update={"source": initial}), other.title, other) or "")

    def test_catalog_links_ignore_external_navigation_and_rank_format(self) -> None:
        page = ProductPage(
            f"{INKOM}/search",
            '''<a class="item" href="/cart">Бумага офисная А4</a>
               <a class="item" href="https://other.example.com/card">Бумага офисная А4</a>
               <a class="item" href="/paper-a3">Бумага офисная А3</a>
               <a class="item" href="/paper-a4?search=paper">Бумага офисная А4</a>
            '''.encode(), "utf-8",
        )
        self.assertEqual(
            catalog_links(page, "inkomservis.by", ".item", SPEC),
            [f"{INKOM}/paper-a4", f"{INKOM}/paper-a3"],
        )


class ResearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_source_failure_keeps_successful_cards_in_input_order(self) -> None:
        async def fetch(url: str) -> list[ProductCard]:
            if url != PAPER:
                raise ValueError("Недоступен")
            return [product(url)]

        with patch("app.core.procurement_search.import_product", fetch):
            batch = await import_batch((f"{INKOM}/missing", PAPER))
        self.assertEqual(batch[0].error, "Недоступен")
        self.assertEqual(batch[1].cards[0].url, PAPER)

    async def test_autosearch_fetches_candidate_and_keeps_source_unchecked(self) -> None:
        async def page(url: str) -> ProductPage:
            if url.startswith(INKOM):
                return ProductPage(url, '''
                    <div class="product-thumb"><div class="caption">
                    <a href="/candidate">Бумага офисная А4</a></div></div>
                '''.encode(), "utf-8")
            raise ValueError("Временно недоступен")

        async def fetch(url: str) -> list[ProductCard]:
            return [product(url)]

        initial = product(PAPER)
        with TemporaryDirectory() as work:
            db = Database(Path(work))
            await db.initialize()
            try:
                with (
                    patch("app.core.procurement_search.download_product_page", page),
                    patch("app.core.procurement_search.import_product", fetch),
                ):
                    result = await find_comparisons(db, SPEC.model_copy(update={"source": initial}), (initial,))
            finally:
                await db.close()
        self.assertEqual({entry.source.url for entry in result.evidence}, {PAPER, f"{INKOM}/candidate"})
        self.assertTrue(all(not row.source.included and row.source.quantity is None for row in result.evidence))
        self.assertIn("Временно недоступен", result.errors[0])
