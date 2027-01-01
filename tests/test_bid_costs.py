"""Статьи затрат, локальная смета лота и перенос цен без потери расчёта."""

import os
import unittest
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from openpyxl import load_workbook
from pydantic import ValidationError

from app.core.bid import BidPlan, LotQuote
from app.core.bid_costs import CostItem, allocate_costs, total_costs
from app.core.bid_report import bid_xlsx
from app.database.models import Tender

# isort: split
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QPushButton,
    QTableWidget,
    QWidget,
)

from app.ui.bid import BidDialog
from app.ui.bid_costs import CostDialog, clipboard_costs
from app.ui.bid_scenario import BidScenarioDialog

COSTS = (
    CostItem(name="Товар", quantity=Decimal(25), rate=Decimal("3.45")),
    CostItem(name="Доставка", rate=Decimal("12.50")),
)


class CostTests(unittest.TestCase):
    def test_equal_split_preserves_last_cent(self) -> None:
        split = allocate_costs(Decimal("0.05"), dict.fromkeys(("1", "2", "3"), Decimal(0)))
        self.assertEqual(list(split.values()), [Decimal("0.02"), Decimal("0.02"), Decimal("0.01")])

    def test_discount_limit_includes_proportional_shared_cost(self) -> None:
        shared = (CostItem(name="Общая доставка", rate=Decimal(40)),)
        plan = BidPlan(
            revision=1, lots=("1", "2"), by_lot=True, shared_costs=shared,
            quotes=(
                LotQuote(lot="1", price=Decimal(100), costs=Decimal(70)),
                LotQuote(lot="2", price=Decimal(80), costs=Decimal(30)),
            ),
        )
        self.assertEqual(plan.total("costs"), Decimal(140))
        self.assertEqual(plan.cost_shares(), {"1": Decimal(28), "2": Decimal(12)})
        scenario = plan.scenario()
        assert scenario
        self.assertEqual(scenario.discount_limit(), Decimal(2))
        self.assertEqual(scenario.lots[0][1].costs, Decimal(98))
        self.assertEqual(scenario.discount(Decimal(5)).at_risk, ("1",))
        book = load_workbook(BytesIO(bid_xlsx("Пример", scenario, Decimal(5))))
        self.assertEqual(book["Смета"]["B3"].value, "Доля общих затрат")
        self.assertEqual(book["Смета"]["E6"].value, 140)
        self.assertIn("Общая доставка", str(book["Условия"]["B12"].value))

    def test_no_allocated_results_until_direct_costs_entered(self) -> None:
        plan = BidPlan(
            revision=1, lots=("1", "2"), by_lot=True, shared_costs=COSTS,
            quotes=(LotQuote(lot="1", price=Decimal(100), costs=Decimal(20)),),
        )
        self.assertIsNone(plan.cost_shares())
        self.assertIsNone(plan.total("costs"))
        self.assertIsNone(plan.scenario())

    def test_round_in_each_item_and_allow_fractional_volumes(self) -> None:
        row = CostItem(name="Вес", rate=Decimal("0.01"), quantity=Decimal("0.50"))
        self.assertEqual(row.amount, Decimal("0.01"))
        self.assertEqual(total_costs([row, row]), Decimal("0.02"))
        with self.assertRaises(ValidationError):
            CostItem(name="Перевозка", rate=Decimal(80), quantity=Decimal(0))

    def test_breakdown_must_balance_and_round_trip(self) -> None:
        amount = total_costs(COSTS)
        self.assertEqual(amount, Decimal("98.75"))
        plan = BidPlan(revision=1, price=Decimal(150), costs=amount, cost_items=COSTS)
        self.assertEqual(BidPlan.model_validate_json(plan.model_dump_json()), plan)
        with self.assertRaises(ValidationError):
            BidPlan(revision=1, costs=Decimal(98), cost_items=COSTS)
        with self.assertRaises(ValidationError):
            LotQuote(lot="1", costs=Decimal(120), cost_items=COSTS)
        with self.assertRaises(ValidationError):
            CostItem(name="Затраты", quantity=Decimal(2), rate=Decimal("92233720368547758.07"))

    def test_table_parse_checks_whole_range_before_appending(self) -> None:
        self.assertEqual(clipboard_costs("Товар\t25\t3,45\nДоставка\t1\t12.50"), COSTS)
        with self.assertRaisesRegex(ValueError, "Строка 2"):
            clipboard_costs("Товар\t1\t5\nДоставка\t5")
        with self.assertRaisesRegex(ValueError, "Строка 1"):
            clipboard_costs("Товар\t0\t10")

    def test_scenario_propagates_breakdown_and_includes_lump_sums(self) -> None:
        first = LotQuote(lot="1", price=Decimal(150), costs=total_costs(COSTS), cost_items=COSTS)
        second = LotQuote(lot="2", price=Decimal(90), costs=Decimal(60))
        plan = BidPlan(revision=1, by_lot=True, lots=("1", "2"), quotes=(first, second))
        scenario = plan.scenario()
        assert scenario
        self.assertEqual(scenario.discount(Decimal(5)).lots[0][1].cost_items, COSTS)
        book = load_workbook(BytesIO(bid_xlsx("Пример", scenario, Decimal(5))))
        sheet = book["Смета"]
        self.assertEqual(sheet["B2"].value, "Товар")
        self.assertEqual(sheet["E3"].value, 12.5)
        self.assertEqual(sheet["E4"].value, 60)
        self.assertEqual(sheet["E5"].value, 158.75)
        self.assertEqual(sheet.auto_filter.ref, "A1:E4")

    def test_legacy_value_has_no_synthetic_breakdown(self) -> None:
        plan = BidPlan.model_validate({"revision": 1, "costs": "101.25", "price": "120"})
        self.assertEqual(plan.cost_items, ())
        self.assertEqual(plan.total("costs"), Decimal("101.25"))
        scenario = plan.scenario()
        assert scenario
        self.assertNotIn("Смета", load_workbook(BytesIO(bid_xlsx("Пример", scenario, Decimal(1)))).sheetnames)


