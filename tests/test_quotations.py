"""Запрос цены, разбор ответов и матрица сопоставимых предложений."""

import os
import unittest
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import load_workbook

from app.core.config import MINSK
from app.core.market import MarketSource
from app.core.procurement import (
    PriceEvidence,
    ProcurementDraft,
    ProcurementLine,
    calculate_line,
    evidence_verdicts,
    load_procurement,
)
from app.core.procurement_xlsx import procurement_xlsx
from app.core.purchase_spec import PurchaseSpec, SpecRow
from app.core.quotations import compare_vendors, import_quotes
from app.core.quote_workbook import quotation_template, read_quotation
from app.database.types import utc_now

# isort: split
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog

from app.ui.procurement import ProcurementPage
from app.ui.quotations import QuoteImportDialog, SupplierComparison

TODAY = utc_now().astimezone(MINSK).date()
PAPER = PurchaseSpec(
    subject="Бумага", quantity="25", unit="пачка", okrb="12.45",
    requirements=(
        SpecRow(parameter="Тип", requirement="А4"),
        SpecRow(parameter="Торговая марка", requirement="Закрытая марка", included=False),
    ), delivery="Доставка до склада", acceptance="По накладной",
)
PENS = PurchaseSpec(subject="Ручки", quantity="100", unit="шт.",
                    requirements=(SpecRow(parameter="Цвет", requirement="синий"),))
REQUEST = ProcurementDraft(lines=(ProcurementLine(spec=PAPER), ProcurementLine(spec=PENS)))


def response(
    name: str = "Офис", prices: tuple[int | str | None, int | str | None] = (250, 180),
    request: ProcurementDraft = REQUEST, *, changes: dict[str, str | float | date] | None = None,
) -> bytes:
    book = load_workbook(BytesIO(quotation_template(request)))
    vendor = book["Поставщик"]
    vendor["B2"] = name
    vendor["B3"] = TODAY - timedelta(days=1)
    vendor["B4"] = TODAY + timedelta(days=5)
    vendor["B5"] = "КП-1"
    vendor["B6"] = "С доставкой"
    for i, value in enumerate(prices, 2):
        book["Цены"][f"F{i}"] = value
    for where, data in (changes or {}).items():
        tab, address = where.split("_")
        book[tab][address] = data
    out = BytesIO()
    book.save(out)
    return out.getvalue()


