"""Извлечение сведений, опубликованных в карточке товара."""

import asyncio
import json
import re
from collections.abc import Iterable, Iterator
from datetime import datetime
from decimal import Decimal
from html import unescape
from itertools import chain, islice
from typing import Any, Literal
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag
from pydantic import Field, field_validator

from app.core.product_http import ProductPage, download_product_page, product_url
from app.core.text import norm
from app.database.schemas import Input, Instant, Money, Text
from app.database.types import utc_now

MAX_FACTS = 100
MAX_PRODUCTS = 30
MAX_SCHEMA_BLOCK = 512 * 1024
PRODUCT_TYPES = {"Product", "ProductModel", "IndividualProduct", "SomeProducts"}
DIMENSIONS = {
    "width": "Ширина", "height": "Высота", "depth": "Глубина", "weight": "Масса",
    "color": "Цвет", "material": "Материал", "size": "Размер",
    "pattern": "Рисунок",
}
UNITS = {"MMT": "мм", "CMT": "см", "MTR": "м", "KGM": "кг", "GRM": "г", "LTR": "л"}
SPEC_HEADINGS = {
    "характеристики", "основные характеристики", "технические характеристики", "технические данные",
    "характарыстыкі", "тэхнічныя характарыстыкі",
    "specification", "specifications", "product specifications", "technical specifications",
    "technical data", "technical details",
}
EXCLUDED_NAMES = {
    "артикул", "код товара", "код производителя", "модель", "бренд", "производитель",
    "торговая марка", "товарный знак", "серия", "штрихкод", "штрих-код", "страна",
    "категория", "рубрика", "гарантия на товар",
    "страна производства", "страна происхождения", "гарантия", "срок гарантии",
    "цена", "стоимость", "наличие", "доставка", "дата выхода на рынок",
    "brand", "manufacturer", "model", "product code", "sku", "mpn", "ean", "upc",
    "gtin", "gtin8", "gtin12", "gtin13", "gtin14", "part number", "order number",
    "part no.", "warranty", "country of origin", "price", "shipping", "availability",
}
FactOrigin = Literal["schema", "table", "manual"]


def plain_text(text: str, limit: int) -> str:
    decoded = unescape(text)
    safe = (
        char for char in decoded
        if char in "\t\n\r" or 32 <= ord(char) <= 0xD7FF
        or 0xE000 <= ord(char) <= 0xFFFD or 0x10000 <= ord(char) <= 0x10FFFF
    )
    return " ".join("".join(safe).split())[:limit].strip()


class ProductFact(Input):
    name: Text = Field(max_length=140)
    value: Text = Field(max_length=500)
    origin: FactOrigin

    @field_validator("name", "value", mode="before")
    @classmethod
    def safe_text(cls, value: object) -> object:
        return plain_text(value, len(value)) if isinstance(value, str) else value


