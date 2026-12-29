"""Операции внутри транзакции вызывающего кода. Сетевого и файлового ввода здесь нет."""

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import ColumnElement, delete, func, or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.bid import BidPlan
from app.core.config import Settings
from app.core.portfolio import FollowUp, PortfolioEntry
from app.core.text import norm

from .models import (
    AppSettings,
    BuyerWatchlist,
    LogEntry,
    LotItem,
    SearchProfile,
    Tender,
    TenderDocument,
    TenderMatch,
    TenderRevision,
)
from .schemas import ProfileData, TenderData
from .types import DownloadState, LogLevel, Portal, Workflow, utc_now

FeedPeriod = Literal["all", "future", "week", "unknown"]
FeedOrder = Literal["new", "deadline", "score", "budget"]


@dataclass(frozen=True)
class BuyerScope:
    name: str
    unp: str | None = None


@dataclass(frozen=True)
class FeedFilters:
    search: str = ""
    portal: Portal | None = None
    status: Workflow | None = None
    period: FeedPeriod = "all"
    order: FeedOrder = "new"
    tracked: bool = False
    buyer: BuyerScope | None = None


async def browse_feed(
    session: AsyncSession, filters: FeedFilters, now: datetime, offset: int, limit: int,
) -> list[Tender]:
    query = select(Tender)
    if filters.portal:
        query = query.where(Tender.portal == filters.portal)
    if filters.status:
        query = query.where(Tender.workflow == filters.status)
    if filters.tracked:
        query = query.where(Tender.follow_up.is_not(None))
    if buyer := filters.buyer:
        if buyer.unp:
            query = query.where(Tender.buyer_unp == buyer.unp)
        else:
            query = query.where(
                Tender.buyer_unp.is_(None), func.rb_normalize(Tender.buyer_name) == norm(buyer.name),
            )
    if filters.period in ("future", "week"):
        query = query.where(Tender.submission_deadline >= now)
    if filters.period == "week":
        query = query.where(Tender.submission_deadline <= now + timedelta(days=7))
    if filters.period == "unknown":
        query = query.where(Tender.submission_deadline.is_(None))
    terms = norm(filters.search).split()
    if terms:
        fields = (
            Tender.title + " " + Tender.external_id + " " + Tender.buyer_name
            + " " + func.coalesce(Tender.buyer_unp, "")
        )
        query = query.where(*(func.instr(func.rb_normalize(fields), term) > 0 for term in terms))
    ordering: dict[str, ColumnElement[Any]] = {
        "deadline": Tender.submission_deadline.asc().nulls_last(),
        "score": Tender.score.desc().nulls_last(),
        "budget": Tender.budget_byn.desc().nulls_last(),
    }
    if filters.order != "new":
        query = query.order_by(ordering[filters.order])
    return list(await session.scalars(query.order_by(Tender.id.desc()).offset(offset).limit(limit)))


async def save_bid_plan(
    session: AsyncSession, key: int, expected: BidPlan | None, plan: BidPlan
) -> None:
    row = await session.get(Tender, key)
    if row is None:
        raise ValueError("Закупка удалена.")
    if row.revision != plan.revision:
        raise ValueError("Закупка обновилась. Скопируйте заметки, закройте и откройте подготовку заново.")
    current = BidPlan.model_validate(row.bid_plan) if row.bid_plan is not None else None
    if current != expected:
        raise ValueError("Подготовка изменена в другом окне. Откройте актуальную карточку.")
    row.bid_plan = plan.model_dump(mode="json")


async def list_portfolio(session: AsyncSession) -> list[PortfolioEntry]:
    rows = await session.scalars(select(Tender).where(Tender.follow_up.is_not(None)))
    return [
        PortfolioEntry(row, FollowUp.model_validate(row.follow_up))
        for row in rows
    ]


async def save_follow_up(
    session: AsyncSession, key: int, expected: FollowUp | None, tracking: FollowUp | None
) -> None:
    row = await session.get(Tender, key)
    if row is None:
        raise ValueError("Закупка удалена.")
    current = FollowUp.model_validate(row.follow_up) if row.follow_up is not None else None
    if current != expected:
        raise ValueError("Карточка уже изменена. Откройте её заново.")
    if tracking is not None and tracking.seen_revision > row.revision:
        raise ValueError("Не удалось подтвердить редакцию закупки.")
    row.follow_up = tracking.model_dump(mode="json") if tracking else None


