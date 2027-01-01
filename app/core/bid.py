"""Подготовка предложения продавцом."""

import re
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from app.core.bid_costs import MAX_COST_ROWS, Costed, CostItem, allocate_costs, total_costs
from app.core.bid_package import MAX_FILES, BidFile
from app.database.schemas import Money, Text

DECISIONS = {
    "review": "Оцениваю участие",
    "prepare": "Готовлю заявку",
    "decline": "Отказ от участия",
}

CHECKS = {
    "requirements": "Сверены требования и характеристики выбранных лотов",
    "eligibility": "Проверены условия допуска и подтверждающие документы",
    "contract": "Проверены оплата, поставка и обеспечение по проекту договора",
    "price": "Проверены цена, расходы и основа расчёта",
    "package": "Собраны и проверены файлы для подачи",
}

BidCheck = Literal["requirements", "eligibility", "contract", "price", "package"]
Margin = Annotated[Decimal, Field(ge=0, le=Decimal("99.99"), decimal_places=2)]


class LotQuote(Costed):
    lot: Text
    price: Money | None = None


CENT = Decimal("0.01")


def minimum_price(costs: Decimal, target: Decimal | None) -> Decimal:
    """Минимальная сумма в целых копейках, обеспечивающая заданную маржу."""
    with localcontext() as ctx:
        ctx.prec = 48
        return (costs / (1 - (target or 0) / Decimal(100))).quantize(CENT, rounding=ROUND_CEILING)


@dataclass(frozen=True)
class OfferResult:
    price: Decimal
    costs: Decimal
    target: Decimal | None
    cost_items: tuple[CostItem, ...] = ()

    @property
    def profit(self) -> Decimal:
        return self.price - self.costs

    @property
    def margin(self) -> Decimal | None:
        return self.profit / self.price * 100 if self.price else None

    @property
    def floor(self) -> Decimal:
        return minimum_price(self.costs, self.target)

    @property
    def reserve(self) -> Decimal:
        return self.price - self.floor

    @property
    def status(self) -> str:
        if self.profit < 0:
            return "Убыток"
        if not self.price:
            return "Нулевая цена"
        if self.reserve < 0:
            return "Ниже цели"
        if not self.profit:
            return "Без прибыли"
        return "По плану" if self.target is not None else "Прибыль"

    @property
    def acceptable(self) -> bool:
        return self.price > 0 and self.reserve >= 0

    def discounted(self, percent: Decimal) -> "OfferResult":
        price = (self.price * (1 - percent / 100)).quantize(CENT, rounding=ROUND_HALF_UP)
        return OfferResult(price, self.costs, self.target, self.cost_items)


@dataclass(frozen=True)
class BidScenario:
    total: OfferResult
    lots: tuple[tuple[str, OfferResult], ...] = ()
    shared_costs: tuple[CostItem, ...] = ()

    @property
    def at_risk(self) -> tuple[str, ...]:
        return tuple(lot for lot, result in self.lots if not result.acceptable)

    def discount(self, percent: Decimal) -> "BidScenario":
        if not percent.is_finite() or not 0 <= percent <= 100:
            raise ValueError("Снижение цены должно быть от 0 до 100%.")
        if not self.lots:
            return BidScenario(self.total.discounted(percent))
        # Округление происходит в предложении по каждому лоту, до суммирования.
        lots = tuple((lot, result.discounted(percent)) for lot, result in self.lots)
        price = sum((result.price for _, result in lots), Decimal(0))
        return BidScenario(OfferResult(price, self.total.costs, self.total.target), lots, self.shared_costs)

    def discount_limit(self) -> Decimal | None:
        """Наибольшее снижение с шагом 0,01%, проходящее для каждого лота."""
        if not self.total.acceptable or self.at_risk:
            return None
        low, high = 0, 10000
        while low < high:
            mid = (low + high + 1) // 2
            trial = self.discount(Decimal(mid) / 100)
            if trial.total.acceptable and not trial.at_risk:
                low = mid
            else:
                high = mid - 1
        return Decimal(low) / 100


