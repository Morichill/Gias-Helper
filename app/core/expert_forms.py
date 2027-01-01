"""Составные характеристики и многострочные ценовые таблицы документов участников."""

import re
from collections.abc import Iterator

from app.analyzer.models import Source
from app.core.expert import Criterion, decimal, key
from app.core.expert_import import Extract
from app.core.text import norm

# В ячейках Word абзацы склеиваются, в PDF слова могут разрываться на границе строк.
FIELD = re.compile(
    r"(?<!\w)(формат(?: бумаги| паперу)?|цвет|колір|толщина|товщина|плотность|щільність|"
    r"непрозрачность|непрозорість|(?:белизна|білизна)(?: [cс][iі][eе])?(?: %)?|"
    r"(?:количество листов|кількість аркушів)(?: (?:в|у) (?:пачке|пачці|упаковке))?|"
    r"длина|высота|ширина|материал|мощность|гарантия|напряжение|объем|масса|вес|"
    r"производительность|емкость|диаметр|срок службы|гарантийный срок)"
    r"(?:\s*[:–—-]\s*|\s+)",
    re.I,
)
STANDARD = re.compile(r"\s*\((?:ISO|ГОСТ|СТБ|ДСТУ)\s+[\w.-]+\)", re.I)
ROW_NUMBER = re.compile(r"(?m)^[ \t]*(\d{1,4})[.)]?[ \t]*\r?$")
MONEY = r"(?:\d{1,3}(?:[ \u00a0]\d{3})+|\d+)[,.]\d{2}"
PRICE_LINE = re.compile(
    rf"\b(пачка|упаковка|уп\.?|шт\.?|ед\.?|штук[аи]?|комплект|кг|литр|л|м|рулон|набор)\s+"
    rf"(\d+(?:[.,]\d+)?)\s+({MONEY})\s+(?:[xх×]\s+)?({MONEY})(?!\d)",
    re.I,
)


def compact(text: str) -> str:
    return " ".join(re.sub(r"(?<=[^\W\d_])-\s*\n\s*(?=[а-яіїєa-z])", "", text).split())


# В выгрузках аукционов номер лота и таблица параметров могут быть на разных
# страницах. Номер пункта сохраняется как ключ, когда PDF потерял границы ячеек.
LOT_HEADING = re.compile(r"^[ \t]*лот[ \t]*№?[ \t]*(\d+)\b", re.M | re.I)
SPEC_HEADING = re.compile(
    r"^[ \t]*(\d+)\.[ \t]*(?:п\s*оказатели\s*\(характеристики\)|"
    r"технические (?:характеристики|требования)|базовые параметры)",
    re.M | re.I,
)
POINT = re.compile(
    r"^[ \t]*(\d+)[ \t]*[.,][ \t]*(\d+(?:[ \t]+\d(?=[ \t]*[.,*]))?)[.,]?[ \t]*\*?(?=\s|$)", re.M
)
SECTION_END = re.compile(r"^[ \t]*\d+\.[ \t]*[А-ЯЁA-Z]", re.M)


def numbered_spec(src: Source) -> Iterator[tuple[str, Extract]]:
    """Извлекаем пункты раздела характеристик лота, включая продолжение на обороте."""
    lot = ""
    section = ""
    point = ""
    data = Extract()
    pieces: list[str] = []
    pages: list[str] = []
    scanned = False

    def finish() -> None:
        if point and pieces:
            data.facts.append(
                Criterion(
                    name=point,
                    value=compact("\n".join(pieces)),
                    source=f"{src.name} · {', '.join(pages)} · {point}",
                    ocr=scanned,
                )
            )

    for block in src.blocks:
        for line in block.text.splitlines():
            marker = LOT_HEADING.match(line)
            heading = SPEC_HEADING.match(line)
            row = POINT.match(line) if section else None
            boundary = marker or heading or row or SECTION_END.match(line)
            if boundary:
                finish()
                point, pieces, pages, scanned = "", [], [], False
                if marker:
                    if data.facts:
                        yield lot, data
                    lot, section, data = marker[1], "", Extract()
                    continue
                if heading:
                    section = heading[1]
                    continue
                if not row or row[1] != section:
                    section = ""
                    continue
                point = f"Пункт {row[1]}." + "".join(row[2].split())
                line = line[row.end() :]
            if point:
                scanned |= block.ocr
                if not pages or pages[-1] != block.location:
                    pages.append(block.location)
                if line.strip():
                    pieces.append(line)
    finish()
    if data.facts:
        yield lot, data


