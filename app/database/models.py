"""Схема SQLite. Сведения портала отделены от действий продавца."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Enum,
    ForeignKey,
    Index,
    MetaData,
    UniqueConstraint,
)
from sqlalchemy.ext.mutable import MutableList
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .types import DownloadState, FixedDecimal, LogLevel, Portal, UTCDateTime, Workflow, utc_now


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_name)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map = {datetime: UTCDateTime()}


def enum_type(cls: type[StrEnum]) -> Enum:
    return Enum(
        cls,
        native_enum=False,
        create_constraint=True,
        validate_strings=True,
        values_callable=lambda members: [item.value for item in members],
    )


def unp_check() -> CheckConstraint:
    return CheckConstraint(
        "buyer_unp IS NULL OR (length(buyer_unp) = 9 AND buyer_unp NOT GLOB '*[^0-9A-ZА-ЯЁ]*')",
        name="unp_format",
    )


class Timestamped:
    created_at: Mapped[datetime] = mapped_column(default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(default=utc_now, onupdate=utc_now)


class Tender(Timestamped, Base):
    __tablename__ = "tenders"
    __table_args__ = (
        UniqueConstraint("portal", "external_id"),
        CheckConstraint("length(trim(external_id)) > 0", name="external_id"),
        CheckConstraint("budget_byn >= 0", name="budget"),
        CheckConstraint("score BETWEEN 1 AND 100", name="score"),
        CheckConstraint("bidder_count >= 0", name="bidders"),
        unp_check(),
        Index("ix_feed", "workflow", "submission_deadline"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    portal: Mapped[Portal] = mapped_column(enum_type(Portal))
    external_id: Mapped[str]
    url: Mapped[str]
    title: Mapped[str]
    description: Mapped[str | None]
    buyer_name: Mapped[str]
    buyer_unp: Mapped[str | None] = mapped_column(index=True)
    contacts: Mapped[str | None]
    region: Mapped[str | None]
    procedure: Mapped[str | None]
    portal_status: Mapped[str] = mapped_column(index=True)
    budget_byn: Mapped[Decimal | None] = mapped_column(FixedDecimal(2))
    amount: Mapped[Decimal | None] = mapped_column(FixedDecimal(2))
    currency: Mapped[str] = mapped_column(default="BYN", server_default="BYN")
    bidder_count: Mapped[int | None]
    published_at: Mapped[datetime | None]
    submission_deadline: Mapped[datetime | None] = mapped_column(index=True)
    auction_at: Mapped[datetime | None] = mapped_column(index=True)
    clarification_deadline: Mapped[datetime | None] = mapped_column(index=True)
    source_updated_at: Mapped[datetime | None]
    last_seen_at: Mapped[datetime] = mapped_column(default=utc_now)
    revision: Mapped[int] = mapped_column(default=1)
    fingerprint: Mapped[str]
    workflow: Mapped[Workflow] = mapped_column(enum_type(Workflow), default=Workflow.NEW)
    notes: Mapped[str | None]
    summary: Mapped[str | None]
    score: Mapped[int | None]
    recommendation: Mapped[str | None]
    analysis: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    bid_plan: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    follow_up: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    folder_path: Mapped[str | None]
    zip_path: Mapped[str | None]
    processed_revision: Mapped[int | None]

    lots: Mapped[list["LotItem"]] = relationship(
        back_populates="tender", cascade="all, delete-orphan", lazy="raise", order_by="LotItem.id"
    )
    documents: Mapped[list["TenderDocument"]] = relationship(
        back_populates="tender",
        cascade="all, delete-orphan",
        lazy="raise",
        order_by="TenderDocument.id",
    )


class TenderRevision(Base):
    __tablename__ = "tender_revisions"
    tender_id: Mapped[int] = mapped_column(
        ForeignKey("tenders.id", ondelete="CASCADE"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(primary_key=True)
    observed_at: Mapped[datetime] = mapped_column(default=utc_now)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON)


class LotItem(Base):
    """Позиция лота. У одного номера лота может быть несколько строк."""

    __tablename__ = "lot_items"
    __table_args__ = (
        UniqueConstraint("tender_id", "lot_number", "position"),
        CheckConstraint("quantity >= 0", name="quantity"),
        CheckConstraint("budget_byn >= 0", name="budget"),
        CheckConstraint("position > 0", name="position"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    tender_id: Mapped[int] = mapped_column(ForeignKey("tenders.id", ondelete="CASCADE"))
    lot_number: Mapped[str]
    position: Mapped[int] = mapped_column(default=1)
    name: Mapped[str]
    description: Mapped[str | None]
    quantity: Mapped[Decimal | None] = mapped_column(FixedDecimal(6))
    unit: Mapped[str | None]
    okrb_code: Mapped[str | None] = mapped_column(index=True)
    budget_byn: Mapped[Decimal | None] = mapped_column(FixedDecimal(2))
    amount: Mapped[Decimal | None] = mapped_column(FixedDecimal(2))
    currency: Mapped[str] = mapped_column(default="BYN", server_default="BYN")
    delivery_place: Mapped[str | None]
    delivery_terms: Mapped[str | None]
    requirements: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    tender: Mapped[Tender] = relationship(back_populates="lots", lazy="raise")


class TenderDocument(Timestamped, Base):
    __tablename__ = "tender_documents"
    __table_args__ = (
        UniqueConstraint("tender_id", "source_id"),
        CheckConstraint("size_bytes >= 0", name="size"),
        CheckConstraint("length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'", name="hash"),
        CheckConstraint(
            "state != 'downloaded' OR (local_path IS NOT NULL AND sha256 IS NOT NULL "
            "AND downloaded_at IS NOT NULL AND size_bytes IS NOT NULL)",
            name="downloaded",
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    tender_id: Mapped[int] = mapped_column(ForeignKey("tenders.id", ondelete="CASCADE"))
    source_id: Mapped[str]
    url: Mapped[str]
    filename: Mapped[str]
    source_version: Mapped[str | None]
    state: Mapped[DownloadState] = mapped_column(
        enum_type(DownloadState), default=DownloadState.PENDING
    )
    local_path: Mapped[str | None]
    size_bytes: Mapped[int | None]
    sha256: Mapped[str | None] = mapped_column(index=True)
    downloaded_at: Mapped[datetime | None]
    error: Mapped[str | None]
    extracted_text: Mapped[str | None]
    analysis: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    tender: Mapped[Tender] = relationship(back_populates="documents", lazy="raise")


class SearchProfile(Timestamped, Base):
    __tablename__ = "search_profiles"
    __table_args__ = (
        CheckConstraint("length(trim(name)) > 0", name="name"),
        CheckConstraint("min_budget >= 0 AND max_budget >= 0", name="positive"),
        CheckConstraint("min_budget <= max_budget", name="range"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    enabled: Mapped[bool] = mapped_column(default=True)
    portals: Mapped[list[str]] = mapped_column(
        MutableList.as_mutable(JSON), default=lambda: [p.value for p in Portal]
    )
    keywords: Mapped[list[str]] = mapped_column(MutableList.as_mutable(JSON), default=list)
    stop_words: Mapped[list[str]] = mapped_column(MutableList.as_mutable(JSON), default=list)
    regions: Mapped[list[str]] = mapped_column(MutableList.as_mutable(JSON), default=list)
    procedures: Mapped[list[str]] = mapped_column(MutableList.as_mutable(JSON), default=list)
    statuses: Mapped[list[str]] = mapped_column(
        MutableList.as_mutable(JSON), default=lambda: ["Прием предложений", "Активные"]
    )
    min_budget: Mapped[Decimal | None] = mapped_column(FixedDecimal(2))
    max_budget: Mapped[Decimal | None] = mapped_column(FixedDecimal(2))
    buyers_only: Mapped[bool] = mapped_column(default=False)
    buyers: Mapped[list["BuyerWatchlist"]] = relationship(
        back_populates="profile", cascade="all, delete-orphan", lazy="raise"
    )


class BuyerWatchlist(Base):
    __tablename__ = "buyer_watchlist"
    __table_args__ = (
        UniqueConstraint("profile_id", "buyer_unp"),
        CheckConstraint(
            "buyer_unp IS NOT NULL OR length(trim(coalesce(buyer_name, ''))) > 0", name="identity"
        ),
        unp_check(),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("search_profiles.id", ondelete="CASCADE"))
    buyer_unp: Mapped[str | None]
    buyer_name: Mapped[str | None]
    priority: Mapped[bool] = mapped_column(default=True)
    profile: Mapped[SearchProfile] = relationship(back_populates="buyers", lazy="raise")


Index(
    "ix_unique_buyer_by_name",
    BuyerWatchlist.profile_id,
    BuyerWatchlist.buyer_name,
    unique=True,
    sqlite_where=BuyerWatchlist.buyer_unp.is_(None),
)


class TenderMatch(Base):
    __tablename__ = "tender_matches"
    tender_id: Mapped[int] = mapped_column(
        ForeignKey("tenders.id", ondelete="CASCADE"), primary_key=True
    )
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("search_profiles.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    matched_at: Mapped[datetime] = mapped_column(default=utc_now)
    notified_at: Mapped[datetime | None]


class AppSettings(Base):
    __tablename__ = "app_settings"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)
    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(default=utc_now, onupdate=utc_now)


class LogEntry(Base):
    __tablename__ = "log_entries"
    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utc_now, index=True)
    level: Mapped[LogLevel] = mapped_column(enum_type(LogLevel))
    component: Mapped[str]
    message: Mapped[str]
    tender_id: Mapped[int | None] = mapped_column(
        ForeignKey("tenders.id", ondelete="SET NULL"), index=True
    )
