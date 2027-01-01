"""Сверка ответов поставщиков с текущей закупкой и сравнение предложений."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from app.core.config import MINSK
from app.core.procurement import (
    MAX_OFFERS,
    PriceEvidence,
    ProcurementDraft,
    evidence_key,
    evidence_verdicts,
    request_id,
)
from app.core.text import norm
from app.database.types import utc_now

MAX_RESPONSES = 25
Change = Literal["Новая цена", "Без изменений", "Уже есть цена", "Заменить", "Срок истёк", "Пропустить"]


@dataclass(frozen=True)
class Quotation:
    supplier: str
    prices: tuple[tuple[int, PriceEvidence], ...]


@dataclass(frozen=True)
class PriceChange:
    index: int
    offered: PriceEvidence
    previous: PriceEvidence | None
    status: Change


@dataclass(frozen=True)
class QuoteImport:
    updated: ProcurementDraft
    changes: tuple[PriceChange, ...]
    counts: tuple[int, ...]

    @property
    def changed(self) -> int:
        return sum(self.counts)

    @property
    def replaces(self) -> int:
        return sum(c.status == "Заменить" for c in self.changes)


def import_quotes(
    draft: ProcurementDraft,
    replies: tuple[Quotation, ...],
    *,
    approved: bool = False,
    replace: bool = False,
    today: date | None = None,
) -> QuoteImport:
    if not 1 <= len(replies) <= MAX_RESPONSES:
        raise ValueError(f"За один раз выберите от 1 до {MAX_RESPONSES} ответов.")
    if len({norm(reply.supplier) for reply in replies}) != len(replies):
        raise ValueError("Есть несколько файлов одного поставщика. Выберите один актуальный ответ.")
    today = today or utc_now().astimezone(MINSK).date()
    rows = [list(line.evidence) for line in draft.lines]
    counts = [0] * len(rows)
    changes: list[PriceChange] = []
    for reply in replies:
        for i, item in reply.prices:
            if not 0 <= i < len(rows) or item.request_id != request_id(draft.lines[i].spec):
                raise ValueError(f"Позиция {i + 1} изменилась. Отправьте актуальный запрос.")
            row = rows[i]
            key = evidence_key(item.source)
            at = next((
                j for j, it in enumerate(row) if evidence_key(it.source) == key
                or (it.discovery == "response" and norm(it.source.origin) == norm(reply.supplier))
            ), None)
            old = row[at] if at is not None else None
            decision: Change
            clean = item.source.model_copy(update={"included": False})
            if item.valid_until is not None and item.valid_until < today:
                decision = "Срок истёк"
            elif old is None:
                decision = "Новая цена"
            elif (old.source.model_copy(update={"included": False}) == clean
                  and item.valid_until == old.valid_until and item.request_id == old.request_id
                  and item.details == old.details and item.response_id == old.response_id):
                decision = "Без изменений"
            elif old.discovery != "response" or (
                old.source.on_date and clean.on_date and old.source.on_date > clean.on_date
            ):
                decision = "Пропустить"
            elif replace:
                decision = "Заменить"
            else:
                decision = "Уже есть цена"
            changes.append(PriceChange(i, item, old, decision))
            if decision in ("Новая цена", "Заменить"):
                ready = item.model_copy(update={"source": clean.model_copy(update={"included": approved})})
                if at is not None:
                    row[at] = ready
                elif len(row) < MAX_OFFERS:
                    row.append(ready)
                else:
                    raise ValueError(f"Позиция {i + 1}. Превышен лимит в {MAX_OFFERS} источников.")
                counts[i] += 1
    updated = tuple(
        line.model_copy(update={"evidence": tuple(row)})
        for line, row in zip(draft.lines, rows, strict=True)
    )
    return QuoteImport(draft.model_copy(update={"lines": updated}), tuple(changes), tuple(counts))


@dataclass(frozen=True)
class VendorPrices:
    supplier: str
    values: tuple[Decimal | None, ...]
    reference: str

    @property
    def label(self) -> str:
        return "\n".join(filter(None, (self.supplier, self.reference)))

    @property
    def count(self) -> int:
        return sum(v is not None for v in self.values)

    @property
    def total(self) -> Decimal | None:
        if self.count != len(self.values):
            return None
        return sum((v for v in self.values if v is not None), Decimal(0))


def compare_vendors(draft: ProcurementDraft) -> tuple[VendorPrices, ...]:
    offers: dict[tuple[str, str], list[Decimal | None]] = {}
    labels: dict[tuple[str, str], tuple[str, str]] = {}
    for i, line in enumerate(draft.lines):
        for item, status in zip(line.evidence, evidence_verdicts(line), strict=True):
            if item.discovery != "response" or status != "В расчёте":
                continue
            source = item.source
            stamp = source.on_date.strftime("%d.%m.%Y") if source.on_date else ""
            reference = " · ".join(filter(None, (stamp, item.details.rstrip("."))))
            key = norm(source.origin), item.response_id or reference
            labels.setdefault(key, (source.origin, reference))
            offered = offers.setdefault(key, [None] * len(draft.lines))
            offered[i] = source.amount
    vendors = (VendorPrices(labels[k][0], tuple(v), labels[k][1]) for k, v in offers.items())
    return tuple(sorted(vendors, key=lambda v: (
        v.total is None, v.total or Decimal(0), -v.count, norm(v.supplier),
    )))
