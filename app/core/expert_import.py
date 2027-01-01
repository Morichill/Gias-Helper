"""Чтение параметров задания или одного предложения с сохранением ссылок на строки."""

import asyncio
import re
from dataclasses import dataclass, field

from app.analyzer.models import Block, Source
from app.analyzer.readers import InputFile, Reader
from app.core.expert import Criterion, ItemReview
from app.core.text import norm


@dataclass
class Extract:
    facts: list[Criterion] = field(default_factory=list)
    supplier: str = ""
    product: str = ""
    mixed: bool = False
    prices: dict[str, str] = field(default_factory=dict)
    issues: list[str] = field(default_factory=list)
    text: str = ""
    quoted_requirements: list[Criterion] = field(default_factory=list)
    registry_row: str = ""


COLUMNS = {
    "purchase": r"(?:идентификационный |регистрационный )?(?:№|номер|идентификатор) (?:закупки|процедуры(?: закупки)?|запроса)",
    "lot": r"(?:№|номер)?\s*лот(?:а)?",
    "position": r"(?:№|номер)?\s*позици[яи]|поз\.",
    "name": r"(?:наименование )?(?:(?:техническ\w+|функциональн\w+) )?(?:характеристик[аи]|параметр[а]?|показател[ья])(?: товара)?",
    "unit": r"ед(?:\.|иниц[аы])\s*(?:изм.*)?|одиниця вимір\w+",
    "supplier": r"(?:полное )?(?:наименование )?(?:участник|поставщик|продавец|претендент|организаци[яи])а?(?: закупки| процедуры закупки)?|учасник|компания-участник|наименование \(фамилия.*участника.*",
    "bid_id": r"(?:№|номер|регистрационный номер) (?:ценового )?(?:предложения|заявки)|(?:регистрационный )?номер участника",
    "metadata": r"унп.*|место нахождения.*|адрес.*|номер п/п|победитель|(?:стоимость|сумма|цена) (?:заключенного )?договора.*|(?:начальная|первоначальная|ориентировочная|предельная) стоимость.*|обоснование.*|решение.*|примечание.*|дата.*",
    "product": r"(?:наименование )?(?:предлагаемого )?(?:товара|товар|модель|продукции|изделия)|наименование(?: и модель)?|найменування(?: товару)?",
    "description": r"(?:описание|опис,? характеристика|технические характеристики|характеристики товара|характеристики предлагаемого товара).*",
    "req": r"требовани[ея].*|требуем\w+ значени\w+.*|по заданию",
    "fact": r"предлагаем\w+ (?:значение|характеристик\w+).*|предложени[ея].*|предложено|фактическ\w+ значение.*|значение участника",
    "value": r"значение(?: параметра| характеристики)?",
    "price": r"(?:общая |итоговая )?(?:цена|стоимость|сумма)(?: (?:за|товара|предложения|по лоту|с ндс|без ндс|итого|в ).*)?(?:[ ,]+(?:byn|rub|usd|eur|руб\.?))?|итого(?:,? (?:byn|rub|usd|eur|руб\.?))?",
    "quantity": r"(?:предлагаемое |заявленное )?(?:количество|кол-во)(?: (?:товара|к поставке|предлагаемого товара|продукции))?(?:\s*\(объем.*\))?(?:,\s*\w+\.?)?|кількість|к-ть",
}
STOP = {"обоснование предельной стоимости", "карточки исходных товаров", "справка об источнике"}
MAX_FACTS = 1000


def role(cell: str) -> str:
    s = norm(cell).strip(" :").replace("ё", "е")
    if s in {
        "заказчик",
        "состояние закупки",
        "статус закупки",
        "код окрб",
        "отрасль",
        "вид процедуры закупки",
        "ссылка на закупку",
        "месяц",
        "% снижения",
    }:
        return "metadata"
    if re.match(r"(?:полное )?наименование (?:участника|поставщика)\b", s):
        return "supplier"
    if re.fullmatch(
        r"(?:предлагаемая цена|цена (?:ценового )?предложения|общая стоимость|сумма предложения|стоимость лота)(?:[ (,].*)?",
        s,
    ):
        return "price"
    if re.fullmatch(
        r"наименование (?:и (?:описание|характеристики) )?(?:предмета закупки|предлагаемой продукции|предлагаемого товара).*",
        s,
    ):
        return "product"
    if re.fullmatch(
        r"(?:показатели|параметры|характеристики) (?:предлагаемого товара|участника).*", s
    ):
        return "description"
    return next((kind for kind, pattern in COLUMNS.items() if re.fullmatch(pattern, s)), "")


