"""Статьи затрат продавца с округлением в строке и сверкой общей суммы."""

from collections.abc import Iterable
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Self

from pydantic import Field, TypeAdapter, model_validator

from app.database.schemas import Input, Money, Quantity

MAX_COST_ROWS = 100
MONEY = TypeAdapter(Money)


class CostItem(Input):
    name: str = Field(min_length=1, max_length=160)
    quantity: Quantity = Decimal(1)
    rate: Money

    @model_validator(mode="after")
    def check_value(self) -> Self:
        if self.quantity <= 0:
            raise ValueError("Количество должно быть больше нуля.")
        MONEY.validate_python(self.amount)
        return self

    @property
    def amount(self) -> Decimal:
        with localcontext() as context:
            context.prec = 48
            return (self.rate * self.quantity).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    @property
    def description(self) -> str:
        return f"{self.name} · {self.quantity.normalize():f} × {self.rate:.2f} = {self.amount:.2f} BYN"


def total_costs(items: Iterable[CostItem]) -> Decimal:
    return MONEY.validate_python(sum((row.amount for row in items), Decimal(0)))


def allocate_costs(amount: Decimal, direct: dict[str, Decimal]) -> dict[str, Decimal]:
    """Распределить общую сумму по прямым затратам, сохранив каждую копейку."""
    if not direct:
        return {}
    cents = int(amount * 100)
    weights = [int(value * 100) for value in direct.values()]
    if not any(weights):
        weights = [1] * len(direct)
    scale = sum(weights)
    parts = [divmod(cents * weight, scale) for weight in weights]
    leftover = cents - sum(part for part, _ in parts)
    order = sorted(range(len(parts)), key=lambda index: -parts[index][1])
    extra = set(order[:leftover])
    return {
        lot: Decimal(part + (index in extra)).scaleb(-2)
        for index, (lot, (part, _)) in enumerate(zip(direct, parts, strict=True))
    }


class Costed(Input):
    costs: Money | None = None
    cost_items: tuple[CostItem, ...] = Field(default=(), max_length=MAX_COST_ROWS)

    @model_validator(mode="after")
    def check_costs(self) -> Self:
        if self.cost_items and total_costs(self.cost_items) != self.costs:
            raise ValueError("Итог затрат не совпадает с суммой сметы.")
        return self
