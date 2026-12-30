"""Поиск источников и рабочий расчёт цены покупателя."""

import asyncio
import hashlib
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path
from statistics import median
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import InstrumentedAttribute, selectinload

from app.core.config import MINSK
from app.core.tabular import csv_text
from app.core.text import norm
from app.database.connection import Database
from app.database.models import Tender, TenderDocument
from app.database.repository import load_settings
from app.database.schemas import Input, Money, Quantity, Text
from app.database.types import DownloadState, Portal
from app.parsers.base import BaseTenderParser, ParsedTender
from app.parsers.gias_parser import GiasParser
from app.parsers.goszakupki_parser import GoszakupkiParser

MarketKind = Literal["budget", "contract", "quote", "document", "listing"]
KINDS = {
    "budget": "Объявленная стоимость",
    "contract": "Цена договора",
    "quote": "Коммерческое предложение",
    "listing": "Цена из каталога",
    "document": "Документ",
}
MarketView = Literal["all", "prices", "agreements", "documents", "protocols", "comparable"]
UNIT_ALIASES = {
    "штука": "шт", "штук": "шт", "штуки": "шт",
    "килограмм": "кг", "килограмма": "кг", "килограммов": "кг",
    "литр": "л", "литра": "л", "литров": "л",
    "метр": "м", "метра": "м", "метров": "м",
    "м2": "м²", "м3": "м³",
}
ARCHIVE_FILE_TYPES = {
    ".pdf", ".doc", ".docx", ".rtf", ".odt", ".xls", ".xlsx", ".ods",
    ".zip", ".rar", ".7z", ".txt", ".png", ".jpg", ".jpeg", ".tif", ".tiff",
}


def normalized_unit(value: str) -> str:
    unit = norm(value).rstrip(".")
    return UNIT_ALIASES.get(unit, unit)


class ArchiveReference(Input):
    portal: Portal
    number: Text
    file_id: Text
    checksum: str = Field(pattern=r"^[a-f0-9]{64}$")


class MarketSource(Input):
    kind: MarketKind
    title: Text
    origin: Text
    url: str = ""
    lot: str = ""
    okrb: str = ""
    on_date: date | None = None
    date_basis: Literal["notice", "record", "observed"] | None = None
    amount: Money | None = None
    quantity: Quantity | None = None
    unit: str = ""
    currency: str = "BYN"
    terms: str = ""
    included: bool = True
    excerpt: str = Field(default="", max_length=320)
    archive: ArchiveReference | None = None

    @field_validator("url")
    @classmethod
    def web_url(cls, value: str) -> str:
        if value:
            link = urlsplit(value)
            if (link.scheme not in ("http", "https") or not link.hostname
                    or link.username is not None or any(ord(char) < 32 for char in value)):
                raise ValueError("Введите адрес http:// или https://")
        return value

    @property
    def basis(self) -> str:
        return normalized_unit(self.unit)

    @property
    def date_description(self) -> str:
        if self.on_date is None:
            return ""
        if self.date_basis == "notice":
            return "Публикация карточки"
        if self.date_basis == "record":
            return "Указана для источника"
        if self.date_basis == "observed":
            return "Дата просмотра карточки"
        return "Основание даты не указано"

    @property
    def unit_price(self) -> Decimal | None:
        if self.currency == "BYN" and self.quantity and self.amount and self.basis:
            return self.amount / self.quantity
        return None

    @property
    def calculation_note(self) -> str:
        if self.kind == "document":
            return "Документ"
        if not self.included:
            return "Исключён вручную"
        if self.currency != "BYN":
            return "Валюта отлична от BYN"
        if not self.amount:
            return "Нет положительной цены"
        if not self.quantity:
            return "Нет количества для расчёта"
        if not self.basis:
            return "Нет единицы измерения"
        return "В расчёте"


class MarketStudy(Input):
    subject: str = ""
    quantity: Quantity | None = None
    unit: str = ""
    sources: tuple[MarketSource, ...] = Field(default=(), max_length=1000)

    def estimates(self) -> list[tuple[str, str, int, Decimal, Decimal, Decimal]]:
        groups: dict[tuple[str, str], list[Decimal]] = {}
        for source in unique_market_sources(self.sources):
            if (price := source.unit_price) is not None and source.included and source.kind != "document":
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


