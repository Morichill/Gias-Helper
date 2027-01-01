"""Регрессии расчёта закупки и предела снижения заявки."""

import unittest
from decimal import Decimal as D
from decimal import InvalidOperation
from io import BytesIO

from docx import Document
from openpyxl import load_workbook
from pydantic import ValidationError

from app.core.bid import BidPlan, BidScenario, LotQuote, OfferResult, parse_amount
from app.core.bid_report import bid_xlsx
from app.core.market import MarketSource
from app.core.portfolio import FollowUp, PortfolioEntry, portfolio_csv, portfolio_view
from app.core.procurement import (
    PriceEvidence,
    ProcurementDraft,
    ProcurementLine,
    calculate_line,
    evidence_verdicts,
    load_procurement,
    price_total,
    review_line,
)
from app.core.procurement_report import display_unit_price, procurement_docx
from app.core.procurement_xlsx import procurement_xlsx
from app.core.purchase_spec import PurchaseSpec, SpecRow
from app.database.models import Tender
from app.database.types import Portal, Workflow, utc_now

SPEC = PurchaseSpec(
    subject="Картридж", quantity="3", unit="шт.",
    requirements=(SpecRow(parameter="Цвет", requirement="Чёрный"),),
)


def source(n: int, amount: str, units: str = "1", **kwargs: object) -> PriceEvidence:
    return PriceEvidence(source=MarketSource.model_validate({
        "kind": "quote", "title": "Картридж", "origin": f"Поставщик {n}",
        "url": f"https://example.org/{n}", "amount": amount, "quantity": units,
        "unit": "шт.", **kwargs,
    }))


class PurchaseReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.line = ProcurementLine(
            spec=SPEC, evidence=(source(1, "1000"), source(2, "10"), source(3, "9")), method="median",
        )

    def test_select_method_by_position_and_report_mixed_methods(self) -> None:
        mean = self.line.model_copy(update={"method": "mean"})
        self.assertEqual(calculate_line(self.line).total, D("30"))
        self.assertEqual(calculate_line(mean).total, D("1019"))
        draft = ProcurementDraft(lines=(self.line, mean))
        self.assertEqual(load_procurement(draft.model_dump_json().encode()), draft)
        doc = Document(BytesIO(procurement_docx(draft)))
        text = "\n".join(p.text for p in doc.paragraphs)
        self.assertIn("Медиана — 10,000000 BYN", text)
        self.assertIn("Средняя цена", text)
        self.assertIn("Итого — 1049,00 BYN", text)

    def test_even_median_rounds_only_final_total(self) -> None:
        prices = (source(1, "1", "3"), source(2, "1", "6"), source(3, "99"), source(4, "0.01"))
        line = self.line.model_copy(update={"evidence": prices})
        self.assertEqual(calculate_line(line).total, D("0.75"))

    def test_unit_price_shows_subcent_precision_and_does_not_display_false_zero(self) -> None:
        self.assertEqual(display_unit_price(D("17")), "17,00")
        self.assertEqual(display_unit_price(D("0.123400")), "0,1234")
        self.assertEqual(display_unit_price(D("0.0000001")), "< 0,000001")

    def test_legacy_defaults_and_unknown_method(self) -> None:
        draft = load_procurement(b'{"lines":[{}]}')
        self.assertEqual(draft.lines[0].method, "mean")
        with self.assertRaises(ValidationError):
            load_procurement(b'{"lines":[{"method":"unknown"}]}')

    def test_excluded_duplicate_does_not_override_accepted_source(self) -> None:
        line = ProcurementLine(spec=SPEC, evidence=(
            source(1, "75", included=False), source(1, "11"), source(1, "22"), source(2, "44", currency="EUR"),
        ))
        self.assertEqual(evidence_verdicts(line), (
            "Не выбран", "В расчёте", "Повтор источника", "Валюта отлична от BYN",
        ))
        self.assertEqual(calculate_line(line).total, D("33"))

    def test_missing_spec_does_not_hide_known_price(self) -> None:
        line = self.line.model_copy(update={"spec": SPEC.model_copy(update={"requirements": ()})})
        review = review_line(line)
        self.assertFalse(review.ready)
        self.assertTrue(review.spec_issue)
        self.assertIsNotNone(review.result)
        self.assertEqual(review.price_issue, "")

    def test_invalid_quantity_has_readable_message(self) -> None:
        line = self.line.model_copy(update={"spec": SPEC.model_copy(update={"quantity": "неизвестно"})})
        review = review_line(line)
        self.assertIn("количество", review.price_issue)
        self.assertNotIn("pydantic", review.price_issue)
        self.assertIsNone(review.result)

    def test_totals_do_not_lose_small_amounts(self) -> None:
        huge = ProcurementLine(
            spec=SPEC.model_copy(update={"quantity": "9000000000000"}),
            evidence=(source(1, "10000000000000000", "0.000001"),),
        )
        tiny = ProcurementLine(spec=SPEC, evidence=(source(1, "0.01"),))
        self.assertEqual(price_total(map(calculate_line, (huge, tiny))), D("9" + "0" * 34 + ".03"))
        book = load_workbook(BytesIO(procurement_xlsx(ProcurementDraft(lines=(huge, tiny)))))
        self.assertEqual(book["Закупка"]["H4"].value, "9" + "0" * 34 + ".03")
        self.assertEqual(book["Закупка"]["H3"].value, 0.03)

    def test_xlsx_partial_totals_and_untrusted_cells(self) -> None:
        line = self.line.model_copy(update={
            "basis": "=2+2", "evidence": (*self.line.evidence, source(4, "10", currency="EUR", title="=1+1")),
        })
        book = load_workbook(BytesIO(procurement_xlsx(ProcurementDraft(lines=(line, ProcurementLine())))))
        self.assertEqual(book.sheetnames, ["Закупка", "Источники", "Требования"])
        summary = book["Закупка"]
        self.assertEqual(summary["K2"].data_type, "s")
        self.assertIsNone(summary["H3"].value)
        self.assertEqual(summary["B4"].value, "Только рассчитанные позиции")
        self.assertEqual(summary["H4"].value, 30)
        self.assertEqual(summary.auto_filter.ref, "A1:M3")
        self.assertEqual(book["Источники"]["D5"].value, "Валюта отлична от BYN")
        self.assertEqual(book["Источники"]["B5"].data_type, "s")
        self.assertEqual(book["Требования"]["E2"].value, "Чёрный")

    def test_no_prices_does_not_imply_zero_total(self) -> None:
        content = procurement_xlsx(ProcurementDraft(lines=(ProcurementLine(),)))
        self.assertIsNone(load_workbook(BytesIO(content))["Закупка"]["H3"].value)
        with self.assertRaises(ValueError):
            procurement_xlsx(ProcurementDraft())


