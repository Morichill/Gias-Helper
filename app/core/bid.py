"""Подготовка предложения продавцом."""

import re
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import Field

from app.database.schemas import Input, Money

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


class BidPlan(Input):
    revision: int = Field(ge=1)
    decision: Literal["review", "prepare", "decline"] = "review"
    lots: tuple[str, ...] = ()
    checked: tuple[BidCheck, ...] = ()
    price: Money | None = None
    costs: Money | None = None
    notes: str = Field(default="", max_length=12000)

    @property
    def estimate(self) -> str:
        if self.price is None or self.costs is None:
            return "Для расчёта укажите цену и полные затраты."
        profit = self.price - self.costs
        amount = f"Прибыль {profit:,.2f} BYN"
        if not self.price:
            return amount
        return f"{amount} · Маржа {profit / self.price:.2%}"


def parse_amount(value: str) -> Decimal | None:
    value = value.strip().replace(",", ".")
    if value and not re.fullmatch(r"[0-9]{1,17}(?:\.[0-9]{1,2})?", value):
        raise InvalidOperation
    return Decimal(value) if value else None
