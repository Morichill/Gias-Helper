"""Предварительная сверка при переносе документов и цен из исследования рынка."""

from dataclasses import dataclass

from app.core.market import MarketSource
from app.core.procurement import (
    MAX_OFFERS,
    PriceEvidence,
    ProcurementLine,
    comparable_unit,
    evidence_key,
    evidence_status,
)
from app.core.purchase_spec import PurchaseSpec


def initial_spec(
    sources: tuple[MarketSource, ...], subject: str = "", quantity: str = "", unit: str = "",
) -> PurchaseSpec:
    """Объём продавца относится к источнику и не задаёт требуемый объём."""
    prices = [s for s in sources if s.kind != "document"]
    units = {comparable_unit(s.unit) for s in prices}
    names = {s.title for s in prices}
    codes = {s.okrb for s in prices if s.okrb}
    if not unit and len(units) == 1 and prices:
        unit = prices[0].unit
    if not subject and len(names) == 1:
        subject = prices[0].title
    return PurchaseSpec(
        subject=subject[:240], quantity=quantity[:32], unit=unit[:32],
        okrb=next(iter(codes))[:32] if len(codes) == 1 else "",
    )


@dataclass(frozen=True)
class TransferPreview:
    original: ProcurementLine
    additions: tuple[PriceEvidence, ...]
    verdicts: tuple[str, ...]

    @property
    def remaining(self) -> int:
        return MAX_OFFERS - len(self.original.evidence)

    @property
    def error(self) -> str:
        if not self.additions:
            return "Все выбранные источники уже есть в позиции."
        if len(self.additions) > self.remaining:
            return (
                f"Свободных мест — {self.remaining}, новых источников — {len(self.additions)}. "
                "Выберите меньше строк или другую позицию."
            )
        return ""

    def apply(self) -> ProcurementLine:
        if self.error:
            raise ValueError(self.error)
        return self.original.model_copy(update={"evidence": self.original.evidence + self.additions})


def preview_transfer(
    line: ProcurementLine, sources: tuple[MarketSource, ...], *, confirm: bool = False,
) -> TransferPreview:
    known = {evidence_key(item.source) for item in line.evidence}
    additions = []
    statuses = []
    for source in sources:
        key = evidence_key(source)
        if key in known:
            statuses.append("Повтор, пропустим")
            continue
        known.add(key)
        status = evidence_status(source, line.spec.unit)
        included = confirm and status == "В расчёте"
        if status == "В расчёте" and not included:
            status = "Ждёт подтверждения"
        elif status == "Не выбран":
            status = "Исключён в подборке"
        statuses.append(status)
        additions.append(PriceEvidence(
            source=source.model_copy(update={"included": included}),
            details="Перенесено из исследования рынка.", discovery="study",
        ))
    return TransferPreview(line, tuple(additions), tuple(statuses))