class QuotesTests(unittest.TestCase):
    def test_supplier_template_has_no_private_information(self) -> None:
        secret = PriceEvidence(source=MarketSource(
            title="Конкурент", kind="listing", origin="Магазин", url="https://example.org/private",
            amount=Decimal("52.01"), quantity=Decimal(1), unit="пачка",
        ))
        draft = ProcurementDraft(lines=(ProcurementLine(
            spec=PAPER, evidence=(secret,), basis="Внутренняя цена",
        ),))
        book = load_workbook(BytesIO(quotation_template(draft)))
        self.assertEqual(book.sheetnames, ["Поставщик", "Цены", "Требования"])
        texts = str([cell.value for ws in book for row in ws for cell in row])
        for private in ("Конкурент", "Закрытая марка", "example.org", "52.01", "Внутренняя цена"):
            self.assertNotIn(private, texts)
        self.assertIn("Доставка до склада", texts)
        self.assertIsNone(book["Цены"]["F2"].value)

    def test_positive_partial_and_explicit_review(self) -> None:
        offer = read_quotation(REQUEST, response(prices=("200,12", None)))
        preview = import_quotes(REQUEST, (offer,))
        self.assertEqual(preview.counts, (1, 0))
        self.assertEqual(compare_vendors(preview.updated), ())
        approved = import_quotes(REQUEST, (offer,), approved=True)
        line = approved.updated.lines[0]
        self.assertEqual(calculate_line(line).total, Decimal("200.12"))
        self.assertEqual(line.evidence[0].source.terms, "С доставкой")
        self.assertEqual(line.evidence[0].valid_until, TODAY + timedelta(days=5))
        self.assertIsNone(compare_vendors(approved.updated)[0].total)
        self.assertEqual(load_procurement(approved.updated.model_dump_json().encode()), approved.updated)

    def test_all_or_nothing_validation(self) -> None:
        cases: tuple[tuple[dict[str, str | float | date], str], ...] = (
            ({"Цены_C2": 1}, "Позиция 1"),
            ({"Цены_D3": "пачка"}, "Позиция 2"),
            ({"Цены_F3": 0}, "F3"),
            ({"Цены_F3": 0.051}, "F3"),
            ({"Цены_F3": "=1+2"}, "формулу"),
            ({"Поставщик_B2": ""}, "поставщик"),
            ({"Поставщик_B3": TODAY + timedelta(days=2)}, "дату выпуска"),
            ({"Требования_C2": "A5"}, "Требования"),
        )
        for changes, message in cases:
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, message):
                read_quotation(REQUEST, response(changes=changes))
        with self.assertRaisesRegex(ValueError, "нет цен"):
            read_quotation(REQUEST, response(prices=(None, None)))
        with self.assertRaises(ValueError):
            read_quotation(REQUEST, b"wrong")
        with self.assertRaisesRegex(ValueError, "Позиция 1"):
            quotation_template(ProcurementDraft(lines=(ProcurementLine(),)))

    def test_expiry_duplicate_and_update(self) -> None:
        offer = read_quotation(REQUEST, response())
        first = import_quotes(REQUEST, (offer,), approved=True)
        self.assertEqual(import_quotes(first.updated, (offer,)).changed, 0)
        other = read_quotation(REQUEST, response(prices=(150, 100)))
        with self.assertRaisesRegex(ValueError, "одного поставщика"):
            import_quotes(REQUEST, (offer, other))
        self.assertEqual(import_quotes(first.updated, (other,)).changed, 0)
        changed = import_quotes(first.updated, (other,), replace=True)
        self.assertEqual(changed.replaces, 2)
        self.assertFalse(changed.updated.lines[0].evidence[0].source.included)
        expiry = TODAY + timedelta(days=7)
        self.assertEqual(import_quotes(REQUEST, (offer,), approved=True, today=expiry).changed, 0)
        with patch("app.core.procurement.utc_now", return_value=utc_now() + timedelta(days=7)):
            self.assertEqual(evidence_verdicts(first.updated.lines[0]), ("Срок истёк",))

    def test_changed_request_invalidates_volume_and_terms(self) -> None:
        reply = read_quotation(REQUEST, response())
        previous = import_quotes(REQUEST, (reply,), approved=True).updated
        for changes in ({"quantity": "99"}, {"delivery": "Самовывоз"}, {"okrb": "111"}):
            edited = previous.lines[0].model_copy(update={"spec": PAPER.model_copy(update=changes)})
            self.assertEqual(evidence_verdicts(edited), ("Запрос изменён",))
            with self.assertRaises(ValueError):
                calculate_line(edited)

    def test_low_partial_offer_does_not_rank_ahead_of_complete_offer(self) -> None:
        replies = (
            read_quotation(REQUEST, response("Канцелярия", (250, 120))),
            read_quotation(REQUEST, response("Склад", (None, 50))),
            read_quotation(REQUEST, response("Бумага", (100, 145))),
        )
        full = import_quotes(REQUEST, replies, approved=True).updated
        vendors = compare_vendors(full)
        self.assertEqual([v.supplier for v in vendors], ["Бумага", "Канцелярия", "Склад"])
        self.assertEqual([v.total for v in vendors], [Decimal(245), Decimal(370), None])
        book = load_workbook(BytesIO(procurement_xlsx(full)))
        self.assertEqual(book["Предложения"]["C2"].value, 245)
        self.assertIsNone(book["Предложения"]["C4"].value)

    def test_supplier_cannot_modify_prior_manual_price(self) -> None:
        manual = PriceEvidence(source=MarketSource(
            kind="quote", title="Бумага", origin="Офис", amount=Decimal(190), quantity=Decimal(25), unit="пачка",
        ))
        line = ProcurementLine(spec=PAPER, evidence=(manual,))
        draft = ProcurementDraft(lines=(line, REQUEST.lines[1]))
        preview = import_quotes(draft, (read_quotation(REQUEST, response()),), replace=True, approved=True)
        self.assertEqual(preview.updated.lines[0], line)
        self.assertEqual(preview.counts, (0, 1))

    def test_partial_replacement_is_not_combined_with_older_quote(self) -> None:
        first = read_quotation(REQUEST, response())
        partial = read_quotation(REQUEST, response(prices=(185, None)))
        prior = import_quotes(REQUEST, (first,), approved=True).updated
        outcome = import_quotes(prior, (partial,), approved=True, replace=True)
        offers = compare_vendors(outcome.updated)
        self.assertEqual(len(offers), 2)
        self.assertTrue(all(v.total is None and v.count == 1 for v in offers))
        self.assertEqual(outcome.replaces, 1)


class QuoteWidgets(unittest.TestCase):
    app: object

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.page = ProcurementPage(self.root / "spec.json")
        self.addCleanup(self.page.deleteLater)
        self.page.present(REQUEST)

    def test_import_confirm_and_comparison(self) -> None:
        paths = []
        for i, name in enumerate(("Линия", "Печать")):
            path = self.root / f"{i}.xlsx"
            path.write_bytes(response(name))
            paths.append(str(path))

        def accept(dialog: QuoteImportDialog) -> int:
            self.assertFalse(dialog.approve.isChecked())
            dialog.approve.setChecked(True)
            return QDialog.DialogCode.Accepted

        with (
            patch.object(QFileDialog, "getOpenFileNames", return_value=(paths, "")),
            patch.object(QuoteImportDialog, "exec", accept),
        ):
            self.page.import_replies()
        self.assertEqual(self.page.views.currentIndex(), 2)
        current = self.page.current()
        dialog = SupplierComparison(self.page, current)
        self.assertEqual(dialog.table.rowCount(), 2)
        self.assertIn("430,00", dialog.note.text())
        assert self.page.library
        self.assertEqual(self.page.library.load(self.page.library.entries()[0]), REQUEST)

    def test_malformed_second_answer_cancels_the_batch(self) -> None:
        a, b = self.root / "a.xlsx", self.root / "b.xlsx"
        a.write_bytes(response())
        b.write_bytes(b"broken")
        with patch.object(QFileDialog, "getOpenFileNames", return_value=([str(a), str(b)], "")):
            self.page.import_replies()
        self.assertIn(b.name, self.page.status.text())
        self.assertEqual(self.page.current(), REQUEST)

    def test_menu_creates_template(self) -> None:
        dest = self.root / "template.xlsx"
        menu = self.page.overview.offers.menu()
        assert menu is not None
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(dest), "")):
            menu.actions()[0].trigger()
        self.assertTrue(dest.is_file())
