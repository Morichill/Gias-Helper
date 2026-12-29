"""Разбор публичных карточек и общего табличного представления."""

import hashlib
import re
from collections import Counter
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from app.core.config import MINSK
from app.database.types import Portal

from .base import IncompleteCard, ParsedDocLink, ParsedLot, ParsedTender, norm, public_url


def text(node: Tag | None) -> str:
    return " ".join(node.stripped_strings).replace("\xa0", " ") if node else ""


def date(value: Any) -> datetime | None:
    if value in ("", None, 0, "0", "-", "—"):
        return None
    if isinstance(value, (int, float)) or str(value).isdigit():
        raw = int(value)
        return datetime.fromtimestamp(raw / 1000 if raw > 10**11 else raw, MINSK)
    match = re.search(r"(\d{2}\.\d{2}\.\d{4})(?:\D{1,12}(\d{1,2}:\d\d(?::\d\d)?))?", str(value))
    if match:
        clock = match[2] or "00:00"
        fmt = "%d.%m.%Y %H:%M" + (":%S" if clock.count(":") == 2 else "")
        return datetime.strptime(f"{match[1]} {clock}", fmt).replace(tzinfo=MINSK)
    parsed = datetime.fromisoformat(str(value))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=MINSK)


def number(value: str) -> Decimal | None:
    match = re.search(r"\d[\d\s]*(?:[.,]\d+)?", value)
    return Decimal("".join(match[0].split()).replace(",", ".")) if match else None


def price(value: str) -> dict[str, Any]:
    code = re.search(r"\b(BYN|USD|RUB|EUR)\b", value, re.I)
    return {"amount": number(value), "currency": code[0].upper() if code else "BYN"}


def document(url: str, name: str = "", version: str | None = None) -> ParsedDocLink:
    url = public_url(url)
    filename = name.strip() or unquote(urlsplit(url).path.split("/")[-1]) or "document"
    return ParsedDocLink(
        source_id=hashlib.sha256(url.encode()).hexdigest(),
        url=url,
        filename=filename,
        source_version=version,
    )


def attachments(soup: BeautifulSoup, base: str) -> dict[str, ParsedDocLink]:
    out = {}
    for a in soup.select("a[href], [data-download-url]"):
        href = str(a.get("data-download-url") or a.get("href") or "")
        if not (
            a.has_attr("download")
            or a.has_attr("data-download-url")
            or re.search(
                r"download|get-file|/files?/|\.(?:docx?|xlsx?|pdf|rtf|zip|rar|7z|odt|jpe?g|png)(?:[?#]|$)",
                href,
                re.I,
            )
            or re.match("скачать", text(a), re.I)
        ):
            continue
        if href.startswith(("#", "javascript:")):
            raise IncompleteCard("Вложение без прямой ссылки")
        url = urljoin(base, href)
        label = str(a.get("download") or a.get("title") or text(a))
        label = re.sub(r"^скачать\s*", "", label, flags=re.I)
        out[url] = document(url, label if "." in label else "")
    return out


def pairs(soup: BeautifulSoup) -> list[tuple[str, str]]:
    result = []
    key: Tag | None
    value: Tag | None
    for row in soup.select("tr, .ant-form-item, .form-group, dt, .field"):
        if row.name == "tr":
            cells = row.find_all(["td", "th"], recursive=False)
            if len(cells) != 2:
                continue
            key, value = cells
        elif row.name == "dt":
            key, value = row, row.find_next_sibling("dd")
        else:
            key = row.select_one("label,.label")
            value = row.select_one(
                ".ant-form-item-control,.value,.form-control-static,.col-sm-9,.col-md-9"
            )
        if key and value:
            result.append((norm(text(key)).rstrip(":"), text(value)))
    return result


def lookup(values: list[tuple[str, str]], pattern: str) -> str:
    return next((v for k, v in values if re.search(pattern, k) and v not in ("", "-", "—")), "")