def set_rows(editor: CostDialog) -> int:
    editor.items = COSTS
    editor.amount = total_costs(COSTS)
    return QDialog.DialogCode.Accepted


class CostWidgets(unittest.TestCase):
    app: object

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.parent = QWidget()
        self.addCleanup(self.parent.deleteLater)
        self.tender = Tender(
            title="Поставка", external_id="101", revision=1, url="https://gias.by/", lots=[],
        )

    def test_live_calculation_and_error_feedback(self) -> None:
        editor = CostDialog(self.parent, "Заявка", COSTS, total_costs(COSTS), Decimal(120), Decimal(15))
        self.assertEqual(editor.amount, Decimal("98.75"))
        cell = editor.table.item(0, 1)
        assert cell
        cell.setText("-2")
        self.assertFalse(editor.apply_button.isEnabled())
        self.assertIn("Строка 1", editor.message.text())
        cell.setText("50")
        self.assertTrue(editor.apply_button.isEnabled())
        self.assertEqual(editor.amount, Decimal(185))
        self.assertTrue(editor.summary.property("risk"))
        editor.table.setCurrentCell(0, 0)
        editor.remove_row()
        self.assertEqual(editor.amount, Decimal("12.50"))

    def test_application_estimate_resets_checks_only_after_approval(self) -> None:
        editor = BidDialog(self.parent, self.tender, ["1"], "ГИАС")
        editor.price.setText("120")
        editor.checks["price"].setChecked(True)
        with patch.object(CostDialog, "exec", return_value=QDialog.DialogCode.Rejected):
            editor.open_costs()
        self.assertTrue(editor.checks["price"].isChecked())
        with patch.object(CostDialog, "exec", set_rows):
            editor.open_costs()
        self.assertTrue(editor.costs.isReadOnly())
        self.assertFalse(editor.checks["price"].isChecked())
        plan = editor.draft()
        assert plan
        self.assertEqual(plan.cost_items, COSTS)
        self.assertEqual(plan.costs, Decimal("98.75"))
        self.tender.bid_plan = plan.model_dump(mode="json")
        restored = BidDialog(self.parent, self.tender, ["1"], "ГИАС")
        self.assertEqual(restored.draft(), plan)

    def test_lot_costs_survive_price_transfer(self) -> None:
        original = BidPlan(
            revision=1, lots=("1",), by_lot=True,
            quotes=(LotQuote(lot="1", price=Decimal(120), costs=Decimal(60)),),
        )
        self.tender.bid_plan = original.model_dump(mode="json")
        editor = BidDialog(self.parent, self.tender, ["1"], "ГИАС")

        def edit(dialog: QDialog) -> int:
            table = dialog.findChild(QTableWidget)
            assert table and table.currentRow() == 0
            next(b for b in dialog.findChildren(QPushButton) if "Смета по" in b.text()).click()
            buttons = dialog.findChild(QDialogButtonBox)
            assert buttons
            buttons.button(QDialogButtonBox.StandardButton.Ok).click()
            return QDialog.DialogCode.Accepted

        def discount(dialog: BidScenarioDialog) -> int:
            dialog.percent.setValue(5)
            return QDialog.DialogCode.Accepted

        with patch.object(CostDialog, "exec", set_rows), patch.object(QDialog, "exec", edit):
            editor.open_quotes()
        with patch.object(BidScenarioDialog, "exec", discount):
            editor.open_scenario()
        plan = editor.draft()
        assert plan
        self.assertEqual(plan.quotes[0].cost_items, COSTS)
        self.assertEqual(plan.quotes[0].price, Decimal(114))
        self.assertEqual(plan.total("costs"), Decimal("98.75"))

    def test_shared_costs_are_applied_and_kept_separate_from_direct_expenses(self) -> None:
        plan = BidPlan(
            revision=1, lots=("1",), by_lot=True,
            quotes=(LotQuote(lot="1", price=Decimal(200), costs=Decimal(40)),),
        )
        self.tender.bid_plan = plan.model_dump(mode="json")
        editor = BidDialog(self.parent, self.tender, ["1"], "ГИАС")

        def add_common(dialog: QDialog) -> int:
            next(b for b in dialog.findChildren(QPushButton) if "Общие затраты" in b.text()).click()
            buttons = dialog.findChild(QDialogButtonBox)
            assert buttons
            buttons.button(QDialogButtonBox.StandardButton.Ok).click()
            return QDialog.DialogCode.Accepted

        with patch.object(CostDialog, "exec", set_rows), patch.object(QDialog, "exec", add_common):
            editor.open_quotes()
        updated = editor.draft()
        assert updated
        self.assertEqual(updated.shared_costs, COSTS)
        self.assertEqual(updated.quotes[0].costs, Decimal(40))
        self.assertEqual(updated.total("costs"), Decimal("138.75"))
