"""Проверка данных на границе между источниками и хранилищем."""

from datetime import UTC
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    StringConstraints,
    field_validator,
    model_validator,
)

from .types import Portal

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
UNP = Annotated[str, StringConstraints(pattern=r"^[0-9A-ZА-ЯЁ]{9}$")]
Money = Annotated[
    Decimal,
    Field(ge=0, decimal_places=2, le=Decimal("92233720368547758.07")),
    PlainSerializer(lambda x: format(x, ".2f"), when_used="json"),
]
Quantity = Annotated[
    Decimal,
    Field(ge=0, decimal_places=6, le=Decimal("9223372036854.775807")),
    PlainSerializer(lambda x: format(x, ".6f"), when_used="json"),
]
Instant = Annotated[AwareDatetime, AfterValidator(lambda value: value.astimezone(UTC))]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)


class BuyerData(Input):
    buyer_unp: UNP | None = None
    buyer_name: Text | None = None
    priority: bool = True

    @model_validator(mode="after")
    def require_identity(self) -> Self:
        if not (self.buyer_unp or self.buyer_name):
            raise ValueError("Укажите УНП или название покупателя")
        return self


class ProfileData(Input):
    name: Text
    enabled: bool = True
    portals: tuple[Portal, ...] = Field(default=tuple(Portal), min_length=1)
    keywords: tuple[Text, ...] = ()
    stop_words: tuple[Text, ...] = ()
    regions: tuple[Text, ...] = ()
    procedures: tuple[Text, ...] = ()
    statuses: tuple[Text, ...] = ("Прием предложений", "Активные")
    min_budget: Money | None = None
    max_budget: Money | None = None
    buyers_only: bool = False
    buyers: tuple[BuyerData, ...] = ()

    @model_validator(mode="after")
    def validate_filters(self) -> Self:
        low, high = self.min_budget, self.max_budget
        if low is not None and high is not None and low > high:
            raise ValueError("Нижняя граница бюджета выше верхней")
        if self.buyers_only and not self.buyers:
            raise ValueError("Белый список покупателей пуст")
        keys = {
            (b.buyer_unp, None if b.buyer_unp else (b.buyer_name or "").casefold())
            for b in self.buyers
        }
        if len(keys) != len(self.buyers):
            raise ValueError("Повтор покупателя в профиле")
        return self


class Priced(Input):
    amount: Money | None = None
    currency: Literal["BYN", "RUB", "USD", "EUR"] = "BYN"
    budget_byn: Money | None = None

    @model_validator(mode="after")
    def normalize_price(self) -> Self:
        if self.currency == "BYN":
            if self.amount is not None and self.budget_byn not in (None, self.amount):
                raise ValueError("Разные значения суммы BYN")
            value = self.amount if self.amount is not None else self.budget_byn
            object.__setattr__(self, "amount", value)
            object.__setattr__(self, "budget_byn", value)
        return self


class LotData(Priced):
    lot_number: Text
    position: int = Field(default=1, ge=1)
    name: Text
    description: str | None = None
    quantity: Quantity | None = None
    unit: str | None = None
    okrb_code: str | None = None
    delivery_place: str | None = None
    delivery_terms: str | None = None


class DocumentData(Input):
    source_id: Text
    url: Text
    filename: Text
    source_version: str | None = None


class TenderData(Priced):
    """Полная карточка. Пропущенный список нельзя принять за удаление всех строк."""

    portal: Portal
    external_id: Text
    url: Text
    title: Text
    description: str | None = None
    buyer_name: Text
    buyer_unp: UNP | None = None
    contacts: str | None = None
    region: str | None = None
    procedure: str | None = None
    portal_status: Text
    bidder_count: int | None = Field(default=None, ge=0)
    published_at: Instant | None = None
    submission_deadline: Instant | None = None
    auction_at: Instant | None = None
    clarification_deadline: Instant | None = None
    source_updated_at: Instant | None = None
    lots: tuple[LotData, ...]
    documents: tuple[DocumentData, ...]

    @field_validator("lots")
    @classmethod
    def sort_lots(cls, rows: tuple[LotData, ...]) -> tuple[LotData, ...]:
        if len({(x.lot_number, x.position) for x in rows}) != len(rows):
            raise ValueError("Повтор позиции лота")
        return tuple(sorted(rows, key=lambda x: (x.lot_number, x.position)))

    @field_validator("documents")
    @classmethod
    def sort_documents(cls, rows: tuple[DocumentData, ...]) -> tuple[DocumentData, ...]:
        if len({x.source_id for x in rows}) != len(rows):
            raise ValueError("Повтор документа")
        return tuple(sorted(rows, key=lambda x: x.source_id))
