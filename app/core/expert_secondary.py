"""Предварительные числовые ориентиры из опубликованных сведений о рассмотрении заявок."""

import re
from collections.abc import Iterator

from app.analyzer.models import Block, Source
from app.core.expert import Criterion
from app.core.expert_import import Extract
from app.core.text import norm

LINK = re.compile(r"https?://(?:www\.)?goszakupki\.by/[\w-]+/view/(?:auc)?0*(\d+)\b", re.I)
NUMBER = r"\d+(?:[,.]\d+)?"
UNIT = r"(?:кг|г|мл|л|м|шт|т)"
VALUE = rf"({NUMBER})\s*({UNIT})\b"
LIMIT = re.compile(rf"(не более|не менее|не выше|не ниже|до|от)\s+{VALUE}", re.I)
MASS = re.compile(
    rf"(?:объемом|объёмом|количеством|массой|весом)\s+(?:по\s+)?{VALUE}.{{0,45}}?\bвместо\s+{VALUE}",
    re.I,
)
RATE = re.compile(rf"{VALUE}\.?\s*(?:на\s+|/)\s*(?:1\s*)?(тонн\w*|т\b|м²|кг\b|литр\w*|л\b)", re.I)
NAME = re.compile(r'[«“"]([^»”"\n]{1,140})[»”"]')
OFFER = re.compile(
    r"\bпредложени[ея]\s+(?:поставщика\s+)?(?:(?:ооо|зао|оао|одо|ип|чуп|руп)\s*)?[«“\"]", re.I
)
ABSENT = re.compile(r"\bне (?:указа|подтверди|представи|предостави)\w*", re.I)


def related_blocks(src: Source, number: str) -> Iterator[Block]:
    """В одном обзоре могут быть разные процедуры. Участки разделяются по ссылкам."""
    key = re.sub(r"^auc0*", "", number, flags=re.I)
    active = False
    for b in src.blocks:
        links = LINK.findall(b.text)
        if links:
            active = set(links) == {key}
        if active:
            yield b


def rate_name(text: str) -> str:
    if re.search(r"(?:на\s+|/)\s*(?:1\s*)?(?:тонн\w*|т\b)", text, re.I):
        return "Расход на 1 т"
    if re.search(r"(?:на\s+|/)\s*(?:1\s*)?м²", text, re.I):
        return "Расход на 1 м²"
    return "Расход"


def _entries(text: str) -> Iterator[tuple[str, str, str]]:
    """Подписанные варианты в перечне либо отдельные значения без указания марки."""
    quoted = NAME.findall(text)
    if not quoted:
        return
    vendor = quoted[0]
    if ABSENT.search(text) and "расход" in norm(text):
        yield vendor, quoted[1] if len(quoted) > 1 else "", "не указано"
        return
    if "расход" not in norm(text):
        return
    if ":" in text and ";" in text:
        for part in text.rsplit(":", 1)[1].split(";"):
            if row := re.fullmatch(
                rf"\s*(.{{1,120}})\s+[–—-]\s+{VALUE}\.?(?:\s+на\s+\w+)?\.?\s*", part
            ):
                yield vendor, row[1].strip(), f"{row[2]} {row[3]}"
        return
    # Границы требования и числа в примечаниях не являются данными поставщика.
    body = re.split(r"\(\s*(?:заявленн|требован|согласн)", text, maxsplit=1, flags=re.I)[0]
    rates = list(RATE.finditer(body))
    if not rates and len(quoted) >= 2:
        if one := re.search(rf"расход[^.:\d]{{0,50}}?(?:составляет|—|:)\s*{VALUE}", body, re.I):
            yield vendor, quoted[1], f"{one[1]} {one[2]}"
    for i, rate in enumerate(rates, 1):
        product = (
            quoted[1] if len(quoted) > 1 and len(rates) == 1 else f"Вариант {i} · марка не указана"
        )
        yield vendor, product, f"{rate[1]} {rate[2]}"


def published_review(src: Source, number: str) -> tuple[list[Criterion], list[Extract]]:
    """Не используем цены договора, диапазон цен и данные соседних закупок."""
    criteria: list[Criterion] = []
    entries: list[Extract] = []
    batches: dict[str, tuple[str, Criterion]] = {}
    blocks = list(related_blocks(src, number))
    for block in blocks:
        line = block.text
        ref = f"{src.name} · {block.location} · публикация"
        if "расход" in norm(line):
            for bound in LIMIT.finditer(line):
                nearby = line[max(0, bound.start() - 90) : bound.end() + 30]
                if "расход" not in norm(nearby):
                    continue
                criteria.append(
                    Criterion(
                        name=rate_name(nearby),
                        value=f"{bound[1]} {bound[2]} {bound[3]}",
                        source=ref,
                        indirect=True,
                    )
                )
        if (
            (batch := MASS.search(line))
            and (vendor := NAME.search(line))
            and "договор" in norm(line)
        ):
            title = "Партия по договору (справочно)"
            criteria.append(
                Criterion(name=title, value=f"{batch[3]} {batch[4]}", source=ref, indirect=True)
            )
            batches[norm(vendor[1])] = (
                vendor[1],
                Criterion(name=title, value=f"{batch[1]} {batch[2]}", source=ref, indirect=True),
            )
    names = {f.name for f in criteria if f.name.startswith("Расход")}
    if len(names) != 1:
        return [], []
    label = next(iter(names))
    for block in blocks:
        line = block.text
        if not (OFFER.search(line) or ("предложенн" in norm(line) and "расход" in norm(line))):
            continue
        chunks = re.split(
            r'(?=\bпредложени[ея]\s+(?:поставщика\s+)?(?:(?:ооо|зао|оао|одо|ип|чуп|руп)\s*)?[«“"])',
            line,
            flags=re.I,
        )
        for part in chunks:
            if not (OFFER.match(part) or "предложенн" in norm(part)):
                continue
            for supplier, product, value in _entries(part):
                ref = f"{src.name} · {block.location} · публикация"
                # Творительный падеж в описании товара. Берём исходное имя
                # только из явно указанного предложения в этом же разделе.
                batch_key = norm(supplier)
                if batch_key not in batches and "предложенн" in norm(part):
                    base = re.sub(r"(?:ом|ем)$", "", batch_key)
                    if base in batches:
                        batch_key = base
                        supplier = batches[base][0]
                data = Extract(supplier=supplier, product=product)
                data.facts.append(Criterion(name=label, value=value, source=ref, indirect=True))
                if batch_key in batches:
                    data.facts.append(batches[batch_key][1])
                entries.append(data)
    return criteria, entries
