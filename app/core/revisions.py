"""Сравнение двух сохранённых карточек закупки."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from app.core.config import MINSK
from app.database.schemas import DocumentData, LotData, TenderData

TENDER_FIELDS = {
    "title": "Предмет закупки",
    "description": "Описание",
    "buyer_name": "Заказчик",
    "buyer_unp": "УНП",
    "contacts": "Контакты",
    "region": "Регион",
    "procedure": "Вид процедуры",
    "portal_status": "Статус на портале",
    "published_at": "Дата публикации",
    "submission_deadline": "Срок подачи предложений",
    "clarification_deadline": "Срок запроса разъяснений",
    "auction_at": "Дата торгов",
    "bidder_count": "Количество участников",
}
LOT_FIELDS = {
    "name": "Позиция",
    "description": "Описание",
    "quantity": "Количество",
    "unit": "Единица измерения",
    "okrb_code": "Код ОКРБ",
    "delivery_place": "Место поставки",
    "delivery_terms": "Условия поставки",
}


@dataclass(frozen=True)
class RevisionChange:
    section: str
    attribute: str
    before: str
    after: str


def display(value: object) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    if isinstance(value, datetime):
        return value.astimezone(MINSK).strftime("%d.%m.%Y %H:%M:%S")
    return str(value)


def display_price(value: TenderData | LotData) -> str:
    return "—" if value.amount is None else f"{value.amount:.2f} {value.currency}"


def compare_fields(
    before: TenderData | LotData, after: TenderData | LotData, section: str, fields: dict[str, str],
) -> list[RevisionChange]:
    changes = []
    for key, label in fields.items():
        old, new = getattr(before, key), getattr(after, key)
        if old != new:
            changes.append(RevisionChange(section, label, display(old), display(new)))
    if (before.amount, before.currency) != (after.amount, after.currency):
        changes.append(RevisionChange(section, "Стоимость", display_price(before), display_price(after)))
    return changes


def document_state(value: DocumentData) -> str:
    suffix = f" · версия {value.source_version}" if value.source_version else ""
    return value.filename + suffix


def compare_revisions(before: TenderData, after: TenderData) -> list[RevisionChange]:
    if (before.portal, before.external_id) != (after.portal, after.external_id):
        raise ValueError("Можно сравнивать только редакции одной закупки.")
    changes = compare_fields(before, after, "Карточка", TENDER_FIELDS)
    old_lots = {(lot.lot_number, lot.position): lot for lot in before.lots}
    new_lots = {(lot.lot_number, lot.position): lot for lot in after.lots}
    for number, position in sorted(old_lots.keys() | new_lots.keys()):
        key = (number, position)
        section = f"Лот {number} · позиция {position}"
        if key not in old_lots:
            changes.append(RevisionChange(section, "Добавлена", "—", new_lots[key].name))
        elif key not in new_lots:
            changes.append(RevisionChange(section, "Удалена", old_lots[key].name, "—"))
        else:
            changes.extend(compare_fields(old_lots[key], new_lots[key], section, LOT_FIELDS))

    old_docs = {doc.source_id: doc for doc in before.documents}
    new_docs = {doc.source_id: doc for doc in after.documents}
    for source_id in sorted(old_docs.keys() | new_docs.keys()):
        if source_id not in old_docs:
            changes.append(RevisionChange("Документы", "Добавлен", "—", document_state(new_docs[source_id])))
        elif source_id not in new_docs:
            changes.append(RevisionChange("Документы", "Удалён", document_state(old_docs[source_id]), "—"))
        elif old_docs[source_id] != new_docs[source_id]:
            old_state, new_state = document_state(old_docs[source_id]), document_state(new_docs[source_id])
            if old_state == new_state:
                new_state += " · адрес файла изменён"
            changes.append(RevisionChange("Документы", "Обновлён", old_state, new_state))
    return changes