class ListedPrice(Input):
    amount: Money = Field(gt=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")


class ProductCard(Input):
    title: Text = Field(max_length=300)
    url: str = ""
    observed_at: Instant
    brand: str = Field(default="", max_length=140)
    model: str = Field(default="", max_length=140)
    sku: str = Field(default="", max_length=140)
    category: str = Field(default="", max_length=180)
    facts: tuple[ProductFact, ...] = Field(default=(), max_length=MAX_FACTS)
    price: ListedPrice | None = None

    @field_validator("url")
    @classmethod
    def source_url(cls, value: str) -> str:
        return product_url(value) if value else value

    @field_validator("title", "brand", "model", "sku", "category", mode="before")
    @classmethod
    def safe_text(cls, value: object) -> object:
        return plain_text(value, len(value)) if isinstance(value, str) else value


def object_items(value: Any) -> list[dict[str, Any]]:
    items = value if isinstance(value, list) else [value]
    return [item for item in items if isinstance(item, dict)]


def schema_name(value: Any) -> str:
    if isinstance(value, str):
        return value.rsplit("/", 1)[-1].removeprefix("schema:")
    return ""


def types(node: dict[str, Any]) -> set[str]:
    value = node.get("@type")
    return {schema_name(item) for item in (value if isinstance(value, list) else [value])}


def scalar(value: Any, limit: int = 140) -> str:
    if isinstance(value, dict):
        value = value.get("name") or value.get("@value")
    if isinstance(value, (str, Decimal)) or type(value) in (float, int):
        return plain_text(str(value), limit)
    if type(value) is bool:
        return "Да" if value else "Нет"
    return ""


def quantity_value(value: Any) -> str:
    if not isinstance(value, dict):
        return scalar(value, 500)
    unit = scalar(value.get("unitText")) or UNITS.get(scalar(value.get("unitCode")), "")
    text = scalar(value.get("value"), 500)
    if not text:
        minimum, maximum = scalar(value.get("minValue")), scalar(value.get("maxValue"))
        if minimum and maximum:
            text = minimum if minimum == maximum else f"{minimum}–{maximum}"
        elif minimum or maximum:
            text = f"от {minimum}" if minimum else f"до {maximum}"
    return plain_text(f"{text} {unit}", 500) if text else ""


def normalize_facts(
    pairs: Iterable[tuple[str, str, FactOrigin]],
) -> tuple[ProductFact, ...]:
    facts: dict[tuple[str, str], ProductFact] = {}
    for raw_name, raw_value, origin in pairs:
        name, value = plain_text(raw_name, 140).rstrip(" :"), plain_text(raw_value, 500)
        if not name or not value or value in {"–", "—", "-"}:
            continue
        key = (norm(name), norm(value))
        if key[0] in EXCLUDED_NAMES or key in facts:
            continue
        facts[key] = ProductFact(name=name, value=value, origin=origin)
        if len(facts) == MAX_FACTS:
            break
    return tuple(facts.values())


def schema_facts(node: dict[str, Any]) -> Iterator[tuple[str, str, FactOrigin]]:
    for field, caption in DIMENSIONS.items():
        value = node.get(field)
        entries = value if isinstance(value, list) else [value]
        for entry in entries[:12]:
            yield caption, quantity_value(entry), "schema"
    for prop in object_items(node.get("additionalProperty")):
        value = prop.get("value")
        yield (
            scalar(prop.get("name") or prop.get("propertyID")),
            quantity_value(value if isinstance(value, dict) else prop),
            "schema",
        )


def parse_price(value: Any, currency: Any) -> ListedPrice | None:
    if isinstance(value, Decimal):
        raw = str(value)
    elif type(value) in (str, float, int):
        raw = str(value)
    else:
        return None
    number = raw.strip().replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,17}(?:\.[0-9]{1,8})?", number):
        return None
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Za-z]{3}", currency.strip()):
        return None
    amount = Decimal(number)
    cent = amount.quantize(Decimal("0.01"))
    if cent != amount or not 0 < cent <= Decimal("92233720368547758.07"):
        return None
    return ListedPrice(amount=cent, currency=currency.strip().upper())


def offer_price(value: Any) -> ListedPrice | None:
    offers = object_items(value)
    prices = [
        parse_price(offer.get("price"), offer.get("priceCurrency"))
        if "AggregateOffer" not in types(offer) else None
        for offer in offers
    ]
    return prices[0] if prices and prices[0] and all(price == prices[0] for price in prices) else None


def walk_schema(node: Any, depth: int = 0) -> Iterator[dict[str, Any]]:
    if depth >= 10:
        return
    for item in object_items(node):
        yield item
        for key in ("@graph", "mainEntity", "hasVariant", "itemOffered"):
            yield from walk_schema(item.get(key), depth + 1)


def structured_nodes(soup: BeautifulSoup) -> list[dict[str, Any]]:
    def published() -> Iterator[dict[str, Any]]:
        for tag in soup.select('script[type="application/ld+json"]', limit=64):
            content = tag.string
            if not content or len(content) > MAX_SCHEMA_BLOCK:
                continue
            try:
                value = json.loads(content, parse_float=Decimal)
            except (ValueError, RecursionError):
                continue
            yield from walk_schema(value)

    return list(islice(published(), 4000))


def in_product_scope(tag: Tag, scope: Tag) -> bool:
    for ancestor in tag.parents:
        if ancestor is scope:
            return True
        if str(ancestor.get("itemtype", "")).rsplit("/", 1)[-1] in PRODUCT_TYPES:
            return False
    return False