class BidPlan(Costed):
    revision: int = Field(ge=1)
    decision: Literal["review", "prepare", "decline"] = "review"
    lots: tuple[str, ...] = ()
    checked: tuple[BidCheck, ...] = ()
    price: Money | None = None
    by_lot: bool = False
    quotes: tuple[LotQuote, ...] = ()
    shared_costs: tuple[CostItem, ...] = Field(default=(), max_length=MAX_COST_ROWS)
    target_margin: Margin | None = None
    notes: str = Field(default="", max_length=12000)
    files: tuple[BidFile, ...] = Field(default=(), max_length=MAX_FILES)

    @model_validator(mode="after")
    def check_quotes(self) -> Self:
        identifiers = {quote.lot for quote in self.quotes}
        if len(identifiers) != len(self.quotes) or not identifiers.issubset(self.lots):
            raise ValueError("Расчёт может содержать по одной строке для каждого выбранного лота.")
        if self.shared_costs:
            total_costs(self.shared_costs)
        return self

    def total(self, field: Literal["price", "costs"]) -> Decimal | None:
        if not self.by_lot:
            return self.price if field == "price" else self.costs
        if not self.lots or {quote.lot for quote in self.quotes} != set(self.lots):
            return None
        values = [(quote.price if field == "price" else quote.costs) for quote in self.quotes]
        if any(value is None for value in values):
            return None
        total = sum((value for value in values if value is not None), Decimal(0))
        return total + total_costs(self.shared_costs) if field == "costs" else total

    def cost_shares(self) -> dict[str, Decimal] | None:
        if not self.by_lot or not self.shared_costs:
            return {}
        direct = {q.lot: q.costs for q in self.quotes if q.costs is not None}
        if set(self.lots) != direct.keys():
            return None
        ordered = {lot: direct[lot] for lot in self.lots}
        return allocate_costs(total_costs(self.shared_costs), ordered)

    def lot_estimates(self) -> tuple[tuple[str, OfferResult], ...]:
        shares = self.cost_shares()
        if shares is None:
            return ()
        results = []
        for quote in self.quotes:
            if quote.price is None or quote.costs is None:
                continue
            portion = shares.get(quote.lot, Decimal(0))
            items = quote.cost_items
            if portion:
                line = CostItem(name="Доля общих затрат", rate=portion)
                items = (*(items or (CostItem(name="Прямые затраты", rate=quote.costs),)), line)
            results.append((quote.lot, OfferResult(quote.price, quote.costs + portion, self.target_margin, items)))
        return tuple(results)

    @property
    def floor_price(self) -> Decimal | None:
        costs = self.total("costs")
        if costs is None or self.target_margin is None:
            return None
        return minimum_price(costs, self.target_margin)

    def scenario(self) -> BidScenario | None:
        price = self.total("price")
        costs = self.total("costs")
        if price is None or costs is None:
            return None
        lots = self.lot_estimates() if self.by_lot else ()
        return BidScenario(
            OfferResult(price, costs, self.target_margin, () if self.by_lot else self.cost_items), lots,
            self.shared_costs if self.by_lot else (),
        )

    @property
    def estimate(self) -> str:
        return self.describe()

    def describe(self, *, localized: bool = False) -> str:
        def money(amount: Decimal) -> str:
            text = f"{amount:,.2f}"
            return text.replace(",", "\u202f").replace(".", ",") if localized else text

        price, costs = self.total("price"), self.total("costs")
        if price is None or costs is None:
            amount = ("Укажите цену и затраты по всем выбранным лотам."
                      if self.by_lot else "Для расчёта укажите цену и полные затраты.")
        else:
            profit = price - costs
            amount = f"Прибыль {money(profit)} BYN"
            if price:
                percent = f"{profit / price:.2%}"
                amount += " · Маржа " + (percent.replace(".", ",") if localized else percent)
            if self.by_lot:
                amount = f"Цена {money(price)} BYN · Затраты {money(costs)} BYN\n{amount}"
                if self.shared_costs:
                    amount += f" · Общие затраты {money(total_costs(self.shared_costs))} BYN"
        floor = self.floor_price
        if floor is not None:
            target = str(self.target_margin).replace(".", ",") if localized else str(self.target_margin)
            amount += f"\nЦена для целевой маржи {target}% от {money(floor)} BYN"
            if price is not None and price < floor:
                amount += f" · до цели не хватает {money(floor - price)} BYN"
        if self.by_lot:
            risks = [
                f"№ {lot} ({result.status.lower()})"
                for lot, result in self.lot_estimates()
                if not result.acceptable
            ]
            if risks:
                more = f" и ещё {len(risks) - 3}" if len(risks) > 3 else ""
                amount += "\nПроверьте лоты " + ", ".join(risks[:3]) + more
        return amount


def parse_amount(value: str) -> Decimal | None:
    value = value.strip().replace(",", ".")
    if re.fullmatch(r"[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3})+(?:\.[0-9]{1,2})?", value):
        value = "".join(value.split())
    if value and not re.fullmatch(r"[0-9]{1,17}(?:\.[0-9]{1,2})?", value):
        raise InvalidOperation
    return Decimal(value) if value else None