async def load_settings(session: AsyncSession) -> Settings:
    row = await session.get_one(AppSettings, 1)
    return Settings.model_validate(row.payload)


async def save_settings(session: AsyncSession, settings: Settings) -> None:
    row = await session.get_one(AppSettings, 1)
    row.payload = Settings.model_validate(settings.model_dump()).model_dump(mode="json")
    await session.flush()


async def list_profiles(
    session: AsyncSession, *, enabled_only: bool = False
) -> list[SearchProfile]:
    query = (
        select(SearchProfile)
        .options(selectinload(SearchProfile.buyers))
        .order_by(SearchProfile.name)
    )
    if enabled_only:
        query = query.where(SearchProfile.enabled.is_(True))
    return list(await session.scalars(query))


async def save_profile(
    session: AsyncSession, data: ProfileData, profile_id: int | None = None
) -> SearchProfile:
    if profile_id is None:
        row = SearchProfile(buyers=[])
        session.add(row)
    else:
        query = select(SearchProfile).where(SearchProfile.id == profile_id)
        row = (await session.scalars(query.options(selectinload(SearchProfile.buyers)))).one()
        row.buyers.clear()
        await session.flush()
    for key, value in data.model_dump(exclude={"buyers"}).items():
        setattr(row, key, list(value) if isinstance(value, tuple) else value)
    row.buyers = [BuyerWatchlist(**buyer.model_dump()) for buyer in data.buyers]
    await session.flush()
    return row


async def delete_profile(session: AsyncSession, profile_id: int) -> None:
    await session.execute(delete(SearchProfile).where(SearchProfile.id == profile_id))


@dataclass(frozen=True)
class SaveResult:
    tender: Tender
    created: bool
    changed: bool

    @property
    def needs_processing(self) -> bool:
        return self.tender.processed_revision != self.tender.revision


def sync_children(tender: Tender, data: TenderData) -> None:
    lots = {(row.lot_number, row.position): row for row in tender.lots}
    positions = []
    for item in data.lots:
        lot = lots.get((item.lot_number, item.position)) or LotItem()
        for key, value in item.model_dump().items():
            setattr(lot, key, value)
        lot.requirements = None
        positions.append(lot)
    tender.lots = positions

    documents = {doc.source_id: doc for doc in tender.documents}
    attachments = []
    for attachment in data.documents:
        doc = documents.get(attachment.source_id) or TenderDocument()
        metadata = attachment.model_dump()
        if any(getattr(doc, key) != value for key, value in metadata.items()):
            for key, value in metadata.items():
                setattr(doc, key, value)
            doc.state = DownloadState.PENDING
            doc.local_path = doc.sha256 = doc.error = doc.extracted_text = None
            doc.downloaded_at = doc.size_bytes = doc.analysis = None
        attachments.append(doc)
    tender.documents = attachments


async def save_tender(
    session: AsyncSession,
    data: TenderData,
    profile_ids: Iterable[int] = (),
) -> SaveResult:
    """Сохранить полную карточку и совпадения. Вызывать внутри Database.write()."""
    snapshot = data.model_dump(mode="json")
    payload = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    fingerprint = hashlib.sha256(payload.encode()).hexdigest()
    query = select(Tender).where(
        Tender.portal == data.portal, Tender.external_id == data.external_id
    )
    row = await session.scalar(
        query.options(
            selectinload(Tender.lots),
            selectinload(Tender.documents)
            .defer(TenderDocument.extracted_text, raiseload=True)
            .defer(TenderDocument.analysis, raiseload=True),
        )
    )
    created = row is None
    if row is None:
        row = Tender(revision=0, lots=[], documents=[])
        session.add(row)
    now = utc_now()
    row.last_seen_at = now
    older = (
        data.source_updated_at is not None
        and row.source_updated_at is not None
        and data.source_updated_at < row.source_updated_at
    )
    changed = not older and row.fingerprint != fingerprint
    if changed:
        for key, value in data.model_dump(exclude={"lots", "documents"}).items():
            setattr(row, key, value)
        row.fingerprint = fingerprint
        row.revision += 1
        row.score = row.recommendation = row.summary = None
        row.analysis = None
        sync_children(row, data)
        await session.flush()
        session.add(
            TenderRevision(
                tender_id=row.id, revision=row.revision, observed_at=now, snapshot=snapshot
            )
        )
    for profile_id in set(profile_ids):
        await session.execute(
            insert(TenderMatch)
            .values(tender_id=row.id, profile_id=profile_id)
            .on_conflict_do_nothing(index_elements=["tender_id", "profile_id"])
        )
    await session.flush()
    return SaveResult(row, created, changed)


