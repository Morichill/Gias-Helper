"""Поиск задания и заполненных предложений внутри одной редакции закупки."""

import asyncio
import re
from collections import defaultdict
from collections.abc import Iterator
from hashlib import sha256
from pathlib import PurePosixPath

from app.analyzer.models import Block, Source
from app.analyzer.readers import InputFile, Reader
from app.core.expert import Criterion, ItemReview, Offer, Review, key
from app.core.expert_by import (
    COMPLAINT,
    PROTOCOL,
    complaint_facts,
    is_scanned_table,
    matrix,
    scan_rows,
)
from app.core.expert_forms import SPEC_HEADING, compact, numbered_spec, priced_rows
from app.core.expert_import import STOP, Extract, cells_in, columns, parse_source, role
from app.core.expert_secondary import published_review
from app.core.text import norm

TASK = re.compile(
    r"\b(?:тз|tz|тех\.?\s*задани\w*|техническ\w+ (?:задани|спецификаци|требовани|характеристик)\w*|"
    r"задани\w+ (?:на|для) закупк\w*|задание|спецификация|требования к (?:предмету|товару|продукции)|"
    r"описание (?:предмета|объекта) закупки|характеристики предмета закупівлі)\b"
)
BID = re.compile(
    r"\b(?:(?:(?:коммерческ|ценов|конкурсн|тендерн|техническ|аукционн)\w+ )?предложени[еяй]|"
    r"заявк[аи]|оферта|первая часть заявки|тендерна пропозиція|кп|predlozhenie|zayavka)\b"
)
EXCLUDE = re.compile(
    r"\b(?:договор\w*|образец|проект\w*|проєкт\w*|шаблон\w*|инструкци\w*|"
    r"извещение|объявление|обоснование|перелік документів|перечень документов|"
    r"доверенность|уведомление|бланк)\b"
)
COMPANY = re.compile(
    r"\b(ООО|ОАО|ЗАО|ЧУП|УП|ТОВ|ОДО|ИП|РУП|ЧТУП|"
    r"общество с ограниченной ответственностью|товариство з обмеженою відповідальністю)"
    r'\s*[«"“]([^»"”]{2,100})[»"”]',
    re.I,
)
EMPTY = re.compile(
    r"[-—–_.…\s]*|(?:указать|вказати|заполняет|заполняется|вписать|введите)\b.*", re.I
)
MARKER = re.compile(r"\b(лот|позиция|поз\.)\s*[:№-]?\s*№?\s*(\d+)\b")


def signature(files: list[InputFile], ocr: bool) -> str:
    data = [(f.name, f.digest) for f in files]
    return sha256(repr(("expert-v4-by", ocr, data)).encode()).hexdigest()


def company(text: str) -> str:
    found = COMPANY.search(compact(text[:2500]))
    if not found:
        return ""
    form = {
        "общество с ограниченной ответственностью": "ООО",
        "товариство з обмеженою відповідальністю": "ТОВ",
    }.get(norm(found[1]), found[1].upper())
    return f"{form} «{found[2].strip()}»"


def classify(src: Source) -> tuple[str, str]:
    """Роль определяем по заголовку, заполненным полям и структуре таблицы."""
    file = norm(PurePosixPath(src.name).stem.replace("_", " "))
    if EXCLUDE.search(file) or not src.blocks:
        return "", ""
    text = "\n".join(b.text for b in src.blocks[:30])
    heading = norm(text[:340])
    if (
        COMPLAINT.search(file)
        or COMPLAINT.search(heading)
        or re.search(
            r"просим обязать|неправильно выбран победитель|нарушены следующие нормы",
            norm(text[:5000]),
        )
    ):
        return "Жалоба", ""
    protocol = PROTOCOL.search(file) or PROTOCOL.match(heading)
    if is_scanned_table(src):
        return "Сводная таблица", ""
    if src.name.lower().endswith((".txt", ".html", ".htm")):
        if any("goszakupki.by/" in b.text.lower() for b in src.blocks):
            return "Публикация", ""
        if not src.name.lower().endswith(".txt"):
            return "", ""
    template = re.search(r"\bформа\b.{0,30}(?:предложени|заявк|пропозиці)", file + " " + heading)
    has_task, has_bid = False, False
    explicit = ""
    for line in text.splitlines()[:100]:
        cells = cells_in(line)
        if len(cells) < 2:
            continue
        header = columns(cells)
        if {"purchase", "supplier"} <= header.keys():
            return "Сводная таблица", ""
        if "fact" in header or "supplier" in header:
            has_bid = True
        if "req" in header:
            has_task = True
        if not header and role(cells[0]) == "supplier" and not EMPTY.fullmatch(cells[1]):
            explicit = cells[1]
    if re.match(r"(?:проект договора|инструкция\b|образец\b)", heading):
        return "", ""
    if protocol:
        return "Протокол", ""
    if re.match(r"запрос ценовых предложений", file) and not explicit and not has_task:
        return "", ""
    supplier = explicit or company(text) or company(PurePosixPath(src.name).stem)
    if template and not explicit and not (has_bid and supplier):
        return "", ""
    if (
        (BID.search(file) and not TASK.search(file))
        or explicit
        or (has_bid and not TASK.search(file))
    ):
        return "Предложение", supplier
    if SPEC_HEADING.search(text) and "базовые параметры" in norm(text):
        return "Задание", ""
    if TASK.search(file) or TASK.search(heading) or has_task:
        if supplier and not has_task and not TASK.search(heading[:90]):
            return "", ""
        return "Задание", ""
    if BID.search(heading) and supplier:
        return "Предложение", supplier
    return "", ""