def microdata_values(scope: Tag, name: str) -> Iterator[str]:
    for tag in scope.select(f'[itemprop~="{name}"]'):
        if in_product_scope(tag, scope):
            yield scalar(tag.get("content") or element_text(tag), 500)


def item_property(scope: Tag, name: str) -> str:
    return next(microdata_values(scope, name), "")


def microdata_price(scope: Tag) -> ListedPrice | None:
    offers = [
        offer for offer in scope.select('[itemprop~="offers"]', limit=40)
        if in_product_scope(offer, scope)
    ] or [scope]
    prices = []
    for offer in offers:
        if str(offer.get("itemtype", "")).endswith("/AggregateOffer"):
            return None
        amounts = set(microdata_values(offer, "price"))
        currencies = set(microdata_values(offer, "priceCurrency"))
        if len(amounts) != 1 or len(currencies) != 1:
            return None
        prices.append(parse_price(amounts.pop(), currencies.pop()))
    return prices[0] if all(price == prices[0] for price in prices) else None


def microdata_cards(soup: BeautifulSoup, url: str, observed: datetime) -> list[ProductCard]:
    cards = []
    for scope in soup.select('[itemscope][itemtype$="/Product"]', limit=MAX_PRODUCTS):
        title = item_property(scope, "name")
        if not title:
            continue
        pairs: Iterable[tuple[str, str, FactOrigin]] = (
            (caption, item_property(scope, key), "schema") for key, caption in DIMENSIONS.items()
        )
        cards.append(ProductCard(
            title=title[:300], url=url, observed_at=observed, brand=item_property(scope, "brand")[:140],
            model=item_property(scope, "model")[:140], sku=item_property(scope, "sku")[:140],
            category=item_property(scope, "category")[:180], facts=normalize_facts(pairs),
            price=microdata_price(scope),
        ))
    return cards


def element_text(element: Tag | None) -> str:
    return element.get_text(" ", strip=True) if element else ""


def cell_text(element: Tag) -> str:
    parts = []
    for text in element.find_all(string=True):
        ignore = False
        for parent in text.parents:
            if parent is element:
                break
            markers = str(parent.get("class", "")).lower()
            if (
                parent.name in ("script", "style", "svg")
                or parent.has_attr("hidden")
                or any(name in markers for name in ("tooltip", "popup", "hint"))
            ):
                ignore = True
                break
        if not ignore:
            parts.append(str(text).strip())
    return " ".join(part for part in parts if part)


def metadata(soup: BeautifulSoup, key: str) -> str:
    tag = soup.find("meta", attrs={"property": key}) or soup.find("meta", attrs={"name": key})
    return scalar(tag.get("content"), 300) if isinstance(tag, Tag) else ""


def table_facts(soup: BeautifulSoup) -> Iterator[tuple[str, str, FactOrigin]]:
    sections: dict[int, Tag] = {}
    for heading in soup.find_all(re.compile(r"^h[1-6]$"), limit=300):
        if norm(element_text(heading)).rstrip(":") not in SPEC_HEADINGS:
            continue
        section = heading.find_parent(("section", "article"))
        if section and section.find(re.compile(r"^h[1-6]$")) is heading:
            sections[id(section)] = section
        level = int(heading.name[1])
        for sibling in heading.next_siblings:
            if not isinstance(sibling, Tag):
                continue
            if re.fullmatch(r"h[1-6]", sibling.name) and int(sibling.name[1]) <= level:
                break
            sections[id(sibling)] = sibling
    for table in soup.find_all(("table", "dl"), limit=120):
        caption = norm(element_text(table.find("caption"))).rstrip(":")
        marker = f"{table.get('id', '')} {table.get('class', '')}"
        if (caption in SPEC_HEADINGS or re.search(r"specif|technical[-_]data|character(?:i)?stic", marker, re.I)
                or any(id(parent) in sections for parent in (table, *table.parents))):
            if table.name == "table":
                for row in table.find_all("tr"):
                    cells = row.find_all(("td", "th"), recursive=False)
                    if len(cells) == 2 and cells[1].name == "td":
                        yield cell_text(cells[0]), cell_text(cells[1]), "table"
            else:
                for term in table.find_all("dt"):
                    definition = term.find_next_sibling(["dt", "dd"])
                    if definition and definition.name == "dd":
                        yield element_text(term), element_text(definition), "table"
    for row in soup.select('[role="row"], .table__body-row', limit=400):
        if not any(id(parent) in sections for parent in row.parents):
            continue
        cells = row.find_all(recursive=False)
        if len(cells) == 2:
            yield element_text(cells[0]), element_text(cells[1]), "table"
    for row in soup.select(".product-info-details ul.attributes > li", limit=MAX_FACTS):
        name = " ".join(str(text).strip() for text in row.find_all(string=True, recursive=False))
        value = row.find(["span", "a"], recursive=False)
        if value:
            yield name, cell_text(value), "table"