async def get_tender(session: AsyncSession, tender_id: int) -> Tender:
    query = (
        select(Tender)
        .where(Tender.id == tender_id)
        .options(selectinload(Tender.lots), selectinload(Tender.documents))
    )
    return (await session.scalars(query)).one()


async def list_tenders(
    session: AsyncSession,
    *,
    workflow: Workflow | None = None,
    portal: Portal | None = None,
    profile_id: int | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[Tender]:
    if limit <= 0 or offset < 0:
        raise ValueError("Неверные параметры страницы")
    query = select(Tender)
    if workflow is not None:
        query = query.where(Tender.workflow == workflow)
    if portal is not None:
        query = query.where(Tender.portal == portal)
    if profile_id is not None:
        query = query.join(TenderMatch).where(TenderMatch.profile_id == profile_id)
    return list(await session.scalars(query.order_by(Tender.id.desc()).limit(limit).offset(offset)))


async def deadlines(session: AsyncSession, start: datetime, end: datetime) -> list[Tender]:
    """Карточки хотя бы с одним событием в полуоткрытом интервале [start, end)."""
    fields = (Tender.submission_deadline, Tender.auction_at, Tender.clarification_deadline)
    query = select(Tender).where(or_(*((f >= start) & (f < end) for f in fields)))
    return list(await session.scalars(query))


async def history(session: AsyncSession, tender_id: int) -> list[TenderRevision]:
    query = select(TenderRevision).where(TenderRevision.tender_id == tender_id)
    return list(await session.scalars(query.order_by(TenderRevision.revision.desc())))


async def set_workflow(session: AsyncSession, tender_id: int, state: Workflow) -> None:
    row = await session.get_one(Tender, tender_id)
    row.workflow = state
    await session.flush()


async def delete_tender(session: AsyncSession, tender_id: int) -> None:
    await session.execute(delete(Tender).where(Tender.id == tender_id))


async def record_download(
    session: AsyncSession, document_id: int, *, revision: int, path: Path, size: int, sha256: str
) -> None:
    doc = await session.get_one(TenderDocument, document_id)
    tender = await session.get_one(Tender, doc.tender_id)
    if tender.revision != revision:
        raise ValueError("Карточка обновлена во время загрузки")
    if doc.sha256 != sha256.lower():
        doc.extracted_text = doc.analysis = None
        tender.processed_revision = None
        tender.summary = tender.score = tender.recommendation = None
        tender.analysis = None
        for item in await session.scalars(select(LotItem).where(LotItem.tender_id == tender.id)):
            item.requirements = None
    doc.local_path = str(path)
    doc.size_bytes = size
    doc.sha256 = sha256.lower()
    doc.downloaded_at = utc_now()
    doc.state = DownloadState.DOWNLOADED
    doc.error = None
    await session.flush()


async def finish_processing(
    session: AsyncSession,
    tender_id: int,
    revision: int,
    *,
    folder: Path | None = None,
    archive: Path | None = None,
) -> None:
    """Записать результат обработки только для актуальной и комплектной версии."""
    tender = await session.get_one(Tender, tender_id)
    if tender.revision != revision:
        raise ValueError("Карточка обновлена во время обработки")
    if folder is None and archive is None:
        raise ValueError("Не задана ни папка, ни архив закупки")
    pending = select(TenderDocument.id).where(
        TenderDocument.tender_id == tender_id, TenderDocument.state != DownloadState.DOWNLOADED
    )
    if await session.scalar(pending.limit(1)) is not None:
        raise ValueError("Загружены не все документы")
    tender.folder_path = str(folder) if folder else None
    tender.zip_path = str(archive) if archive else None
    tender.processed_revision = revision
    await session.flush()


async def log_event(
    session: AsyncSession,
    level: LogLevel,
    component: str,
    message: str,
    tender_id: int | None = None,
) -> None:
    session.add(LogEntry(level=level, component=component, message=message, tender_id=tender_id))
    await session.flush()


async def recent_logs(session: AsyncSession, limit: int = 200) -> list[LogEntry]:
    query = select(LogEntry).order_by(LogEntry.id.desc()).limit(limit)
    return list(await session.scalars(query))
