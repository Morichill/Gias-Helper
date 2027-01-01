"""Предварительная сверка предложений по отдельным позициям одной редакции закупки."""

import re
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from pydantic import Field

from app.core.text import norm
from app.database.models import Tender
from app.database.schemas import Input, Text


class Criterion(Input):
    name: Text
    value: str = ""
    source: str = "Ручной ввод"
    ocr: bool = False
    warning: str = ""
    indirect: bool = False


class Offer(Input):
    supplier: Text
    product: str = ""
    price: str = ""
    price_source: str = ""
    facts: tuple[Criterion, ...] = ()


class ItemReview(Input):
    lot: str
    position: int
    title: str
    requirements: tuple[Criterion, ...] = ()
    offers: tuple[Offer, ...] = ()
    edited_requirements: bool = False
    edited_offers: bool = False

    @property
    def label(self) -> str:
        prefix = (
            f"Лот {self.lot} · поз. {self.position} · " if self.lot else f"Поз. {self.position} · "
        )
        return prefix + self.title


class Review(Input):
    number: str
    revision: int
    buyer: str
    title: str
    portal: str
    items: tuple[ItemReview, ...] = Field(min_length=1)
    scan_signature: str = ""
    scan_log: tuple[str, ...] = ()


def new_review(row: Tender) -> Review:
    items = []
    for lot in row.lots:
        criteria = []
        source = f"Карточка закупки · лот {lot.lot_number}, поз. {lot.position}"
        if lot.quantity is not None:
            value = f"{number(lot.quantity)} {lot.unit or ''}".strip()
            criteria.append(Criterion(name="Количество", value=value, source=source))
        if lot.description:
            criteria.append(Criterion(name="Описание", value=lot.description, source=source))
        items.append(
            ItemReview(
                lot=lot.lot_number,
                position=lot.position,
                title=lot.name,
                requirements=tuple(criteria),
            )
        )
    return Review(
        number=row.external_id,
        revision=row.revision,
        title=row.title,
        buyer=row.buyer_name,
        portal=row.portal.value,
        items=tuple(items) or (ItemReview(lot="", position=1, title=row.title),),
    )


class Result(StrEnum):
    MATCH = "Соответствует"
    MISMATCH = "Не соответствует"
    CHECK = "Уточнить"


@dataclass(frozen=True)
class Finding:
    requirement: Criterion
    offered: str
    source: str
    result: Result
    reason: str
    preliminary: Result | None = None


ALIASES = {
    "кол-во": "количество",
    "кол во": "количество",
    "количество товара": "количество",
    "гарантийный срок": "гарантия",
    "срок гарантии": "гарантия",
    "формат бумаги": "формат",
    "плотность бумаги": "плотность",
    "число листов": "количество листов",
    "цвет изделия": "цвет",
    "кількість": "количество",
    "формат паперу": "формат",
    "колір": "цвет",
    "щільність": "плотность",
    "товщина": "толщина",
    "непрозорість": "непрозрачность",
    "кількість аркушів в пачці": "количество листов в пачке",
}


def key(name: str) -> str:
    if point := re.fullmatch(r"(?:(?:пункт|п\.)\s*)?(\d+\.\d+)\.?", norm(name)):
        return f"пункт {point[1]}"
    label = re.sub(r"^(?:п\.\s*)?\d+(?:\.\d+)*[.)]?\s+", "", norm(name)).rstrip(".: ")
    return ALIASES.get(label, label)


def number(value: Decimal) -> str:
    return format(value.normalize(), "f").replace(".", ",")


# Различаем несовместимые размерности и не приписываем числу отсутствующую единицу.
UNITS: dict[str, tuple[str, int]] = {}
for group, factors in {
    "мм": {1: "мм mm", 10: "см cm", 1000: "м m"},
    "мг": {1: "мг mg", 1000: "г g гр", 1000000: "кг kg"},
    "мл": {1: "мл ml", 1000: "л l"},
    "Вт": {1: "вт w", 1000: "квт kw"},
    "г/м²": {1: "г/м2 г/м² g/m2 g/m²"},
    "мес.": {1: "мес месяц месяца месяцев", 12: "год года лет"},
    "шт.": {1: "шт штука штуки штук"},
    "компл.": {1: "компл комплект комплекта комплектов"},
    "уп.": {1: "уп упаковка упаковки упаковок упак пачка пачки пачек"},
    "мкм": {1: "мкм мікр микрон мк"},
    "дн.": {1: "день дня дней дн"},
    "листы": {1: "лист листа листов лис"},
}.items():
    for factor, names in factors.items():
        for alias in names.split():
            UNITS[alias] = (group, factor)

NUM = r"[+-]?(?:\d{1,3}(?: \d{3})+|\d+)(?:[.,]\d+)?"
UNIT = r"[а-яіїєa-z°%µμ²³/]+[23]?\.?"
LIMIT = re.compile(
    rf"(не менее|не менее чем|не ниже|не меньше|от|>=|≥|не более|не более чем|не выше|не больше|до|<=|≤|>|<|более|менее|=)?\s*({NUM})\s*({UNIT})?"
)
RANGE = re.compile(rf"(?:от\s*)?({NUM})\s*({UNIT})?\s*(?:до|[-–—…])\s*({NUM})\s*({UNIT})?")


def measurement(value: str) -> tuple[Decimal, str]:
    unit = norm(value).rstrip(".")
    group, factor = UNITS.get(unit, (unit, 1))
    return Decimal(factor), group


def decimal(raw: str) -> Decimal:
    return Decimal(raw.replace(",", ".").replace(" ", ""))


