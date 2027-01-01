"""Черновик задания покупателя и выгрузка в редактируемый Word."""

import re
from collections import Counter
from decimal import Decimal
from io import BytesIO
from typing import TYPE_CHECKING, Self

from pydantic import Field, TypeAdapter, ValidationError, field_validator, model_validator

from app.core.config import MINSK
from app.core.market import MarketSource
from app.core.product_card import (
    MAX_FACTS,
    FactOrigin,
    ProductCard,
    normalize_facts,
    plain_text,
    product_origin,
)
from app.core.text import norm
from app.database.schemas import Input, Quantity

MAX_REQUIREMENTS = MAX_FACTS + 50
QUANTITY = TypeAdapter(Quantity)

if TYPE_CHECKING:
    from docx.document import Document as WordDocument


class SpecRow(Input):
    parameter: str = Field(default="", max_length=140)
    requirement: str = Field(default="", max_length=800)
    origin: FactOrigin = "manual"
    included: bool = True

    @field_validator("parameter", "requirement", mode="before")
    @classmethod
    def safe_text(cls, value: object) -> object:
        return plain_text(value, len(value)) if isinstance(value, str) else value


class PurchaseSpec(Input):
    source: ProductCard | None = None
    subject: str = Field(default="", max_length=240)
    quantity: str = Field(default="", max_length=32)
    unit: str = Field(default="", max_length=32)
    okrb: str = Field(default="", max_length=32)
    delivery: str = Field(default="", max_length=1600)
    acceptance: str = Field(default="", max_length=1600)
    warranty: str = Field(default="", max_length=1600)
    requirements: tuple[SpecRow, ...] = Field(default=(), max_length=MAX_REQUIREMENTS)

    @field_validator("subject", "unit", "okrb", "quantity", mode="before")
    @classmethod
    def safe_single_line(cls, value: object) -> object:
        return plain_text(value, len(value)) if isinstance(value, str) else value

    @field_validator("delivery", "acceptance", "warranty", mode="before")
    @classmethod
    def safe_lines(cls, value: object) -> object:
        if isinstance(value, str):
            return "\n".join(plain_text(line, len(line)) for line in value.splitlines())
        return value

    @model_validator(mode="after")
    def has_provenance(self) -> Self:
        if self.source is None and any(row.origin != "manual" for row in self.requirements):
            raise ValueError("Для импортированных характеристик нужна исходная карточка.")
        return self

    @property
    def selected(self) -> tuple[SpecRow, ...]:
        return tuple(row for row in self.requirements if row.included and (row.parameter or row.requirement))

    def require_export_data(self) -> Decimal:
        if not self.subject:
            raise ValueError("Укажите общее наименование предмета закупки.")
        if not self.unit:
            raise ValueError("Укажите единицу измерения.")
        try:
            quantity = QUANTITY.validate_python(self.quantity.replace(",", "."))
        except ValidationError as exc:
            raise ValueError("Введите положительное количество с точностью до шести знаков.") from exc
        if quantity <= 0:
            raise ValueError("Количество должно быть больше нуля.")
        if not self.selected:
            raise ValueError("Отметьте хотя бы одно требование для задания.")
        if any(not (row.parameter and row.requirement) for row in self.selected):
            raise ValueError("Заполните параметр и значение в каждой отмеченной строке.")
        if len({norm(row.parameter) for row in self.selected}) != len(self.selected):
            raise ValueError("Оставьте одно согласованное требование для каждого параметра.")
        return quantity


def has_identity(value: str, identifiers: tuple[str, ...]) -> bool:
    words = norm(value)
    return any(
        re.search(rf"(?<!\w){re.escape(identifier)}(?!\w)", words)
        for identifier in identifiers
    )


def prepare_purchase_spec(card: ProductCard, existing: PurchaseSpec) -> PurchaseSpec:
    identities = tuple(
        normalized for item in (card.brand, card.model, card.sku)
        if len(normalized := norm(item)) >= 3
    )
    counts = Counter(norm(fact.name) for fact in card.facts)
    requirements = tuple(
        SpecRow(parameter=fact.name, requirement=fact.value, origin=fact.origin, included=(
            counts[norm(fact.name)] == 1 and not has_identity(f"{fact.name} {fact.value}", identities)
        ))
        for fact in card.facts
    )
    category = card.category
    if category and (has_identity(category, identities) or norm(category) == norm(card.title)):
        category = ""
    subject = existing.subject
    if not subject or (existing.source and subject == existing.source.category):
        subject = category
    return existing.model_copy(update={
        "source": card,
        "subject": subject,
        "requirements": requirements,
    })