def target(items: tuple[ItemReview, ...], lot: str, position: str) -> int | None:
    matches = [
        i
        for i, it in enumerate(items)
        if (not lot or it.lot == lot) and (not position or str(it.position) == position)
    ]
    return matches[0] if len(matches) == 1 else None


def scope(text: str, lot: str = "", position: str = "") -> tuple[str, str]:
    for label, number in MARKER.findall(norm(text.replace("_", " "))):
        if label == "лот":
            lot, position = number, ""
        else:
            position = number
    return lot, position


def same_purchase(row_id: str, number: str) -> bool:
    def normalized(value: str) -> str:
        return re.sub(r"^(?:№\s*)?(?:auc)?0*", "", norm(value))

    return bool(normalized(row_id)) and normalized(row_id) == normalized(number)


def sections(
    src: Source,
    items: tuple[ItemReview, ...],
    is_offer: bool,
    supplier: str,
    issues: list[str],
    *,
    protocol: bool = False,
    number: str = "",
) -> Iterator[tuple[int, Extract]]:
    """У каждой группы один участник и ровно одна однозначно определённая позиция."""
    lot, position = scope(src.name)
    if is_offer:
        if protocol and is_scanned_table(src):
            for code, details in scan_rows(src, issues):
                idx = target(items, code or lot, position)
                if idx is not None:
                    yield idx, details
                else:
                    issues.append("Не определена позиция строки протокола.")
            if any(b.ocr for b in src.blocks):
                issues.append(
                    "Суммы и количества распознаны со скана. Проверьте столбцы по оригиналу."
                )
            return
        grid = list(matrix(src)) if protocol else []
        if grid:
            for code, details in grid:
                idx = target(items, code or lot, position)
                if idx is not None:
                    yield idx, details
                else:
                    issues.append("Не определена позиция в сводной таблице.")
            return
    if not is_offer and src.name.casefold().endswith(".pdf"):
        specs = list(numbered_spec(src))
        if specs:
            for code, details in specs:
                idx = target(items, code or lot, position)
                if idx is not None:
                    yield idx, details
                else:
                    issues.append(f"Лот {code or lot} · не определена позиция для пунктов задания.")
            issues.append(
                "Извлечены пронумерованные характеристики. Проверьте комплектность и остальные разделы по оригиналу."
            )
            return
    numbered = list(priced_rows(src)) if is_offer else []
    if numbered:
        for pos, extract in numbered:
            idx = target(items, lot, str(pos))
            if idx is not None:
                extract.supplier = supplier
                yield idx, extract
            else:
                issues.append(f"Не определён лот для позиции {pos}.")
        return
    groups: dict[tuple[int, str, str], list[Block]] = defaultdict(list)
    table = ""
    header: dict[str, int] = {}
    labels: Block | None = None
    has_table = any(
        columns(cells_in(b.text)) for b in src.blocks if "|" in b.text or "\t" in b.text
    )
    for block in src.blocks:
        if norm(block.text) in STOP:
            break
        section = block.location.rpartition(", строка ")[0]
        if section != table:
            table, header = section, {}
        for line_number, line in enumerate(block.text.splitlines(), 1):
            if norm(line) in STOP:
                break
            if MARKER.fullmatch(norm(line)):
                lot, position = scope(line, lot, position)
                header = {}
                continue
            cells = cells_in(line)
            if len(cells) < 2:
                continue
            part = block.model_copy(update={"text": line})
            if names := columns(cells):
                if (
                    protocol
                    and "supplier" in names
                    and "position" in names
                    and role(cells[names["position"]]) != "position"
                ):
                    cells[names.pop("position")] = "Номер п/п"
                    part = part.model_copy(update={"text": " | ".join(cells)})
                header, labels = names, part
                continue
            kind = role(cells[0])
            if kind in {"lot", "position"} and cells[1].isdigit():
                if kind == "lot":
                    lot, position = cells[1], ""
                else:
                    position = cells[1]
                header = {}
                continue
            if kind == "supplier" and len(cells) == 2:
                supplier = cells[1]
                header = {}
                continue
            if kind == "price" and len(cells) == 2:
                header = {}
            row_lot, row_pos, vendor = lot, position, supplier
            variant = ""
            if header:
                values = {k: cells[i] for k, i in header.items() if i < len(cells)}
                if "purchase" in header and not same_purchase(values.get("purchase", ""), number):
                    issues.append("Пропущены строки без номера выбранной закупки.")
                    continue
                if protocol and not ("supplier" in header or supplier):
                    continue
                if is_offer:
                    variant = values.get("product", "")
                if not is_offer and (
                    "supplier" in header or "fact" in header and "req" not in header
                ):
                    continue
                if any(EMPTY.fullmatch(v) and len(v) > 2 and v[0].isalpha() for v in cells):
                    continue
                if values.get("lot"):
                    row_lot = re.sub(r"^(?:лот\s*)?№?\s*", "", norm(values["lot"]))
                row_pos = values.get("position") or position
                vendor = values.get("supplier", supplier)
                if "supplier" in header and EMPTY.fullmatch(vendor):
                    issues.append("Пропущены строки без участника.")
                    continue
            elif protocol and (not supplier or kind not in {"quantity", "price", "product"}):
                continue
            elif (
                (has_table and kind != "price")
                or len(cells) != 2
                or kind in {"req", "fact", "unit"}
            ):
                continue
            elif re.search(
                r"предмет закуп|адрес|телефон|реквизит|контакт|дата|заказчик|унп|инн|e-mail|сумма закуп",
                norm(cells[0]),
            ):
                continue
            idx = target(items, row_lot, row_pos)
            if idx is None:
                issues.append("Не определена позиция. Строки без однозначной привязки пропущены.")
                continue
            if (
                is_offer
                and labels is not None
                and {"purchase", "supplier", "product", "price"} <= header.keys()
                and not ({"fact", "name"} & header.keys())
            ):
                # В реестре у одного участника могут быть разные суммы даже для
                # одинаково названных услуг. Без номера лота сохраняем строки отдельно.
                data = Extract(
                    supplier=vendor, registry_row=f"{src.name}/{block.location}/{line_number}"
                )
                parse_source(
                    data, src.model_copy(update={"blocks": [labels, part]}), items[idx], True
                )
                yield idx, data
                continue
            dest = groups[(idx, vendor, variant)]
            if header and labels is not None:
                dest.append(labels)
            dest.append(part)
    for (idx, vendor, _), blocks in groups.items():
        data = Extract(supplier=vendor if is_offer else "")
        parse_source(data, src.model_copy(update={"blocks": blocks}), items[idx], is_offer)
        yield idx, data


