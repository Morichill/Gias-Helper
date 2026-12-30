"""Позиции закупки, сопоставимые цены и обоснование расчёта."""

import re
from dataclasses import dataclass
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import Field

from app.core.config import MINSK
from app.core.market import MarketSource, normalized_unit
from app.core.product_card import ProductCard, plain_text, product_origin
from app.core.product_http import product_url
from app.core.purchase_spec import QUANTITY, PurchaseSpec, listing_source
from app.core.text import norm
from app.database.schemas import Input

MAX_LINES = 20
MAX_OFFERS = 60
UNITS = {"упаковка": "уп", "упак": "уп", "пачка": "уп", "пачек": "уп", "пачки": "уп",
         "комплект": "компл", "комплекта": "компл"}
SPEC_ALIASES = {
    "формат": "формат", "размер бумаги": "формат", "формат бумаги": "формат",
    "цвет": "цвет", "плотность": "плотность", "плотность общая": "плотность",
    "плотность бумаги": "плотность", "количество листов": "листов",
    "количество листов в упаковке": "листов", "листов в пачке": "листов",
    "тип бумаги": "тип бумаги", "класс": "класс",
}


class PriceEvidence(Input):
    source: MarketSource
    details: str = Field(default="", max_length=400)
    discovery: Literal["manual", "catalog", "archive"] = "manual"


class ProcurementLine(Input):
    spec: PurchaseSpec = Field(default_factory=PurchaseSpec)
    evidence: tuple[PriceEvidence, ...] = Field(default=(), max_length=MAX_OFFERS)
    basis: str = Field(default="", max_length=1600)


class ProcurementDraft(Input):
    lines: tuple[ProcurementLine, ...] = Field(default=(), max_length=MAX_LINES)


def load_procurement(data: bytes) -> ProcurementDraft:
    import json

    record = json.loads(data)
    if isinstance(record, dict) and "lines" not in record:
        return ProcurementDraft(lines=(ProcurementLine(spec=PurchaseSpec.model_validate(record)),))
    return ProcurementDraft.model_validate(record)


def link_key(value: str) -> str:
    parts = urlsplit(value)
    ignored = {"yclid", "gclid", "fbclid"}
    if parts.hostname == "inkomservis.by":
        ignored.add("search")
    query = [(key, item) for key, item in parse_qsl(parts.query, keep_blank_values=True)
             if not key.lower().startswith("utm_") and key.lower() not in ignored]
    return urlunsplit(("", parts.netloc.removeprefix("www."), parts.path.rstrip("/"), urlencode(sorted(query)), ""))


def product_links(values: str) -> tuple[str, ...]:
    links: dict[str, str] = {}
    entries = values.split()
    if not entries:
        raise ValueError("Вставьте ссылки на товары, по одной в строке.")
    for raw in entries:
        url = product_url(raw)
        links.setdefault(link_key(url), url)
    if len(links) > MAX_LINES:
        raise ValueError(f"За один раз можно загрузить до {MAX_LINES} разных ссылок.")
    return tuple(links.values())


def evidence_key(source: MarketSource) -> str:
    if source.url:
        return "\n".join((link_key(source.url), source.lot, source.kind if source.lot else ""))
    return "\n".join((norm(source.origin), norm(source.title), source.lot))


def merge_evidence(
    current: tuple[PriceEvidence, ...], additions: tuple[PriceEvidence, ...],
) -> tuple[PriceEvidence, ...]:
    by_key: dict[str, PriceEvidence] = {}
    for item in (*current, *additions):
        by_key.setdefault(evidence_key(item.source), item)
    return tuple(by_key.values())[:MAX_OFFERS]


def catalog_evidence(card: ProductCard, details: str) -> PriceEvidence | None:
    if not card.url:
        return None
    if card.price:
        source = listing_source(card, Decimal(1), "ед.").model_copy(update={"quantity": None, "unit": ""})
    else:
        source = MarketSource(
            kind="listing", title=card.title, origin=product_origin(card), url=card.url,
            on_date=card.observed_at.astimezone(MINSK).date(), date_basis="observed",
            currency="", included=False,
        )
    return PriceEvidence(source=source, details=details[:400], discovery="catalog")


def comparable_unit(value: str) -> str:
    base = normalized_unit(value)
    return UNITS.get(base, base)


