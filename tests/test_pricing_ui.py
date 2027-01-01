"""Пользовательские действия в подготовке закупки и заявки без внешних порталов."""

import os
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core.bid import BidPlan, LotQuote
from app.core.market import MarketSource
from app.core.procurement import PriceEvidence, ProcurementDraft, ProcurementLine
from app.core.purchase_spec import PurchaseSpec, SpecRow
from app.database.models import Tender

# isort: split
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox, QWidget

from app.ui.bid import BidDialog
from app.ui.bid_scenario import BidScenarioDialog
from app.ui.procurement import ProcurementPage


class PricingWidgets(unittest.TestCase):
    app: object

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "legacy.json"
        self.page = ProcurementPage(self.path)
        self.addCleanup(self.page.deleteLater)
        spec = PurchaseSpec(
            subject="Бумага", quantity="10", unit="шт.",
            requirements=(SpecRow(parameter="Тип", requirement="A4"),),
        )
        self.line = ProcurementLine(spec=spec, evidence=tuple(
            PriceEvidence(source=MarketSource(
                kind="quote", title="Бумага", origin=f"Компания {i}", amount=Decimal(price),
                quantity=Decimal(1), unit="шт.",
            )) for i, price in enumerate((10, 11, 42))
        ))
        self.page.restore_draft()
        self.page.present(ProcurementDraft(lines=(self.line, ProcurementLine(spec=spec), ProcurementLine())))

    def tearDown(self) -> None:
        self.page.timer.stop()

    def test_filter_and_jump_to_prices_or_spec(self) -> None:
        page = self.page
        page.views.setCurrentWidget(page.overview)
        page.overview.problems.setChecked(True)
        self.assertTrue(page.overview.table.isRowHidden(0))
        self.assertEqual(page.index, 1)
        self.assertEqual(page.selector.currentIndex(), 1)
        page.overview.open_row(1, 0)
        self.assertIs(page.views.currentWidget(), page.prices)
        page.views.setCurrentWidget(page.overview)
        page.overview.table.setCurrentCell(2, 0)
        page.overview.open_row(2, 0)
        self.assertEqual(page.index, 2)
        self.assertIs(page.views.currentWidget(), page.editor)
        self.assertEqual(page.current().lines[0], self.line)

    def test_saved_method_and_source_deletion(self) -> None:
        page = self.page
        page.views.setCurrentWidget(page.prices)
        page.prices.method.setCurrentIndex(page.prices.method.findData("median"))
        self.assertIn("110,00", page.summary.text())
        page.prices.table.setCurrentCell(2, 1)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            page.prices.delete_button.click()
        self.assertIn("105,00", page.summary.text())
        page.selector.setCurrentIndex(1)
        self.assertEqual(page.prices.method.currentData(), "mean")
        page.flush_draft()
        restored = ProcurementPage(self.path)
        self.addCleanup(restored.deleteLater)
        restored.restore_draft()
        self.assertEqual(restored.prices.method.currentData(), "median")
        self.assertEqual(len(restored.lines[0].evidence), 2)
        self.assertIn("105,00", restored.summary.text())

    def test_spec_export_focuses_broken_requirements_even_if_another_line_lacks_price(self) -> None:
        page = self.page
        page.write_file("spec")
        self.assertIs(page.views.currentWidget(), page.overview)
        self.assertEqual(page.index, 2)
        self.assertIn("Позиция 3", page.status.text())
        page.selector.setCurrentIndex(0)
        self.assertFalse(page.overview.problems.isChecked())
        self.assertEqual(page.overview.table.currentRow(), 0)

    def test_export_filtered_preview_contains_every_position(self) -> None:
        from openpyxl import load_workbook

        self.page.views.setCurrentWidget(self.page.overview)
        self.page.overview.problems.setChecked(True)
        target = self.path.with_name("review")
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")):
            self.page.overview.export_sheet.emit()
        book = load_workbook(target.with_suffix(".xlsx"))
        self.assertEqual(book["Закупка"].max_row, 5)
        self.assertEqual(book["Закупка"]["H2"].value, 210)

    def test_recheck_all_skips_untitled_drafts(self) -> None:
        requests = []
        self.page.analogues_requested.connect(lambda specs, _cards: requests.append(specs))
        self.page.overview.compare_all.emit()
        self.assertEqual([i for i, _spec in requests[0]], [0, 1])
        self.assertFalse(self.page.views.isEnabled())
        self.page.failed("Отменено")
        self.assertTrue(self.page.views.isEnabled())

    def test_scenario_cancel_then_transfer_only_changes_prices_and_related_checks(self) -> None:
        plan = BidPlan(
            revision=1, lots=("1", "2"), by_lot=True,
            checked=("requirements", "eligibility", "contract", "price", "package"),
            quotes=(
                LotQuote(lot="1", price=Decimal(1000), costs=Decimal(500)),
                LotQuote(lot="2", price=Decimal(500), costs=Decimal(410)),
            ),
        )
        tender = Tender(
            title="Поставка", external_id="1001", revision=1, bid_plan=plan.model_dump(mode="json"),
            url="https://gias.by/", lots=[],
        )
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        dialog = BidDialog(parent, tender, ["1", "2"], "ГИАС")
        with patch.object(BidScenarioDialog, "exec", return_value=QDialog.DialogCode.Rejected):
            dialog.open_scenario()
        self.assertEqual(dialog.draft(), plan)

        def decrease(widget: BidScenarioDialog) -> int:
            widget.percent.setValue(5)
            return QDialog.DialogCode.Accepted

        with patch.object(BidScenarioDialog, "exec", decrease):
            dialog.open_scenario()
        updated = dialog.draft()
        assert updated
        self.assertEqual(updated.total("price"), Decimal(1425))
        self.assertEqual(updated.total("costs"), Decimal(910))
        self.assertEqual(updated.checked, ("requirements", "eligibility", "contract"))
        self.assertIn("3 из 5", dialog.progress.text())
        self.assertEqual(tender.bid_plan, plan.model_dump(mode="json"))
