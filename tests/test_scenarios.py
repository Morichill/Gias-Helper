"""Тысяча пронумерованных проверок комбинаций сроков, фильтров и цен."""

import unittest
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from decimal import Decimal
from functools import partial
from itertools import product
from typing import Literal

from app.core.bid import BidPlan
from app.core.config import MINSK
from app.core.market import (
    MarketKind,
    MarketSource,
    MarketStudy,
    MarketView,
    filter_market_sources,
)
from app.core.portfolio import FollowUp, PortfolioEntry, portfolio_view
from app.database.models import Tender
from app.database.types import Portal, Workflow

Case = tuple[str, Callable[[], None]]
ANCHOR = datetime(2027, 1, 15, 12, 0, tzinfo=MINSK)


def tender(stage: Workflow, submission: datetime | None = None) -> Tender:
    return Tender(
        id=1, portal=Portal.GIAS, external_id="701", title="Медицинский янтарь",
        buyer_name="Покупатель", url="https://gias.by", workflow=stage, revision=2,
        submission_deadline=submission,
    )


def deadlines_cases() -> Iterator[Case]:
    priorities = ("overdue", "today", "soon", "later", "none")
    for stage, submit_case, task_case, minute in product(Workflow, range(5), range(5), (1, 720, 1439)):
        now = ANCHOR.replace(hour=minute // 60, minute=minute % 60)
        portal = (
            now - timedelta(seconds=1), now, now + timedelta(days=1), now + timedelta(days=8), None,
        )[submit_case]
        task = (
            now.date() - timedelta(days=1), now.date(), now.date() + timedelta(days=7),
            now.date() + timedelta(days=8), None,
        )[task_case]
        row = tender(stage, portal)
        plan = FollowUp(seen_revision=2, due=task)
        expected_portal = submit_case if stage in (Workflow.NEW, Workflow.IN_PROGRESS) else 4
        expected = priorities[min(expected_portal, task_case)]

        def verify(entry: PortfolioEntry, clock: datetime, urgency: str) -> None:
            if entry.urgency(clock) != urgency:
                raise AssertionError(f"Ожидалось {urgency}, получено {entry.urgency(clock)}")
            if (entry.deadline is None) != (urgency == "none"):
                raise AssertionError("Срок должен быть определён для всех категорий срочности.")

        yield (
            f"Сроки | {stage.value} | срок портала {portal} | личный {task} | часы {now:%H:%M}",
            partial(verify, PortfolioEntry(row, plan), now, expected),
        )


def facets_cases() -> Iterator[Case]:
    from datetime import date

    candidates = (
        MarketSource(kind="budget", title="Цена", origin="ГИАС", on_date=ANCHOR.date(), okrb="32.50.22",
                     amount=Decimal("100"), quantity=Decimal("4"), unit="шт"),
        MarketSource(kind="quote", title="КП", origin="Продавец", on_date=ANCHOR.date(), okrb="11.20",
                     amount=Decimal("100"), quantity=Decimal("4"), unit="шт", currency="EUR"),
        MarketSource(kind="document", title="Проект договора.docx", origin="ГИАС"),
        MarketSource(kind="document", title="Протокол выбора.pdf", origin="ГИАС",
                     on_date=ANCHOR.date() + timedelta(days=7)),
        MarketSource(kind="document", title="Техническое задание.pdf", origin="Госзакупки",
                     on_date=ANCHOR.date() - timedelta(days=91)),
    )
    views: dict[MarketView, set[int]] = {
        "all": {0, 1, 2, 3, 4}, "prices": {0, 1}, "agreements": {2},
        "documents": {2, 3, 4}, "protocols": {3}, "comparable": {0},
    }
    recent = (
        (None, {0, 1, 2, 3, 4}),
        (ANCHOR.date() - timedelta(days=90), {0, 1, 3}),
        (ANCHOR.date(), {0, 1, 3}),
        (ANCHOR.date() + timedelta(days=7), {3}),
    )

    def verify(item: MarketSource, view: MarketView, since: date | None, code: str, expected: bool) -> None:
        if filter_market_sources([item], view, since, code) != ([item] if expected else []):
            raise AssertionError(f"Некорректный результат фильтра {view} для {item.title}.")

    for (view, group), (index, item), (since, dated), code in product(
        views.items(), enumerate(candidates), recent, ("", "32.50."),
    ):
        expected = index in group and index in dated and (not code or index == 0)
        yield (
            f"Отбор рынка | {view} | {item.title} | с {since} | ОКРБ {code or 'любой'}",
            partial(verify, item, view, since, code, expected),
        )


def portfolio_cases() -> Iterator[Case]:
    scope_keys: tuple[Literal["active", "all", "attention", "changed", "high"], ...] = (
        "all", "active", "attention", "changed", "high",
    )
    base = ANCHOR.date()
    options: tuple[tuple[str, Literal["normal", "high"], int, int | None], ...] = (
        ("обычный", "normal", 2, None),
        ("высокий", "high", 2, None),
        ("изменён", "normal", 1, None),
        ("на сегодня", "normal", 2, 0),
        ("просрочен и изменён", "high", 1, -1),
    )

    def verify(
        entry: PortfolioEntry, query: str, scope: Literal["active", "all", "attention", "changed", "high"],
        expected: bool,
    ) -> None:
        result = portfolio_view([entry], query, None, scope, ANCHOR)
        if result != ([entry] if expected else []):
            raise AssertionError(f"Некорректный список для запроса {query!r} и вида {scope!r}.")

    for scope, stage, (name, priority, seen, days), matched in product(scope_keys, Workflow, options, (True, False)):
        query = "ЯНТАРЬ минск" if matched else "ЯНТАРЬ гродно"
        entry = PortfolioEntry(
            tender(stage), FollowUp(seen_revision=seen, priority=priority, tags=("Минск",),
                                    due=base + timedelta(days=days) if days is not None else None),
        )
        include = {
            "all": True, "active": stage != Workflow.ARCHIVED, "high": priority == "high",
            "changed": seen < 2, "attention": days is not None,
        }[scope]
        yield (
            f"Портфель | {scope} | {stage.value} | {name} | запрос {query}",
            partial(verify, entry, query, scope, include and matched),
        )


def market_price_cases() -> Iterator[Case]:
    options: tuple[tuple[str, MarketKind, str, str | None, bool], ...] = (
        ("объявление", "budget", "BYN", "123.45", True),
        ("неизвестная", "budget", "BYN", None, False),
        ("нулевая", "contract", "BYN", "0", False),
        ("валютная", "quote", "USD", "123.45", False),
        ("документ", "document", "BYN", "123.45", False),
    )

    def verify(source: MarketSource, expected: bool, value: Decimal | None) -> None:
        estimates = MarketStudy(sources=(source, source)).estimates()
        if bool(estimates) != expected or (source.calculation_note == "В расчёте") != expected:
            raise AssertionError(f"Ошибка включения цены {source.title}.")
        if expected and (estimates[0][2], estimates[0][3:]) != (1, (value, value, value)):
            raise AssertionError("Цена за единицу или исключение дубля рассчитаны неверно.")

    for (title, kind, currency, amount, eligible), qty, unit, included in product(
        options, (None, "0", "0.125", "4"), ("ШТ.", "килограммов", "комплект", ""), (False, True),
    ):
        item = MarketSource(
            kind=kind, title=title, origin="Тестовый источник", currency=currency,
            amount=Decimal(amount) if amount else None,
            quantity=Decimal(qty) if qty else None, unit=unit, included=included,
        )
        expected = eligible and included and qty not in (None, "0") and bool(unit)
        price = Decimal("123.45") / Decimal(qty) if expected and qty else None
        yield (
            f"Расчёт рынка | {title} | количество {qty} | ед. {unit or '—'} | включён {included}",
            partial(verify, item, expected, price),
        )


def bid_price_cases() -> Iterator[Case]:
    def verify(plan: BidPlan, floor: Decimal | None) -> None:
        if plan.floor_price != floor:
            raise AssertionError(f"Минимальная цена {plan.floor_price}, ожидалось {floor}.")
        if floor is not None and plan.price is not None:
            if ("до цели не хватает" in plan.estimate) != (plan.price < floor):
                raise AssertionError("Некорректное предупреждение о цене ниже цели.")

    for costs, margin, price in product(
        (None, "0", "1.01", "100.01", "92233720368547758.07"),
        (None, "0", "10", "33.33", "99.99"),
        (None, "0", "1.01", "1000"),
    ):
        plan = BidPlan(
            revision=1, costs=Decimal(costs) if costs else None, price=Decimal(price) if price else None,
            target_margin=Decimal(margin) if margin else None,
        )
        floor = None
        if costs is not None and margin is not None:
            scaled = int(Decimal(costs) * 100) * 10000
            denominator = 10000 - int(Decimal(margin) * 100)
            cents, remainder = divmod(scaled, denominator)
            floor = Decimal(cents + bool(remainder)).scaleb(-2)
        yield (
            f"Цена продавца | затраты {costs} | целевая маржа {margin} | предложение {price}",
            partial(verify, plan, floor),
        )


def scenario(number: int, name: str, verify: Callable[[], None]) -> unittest.FunctionTestCase:
    def operation() -> None:
        verify()

    operation.__name__ = f"scenario_{number:04d}"
    return unittest.FunctionTestCase(operation, description=f"{number:04d} · {name}")


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None,
) -> unittest.TestSuite:
    cases = [
        *deadlines_cases(), *facets_cases(), *portfolio_cases(), *market_price_cases(), *bid_price_cases(),
    ]
    if len(cases) != 1000 or len({name for name, _ in cases}) != 1000:
        raise AssertionError("Ожидается ровно 1000 различных проверок.")
    return unittest.TestSuite(scenario(number, *case) for number, case in enumerate(cases, 1))


if __name__ == "__main__":
    unittest.main()