def characteristics(text: str, reference: str, ocr: bool, *, title: str = "") -> list[Criterion]:
    """Разделяем параметры, не интерпретируя обрывок текста как подтверждение."""
    facts = []
    for part in re.split(r";|\n(?=[^:\n]{1,60}:)", text):
        part = compact(part).strip(" ;,")
        if not part:
            continue
        matches = list(FIELD.finditer(part))
        if not matches and ":" in part:
            name, value = part.split(":", 1)
            if value.strip() and 0 < len(name.strip()) <= 80:
                facts.append(Criterion(name=name, value=value.strip(), source=reference, ocr=ocr))
            continue
        for index, match in enumerate(matches):
            name = re.sub(r"[cс][iі][eе]", "CIE", match[1], flags=re.I)
            end = matches[index + 1].start() if index + 1 < len(matches) else len(part)
            value = STANDARD.sub("", part[match.end() : end]).strip(" .,;")
            if not value:
                continue
            warning = ""
            if (
                key(name) == "плотность"
                and re.search(r"г/см[2²]", value, re.I)
                and re.search(r"г/м[2²]", title, re.I)
            ):
                warning = "В названии позиции указаны г/м², в характеристике — г/см². Уточните единицу по оригиналу."
            if re.search(r"[_]{1,}|\.{3}", value):
                warning = "В значении есть пропуски или посторонние знаки. Проверьте оригинал."
            facts.append(
                Criterion(name=name, value=value, source=reference, ocr=ocr, warning=warning)
            )
    return facts


def priced_rows(src: Source) -> Iterator[tuple[int, Extract]]:
    """PDF, где номер позиции стоит на отдельной строке, а сумма следует за ценой."""
    if not src.name.lower().endswith(".pdf"):
        return
    text = "\n".join(b.text for b in src.blocks)
    header = norm(text[:8000])
    if not (
        re.search(r"(?:цена|ціна) за", header) and re.search(r"сумма|[cс]ума|стоимость", header)
    ):
        return
    currency = re.search(r"\b(byn|rub|eur|usd|uah|грн|бел\. руб|руб)\b", header)
    unit = (
        {"грн": "UAH", "бел. руб": "BYN", "руб": "руб."}.get(currency[1], currency[1].upper())
        if currency
        else ""
    )
    tax = re.search(r"без (ндс|пдв)", header)
    basis = " без " + tax[1].upper() if tax else ""
    # Перенос в значении характеристики иногда оставляет число на отдельной
    # строке прямо перед единицей измерения и суммой этой же позиции.
    boundaries = [
        m
        for m in ROW_NUMBER.finditer(text)
        if not PRICE_LINE.match(compact(text[m.end() : m.end() + 140]))
    ]
    page_ends = []
    offset = 0
    for block in src.blocks:
        offset += len(block.text) + 1
        page_ends.append(offset)
    for i, marker in enumerate(boundaries):
        end = boundaries[i + 1].start() if i + 1 < len(boundaries) else len(text)
        raw = text[marker.end() : end]
        raw = re.split(
            r"(?i)\b(?:загалом|итого|всего к оплате|примітка|примечание)\b", raw, maxsplit=1
        )[0]
        row = compact(raw)
        price = PRICE_LINE.search(row)
        if not price:
            continue
        start = marker.end()
        last = start + len(raw.rstrip())
        pages = [
            block
            for j, block in enumerate(src.blocks)
            if page_ends[j] > start and (j == 0 or page_ends[j - 1] < last)
        ]
        ref = f"{src.name} · {', '.join(b.location for b in pages)}, поз. {marker[1]}"
        ocr = any(b.ocr for b in pages)
        body = row[: price.start()] + " " + row[price.end() :]
        first = FIELD.search(body)
        if not first or not body[: first.start()].strip():
            continue
        data = Extract(product=body[: first.start()].strip())
        data.facts = characteristics(body[first.start() :], ref, ocr, title=data.product)
        data.facts.append(
            Criterion(name="Количество", value=f"{price[2]} {price[1]}", source=ref, ocr=ocr)
        )
        if ocr or decimal(price[2]) * decimal(price[3]) != decimal(price[4]):
            data.issues.append(f"Позиция {marker[1]} · проверьте цену и сумму по оригиналу.")
        else:
            data.prices[f"{price[4]} {unit}{basis}".strip()] = ref
        yield int(marker[1]), data