def unique_market_sources(sources: list[MarketSource] | tuple[MarketSource, ...]) -> list[MarketSource]:
    unique: dict[MarketSource, MarketSource] = {}
    for source in sources:
        identity = source.model_copy(update={
            "included": True, "excerpt": "", "archive": None, "date_basis": None,
        })
        if existing := unique.get(identity):
            unique[identity] = existing.model_copy(update={
                "excerpt": existing.excerpt or source.excerpt,
                "archive": existing.archive or source.archive,
                "date_basis": existing.date_basis or source.date_basis,
            })
        else:
            unique[identity] = source
    return list(unique.values())


def filter_market_sources(
    sources: list[MarketSource], view: MarketView, since: date | None, okrb: str,
) -> list[MarketSource]:
    prefix = "".join(okrb.split()).rstrip(".")
    return [
        source for source in sources
        if (since is None or (source.on_date is not None and source.on_date >= since))
        and (not prefix or source.okrb.startswith(prefix))
        and matches_market_view(source, view)
    ]


def matches_market_view(source: MarketSource, view: MarketView) -> bool:
    if view == "all":
        return True
    if view == "prices":
        return source.kind != "document"
    if view == "comparable":
        return source.calculation_note == "В расчёте"
    if source.kind != "document":
        return False
    if view == "documents":
        return True
    label = document_label(source.title)
    if view == "agreements":
        return label in ("Договор по названию", "Проект договора")
    return label == "Протокол"


def market_csv(study: MarketStudy) -> str:
    def fixed(value: Decimal | None, places: int) -> str:
        return f"{value:.{places}f}".replace(".", ",") if value is not None else ""

    return csv_text(
        (
            "Вид", "Название", "Источник", "Дата", "Основание даты", "Лот", "ОКРБ", "Валюта", "Сумма",
            "Количество", "Ед. изм.", "BYN за единицу", "Участие в расчёте", "Условия", "Адрес", "Фрагмент",
        ),
        (
            (
                document_label(source.title) if source.kind == "document" else KINDS[source.kind],
                source.title, source.origin, str(source.on_date or ""), source.date_description,
                source.lot, source.okrb,
                source.currency if source.amount is not None else "", fixed(source.amount, 2),
                fixed(source.quantity, 6), source.unit, fixed(source.unit_price, 4),
                source.calculation_note, source.terms, source.url, source.excerpt,
            )
            for source in unique_market_sources(study.sources)
        ),
    )


def matching_excerpt(text: str, tokens: list[str]) -> str:
    if not text or not tokens:
        return ""
    compact = " ".join(text.split())
    normalized = norm(compact)
    offset = next((normalized.find(token) for token in tokens if token in normalized), -1)
    if offset < 0:
        return ""
    start = max(0, offset - 65)
    stop = min(len(compact), start + 300)
    return ("…" if start else "") + compact[start:stop] + ("…" if stop < len(compact) else "")


def collect_sources(
    card: Tender | ParsedTender, query: str, *, match_documents: bool = False,
) -> list[MarketSource]:
    tokens = norm(query).split()

    def matches(value: str) -> bool:
        return all(token in norm(value) for token in tokens)

    date_value = card.published_at.astimezone(MINSK).date() if card.published_at else None
    origin = f"{card.portal.value.upper()} № {card.external_id} · {card.buyer_name}"
    sizes = Counter(lot.lot_number for lot in card.lots)
    base = f"{card.external_id} {card.buyer_name} {getattr(card, 'buyer_unp', None) or ''}"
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
                date_basis="notice" if date_value else None,
                amount=lot.amount,
                quantity=quantity,
                unit=lot.unit or "",
                currency=lot.currency,
            )
        )
    for doc in card.documents:
        metadata = f"{base} {card.title} {doc.filename}"
        found = matched_lot or matches(metadata)
        excerpt = ""
        if match_documents and isinstance(doc, TenderDocument) and doc.extracted_text:
            if found or matches(f"{metadata} {doc.extracted_text}"):
                found = True
                excerpt = matching_excerpt(doc.extracted_text, tokens)
        if found:
            archive = None
            if (isinstance(doc, TenderDocument) and doc.state == DownloadState.DOWNLOADED
                    and doc.local_path and doc.sha256
                    and Path(doc.local_path).suffix.casefold() in ARCHIVE_FILE_TYPES):
                archive = ArchiveReference(
                    portal=card.portal, number=card.external_id, file_id=doc.source_id, checksum=doc.sha256,
                )
            results.append(
                MarketSource(
                    kind="document",
                    title=doc.filename,
                    origin=origin,
                    url=doc.url,
                    on_date=date_value,
                    date_basis="notice" if date_value else None,
                    excerpt=excerpt,
                    archive=archive,
                )
            )
    return results


