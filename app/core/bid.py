"""Подготовка предложения продавцом."""

import re
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from app.database.schemas import Input, Money, Text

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


class LotQuote(Input):
    lot: Text
    price: Money | None = None
    costs: Money | None = None


class BidPlan(Input):
    revision: int = Field(ge=1)
    decision: Literal["review", "prepare", "decline"] = "review"
    lots: tuple[str, ...] = ()
    checked: tuple[BidCheck, ...] = ()
    price: Money | None = None
    costs: Money | None = None
    by_lot: bool = False
    quotes: tuple[LotQuote, ...] = ()
    target_margin: Margin | None = None
    notes: str = Field(default="", max_length=12000)

    @model_validator(mode="after")
    def check_quotes(self) -> Self:
        identifiers = {quote.lot for quote in self.quotes}
        if len(identifiers) != len(self.quotes) or not identifiers.issubset(self.lots):
            raise ValueError("Расчёт может содержать по одной строке для каждого выбранного лота.")
        return self

    def total(self, field: Literal["price", "costs"]) -> Decimal | None:
        if not self.by_lot:
            return self.price if field == "price" else self.costs
        if not self.lots or {quote.lot for quote in self.quotes} != set(self.lots):
            return None
        values = [(quote.price if field == "price" else quote.costs) for quote in self.quotes]
        if any(value is None for value in values):
            return None
        return sum((value for value in values if value is not None), Decimal(0))

    @property
    def floor_price(self) -> Decimal | None:
        costs = self.total("costs")
        if costs is None or self.target_margin is None:
            return None
        return (costs / (1 - self.target_margin / 100)).quantize(Decimal("0.01"), rounding=ROUND_CEILING)

    @property
    def estimate(self) -> str:
        price, costs = self.total("price"), self.total("costs")
        if price is None or costs is None:
            amount = ("Укажите цену и затраты по всем выбранным лотам."
                      if self.by_lot else "Для расчёта укажите цену и полные затраты.")
        else:
            profit = price - costs
            amount = f"Прибыль {profit:,.2f} BYN"
            if price:
                amount += f" · Маржа {profit / price:.2%}"
            if self.by_lot:
                amount = f"Цена {price:,.2f} BYN · Затраты {costs:,.2f} BYN\n{amount}"
        floor = self.floor_price
        if floor is not None:
            amount += f"\nЦена для целевой маржи {self.target_margin}%: от {floor:,.2f} BYN"
            if price is not None and price < floor:
                amount += f" · до цели не хватает {floor - price:,.2f} BYN"
        return amount


def parse_amount(value: str) -> Decimal | None:
    value = value.strip().replace(",", ".")
    if value and not re.fullmatch(r"[0-9]{1,17}(?:\.[0-9]{1,2})?", value):
        raise InvalidOperation
    return Decimal(value) if value else None
