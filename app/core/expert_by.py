"""Белорусские предложения, протоколы и сканы сводных таблиц."""

import re
from collections.abc import Iterator

from app.analyzer.models import Source
from app.core.expert import Criterion
from app.core.expert_forms import compact
from app.core.expert_import import Extract, add_pair, cells_in, columns, quoted_requirement, role
from app.core.text import norm

COMPLAINT = re.compile(
    r"\b(?:жалоб[аыуе]|обжаловани[ея]|возражени[ея])\b|"
    r"просим (?:обязать|отменить)|по мнению заявителя|неправильно выбран победитель"
)
PROTOCOL = re.compile(
    r"\b(?:протокол\w*|сводн\w+ (?:ведомость|таблиц\w+)|сравнительн\w+ таблиц\w+|"
    r"таблиц\w+ предложени\w*|сведения об изучении конъюнктуры рынка|реестр предложений)\b"
)
ROW = re.compile(r"(?im)^[ \t]*(?:\d+[.)]?[ \t|]+)?(?:ценовое\s+)?предложение[ \t]*[№#][ \t]*")
AMOUNT_QTY = re.compile(
    r"(?<!\d)(\d{1,3}(?:[ \xa0]\d{3})+|\d+)[,.](\d{2})(?:\s*(BYN|руб\.?|бел\. руб\.?))?"
    r"(?:[ \t]*\|[ \t]*|[ \t]+)(\d+(?:[,.]\d+)?)(?:[ \t]*\|?[ \t]*)"
    r"(?:кг|шт\.?|т|л|м|уп\.?|компл\.?)?[ \t|]*$",
    re.I | re.M,
)
UNIT = re.compile(r"(?<!\w)(кг|шт|тонн[аы]?|т|л|м|уп|компл|kg)(?!\w)", re.I)
QUOTED = re.compile(r'[«“"]([^»”"\n]{2,130})[»”"]')
FORMS = {
    "дополнительной": "ОДО",
    "ограниченной": "ООО",
    "закрытое": "ЗАО",
    "открытое": "ОАО",
    "частное": "ЧУП",
    "республиканское": "РУП",
}
BUYER_AMOUNT = re.compile(
    r"\bзаказчик(?:ом)?\b[^.!?]{0,135}?\b(?:указ\w*|треб\w*|запрош\w*|установ\w*|предусмотр\w*)"
    r"(?:\s+(?:количество|объем|в|размере|товара|потребность|поставку)){0,6}\s*[:—-]?\s*"
    r"(\d{1,3}(?: \d{3})+|\d+)([,.]\d+)?\s*(кг|шт|тонн[аы]?|т|л|м|уп|компл)\b"
)


def complaint_facts(src: Source) -> list[Criterion]:
    """Цитата требования допускается лишь как ориентир. Доводы заявителя не являются заявкой."""
    found = []
    for b in src.blocks:
        for m in BUYER_AMOUNT.finditer(norm(b.text)):
            found.append(
                Criterion(
                    name="Количество",
                    value=f"{m[1]}{m[2] or ''} {m[3]}",
                    source=f"{src.name} · {b.location} · по тексту жалобы",
                    ocr=b.ocr,
                    indirect=True,
                )
            )
    return found


def _supplier(body: str) -> str:
    name = QUOTED.search(body)
    if not name:
        return ""
    before = norm(body[: name.start()])
    form = next((v for k, v in FORMS.items() if k in before), "")
    if not form:
        short = re.search(r"\b(ооо|оао|зао|одо|руп|чуп|уп|ип|оао)\b", before)
        if not short:
            return ""
        form = short[1].upper()
    return f"{form} «{compact(name[1])}»"


def is_scanned_table(src: Source) -> bool:
    if not src.name.lower().endswith((".pdf", ".png", ".jpg", ".jpeg")):
        return False
    for b in src.blocks:
        if ROW.search(b.text) and AMOUNT_QTY.search(b.text.replace("\r", "")):
            return True
    return False


