"""Перенос выбранных документов и цен без потери реквизитов и объёмов."""

import os
import unittest
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from app.core.market import ArchiveReference, MarketSource
from app.core.market_transfer import initial_spec, preview_transfer
from app.core.procurement import (
    MAX_OFFERS,
    PriceEvidence,
    ProcurementDraft,
    ProcurementLine,
    calculate_line,
    evidence_verdicts,
    load_procurement,
)
from app.core.purchase_spec import PurchaseSpec
from app.database.types import Portal

# isort: split
from PySide6.QtWidgets import QApplication, QDialog

from app.ui.market import MarketPage
from app.ui.market_transfer import MarketTransferDialog

QUOTE = MarketSource(
    kind="contract", title="Картридж", origin="ООО «Бумага»", amount=Decimal("720"),
    quantity=Decimal(12), unit="штука", currency="BYN", date_basis="record",
    url="https://example.org/a", on_date=date(2026, 12, 4), terms="Доставка включена",
    lot="2", okrb="12.34",
)
DOCUMENT = MarketSource(
    kind="document", title="Договор.pdf", origin="ГИАС № 12345", url="https://example.org/a",
    excerpt="Условия оплаты по договору", archive=ArchiveReference(
        portal=Portal.GIAS, number="12345", file_id="77", checksum="a" * 64,
    ),
)
LINE = ProcurementLine(spec=PurchaseSpec(subject="Картриджи", quantity="3", unit="шт."))


class MarketTransferTests(unittest.TestCase):
    def test_source_pack_does_not_determine_order_volume(self) -> None:
        spec = initial_spec((QUOTE, DOCUMENT))
        self.assertEqual((spec.unit, spec.subject, spec.quantity), ("штука", "Картридж", ""))
        self.assertEqual(initial_spec((QUOTE,), quantity="55").quantity, "55")
        self.assertFalse(initial_spec((QUOTE, QUOTE.model_copy(update={"unit": "кг"}))).unit)

    def test_explicit_confirmation_and_provenance(self) -> None:
        items = (QUOTE, DOCUMENT)
        held = preview_transfer(LINE, items).apply()
        self.assertFalse(any(item.source.included for item in held.evidence))
        with self.assertRaises(ValueError):
            calculate_line(held)
        line = preview_transfer(LINE, items, confirm=True).apply()
        self.assertEqual(calculate_line(line).total, Decimal("180.00"))
        self.assertEqual(evidence_verdicts(line), ("В расчёте", "Документ без цены"))
        self.assertEqual(line.evidence[0].source, QUOTE)
        draft = ProcurementDraft(lines=(line,))
        restored = load_procurement(draft.model_dump_json().encode())
        self.assertEqual(restored.lines[0].evidence[1].source.archive, DOCUMENT.archive)
        self.assertEqual(restored.lines[0].evidence[1].source.excerpt, DOCUMENT.excerpt)
        self.assertTrue(DOCUMENT.included)

    def test_transfer_never_overrides_previous_selection(self) -> None:
        existing = preview_transfer(LINE, (QUOTE,)).apply()
        duplicate = QUOTE.model_copy(update={"url": QUOTE.url + "?utm_medium=forum"})
        added = preview_transfer(existing, (duplicate, DOCUMENT, DOCUMENT), confirm=True)
        self.assertEqual(len(added.additions), 1)
        self.assertEqual(added.apply().evidence[0], existing.evidence[0])
        with self.assertRaises(ValueError):
            preview_transfer(existing, (duplicate,), confirm=True).apply()

    def test_noncomparable_and_excluded_prices_remain_off(self) -> None:
        exclusions: tuple[dict[str, object], ...] = (
            {"currency": "USD"}, {"unit": "кг"}, {"included": False}, {"quantity": None},
        )
        items = tuple(
            QUOTE.model_copy(update={"url": f"https://example.org/{i}", **changes})
            for i, changes in enumerate(exclusions)
        )
        transfer = preview_transfer(LINE, items, confirm=True)
        self.assertEqual(transfer.verdicts[2], "Исключён в подборке")
        self.assertFalse(any(x.source.included for x in transfer.additions))

    def test_capacity_is_checked_before_modifying_anything(self) -> None:
        existing = tuple(PriceEvidence(source=QUOTE.model_copy(update={"lot": str(i + 10)}))
                         for i in range(MAX_OFFERS - 1))
        line = LINE.model_copy(update={"evidence": existing})
        with self.assertRaisesRegex(ValueError, "Свободных мест"):
            preview_transfer(line, (QUOTE, DOCUMENT)).apply()
        self.assertEqual(len(line.evidence), MAX_OFFERS - 1)
        self.assertEqual(len(preview_transfer(line, (DOCUMENT,)).apply().evidence), MAX_OFFERS)


class MarketTransferUI(unittest.TestCase):
    app: object

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.page = MarketPage()
        self.addCleanup(self.page.deleteLater)

    def test_move_two_search_results_to_existing_line(self) -> None:
        page = self.page
        page.procurement.present(ProcurementDraft(lines=(LINE,)))
        page.show_results([QUOTE, DOCUMENT], "")
        page.results_table.selectAll()
        self.assertTrue(page.transfer_result.isEnabled())

        def confirm(widget: MarketTransferDialog) -> int:
            self.assertFalse(widget.confirm.isChecked())
            widget.confirm.setChecked(True)
            return QDialog.DialogCode.Accepted

        with patch.object(MarketTransferDialog, "exec", confirm):
            page.transfer_sources(False)
        self.assertIs(page.views.currentWidget(), page.procurement)
        line = page.procurement.current().lines[0]
        self.assertEqual(line.spec, LINE.spec)
        self.assertEqual(calculate_line(line).total, Decimal("180.00"))
        page.procurement.prices.table.setCurrentCell(1, 1)
        opened: list[ArchiveReference] = []
        page.archive_requested.connect(opened.append)
        page.procurement.prices.review_current()
        self.assertEqual(opened, [DOCUMENT.archive])
        self.assertTrue(page.results[1].included)

    def test_study_to_new_position_or_cancel(self) -> None:
        page = self.page
        page.append_sources([QUOTE])
        page.study_table.selectRow(0)
        page.subject.setText("Расходные материалы")
        page.amount.setText("36")
        page.unit.setText("шт")
        with patch.object(MarketTransferDialog, "exec", return_value=QDialog.DialogCode.Rejected):
            page.transfer_sources(True)
        self.assertEqual(page.procurement.lines, [])
        with patch.object(MarketTransferDialog, "exec", return_value=QDialog.DialogCode.Accepted):
            page.transfer_sources(True)
        line, = page.procurement.current().lines
        self.assertEqual((line.spec.subject, line.spec.quantity), ("Расходные материалы", "36"))
        self.assertFalse(line.evidence[0].source.included)

    def test_changing_position_invalidates_confirmation(self) -> None:
        dialog = MarketTransferDialog(self.page, (QUOTE,), (LINE,), 0, LINE.spec)
        dialog.confirm.setChecked(True)
        dialog.destination.setCurrentIndex(1)
        self.assertFalse(dialog.confirm.isChecked())
        self.assertFalse(dialog.preview.additions[0].source.included)
        dialog.unit.setText("кг")
        self.assertFalse(dialog.confirm.isEnabled())