def cells_in(line: str) -> list[str]:
    if "|" in line or "\t" in line:
        return [v.strip() for v in re.split(r"\||\t", line)]
    if price := re.match(
        r"^((?:итого|цена(?: предложения)?|стоимость(?: предложения)?))\s+(\d.*)$",
        line.strip(),
        re.I,
    ):
        return list(price.groups())
    return [v.strip() for v in re.split(r"\s*:\s*|\s+[—–-]\s+|\s{2,}", line.strip(), maxsplit=1)]


def add_pair(out: Extract, name: str, value: str, ref: str, ocr: bool, offer: bool) -> None:
    name = name.strip(" :")
    value = value.strip()
    if not name or not value or name.isdigit() or len(name) > 250:
        return
    kind = role(name)
    if kind in {"price", "supplier", "product"} and norm(name) != "модель":
        if not offer:
            return
        if kind == "price":
            if re.search(r"\d", value):
                title = (
                    value
                    if norm(name) in {"стоимость", "цена", "цена предложения", "итого"}
                    else f"{name} — {value}"
                )
                out.prices[title] = ref
        else:
            if current := getattr(out, kind):
                if current != value:
                    out.mixed = True
                    out.issues.append(
                        "Обнаружены разные участники или товары. Разделите предложения."
                    )
            else:
                setattr(out, kind, value)
        return
    if offer and norm(name) == "модель" and not out.product:
        out.product = value
    if kind in {
        "lot",
        "position",
        "req",
        "fact",
        "unit",
        "bid_id",
        "metadata",
        "purchase",
    } or re.search(
        r"бюджет|предельн\w+ стоимост|ориентировочн\w+ стоимост|предельн\w+ цен", norm(name)
    ):
        return
    if match := re.fullmatch(r"(.+?)(?:, *|\s*\()([а-яА-Яa-zA-Z%°/²³23.]{1,9})\)?", name):
        if re.search(r"\d$", value):
            name, unit = match.groups()
            value += " " + unit
    if kind == "quantity":
        name = "Количество"
    out.facts.append(Criterion(name=name, value=value, source=ref, ocr=ocr))


def quoted_requirement(out: Extract, name: str, value: str, unit: str, ref: str, ocr: bool) -> None:
    """Колонка требований в заявке или протоколе может цитировать задание."""
    if not value or value.strip() in {"-", "—", "–"}:
        return
    if unit and re.search(r"\d$", value):
        value += " " + unit
    result = Extract()
    add_pair(result, name, value, ref + " · требование из таблицы", ocr, False)
    out.quoted_requirements.extend(r.model_copy(update={"indirect": True}) for r in result.facts)


def columns(cells: list[str]) -> dict[str, int]:
    result = {kind: i for i, v in enumerate(cells) if (kind := role(v))}
    if "purchase" in result and "supplier" in result:
        for i, label in enumerate(cells):
            if norm(label) == "предмет закупки":
                result.setdefault("product", i)
    if "name" in result and result.keys() & {"req", "fact", "value"}:
        return result
    if (
        "supplier" in result
        and ("product" not in result or "bid_id" in result)
        and result.keys() & {"price", "quantity", "description"}
    ):
        # Номер строки в протоколе обозначает участника, а не позицию закупки.
        return result
    if "product" in result and result.keys() & {"price", "quantity", "lot", "description"}:
        for i, label in enumerate(cells):
            if re.fullmatch(r"№\s*[пз]/п", norm(label)):
                result.setdefault("position", i)
        return result
    return {}