def requirements(base: ItemReview, found: list[Criterion]) -> tuple[Criterion, ...]:
    grouped: dict[str, dict[str, Criterion]] = defaultdict(dict)
    for fact in found:
        grouped[key(fact.name)].setdefault(norm(fact.value), fact)
    result = []
    for criteria in grouped.values():
        values = list(criteria.values())
        first = values[0]
        if len(values) > 1:
            first = first.model_copy(
                update={
                    "warning": "В задании разные значения параметра. Уточните действующее требование.",
                    "value": " / ".join(c.value for c in values),
                    "source": "\n".join(dict.fromkeys(c.source for c in values)),
                }
            )
        result.append(first)
    return tuple(result) + tuple(c for c in base.requirements if key(c.name) not in grouped)


def document_items(base: Review, sources: list[Source]) -> tuple[ItemReview, ...]:
    """В неполной карточке список позиций можно восстановить по нумерации задания."""
    if len(base.items) != 1 or base.items[0].lot:
        return base.items
    result: dict[tuple[str, int], ItemReview] = {}
    for src in sources:
        if classify(src)[0] != "Задание":
            continue
        if src.name.casefold().endswith(".pdf"):
            for code, _ in numbered_spec(src):
                if code:
                    result.setdefault((code, 1), ItemReview(lot=code, position=1, title=base.title))
            continue
        header: dict[str, int] = {}
        table = ""
        lot, pos = scope(src.name)
        for b in src.blocks:
            if norm(b.text) in STOP:
                break
            section = b.location.rpartition(", строка ")[0]
            if section != table:
                table, header = section, {}
            cells = cells_in(b.text)
            if MARKER.fullmatch(norm(b.text)):
                lot, pos = scope(b.text, lot, pos)
                continue
            if names := columns(cells):
                header = names
                continue
            if not header:
                continue
            values = {k: cells[i] for k, i in header.items() if i < len(cells)}
            if "purchase" in header and not same_purchase(values.get("purchase", ""), base.number):
                continue
            number = values.get("position") or pos
            code = re.sub(r"^(?:лот\s*)?№?\s*", "", norm(values.get("lot") or lot))
            if not number and not code:
                continue
            if not re.fullmatch(r"[1-9]\d{0,5}", number or "1"):
                continue
            index = int(number or "1")
            result.setdefault(
                (code, index),
                ItemReview(lot=code, position=index, title=values.get("product") or base.title),
            )
    return tuple(result.values()) or base.items