def read_lots(soup: BeautifulSoup) -> list[ParsedLot]:
    result: list[ParsedLot] = []
    positions: Counter[str] = Counter()
    for table in soup.select("table"):
        head = table.select_one("thead tr,tr")
        if not head:
            continue
        columns = [norm(text(cell)) for cell in head.find_all(["th", "td"])]
        if not any(re.search("предмет|наименование|название", c) for c in columns) or not any(
            re.search("колич|объем|окрб|единиц|номер лота|№ лота", c) for c in columns
        ):
            continue
        for row in table.select("tr")[1:]:
            cells = [text(c) for c in row.find_all("td", recursive=False)]
            if len(cells) < 2:
                continue
            values = list(zip(columns, cells, strict=False))

            def get(pattern: str, fields: list[tuple[str, str]] = values) -> str:
                return lookup(fields, pattern)

            name = get("предмет|наименование|название")
            if not name:
                raise IncompleteCard("Не найден предмет лота")
            identifier = get("номер лота|^№|^лот$") or str(len(result) + 1)
            positions[identifier] += 1
            quantity = get("колич|объем")
            unit = get("единиц|ед\\.? изм") or re.sub(r"^[\d,.\s]+", "", quantity)
            result.append(
                ParsedLot(
                    lot_number=identifier,
                    position=positions[identifier],
                    name=name,
                    quantity=number(quantity),
                    unit=unit or None,
                    okrb_code=get("окрб|окпд") or None,
                    delivery_place=get("место|адрес") or None,
                    delivery_terms=get("срок|период") or None,
                    **price(get("стоимост|цена|сумма")),
                )
            )
    return result


def html_card(soup: BeautifulSoup, portal: Portal, url: str) -> ParsedTender:
    fields = pairs(soup)

    def get(pattern: str) -> str:
        return lookup(fields, pattern)

    heading = text(soup.select_one("h1,h2,.page-title"))
    number_match = re.search(r"\bauc\d+\b", heading + " " + text(soup), re.I)
    external_id = (
        number_match[0]
        if portal == Portal.GOSZAKUPKI and number_match
        else get("идентификационный номер закупки|^номер закупки|^№ закупки|^регистрационный номер")
    )
    buyer = get(r"наименование заказчика|^заказчик|^покупатель") or get(
        "наименование организатора|^организатор"
    )
    title = get(
        r"название (?:процедуры|запроса|аукциона|электронного|конкурса|закупки)|наименование предмета|^предмет закупки|^наименование закупки"
    )
    unp = re.search(
        r"\b[0-9A-ZА-ЯЁ]{2}\d{7}\b", get(r"^унп(?: заказчика| организатора|$)") or buyer
    )
    deadline = date(
        get(r"(?:окончани|конечный срок|срок подач|срок приема).*?(?:предложени|заявок)|^дедлайн")
    )
    state = get("статус|состояние закупки")
    if not state and deadline:
        state = "Прием предложений" if deadline > datetime.now(MINSK) else "Прием завершен"
    lots = read_lots(soup)
    if not all((external_id, title, buyer, state, lots)):
        raise IncompleteCard("Не распознаны номер, предмет, заказчик, статус или таблица лотов")
    docs = attachments(soup, url)
    if not docs and not re.search(
        r"(?:документ|файл|вложени).{0,120}(?:нет данных|отсутствуют|не прикреплен|нет файлов)",
        norm(text(soup)),
    ):
        raise IncompleteCard("Не удалось подтвердить наличие или отсутствие вложений")
    contacts = " · ".join(
        dict.fromkeys(v for k, v in fields if re.search("контакт|телефон|e-mail", k) and v != "-")
    )
    total = price(get("стоимость|общая сумма|бюджет"))
    if (
        total["amount"] is None
        and len({lot.currency for lot in lots}) == 1
        and all(lot.amount is not None for lot in lots)
    ):
        total = {
            "amount": sum(lot.amount for lot in lots if lot.amount is not None),
            "currency": lots[0].currency,
        }
    return ParsedTender(
        portal=portal,
        external_id=external_id,
        title=title,
        buyer_name=buyer,
        buyer_unp=unp[0] if unp else None,
        contacts=contacts or None,
        portal_status=state,
        procedure=get("вид процедуры|тип процедуры|способ закупки") or None,
        region=get("регион|область") or None,
        description=get("описание предмета") or None,
        published_at=date(get("размещени|публикац")),
        submission_deadline=deadline,
        auction_at=date(get("дата.*(?:торгов|аукцион)")),
        clarification_deadline=date(get("срок.*разъяснен")),
        url=url,
        lots=tuple(lots),
        documents=tuple(docs.values()),
        **total,
    )
