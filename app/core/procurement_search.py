"""Подбор цен из загруженных карточек, открытых каталогов и архива."""

import asyncio
import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from sqlalchemy.exc import SQLAlchemyError

from app.core.market import local_market
from app.core.procurement import (
    PriceEvidence,
    catalog_evidence,
    link_key,
    match_item,
    merge_evidence,
    pick_query,
    tokens,
)
from app.core.product_card import ProductCard, import_product
from app.core.product_http import ProductPage, download_product_page, product_url
from app.core.purchase_spec import PurchaseSpec
from app.database.connection import Database

CATALOGS: tuple[tuple[str, str, dict[str, str], str, str], ...] = (
    ("inkomservis.by", "/index.php", {"route": "product/search"}, "search", ".product-thumb .caption a"),
    ("www.inksystem.com.by", "/search", {}, "s", ".product-cover a.cover__link"),
)


@dataclass(frozen=True)
class ImportedProduct:
    url: str
    cards: tuple[ProductCard, ...] = ()
    error: str = ""


@dataclass(frozen=True)
class Comparison:
    evidence: tuple[PriceEvidence, ...]
    errors: tuple[str, ...] = ()


async def import_batch(urls: tuple[str, ...]) -> tuple[ImportedProduct, ...]:
    limit = asyncio.Semaphore(3)

    async def one(url: str) -> ImportedProduct:
        async with limit:
            try:
                return ImportedProduct(url, tuple(await import_product(url)))
            except ValueError as exc:
                return ImportedProduct(url, error=str(exc))

    return tuple(await asyncio.gather(*(one(url) for url in urls)))


def catalog_links(page: ProductPage, host: str, selector: str, spec: PurchaseSpec) -> list[str]:
    soup = BeautifulSoup(page.html, "lxml", from_encoding=page.encoding)
    links: dict[str, tuple[int, str]] = {}
    subject_tokens = tokens(pick_query(spec))
    for anchor in soup.select(selector, limit=120):
        href = anchor.get("href")
        title = anchor.get_text(" ", strip=True)
        if not isinstance(href, str) or not match_item(spec, title):
            continue
        try:
            target = product_url(urljoin(page.url, href))
        except ValueError:
            continue
        parts = urlsplit(target)
        if parts.hostname != host or parts.path in ("/", "/cart", "/search"):
            continue
        params = dict(parse_qsl(parts.query))
        if parts.path == "/index.php" and params.get("route") != "product/product":
            continue
        params.pop("search", None)
        clean = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), ""))
        links.setdefault(link_key(clean), (len(subject_tokens & tokens(title)), clean))
    return [url for _, url in sorted(links.values(), reverse=True)[:6]]


def catalog_queries(query: str, spec: PurchaseSpec) -> tuple[str, ...]:
    words = re.findall(r"[^\W_]+", query)
    plain = [word for word in words if word.isalpha() and len(word) >= 4]
    alternatives = [query]
    if len(plain) >= 2:
        alternatives.extend((" ".join(plain[:2]), " ".join(reversed(plain[:2]))))
    if spec.source and spec.source.category:
        options = re.findall(r"[^\W_]+", spec.source.category)
        clean = [word for word in options if word.isalpha() and len(word) >= 4]
        if len(clean) >= 2:
            alternatives.append(" ".join(clean[:2]))
    return tuple(dict.fromkeys(alternatives))[:3]


async def find_comparisons(db: Database, spec: PurchaseSpec, cards: tuple[ProductCard, ...]) -> Comparison:
    query = pick_query(spec)
    if not query:
        raise ValueError("Укажите общее название товара для поиска аналогов.")
    known = {link_key(card.url): card for card in cards if card.url}

    async def links(
        host: str, path: str, fixed: dict[str, str], field: str, selector: str,
    ) -> tuple[list[str], str]:
        found: dict[str, None] = {}
        for term in catalog_queries(query, spec):
            try:
                page = await download_product_page(f"https://{host}{path}?{urlencode({**fixed, field: term})}")
                if urlsplit(page.url).hostname != host:
                    return list(found), f"{host} · изменился адрес каталога"
                for url in catalog_links(page, host, selector, spec):
                    if link_key(url) not in known:
                        found[url] = None
                if len(found) >= 2:
                    break
            except ValueError as exc:
                return list(found), f"{host} · {exc}"
        return list(found)[:6], ""

    async def archive() -> tuple[tuple[PriceEvidence, ...], str]:
        try:
            sources = await local_market(db, query)
            broad = " ".join(sorted(word for word in tokens(query) if word.isalpha())[:2])
            if broad and broad.casefold() != query.casefold() and not any(
                source.kind != "document" for source in sources
            ):
                sources = await local_market(db, broad)
        except (OSError, SQLAlchemyError, ValueError) as exc:
            return (), f"Локальный архив · {exc}"
        return tuple(
            PriceEvidence(
                source=source.model_copy(update={"included": False}),
                details="Материалы закупки из архива.", discovery="archive",
            )
            for source in sources if source.kind != "document" and match_item(spec, source.title)
        )[:20], ""

    async with asyncio.TaskGroup() as task_group:
        archive_task = task_group.create_task(archive())
        link_tasks = [task_group.create_task(links(*catalog)) for catalog in CATALOGS]

    additional = {
        link_key(url): url for task in link_tasks for url in task.result()[0]
        if link_key(url) not in known
    }
    batch = await import_batch(tuple(additional.values()))
    price_rows = []
    own = link_key(spec.source.url) if spec.source and spec.source.url else ""
    discovered = [
        item.cards[0] if len(item.cards) == 1 else item.cards[0].model_copy(update={"price": None})
        for item in batch if item.cards
    ]
    for card in (*known.values(), *discovered):
        reason = "Исходная карточка позиции" if own and own == link_key(card.url) else match_item(spec, card.title, card)
        if reason and (entry := catalog_evidence(card, reason)):
            price_rows.append(entry)
    archive_rows, archive_error = archive_task.result()
    errors = tuple(filter(None, (archive_error, *(task.result()[1] for task in link_tasks),
                                 *(f"{urlsplit(item.url).netloc} · {item.error}" for item in batch if item.error),
                                 *(f"{item.url} · цена требует выбора варианта" for item in batch if len(item.cards) > 1))))
    return Comparison(merge_evidence((), (*price_rows, *archive_rows)), tuple(dict.fromkeys(errors)))