def discover(
    base: Review, sources: list[Source], saved: Review | None = None, stamp: str = ""
) -> Review:
    if (
        saved
        and any(i.edited_requirements or i.edited_offers for i in saved.items)
        and not base.items[0].lot
    ):
        items = tuple(i.model_copy(update={"requirements": (), "offers": ()}) for i in saved.items)
    else:
        items = document_items(base, sources)
    existing = {(i.lot, i.position): i for i in saved.items} if saved else {}
    tasks: dict[int, list[Criterion]] = defaultdict(list)
    secondary: dict[int, list[Criterion]] = defaultdict(list)
    supplemental: dict[int, list[Extract]] = defaultdict(list)
    summaries: set[int] = set()
    bids: dict[tuple[int, str, str], Extract] = {}
    log = []
    for src in sources:
        category, supplier = classify(src)
        issues = list(src.issues)
        count = 0
        if category == "Публикация":
            idx = target(items, *scope(src.name))
            if idx is not None:
                limits, published = published_review(src, base.number)
                if limits and published:
                    secondary[idx].extend(limits)
                    supplemental[idx].extend(published)
                    log.append(
                        f"Публикация · {src.name} · № {base.number} · только для предварительной проверки. Суммы договоров не используются как цены участников."
                    )
                    continue
            log.append(
                f"Не использован · {src.name} · нет однозначных данных по выбранной закупке."
            )
            continue
        if category == "Жалоба":
            idx = target(items, *scope(src.name))
            if idx is not None:
                secondary[idx].extend(complaint_facts(src))
            log.append(
                f"Жалоба · {src.name} · не является предложением. Цитата требования используется только для предварительной проверки без задания."
            )
            continue
        if category:
            for idx, data in sections(
                src,
                items,
                category != "Задание",
                supplier,
                issues,
                protocol=category in {"Протокол", "Сводная таблица"},
                number=base.number,
            ):
                issues.extend(data.issues)
                if data.mixed:
                    continue
                facts = [f for f in data.facts if not EMPTY.fullmatch(f.value)]
                if category == "Задание":
                    if facts:
                        tasks[idx].extend(facts)
                        count += 1
                elif facts or data.prices:
                    secondary[idx].extend(data.quoted_requirements)
                    if category in {"Сводная таблица", "Протокол"}:
                        summaries.add(idx)
                    participant = data.supplier
                    if not participant:
                        if (
                            not data.prices
                            and not data.product
                            and not BID.search(norm(src.name.replace("_", " ")))
                        ):
                            issues.append("Не установлен участник. Проверьте, заполнена ли форма.")
                            continue
                        participant = f"Участник из файла «{src.name}»"
                        issues.append("Имя участника не найдено. Проверьте по оригиналу.")
                    if EMPTY.fullmatch(participant):
                        continue
                    model_key = norm(data.product)
                    if data.registry_row:
                        model_key += "\n" + data.registry_row
                    group = (idx, norm(participant), model_key)
                    entry = bids.setdefault(
                        group, Extract(supplier=participant, product=data.product)
                    )
                    entry.facts.extend(facts)
                    entry.prices.update(data.prices)
                    count += 1
        status = category if count else "Не использован"
        if category and not count and not issues:
            issues.append("Не найдены заполненные строки подходящего формата.")
        log.append(" · ".join([status, src.name, *dict.fromkeys(issues)]))
    for idx, variants in supplemental.items():
        if any(index == idx for index, _, _ in bids):
            continue
        for variant in variants:
            bids.setdefault((idx, norm(variant.supplier), norm(variant.product)), variant)
    # Ценовая часть и техническая часть могут находиться в разных документах.
    # Связываем их, только когда у этого участника один товар на позиции.
    products: dict[tuple[int, str], list[Extract]] = defaultdict(list)
    for (idx, vendor, model), entry in bids.items():
        if model:
            products[idx, vendor].append(entry)
    for (idx, vendor), candidates in products.items():
        if len(candidates) == 1 and (extra := bids.pop((idx, vendor, ""), None)):
            candidates[0].facts.extend(extra.facts)
            candidates[0].prices.update(extra.prices)
    rows = []
    for idx, item in enumerate(items):
        old = existing.get((item.lot, item.position), item)
        if (
            not tasks[idx]
            and not old.edited_requirements
            and secondary[idx]
            and any(k[0] == idx for k in bids)
        ):
            tasks[idx] = secondary[idx]
            log.append(
                f"{item.label} · оригинал задания отсутствует. Предварительный расчёт по косвенным данным."
            )
        if idx in summaries and not tasks[idx] and not old.edited_requirements:
            # Показать найденные строки даже при отсутствии ТЗ, не выдавая
            # значения самого участника за требования заказчика.
            fields = {
                key(f.name): f.name
                for (position, _, _), entry in bids.items()
                if position == idx
                for f in entry.facts
            }
            tasks[idx] = [
                Criterion(
                    name=name,
                    source="Задание не найдено",
                    indirect=True,
                    warning="Для сравнения добавьте задание заказчика.",
                )
                for name in fields.values() or ("Характеристики",)
            ]
            log.append(
                f"{item.label} · задание не найдено. Показаны сведения из таблицы без оценки соответствия."
            )
        req = old.requirements if old.edited_requirements else requirements(item, tasks[idx])
        offers: list[Offer] = []
        if old.edited_offers:
            offers.extend(old.offers)
        elif tasks[idx] or old.edited_requirements:
            for (index, _, _), entry in bids.items():
                if index != idx:
                    continue
                total = [
                    p
                    for p in entry.prices
                    if re.match(r"(?:общая|итоговая|сумма|итого)\b", norm(p))
                ]
                price = next(iter(entry.prices)) if len(entry.prices) == 1 else ""
                if len(total) == 1 and all(
                    p == total[0] or "за единиц" in norm(p) for p in entry.prices
                ):
                    price = total[0]
                if len(entry.prices) > 1 and not price:
                    log.append(
                        f"{item.label} · {entry.supplier} · несколько цен, выберите вручную."
                    )
                offers.append(
                    Offer(
                        supplier=entry.supplier,
                        product=entry.product,
                        price=price,
                        price_source=entry.prices.get(price, ""),
                        facts=tuple(entry.facts),
                    )
                )
        if old.edited_offers or old.edited_requirements:
            log.append(f"{item.label} · сохранены отредактированные вручную данные.")
        if not tasks[idx] and not old.edited_requirements:
            log.append(
                f"{item.label} · не найдено задание. Проверьте документы и заполните его вручную."
            )
        elif not offers:
            log.append(f"{item.label} · заполненные предложения не найдены.")
        rows.append(old.model_copy(update={"requirements": req, "offers": tuple(offers)}))
    ready = sum(bool(r.requirements and r.offers) for r in rows)
    participants = len({norm(o.supplier) for r in rows for o in r.offers})
    overview = f"Сверено позиций {ready} из {len(rows)}   ·   Участников {participants}   ·   Документов {len(sources)}"
    if any(f.indirect for r in rows for f in r.requirements):
        overview = f"Предварительно по косвенным данным   ·   Участников {participants}   ·   Документов {len(sources)}"
    if any(f.source == "Задание не найдено" for r in rows for f in r.requirements):
        overview = f"Нет задания для части позиций. Проверьте документы. Участников {participants}."
    if not ready:
        overview = (
            "Задание найдено. Добавьте предложения участников."
            if any(tasks.values())
            else "Задание не найдено. Проверьте документы закупки."
        )
    return base.model_copy(
        update={"items": tuple(rows), "scan_signature": stamp, "scan_log": (overview, *log)}
    )


async def scan_documents(
    base: Review, files: list[InputFile], ocr: bool, saved: Review | None = None
) -> Review:
    sources = await asyncio.to_thread(Reader(ocr, publications=True).load, files)
    return await asyncio.to_thread(discover, base, sources, saved, signature(files, ocr))