def parse_source(out: Extract, src: Source, item: ItemReview, offer: bool) -> None:
    headers: dict[str, int] = {}
    labels: list[str] = []
    lot, position, table = "", "", ""
    for block in src.blocks:
        section = block.location.rpartition(", строка ")[0]
        if section != table:
            table, headers = section, {}
        for line in block.text.splitlines():
            if len(out.facts) >= MAX_FACTS:
                out.issues.append("Показаны первые 1000 параметров. Уточните выбор документа.")
                return
            if norm(line) in STOP:
                return
            cells = cells_in(line)
            if marker := re.fullmatch(r"(лот|позиция)\s*№?\s*(\d+)", norm(cells[0])):
                if marker[1] == "лот":
                    lot, position = marker[2], ""
                else:
                    position = marker[2]
                headers = {}
                continue
            if len(cells) < 2:
                continue
            if role(cells[0]) in ("lot", "position") and len(cells) == 2 and cells[1].isdigit():
                if role(cells[0]) == "lot":
                    lot, position = cells[1], ""
                else:
                    position = cells[1]
                headers = {}
                continue
            if headers and role(cells[0]) in {"price", "supplier"} and len(cells) == 2:
                headers = {}
            if names := columns(cells):
                labels, headers = cells, names
                continue
            ref = f"{src.name} · {block.location}" + (" · OCR" if block.ocr else "")
            if headers:
                data = {k: cells[i] if i < len(cells) else "" for k, i in headers.items()}
                if data.get("lot"):
                    lot = re.sub(r"^(?:лот\s*)?№?\s*", "", norm(data["lot"]))
                if data.get("position"):
                    position = data["position"]
            if (lot and item.lot and lot != item.lot) or (
                position and position != str(item.position)
            ):
                continue
            if headers:
                for kind in ("supplier", "product", "quantity"):
                    if value := data.get(kind):
                        if kind == "quantity" and data.get("unit") and re.search(r"\d$", value):
                            value += " " + data["unit"]
                        label = labels[headers[kind]]
                        if kind == "product" and norm(label) == "предмет закупки":
                            label = "Наименование товара"
                        if kind == "quantity":
                            if "," in label and re.search(r"\d$", value):
                                value += " " + label.rsplit(",", 1)[1].strip()
                            label = "Количество"
                        add_pair(out, label, value, ref, block.ocr, offer)
                for i, label in enumerate(labels):
                    if i < len(cells) and role(label) == "price":
                        add_pair(out, label, cells[i], ref, block.ocr, offer)
                if "name" in headers:
                    if offer and data.get("req"):
                        quoted_requirement(
                            out, data["name"], data["req"], data.get("unit", ""), ref, block.ocr
                        )
                    value = data.get("fact" if offer else "req", data.get("value", ""))
                    if value and data.get("unit") and re.search(r"\d$", value):
                        value += " " + data["unit"]
                    add_pair(out, data["name"], value, ref, block.ocr, offer)
                elif "product" in headers or "supplier" in headers:
                    if data.get("description"):
                        from app.core.expert_forms import characteristics

                        details = characteristics(
                            data["description"], ref, block.ocr, title=data.get("product", "")
                        )
                        if details:
                            out.facts.extend(details)
                        else:
                            add_pair(out, "Описание", data["description"], ref, block.ocr, offer)
                    for i, label in enumerate(labels):
                        if (
                            i < len(cells)
                            and i != headers.get("product")
                            and not role(label)
                            and norm(label) not in {"№", "№ п/п", "п/п", "№ з/п"}
                        ):
                            add_pair(out, label, cells[i], ref, block.ocr, offer)
                continue
            if len(cells) >= 3 and re.fullmatch(r"\d+(?:\.\d+)*[.)]?", cells[0]):
                cells = cells[1:]
            if len(cells) == 2:
                add_pair(out, cells[0], cells[1], ref, block.ocr, offer)
            else:
                out.issues.append("Строки без однозначной пары параметр/значение пропущены.")
    if any(b.ocr for b in src.blocks):
        out.issues.append("Скан распознан автоматически. Проверьте числа и названия по оригиналу.")


def extract(sources: list[Source], item: ItemReview, offer: bool) -> Extract:
    out = Extract()
    for src in sources:
        out.issues.extend(f"{src.name} · {s}" for s in src.issues)
        parse_source(out, src, item, offer)
        if len(out.text) < 200_000:
            out.text += (
                f"\n{src.name}\n"
                + "\n".join(f"{b.location}   {b.text}" for b in src.blocks)[:200_000]
            )
    if not out.facts:
        out.issues.append(
            "Пары параметров не найдены. Проверьте текст или заполните таблицу вручную."
        )
    if len(out.prices) > 1:
        out.issues.append("Найдено несколько цен. Выберите нужную в поле стоимости.")
    out.issues = list(dict.fromkeys(out.issues))
    return out


def pasted(text: str, item: ItemReview, offer: bool) -> Extract:
    blocks = [
        Block(text=line, location=f"строка {i}") for i, line in enumerate(text.splitlines(), 1)
    ]
    return extract([Source(name="Вставленный текст", parent="", blocks=blocks)], item, offer)


async def read_documents(
    files: list[InputFile], item: ItemReview, offer: bool, ocr: bool
) -> Extract:
    sources = await asyncio.to_thread(Reader(ocr).load, files)
    return await asyncio.to_thread(extract, sources, item, offer)