class BidScenarioTests(unittest.TestCase):
    def setUp(self) -> None:
        self.plan = BidPlan(
            revision=1, lots=("A", "B"), by_lot=True, target_margin=D(20),
            quotes=(LotQuote(lot="A", price=D(100), costs=D(40)), LotQuote(lot="B", price=D(50), costs=D(36))),
        )

    def test_most_constrained_lot_limits_discount(self) -> None:
        scenario = self.plan.scenario()
        assert scenario
        self.assertEqual(scenario.discount_limit(), D("10.01"))
        self.assertEqual(scenario.discount(D("10.02")).at_risk, ("B",))
        self.assertEqual(scenario.discount(D("10.01")).at_risk, ())
        self.assertEqual(scenario.total.price, D("150"))

    def test_profitable_total_does_not_hide_loss_on_single_lot(self) -> None:
        plan = self.plan.model_copy(update={"quotes": (
            self.plan.quotes[0], LotQuote(lot="B", price=D(50), costs=D(51)),
        )})
        scenario = plan.scenario()
        assert scenario
        self.assertTrue(scenario.total.acceptable)
        self.assertEqual(scenario.at_risk, ("B",))
        self.assertIn("№ B (убыток)", plan.estimate)
        self.assertIsNone(scenario.discount_limit())

    def test_discount_rounds_per_lot(self) -> None:
        original = OfferResult(D("0.01"), D(0), None)
        scenario = BidScenario(OfferResult(D("0.02"), D(0), None), (("A", original), ("B", original)))
        self.assertEqual(scenario.discount(D(50)).total.price, D("0.02"))
        self.assertEqual(scenario.discount_limit(), D(50))
        self.assertIsNone(scenario.discount(D(100)).total.margin)

    def test_zero_and_incomplete_prices(self) -> None:
        self.assertIsNone(BidPlan(revision=1).scenario())
        self.assertIsNone(self.plan.model_copy(update={"quotes": self.plan.quotes[:1]}).scenario())
        free = BidScenario(OfferResult(D(0), D(0), None))
        self.assertIsNone(free.discount_limit())
        self.assertEqual(free.total.status, "Нулевая цена")

    def test_no_target_limit_is_break_even(self) -> None:
        scenario = BidScenario(OfferResult(D(100), D(70), None))
        self.assertEqual(scenario.discount_limit(), D(30))
        self.assertEqual(scenario.discount(D(30)).total.status, "Без прибыли")
        for value in ("-1", "100.01", "NaN"):
            with self.assertRaises(ValueError):
                scenario.discount(D(value))

    def test_grouped_input_requires_consistent_thousands(self) -> None:
        for separator in (" ", "\u00a0", "\u202f"):
            self.assertEqual(parse_amount(f"2{separator}345,60"), D("2345.60"))
        for invalid in ("1 23", "23 4 567", "4 567.123", "1.2e3", "-5"):
            with self.assertRaises(InvalidOperation):
                parse_amount(invalid)

    def test_scenario_export_keeps_original_and_marks_risk(self) -> None:
        scenario = self.plan.scenario()
        assert scenario
        book = load_workbook(BytesIO(bid_xlsx("=1+1", scenario, D(15))))
        sheet = book["Предложение"]
        self.assertEqual(sheet["B3"].value, 50)
        self.assertEqual(sheet["C3"].value, 42.5)
        self.assertEqual(sheet["I3"].value, "Ниже цели")
        self.assertEqual(sheet["C4"].value, 127.5)
        self.assertEqual(book["Условия"]["B2"].data_type, "s")
        self.assertEqual(book["Условия"]["B6"].value, "B")


class PortfolioReadinessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ready = BidPlan(
            revision=1, decision="prepare", price=D(120), costs=D(90), target_margin=D(20),
            checked=("requirements", "eligibility", "contract", "price", "package"),
        )

    def entry(
        self, plan: BidPlan | None = None, revision: int = 1, workflow: Workflow = Workflow.IN_PROGRESS,
    ) -> PortfolioEntry:
        row = Tender(
            id=4, external_id="101", title="Поставка", buyer_name="Покупатель",
            revision=revision, portal=Portal.GIAS, workflow=workflow, url="https://gias.by/",
            bid_plan=plan.model_dump(mode="json") if plan else None,
        )
        return PortfolioEntry(row, FollowUp(seen_revision=1))

    def test_scopes_exclude_inactive_and_changed_revision_resets_readiness(self) -> None:
        fresh = self.entry(self.ready)
        revised = self.entry(self.ready, revision=2)
        entries = [
            fresh, revised, self.entry(), self.entry(self.ready.model_copy(update={"decision": "decline"})),
            self.entry(self.ready, workflow=Workflow.SUBMITTED),
            self.entry(self.ready, revision=2, workflow=Workflow.ARCHIVED),
        ]
        self.assertEqual(portfolio_view(entries, "", None, "bid_review", utc_now()), [revised])
        self.assertEqual(portfolio_view(entries, "", None, "bid_done", utc_now()), [fresh])
        self.assertIn("Сверить редакцию", portfolio_csv([revised], utc_now()))

    def test_incomplete_or_unprofitable_plan_cannot_be_checked(self) -> None:
        for update in ({"checked": ()}, {"price": None}, {"costs": D(100)}, {"decision": "review"}):
            entry = self.entry(self.ready.model_copy(update=update))
            self.assertEqual(entry.bid.status, "bid_review")

    def test_risk_is_searchable_even_when_overall_profit_is_positive(self) -> None:
        plan = BidPlan(
            revision=1, decision="prepare", by_lot=True, lots=("1", "2"),
            quotes=(
                LotQuote(lot="1", price=D(1000), costs=D(700)),
                LotQuote(lot="2", price=D(10), costs=D(12)),
            ),
        )
        entry = self.entry(plan)
        self.assertEqual(portfolio_view([entry], "риском", None, "active", utc_now()), [entry])
        self.assertEqual(entry.bid.label, "Лотов с риском — 1")