def comparison_parameters(spec: PurchaseSpec) -> tuple[object, ...]:
    return (
        norm(spec.subject), comparable_unit(spec.unit), norm(spec.delivery), norm(spec.warranty),
        norm(spec.acceptance), tuple(sorted((norm(row.parameter), norm(row.requirement)) for row in spec.selected)),
    )


def evidence_status(source: MarketSource, unit: str) -> str:
    if not source.included:
        return "Не выбран"
    if source.kind == "document":
        return "Документ без цены"
    if source.currency != "BYN":
        return "Валюта отлична от BYN"
    if not source.amount or not source.quantity or not comparable_unit(source.unit):
        return "Уточнить сумму, объём и единицу"
    if not comparable_unit(unit) or comparable_unit(source.unit) != comparable_unit(unit):
        return "Единица отличается от позиции"
    return "В расчёте"


@dataclass(frozen=True)
class PriceLine:
    quantity: Decimal
    unit_price: Decimal
    total: Decimal
    accepted: tuple[tuple[int, Decimal], ...]


def calculate_line(line: ProcurementLine) -> PriceLine:
    quantity = QUANTITY.validate_python(line.spec.quantity.replace(",", "."))
    if quantity <= 0 or not comparable_unit(line.spec.unit):
        raise ValueError("Укажите положительное количество и единицу позиции.")
    accepted = []
    seen = set()
    for index, item in enumerate(line.evidence, 1):
        source = item.source
        key = evidence_key(source)
        if key in seen or evidence_status(source, line.spec.unit) != "В расчёте":
            continue
        assert source.amount is not None and source.quantity is not None
        accepted.append((index, Fraction(source.amount) / Fraction(source.quantity)))
        seen.add(key)
    if not accepted:
        raise ValueError("Подтвердите хотя бы одну сопоставимую цену в BYN.")
    mean = sum((price for _, price in accepted), Fraction()) / len(accepted)
    cost = mean * Fraction(quantity)
    cents = (cost.numerator * 200 + cost.denominator) // (2 * cost.denominator)
    with localcontext() as context:
        context.prec = 80
        prices = tuple((index, Decimal(price.numerator) / Decimal(price.denominator)) for index, price in accepted)
        return PriceLine(quantity, Decimal(mean.numerator) / Decimal(mean.denominator),
                         Decimal(cents).scaleb(-2), prices)


def tokens(value: str) -> set[str]:
    words = re.findall(r"[^\W_]+", norm(value))
    stop = {"для", "товар", "товары", "купить", "каталог", "листов", "упаковка", "pcs"}
    return {
        re.sub(r"(ами|ями|ыми|ими|ая|яя|ой|ый|ий|ое|ие|а|и|ы|у)$", "", word)
        if len(word) > 4 and word.isalpha() else word.replace("а", "a", 1) if word in ("а3", "а4") else word
        for word in words if word not in stop and (len(word) >= 3 or word in {"a4", "а4", "a3", "а3"})
    }


def pick_query(spec: PurchaseSpec) -> str:
    card = spec.source
    subject = spec.subject or (card.category or card.title if card else "")
    if card and subject == card.category and "," in card.category:
        generic = re.sub(r"(?<!\w)[^\W_]*\d[^\W_]*(?!\w)", "", subject, flags=re.UNICODE)
        if len(tokens(generic)) < 2:
            subject = card.title
    return plain_text(subject, 120)


def match_item(spec: PurchaseSpec, title: str, card: ProductCard | None = None) -> str | None:
    requested = tokens(pick_query(spec))
    found = tokens(title + (f" {card.category}" if card else ""))
    shared = requested & found
    if len(shared) < min(2, len(requested)) or not shared:
        return None
    if card and spec.source:
        def features(product: ProductCard) -> dict[str, str]:
            return {key: re.sub(r"\s+", "", norm(fact.value)).replace("а4", "a4").replace("а3", "a3")
                    for fact in product.facts if (key := SPEC_ALIASES.get(norm(fact.name)))}

        wanted = features(spec.source)
        other = features(card)
        common = wanted.keys() & other.keys()
        differences = sorted(key for key in common if wanted[key] != other[key])
        if differences:
            return "Проверьте отличия — " + ", ".join(differences)
        if common:
            return "Совпали параметры — " + ", ".join(sorted(common))
    return "Совпали поисковые слова — " + ", ".join(sorted(shared))