def numeric(expected: str, actual: str) -> tuple[Result, str] | None:
    offer = LIMIT.fullmatch(actual)
    if not offer or offer[1] not in (None, "="):
        return None
    offer_scale, dimension = measurement(offer[3] or "")
    offered = decimal(offer[2]) * offer_scale
    if interval := RANGE.fullmatch(expected):
        start, first_unit, end, last_unit = interval.groups()
        suffix = first_unit or last_unit or ""
        scale, unit = measurement(suffix)
        other, last = measurement(last_unit or suffix)
        if unit != last:
            return None
        lower, upper = decimal(start) * scale, decimal(end) * other
        if lower > upper:
            return None
        inside = lower <= offered <= upper
        boundary = lower if offered < lower else upper
        rule = "нижней границы" if offered < lower else "верхней границы"
    elif limit := LIMIT.fullmatch(expected):
        op, value, suffix = limit.groups()
        scale, unit = measurement(suffix or "")
        boundary = decimal(value) * scale
        if op in ("не менее", "не менее чем", "не ниже", "не меньше", "от", ">=", "≥"):
            inside, rule = offered >= boundary, "минимума"
        elif op in ("не более", "не более чем", "не выше", "не больше", "до", "<=", "≤"):
            inside, rule = offered <= boundary, "максимума"
        elif op in (">", "более", "<", "менее"):
            inside = offered > boundary if op in (">", "более") else offered < boundary
            rule = "строгой границы"
            if offered == boundary and dimension == unit:
                return (
                    Result.MISMATCH,
                    f"Требование «{expected}», предложено «{actual}». Равенство границе не допускается.",
                )
        else:
            inside, rule = offered == boundary, "заданного значения"
    else:
        return None
    if dimension != unit:
        return Result.CHECK, "Проверьте единицы измерения. Прямое сравнение невозможно."
    if inside:
        return Result.MATCH, "Значение удовлетворяет числовому условию."
    if offer_scale < scale:
        scale, suffix = offer_scale, offer[3]
    diff = number(abs(offered - boundary) / scale)
    direction = "ниже" if offered < boundary else "выше"
    delta = f"{diff} {suffix or ''}".strip().rstrip(".")
    return (
        Result.MISMATCH,
        f"Предложено {actual} при условии «{expected}». Значение {direction} {rule} на {delta}.",
    )


def assess(requirement: Criterion, facts: list[Criterion]) -> Finding:
    expected = norm(requirement.value)
    values = {norm(f.value) for f in facts if f.value}
    actual = next(iter(values), "") if len(values) == 1 else ""
    offered = " / ".join(dict.fromkeys(f.value for f in facts if f.value))
    source = "\n".join(dict.fromkeys(f.source for f in facts))
    result = Result.CHECK
    indirect = any(f.indirect for f in (requirement, *facts))
    ocr = any(f.ocr for f in (requirement, *facts))
    preliminary = None
    if requirement.warning or any(f.warning for f in facts):
        reason = " ".join(dict.fromkeys(f.warning for f in (requirement, *facts) if f.warning))
    elif not expected or expected in {"—", "-", "нет данных"}:
        reason = "В задании нет значения. Уточните требование."
    elif not values or actual in {"—", "-", "нет данных", "не указано", "н/д", "уточнить"}:
        reason = (
            f"Не указано значение параметра «{requirement.name}». Требуется «{requirement.value}»."
        )
    elif len(values) > 1:
        reason = "В предложении несколько разных значений. Уточните, какое относится к товару."
    elif ocr or indirect:
        reason = ""
        if calculation := numeric(expected, actual):
            preliminary, detail = calculation
            reason = "По числам — " + preliminary.value.lower() + ". " + detail + " "
        if indirect:
            reason += "Сведения из косвенного источника. "
        if ocr:
            reason += "Текст распознан со скана. "
        reason += "Сверьте значение с оригиналом."
    elif (condition := LIMIT.fullmatch(actual)) and condition[1] not in (None, "="):
        reason = "В предложении указана граница. Проверьте фактическое значение товара."
    elif actual == expected or (
        re.fullmatch(r"[аa][0-9]", expected)
        and actual.replace("а", "a") == expected.replace("а", "a")
    ):
        result, reason = Result.MATCH, "Значение совпадает с заданием."
    elif comparison := numeric(expected, actual):
        result, reason = comparison
    elif (
        {expected, actual} <= {"да", "нет"}
        or all(re.fullmatch(r"[a-zа-я]{1,3}\d{1,5}", s) for s in (expected, actual))
        or (
            key(requirement.name) in ("материал", "цвет", "формат", "класс", "марка", "модель")
            and all(
                len(s.split()) <= 3
                and not re.search(r"\b(?:или|и|не|аналог|эквивалент)\b|[/,;()]", s)
                for s in (expected, actual)
            )
        )
    ):
        result = Result.MISMATCH
        reason = (
            f"Для «{requirement.name}» требуется «{requirement.value}», предложено «{offered}»."
        )
    else:
        reason = f"Формулировки различаются. Проверьте, выполняет ли «{offered}» условие «{requirement.value}»."
    return Finding(requirement, offered, source, result, reason, preliminary)


def compare(item: ItemReview, offer: Offer) -> list[Finding]:
    indexed: dict[str, list[Criterion]] = {}
    for fact in offer.facts:
        indexed.setdefault(key(fact.name), []).append(fact)
    return [assess(req, indexed.get(key(req.name), [])) for req in item.requirements]


def verdict(findings: list[Finding]) -> Result:
    results = {f.result for f in findings}
    if Result.MISMATCH in results:
        return Result.MISMATCH
    return Result.MATCH if results == {Result.MATCH} else Result.CHECK