def pasted_requirements(text: str) -> tuple[SpecRow, ...]:
    pairs: list[tuple[str, str, FactOrigin]] = []
    for line in text.splitlines():
        separator = "\t" if "\t" in line else ":"
        name, found, value = line.partition(separator)
        if found:
            pairs.append((name, value, "manual"))
    return tuple(
        SpecRow(parameter=fact.name, requirement=fact.value)
        for fact in normalize_facts(pairs)
    )


def listing_source(card: ProductCard, pack_quantity: Decimal, unit: str) -> MarketSource:
    if card.price is None or not card.url:
        raise ValueError("Карточка не содержит однозначной цены и валюты.")
    if pack_quantity <= 0 or not unit.strip():
        raise ValueError("Укажите количество и единицу, на которые рассчитана цена сайта.")
    return MarketSource(
        kind="listing", title=card.title, origin=product_origin(card), url=card.url,
        on_date=card.observed_at.astimezone(MINSK).date(), date_basis="observed",
        amount=card.price.amount, currency=card.price.currency, quantity=pack_quantity, unit=unit,
        included=False, terms="Опубликованная цена на дату просмотра карточки.",
    )


def spec_document(title: str) -> "WordDocument":
    from docx import Document
    from docx.shared import Cm, Pt, RGBColor

    document = Document()
    document.core_properties.title = title
    section = document.sections[0]
    section.top_margin = section.bottom_margin = Cm(2)
    section.left_margin = section.right_margin = Cm(2.2)
    normal = document.styles["Normal"]
    normal.font.name = "Arial"
    normal.font.size = Pt(11)
    for name in ("Title", "Heading 1"):
        document.styles[name].font.color.rgb = RGBColor.from_string("233665")
    document.add_heading(title, 0)
    document.add_paragraph("Проект для согласования").runs[0].italic = True
    return document


def add_spec(document: "WordDocument", spec: PurchaseSpec, heading: str) -> None:
    quantity = spec.require_export_data()
    document.add_heading(heading, 1)
    document.add_paragraph(spec.subject)
    document.add_paragraph(f"Количество — {quantity.normalize():f} {spec.unit}")
    if spec.okrb:
        document.add_paragraph(f"Код ОКРБ — {spec.okrb}")
    document.add_heading("Требования к товару", 2)
    table = document.add_table(rows=1, cols=2)
    table.style = "Light Shading Accent 1"
    table.rows[0].cells[0].text = "Параметр"
    table.rows[0].cells[1].text = "Требование"
    for row in spec.selected:
        name, value = table.add_row().cells
        name.text, value.text = row.parameter, row.requirement
    for heading, content in (
        ("Условия поставки", spec.delivery),
        ("Гарантия", spec.warranty),
        ("Приёмка и сопроводительные документы", spec.acceptance),
    ):
        document.add_heading(heading, 2)
        document.add_paragraph(content or "Уточнить при согласовании.")


def add_product_reference(document: "WordDocument", source: ProductCard, separate: bool = True) -> None:
    if separate:
        document.add_heading("Справка об источнике", 1).paragraph_format.page_break_before = True
    document.add_paragraph(source.title)
    for caption, value in (
        ("Бренд", source.brand), ("Модель", source.model), ("Артикул", source.sku),
        ("Адрес", source.url),
    ):
        if value:
            document.add_paragraph(f"{caption} — {value}")
    moment = source.observed_at.astimezone(MINSK)
    document.add_paragraph(f"Источник проверен {moment:%d.%m.%Y %H:%M} (Минск).")
    if source.price is not None:
        document.add_paragraph(f"Цена на странице — {source.price.amount:.2f} {source.price.currency}")


def serialize_docx(document: "WordDocument") -> bytes:
    with BytesIO() as output:
        document.save(output)
        return output.getvalue()


def docx_bytes(spec: PurchaseSpec, include_source: bool = False) -> bytes:
    document = spec_document("Техническое задание")
    document.core_properties.title = f"Техническое задание — {spec.subject}"
    add_spec(document, spec, "Предмет закупки")
    if include_source and spec.source is not None:
        add_product_reference(document, spec.source)
    return serialize_docx(document)
