"""Локальное отслеживание закупок и очередь действий."""

from dataclasses import dataclass
from datetime import date, datetime, time
from functools import cached_property
from typing import Literal

from pydantic import Field, ValidationError, field_validator

from app.core.bid import CHECKS, BidPlan
from app.core.config import MINSK
from app.core.tabular import csv_text
from app.core.text import norm
from app.database.models import Tender
from app.database.schemas import Input
from app.database.types import Workflow

PORTFOLIO_STATES = {
    Workflow.NEW: "Новый",
    Workflow.IN_PROGRESS: "В работе",
    Workflow.SUBMITTED: "Подано",
    Workflow.ARCHIVED: "Архив",
}
PRIORITIES = {"normal": "Обычный", "high": "Высокий"}
URGENCY_LABELS = {
    "overdue": "Просрочено",
    "today": "Сегодня",
    "soon": "До 7 дней",
    "later": "Позже",
    "none": "Без срока",
}
Urgency = Literal["overdue", "today", "soon", "later", "none"]
PortfolioScope = Literal["active", "all", "attention", "changed", "high", "bid_review", "bid_done"]


@dataclass(frozen=True)
class BidReview:
    label: str
    status: Literal["bid_review", "bid_done", "inactive"] = "bid_review"


def review_bid(tender: Tender) -> BidReview:
    if tender.bid_plan is None:
        return BidReview("", "inactive")
    try:
        plan = BidPlan.model_validate(tender.bid_plan)
    except ValidationError:
        return BidReview("Проверить данные")
    if plan.decision == "decline":
        return BidReview("Отказ", "inactive")
    if plan.revision != tender.revision:
        return BidReview("Сверить редакцию")
    if any(file.revision != tender.revision for file in plan.files):
        return BidReview("Сверить файлы")
    scenario = plan.scenario()
    if scenario is None:
        return BidReview("Заполнить цены")
    if scenario.at_risk:
        return BidReview(f"Лотов с риском — {len(scenario.at_risk)}")
    if not scenario.total.acceptable:
        return BidReview(scenario.total.status)
    completed = len(set(plan.checked))
    if completed < len(CHECKS):
        return BidReview(f"Проверено {completed}/{len(CHECKS)}")
    if plan.decision == "review":
        return BidReview("Принять решение")
    return BidReview("Проверена", "bid_done")


class FollowUp(Input):
    seen_revision: int = Field(ge=1)
    priority: Literal["normal", "high"] = "normal"
    tags: tuple[str, ...] = Field(default=(), max_length=12)
    action: str = Field(default="", max_length=180)
    due: date | None = None
    notes: str = Field(default="", max_length=4000)

    @field_validator("tags", mode="before")
    @classmethod
    def clean_tags(cls, value: object) -> object:
        if not isinstance(value, (tuple, list)):
            return value
        tags: dict[str, str] = {}
        for item in value:
            if not isinstance(item, str):
                raise ValueError("Метка должна быть текстом.")
            label = " ".join(item.split())
            if len(label) > 30:
                raise ValueError("Метка может содержать до 30 символов.")
            if label:
                tags.setdefault(norm(label), label)
        return tuple(tags.values())


@dataclass(frozen=True)
class PortfolioEntry:
    tender: Tender
    tracking: FollowUp

    @cached_property
    def bid(self) -> BidReview:
        return review_bid(self.tender)

    @property
    def changed(self) -> bool:
        return self.tender.revision > self.tracking.seen_revision

    @property
    def deadline(self) -> tuple[datetime, str] | None:
        deadlines: list[tuple[datetime, str]] = []
        if self.tender.submission_deadline and self.tender.workflow in (
            Workflow.NEW, Workflow.IN_PROGRESS,
        ):
            deadlines.append((self.tender.submission_deadline.astimezone(MINSK), "Подача заявки"))
        if self.tracking.due:
            due = datetime.combine(self.tracking.due, time.max, tzinfo=MINSK)
            deadlines.append((due, "Личное действие"))
        return min(deadlines) if deadlines else None

    def urgency(self, now: datetime) -> Urgency:
        deadline = self.deadline
        if deadline is None:
            return "none"
        local_now = now.astimezone(MINSK)
        when, _ = deadline
        if when < local_now:
            return "overdue"
        days = (when.date() - local_now.date()).days
        if not days:
            return "today"
        return "soon" if days <= 7 else "later"


def portfolio_view(
    entries: list[PortfolioEntry],
    search: str,
    stage: Workflow | None,
    scope: PortfolioScope,
    now: datetime,
) -> list[PortfolioEntry]:
    terms = norm(search).split()
    result = []
    for entry in entries:
        tender, tracking = entry.tender, entry.tracking
        if stage is not None and tender.workflow != stage:
            continue
        if scope == "active" and tender.workflow == Workflow.ARCHIVED:
            continue
        if scope == "attention" and entry.urgency(now) not in ("overdue", "today"):
            continue
        if scope == "changed" and not entry.changed:
            continue
        if scope == "high" and tracking.priority != "high":
            continue
        if scope in ("bid_review", "bid_done") and (
            tender.workflow not in (Workflow.NEW, Workflow.IN_PROGRESS) or entry.bid.status != scope
        ):
            continue
        corpus = norm(" ".join((
            tender.external_id, tender.title, tender.buyer_name, tender.buyer_unp or "",
            tracking.action, tracking.notes, entry.bid.label, *tracking.tags,
        )))
        if all(term in corpus for term in terms):
            result.append(entry)

    def sort_key(entry: PortfolioEntry) -> tuple[int, bool, bool, datetime, int]:
        deadline = entry.deadline
        return (
            tuple(URGENCY_LABELS).index(entry.urgency(now)),
            entry.tracking.priority != "high",
            not entry.changed,
            deadline[0] if deadline else datetime.max.replace(tzinfo=MINSK),
            -entry.tender.id,
        )

    return sorted(result, key=sort_key)


def portfolio_csv(entries: list[PortfolioEntry], now: datetime) -> str:
    def row(entry: PortfolioEntry) -> tuple[str, ...]:
        tender, details = entry.tender, entry.tracking
        deadline = entry.deadline
        when = ""
        if deadline:
            when = (deadline[0].date().isoformat() if deadline[1] == "Личное действие"
                    else deadline[0].isoformat(timespec="minutes"))
        return (
            tender.portal.value, tender.external_id, tender.title, tender.buyer_name,
            PORTFOLIO_STATES[tender.workflow], PRIORITIES[details.priority], ", ".join(details.tags),
            details.action, str(details.due or ""), when, deadline[1] if deadline else "",
            URGENCY_LABELS[entry.urgency(now)], str(tender.revision), str(details.seen_revision),
            details.notes, tender.url, entry.bid.label,
        )

    return csv_text(
        (
            "Площадка", "Номер", "Закупка", "Заказчик", "Этап", "Приоритет", "Метки",
            "Следующее действие", "Личный срок", "Ближайший срок", "Источник срока", "Срочность",
            "Редакция закупки", "Просмотренная редакция", "Заметки", "Ссылка", "Проверка заявки",
        ),
        map(row, entries),
    )
