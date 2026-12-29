"""Поиск источников и рабочий расчёт цены покупателя."""

import asyncio
from collections import Counter
from datetime import date
from decimal import Decimal
from statistics import median
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core.config import MINSK
from app.database.connection import Database
from app.database.models import Tender, TenderDocument
from app.database.repository import load_settings
from app.database.schemas import Input, Money, Quantity, Text
from app.parsers.base import BaseTenderParser, ParsedTender, norm
from app.parsers.gias_parser import GiasParser
from app.parsers.goszakupki_parser import GoszakupkiParser

MarketKind = Literal["budget", "contract", "quote", "document"]
KINDS = {
    "budget": "Объявленная стоимость",
    "contract": "Цена договора",
    "quote": "Коммерческое предложение",
    "document": "Документ",
}


def normalized_unit(value: str) -> str:
    unit = norm(value).rstrip(".")
    return "шт" if unit in ("штука", "штук", "штуки") else unit


class MarketSource(Input):
    kind: MarketKind
    title: Text
    origin: Text
    url: str = ""
    lot: str = ""
    okrb: str = ""
    on_date: date | None = None
    amount: Money | None = None
    quantity: Quantity | None = None
    unit: str = ""
    currency: str = "BYN"
    terms: str = ""

    @field_validator("url")
    @classmethod
    def web_url(cls, value: str) -> str:
        if value:
            link = urlsplit(value)
            if link.scheme not in ("http", "https") or not link.hostname or link.username:
                raise ValueError("Введите адрес http:// или https://")
        return value

    @property
    def basis(self) -> str:
        return normalized_unit(self.unit)

    @property
    def unit_price(self) -> Decimal | None:
        if self.currency == "BYN" and self.quantity and self.amount and self.basis:
            return self.amount / self.quantity
        return None


class MarketStudy(Input):
    subject: str = ""
    quantity: Quantity | None = None
    unit: str = ""
    sources: tuple[MarketSource, ...] = Field(default=(), max_length=1000)

    def estimates(self) -> list[tuple[str, str, int, Decimal, Decimal, Decimal]]:
        groups: dict[tuple[str, str], list[Decimal]] = {}
        for source in self.sources:
            if (price := source.unit_price) is not None and source.kind != "document":
                groups.setdefault((source.kind, source.basis), []).append(price)
        return [
            (KINDS[kind], unit, len(prices), min(prices), median(prices), max(prices))
            for (kind, unit), prices in sorted(groups.items())
        ]


def document_label(filename: str) -> str:
    name = norm(filename)
    if "договор" in name or "контракт" in name:
        return "Проект договора" if "проект" in name else "Договор по названию"
    if "протокол" in name:
        return "Протокол"
    return "Документ"


def collect_sources(card: Tender | ParsedTender, query: str) -> list[MarketSource]:
    tokens = norm(query).split()

    def matches(value: str) -> bool:
        return all(token in norm(value) for token in tokens)

    date_value = card.published_at.astimezone(MINSK).date() if card.published_at else None
    origin = f"{card.portal.value.upper()} № {card.external_id} · {card.buyer_name}"
    sizes = Counter(lot.lot_number for lot in card.lots)
    base = f"{card.external_id} {card.buyer_name}"
    results = []
    matched_lot = False
    for lot in card.lots:
        if not matches(
            f"{base} {lot.lot_number} {lot.name} {lot.description or ''} {lot.okrb_code or ''}"
        ):
            continue
        matched_lot = True
        if lot.amount is None:
            continue
        # У многопозиционного лота в строках может повторяться общая цена.
        quantity = lot.quantity if sizes[lot.lot_number] == 1 else None
        results.append(
            MarketSource(
                kind="budget",
                title=lot.name,
                origin=origin,
                lot=lot.lot_number,
                okrb=lot.okrb_code or "",
                url=card.url,
                on_date=date_value,
                amount=lot.amount,
                quantity=quantity,
                unit=lot.unit or "",
                currency=lot.currency,
            )
        )
    for doc in card.documents:
        if matched_lot or matches(f"{base} {card.title} {doc.filename}"):
            results.append(
                MarketSource(
                    kind="document",
                    title=doc.filename,
                    origin=origin,
                    url=doc.url,
                    on_date=date_value,
                )
            )
    return results


async def local_market(db: Database, query: str) -> list[MarketSource]:
    async with db.read() as session:
        rows = await session.stream_scalars(
            select(Tender)
            .options(
                selectinload(Tender.lots),
                selectinload(Tender.documents).load_only(
                    TenderDocument.filename, TenderDocument.url
                ),
            )
            .order_by(Tender.published_at.desc(), Tender.id.desc())
            .execution_options(yield_per=100)
        )
        results: dict[MarketSource, None] = {}
        async for row in rows:
            results.update(dict.fromkeys(collect_sources(row, query)))
            if len(results) >= 500:
                break
        return list(results)[:500]


async def online_market(db: Database, query: str) -> tuple[list[MarketSource], list[str]]:
    async with db.read() as session:
        settings = await load_settings(session)
    settings = settings.model_copy(update={"max_pages": min(settings.max_pages, 2)})

    async def search(parser: BaseTenderParser) -> tuple[list[MarketSource], list[str]]:
        async with parser:
            try:
                cards = await parser.search_tenders(
                    [query], [], [], only_active=False, max_cards=12, match_keywords=False
                )
            except Exception as exc:
                return [], [str(exc) or type(exc).__name__]
            return [
                source for card in cards for source in collect_sources(card, query)
            ], parser.errors

    reports = await asyncio.gather(search(GiasParser(settings)), search(GoszakupkiParser(settings)))
    return (
        list(dict.fromkeys(source for sources, _ in reports for source in sources)),
        [error for _, errors in reports for error in errors],
    )