async def local_market(db: Database, query: str, *, match_documents: bool = False) -> list[MarketSource]:
    document_fields: list[InstrumentedAttribute[str] | InstrumentedAttribute[str | None]] = [
        TenderDocument.filename, TenderDocument.url,
        TenderDocument.source_id, TenderDocument.local_path, TenderDocument.sha256,
    ]
    if match_documents:
        document_fields.append(TenderDocument.extracted_text)
    async with db.read() as session:
        rows = await session.stream_scalars(
            select(Tender)
            .options(
                selectinload(Tender.lots),
                selectinload(Tender.documents).load_only(TenderDocument.state, *document_fields),
            )
            .order_by(Tender.published_at.desc(), Tender.id.desc())
            .execution_options(yield_per=20 if match_documents else 100)
        )
        results: dict[MarketSource, None] = {}
        async for row in rows:
            results.update(dict.fromkeys(collect_sources(row, query, match_documents=match_documents)))
            if len(results) >= 500:
                break
        return list(results)[:500]


async def archived_market_file(db: Database, reference: ArchiveReference) -> Path:
    async with db.read() as session:
        local_path = await session.scalar(
            select(TenderDocument.local_path)
            .join(Tender, Tender.id == TenderDocument.tender_id)
            .where(
                Tender.portal == reference.portal,
                Tender.external_id == reference.number,
                TenderDocument.source_id == reference.file_id,
                TenderDocument.sha256 == reference.checksum,
                TenderDocument.state == DownloadState.DOWNLOADED,
            )
        )
    if local_path:
        return await asyncio.to_thread(checked_archive_path, Path(local_path), reference.checksum)
    raise ValueError("Этой версии файла нет в локальном архиве. Откройте источник на портале.")


def checked_archive_path(path: Path, checksum: str) -> Path:
    resolved = path.resolve()
    if resolved.suffix.casefold() not in ARCHIVE_FILE_TYPES or not resolved.is_file():
        raise ValueError("Этой версии файла нет в локальном архиве. Откройте источник на портале.")
    with resolved.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != checksum:
            raise ValueError("Содержимое архивного файла изменилось. Откройте источник на портале.")
    return resolved


async def online_market(db: Database, query: str) -> tuple[list[MarketSource], list[str]]:
    async with db.read() as session:
        settings = await load_settings(session)
    settings = settings.model_copy(update={"max_pages": min(settings.max_pages, 2)})

    async def search(parser: BaseTenderParser) -> tuple[list[MarketSource], list[str]]:
        try:
            async with parser:
                cards = await parser.search_tenders(
                    [query], [], [], only_active=False, max_cards=12, match_keywords=False
                )
                return [
                    source for card in cards for source in collect_sources(card, query)
                ], parser.errors
        except Exception as exc:
            detail = (str(exc).strip() or type(exc).__name__).splitlines()[0]
            portal = parser.portal.value
            return [], [detail if detail.startswith(f"{portal} ") else f"{portal} · {detail}"]

    reports = await asyncio.gather(search(GiasParser(settings)), search(GoszakupkiParser(settings)))
    return (
        list(dict.fromkeys(source for sources, _ in reports for source in sources)),
        [error for _, errors in reports for error in errors],
    )
