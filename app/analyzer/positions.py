"""Позиции из таблиц, спецификаций и карточек вида «поле — значение»."""

import re
from collections.abc import Iterator
from decimal import Decimal

from .models import Position, Source
from .readers import clean

CODE = re.compile(r"(?<![\d.])\d{2}\.\d{2}\.\d{2}(?:\.\d{1,3})?(?![\d.])")
QTY = r"\d{1,3}(?:[ ]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?"
UNIT = r"(?:шт(?:ук[аи]?)?|ед(?:иниц[аы]?)?|кг|тонн[аы]?|т|г|л|м[²³23]?|компл(?:ект\w*)?|уп(?:ак\w*)?|пар[аы]?|наб[оo]р\w*|рулон\w*|флак\w*|короб\w*|пач\w*)\.?"
LOT = re.compile(
    r"\bлот(?:ы|а|у|е|ов|ам)?\s*(?:№|N)?\s*(\d{1,6}(?:\s*(?:[-–—,]|и)\s*\d{1,6})*)", re.I
)


def lots_in(value: str) -> tuple[str, ...]:
    found = []
    for group in LOT.findall(value):
        for part in re.split(r"\s*(?:,|и)\s*", group):
            numbers = re.split("[-—–]", part)
            if len(numbers) == 1:
                found.append(part.strip())
            elif 0 <= int(numbers[1]) - int(numbers[0]) <= 300:
                found.extend(str(i) for i in range(int(numbers[0]), int(numbers[1]) + 1))
    return tuple(dict.fromkeys(found))


def amount(value: str) -> Decimal | None:
    match = re.match(QTY, value.strip())
    return Decimal(match[0].replace(" ", "").replace(",", ".")) if match else None


def code(value: str) -> str:
    return ", ".join(CODE.findall(value))


def table_columns(cells: list[str]) -> dict[str, int]:
    patterns = {
        "lot": r"лот|^№$",
        "name": "наименован|предмет|^товар|позиция",
        "unit": "единиц|ед\\.?\\s*изм",
        "quantity": "колич|кол-?во|объ[её]м",
        "okrb": "окрб|окпд",
    }
    return {
        k: i
        for i, cell in enumerate(cells)
        for k, rx in patterns.items()
        if re.search(rx, cell, re.I)
    }


def extract_positions(source: Source) -> Iterator[Position]:
    if re.search("пример|primer|образец", source.name, re.I):
        return
    current = ""
    fields: dict[str, str] = {}
    columns: dict[str, int] = {}
    header = ""
    example = ""

    def entry() -> Position:
        raw = fields.get("quantity", "")
        unit = fields.get("unit") or re.sub("^(" + QTY + ")", "", raw).strip()
        return Position(
            lot=current,
            name=fields["name"],
            quantity=amount(raw),
            unit=unit,
            okrb=fields.get("okrb", ""),
            source=source.name,
            location=fields["location"],
        )

    for block in source.blocks:
        for raw in block.text.splitlines():
            line = clean(raw)
            cells = [s.strip() for s in line.split("|")]
            key = cells[0].lower()
            table = block.location.rsplit(",", 1)[0]
            if re.search(r"пример.*заполнения", line, re.I) and table.startswith("табл."):
                example = table
            if table == example or block.ocr:
                continue
            if table != header:
                columns = {}
            if len(cells) >= 3:
                detected = table_columns(cells)
                if "name" in detected and "quantity" in detected:
                    columns = detected
                    header = table
                    continue
                if columns:
                    row = {k: cells[i] for k, i in columns.items() if i < len(cells)}
                    if (
                        re.search("[а-яa-z]", row.get("name", ""), re.I)
                        and amount(row.get("quantity", "")) is not None
                    ):
                        raw_lot = row.get("lot", "")
                        lot = re.search(r"\d+", raw_lot)
                        yield Position(
                            lot=lot[0] if lot else current,
                            name=row["name"],
                            quantity=amount(row["quantity"]),
                            unit=row.get("unit", ""),
                            okrb=code(row.get("okrb", "")),
                            source=source.name,
                            location=block.location,
                        )
                    continue
            if re.match(r"^лот\s*(?:№|N)?\s*\d", key):
                if "name" in fields:
                    yield entry()
                fields = {}
                current = next(iter(lots_in(key)), "")
            if len(cells) == 2:
                if re.match(
                    r"(?:краткое )?наименование (?:предмета|товара|позиции|лота)|^предмет закупки",
                    key,
                ):
                    fields.update(name=cells[1], location=block.location)
                elif "окрб" in key:
                    fields["okrb"] = code(cells[1])
                elif key.startswith(("колич", "объём", "объем")):
                    fields["quantity"] = cells[1]
                elif key.startswith(("единиц", "ед.")):
                    fields["unit"] = cells[1]
                continue
            cleaned = CODE.sub("", line)
            match = re.match(
                rf"^(?:(\d+(?:\.\d+)*)[.)]?\s+)?(.{{3,150}}?)\s+({UNIT})\s+({QTY})\s*$",
                cleaned,
                re.I,
            )
            if match:
                idx, name, unit, qty = match.groups()
            else:
                match = re.match(
                    rf"^(?:(\d+(?:\.\d+)*)[.)]?\s+)?(.{{3,150}}?)\s*[-–—: ]+\s*({QTY})\s*({UNIT})\s*$",
                    cleaned,
                    re.I,
                )
                if not match:
                    continue
                idx, name, qty, unit = match.groups()
            if re.search(
                r"срок|позднее|в течение|не более|не менее|гаранти|±|приложение|^(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)$",
                name,
                re.I,
            ):
                continue
            yield Position(
                lot=current or idx or "",
                name=name.strip(" :–—-"),
                quantity=amount(qty),
                unit=unit,
                okrb=code(line),
                source=source.name,
                location=block.location,
                component=bool(idx and "." in idx),
            )
    if "name" in fields:
        yield entry()