def scan_rows(src: Source, issues: list[str]) -> Iterator[tuple[str, Extract]]:
    """Разделяем строки по номерам предложений, а не по произвольным числам или УНП."""
    context = ""
    for block in src.blocks:
        text = block.text.replace("\r", "")
        markers = list(ROW.finditer(text))
        if not markers:
            continue
        lead = text[: markers[0].start()]
        # В некоторых формах повторяется заголовок лота перед каждой группой.
        lots = re.findall(r"(?im)^\s*лот\s*№?\s*(\d+)\b", lead)
        if lots:
            context = lots[-1]
        units = {norm(u) for u in UNIT.findall(text)}
        for i, marker in enumerate(markers):
            end = markers[i + 1].start() if i + 1 < len(markers) else len(text)
            raw = text[marker.end() : end]
            after = re.search(r"(?im)^\s*лот\s*№?\s*(\d+)\b", raw)
            lot = context
            if after:
                context = after[1]
                raw = raw[: after.start()]
            company = _supplier(raw)
            money = list(AMOUNT_QTY.finditer(raw))
            if not company or len(money) != 1:
                issues.append(f"{block.location} · строка {i + 1} не распознана однозначно.")
                continue
            match = money[0]
            # В сканах нередко встречается «Kr» вместо «кг». Сверяем с другими строками.
            tail = [line for line in raw[match.start() :].splitlines() if line.strip()][:2]
            unit = UNIT.search(" ".join(tail))
            if unit:
                symbol = unit[1].lower()
            elif block.ocr and units == {"кг"} and re.search(r"\b[kк][rг]\b", " ".join(tail), re.I):
                symbol = "кг"
                issues.append(
                    f"{block.location} · строка {i + 1} · проверьте распознанное обозначение кг."
                )
            else:
                issues.append(
                    f"{block.location} · строка {i + 1} без однозначной единицы измерения."
                )
                continue
            ref = f"{src.name} · {block.location}, строка {i + 1}" + (" · OCR" if block.ocr else "")
            amount = f"{match[1]},{match[2]}"
            currency = match[3] or ""
            if not currency:
                header_currency = re.search(r"\b(?:byn|руб)\b", lead, re.I)
                currency = header_currency[0] if header_currency else ""
            price = f"{amount} {currency}".strip()
            if not currency:
                issues.append("Валюта суммы не указана в видимой части таблицы.")
                ref += " · валюта не указана"
            qty = Criterion(
                name="Количество", value=f"{match[4]} {symbol}", source=ref, ocr=block.ocr
            )
            yield lot, Extract(supplier=company, prices={price: ref}, facts=[qty])


def matrix(src: Source) -> Iterator[tuple[str, Extract]]:
    """Сводная таблица с параметрами по строкам и участниками по столбцам."""
    labels: dict[int, Extract] = {}
    table = ""
    lot = ""
    unit_col = req_col = -1
    name_col = 0
    for b in src.blocks:
        section = b.location.rpartition(", строка ")[0]
        if table != section:
            for offer in labels.values():
                yield lot, offer
            table, labels = section, {}
        for line in b.text.splitlines():
            if marker := re.fullmatch(r"лот\s*№?\s*(\d+)", norm(line)):
                for offer in labels.values():
                    yield lot, offer
                lot, labels = marker[1], {}
                continue
            cells = cells_in(line)
            if len(cells) < 2:
                continue
            first = 1 if norm(cells[0]) in {"", "№", "№ п/п", "п/п"} else 0
            if role(cells[first]) == "name":
                for offer in labels.values():
                    yield lot, offer
                labels = {}
                name_col = first
                unit_col = req_col = -1
                for idx, cell in enumerate(cells[name_col + 1 :], name_col + 1):
                    if role(cell) == "unit":
                        unit_col = idx
                    elif role(cell) == "req":
                        req_col = idx
                    elif _supplier(cell) or re.match(r"участник\s*(?:№|\d)", norm(cell)):
                        labels[idx] = Extract(supplier=_supplier(cell) or cell)
                continue
            if not labels or name_col >= len(cells) or columns(cells):
                continue
            unit = cells[unit_col] if 0 <= unit_col < len(cells) else ""
            for col, data in labels.items():
                if col >= len(cells) or not cells[col]:
                    continue
                value = cells[col]
                if 0 <= req_col < len(cells):
                    quoted_requirement(
                        data,
                        cells[name_col],
                        cells[req_col],
                        unit,
                        f"{src.name} · {b.location}, столбец {req_col + 1}",
                        b.ocr,
                    )
                if unit and re.search(r"\d$", value):
                    value += " " + unit
                add_pair(
                    data,
                    cells[name_col],
                    value,
                    f"{src.name} · {b.location}, столбец {col + 1}",
                    b.ocr,
                    True,
                )
    for offer in labels.values():
        yield lot, offer