def node_references(nodes: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    references: dict[str, dict[str, Any]] = {}
    for node in nodes:
        key = node.get("@id")
        if isinstance(key, str) and len(node) > len(references.get(key, {})):
            references[key] = node
    return references


def make_card(
    node: dict[str, Any], url: str, observed: datetime, references: dict[str, dict[str, Any]],
) -> ProductCard:
    offers = []
    for item in object_items(node.get("offers")):
        key = item.get("@id")
        offers.append({**references.get(key, {}), **item} if isinstance(key, str) else item)
    return ProductCard(
        title=scalar(node.get("name"), 300), url=url, observed_at=observed,
        brand=scalar(node.get("brand") or node.get("manufacturer")),
        model=scalar(node.get("model")), sku=scalar(node.get("sku") or node.get("mpn")),
        category=scalar(node.get("category"), 180), facts=normalize_facts(schema_facts(node)),
        price=offer_price(offers),
    )


def is_current_page(value: object, url: str) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        return urljoin(url, value) == url
    except ValueError:
        return False


def parse_product_page(page: ProductPage, observed: datetime) -> list[ProductCard]:
    soup = BeautifulSoup(page.html, "lxml", from_encoding=page.encoding)
    nodes = structured_nodes(soup)
    candidates = [
        node for node in nodes if types(node) & PRODUCT_TYPES and scalar(node.get("name"))
    ]
    main_entities = [candidate for node in nodes for candidate in object_items(node.get("mainEntity"))]
    direct_ids = {
        candidate.get("@id") for candidate in main_entities
        if isinstance(candidate.get("@id"), str)
    }
    inline_products = {id(candidate) for candidate in main_entities}
    direct = [
        node for node in candidates if id(node) in inline_products or (
            isinstance(node.get("@id"), str) and node["@id"] in direct_ids
        ) or is_current_page(node.get("url"), page.url)
    ]
    if len(direct) == 1:
        candidates = direct
    references = node_references(nodes)
    cards = [make_card(node, page.url, observed, references) for node in candidates[:MAX_PRODUCTS]]
    if not cards:
        cards = microdata_cards(soup, page.url, observed)
    cards = list(dict.fromkeys(cards))
    if len(cards) > 1:
        return cards
    if cards:
        card = cards[0]
        combined = normalize_facts(chain(
            ((fact.name, fact.value, fact.origin) for fact in card.facts), table_facts(soup),
        ))
        return [card.model_copy(update={"facts": combined})]
    title = metadata(soup, "og:title") or scalar(element_text(soup.find("h1")), 300)
    price = parse_price(metadata(soup, "product:price:amount"), metadata(soup, "product:price:currency"))
    facts = normalize_facts(table_facts(soup))
    if title and (facts or metadata(soup, "og:type") in ("product", "og:product") or price):
        return [ProductCard(title=title, url=page.url, observed_at=observed, facts=facts, price=price)]
    raise ValueError("На странице нет распознанной карточки. Вставьте характеристики вручную.")


async def import_product(url: str) -> list[ProductCard]:
    page = await download_product_page(url)
    return await asyncio.to_thread(parse_product_page, page, utc_now())


def product_origin(card: ProductCard) -> str:
    return urlsplit(card.url).netloc if card.url else "Ручной ввод"
