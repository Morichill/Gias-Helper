"""Госзакупки. Имена GET-полей берутся из формы на странице реестра."""

import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup
from playwright.async_api import TimeoutError as PlaywrightTimeout

from app.core.config import GOSZAKUPKI_URL
from app.database.types import Portal

from .base import (
    BaseTenderParser,
    ChallengeError,
    IncompleteCard,
    ParsedTender,
    PortalError,
    active_status,
    norm,
    public_url,
)
from .html import html_card, text

LIST_URL = urljoin(GOSZAKUPKI_URL, "tenders/posted")
CARD = re.compile(
    r"/(?:tenders?|auc|auctions?|request|contest|competition|single-source-reference|negotiations?|price-request|[a-z-]+)/view/(?:auc)?[\w-]+",
    re.I,
)
EMPTY = re.compile(
    "ничего не найдено|нет данных|закупки не найдены|по вашему запросу .*не найден|нет результатов"
)
CHALLENGE = re.compile(
    r"captcha|подтвердите, что вы|проверка браузера|проверка безопасности|just a moment", re.I
)


def challenged(soup: BeautifulSoup) -> bool:
    return bool(
        soup.select_one("iframe[src*=captcha], input[name*=captcha], .g-recaptcha")
        or CHALLENGE.search(text(soup)[:700])
    )


def anchors(soup: BeautifulSoup, base: str) -> list[str]:
    result: dict[str, None] = {}
    for node in soup.select("a[href],tr[data-url]"):
        raw = str(node.get("href") or node.get("data-url"))
        if CARD.search(urlsplit(raw).path):
            result[public_url(urljoin(base, raw), ("goszakupki.by",))] = None
    return list(result)


def with_params(url: str, params: dict[str, str]) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(query=urlencode({**dict(parse_qsl(parts.query)), **params})))


def search_url(soup: BeautifulSoup, field: str, value: str, only_active: bool) -> str:
    patterns = {
        "unp": r"унп|unp|inn",
        "buyer": r"заказчик|организатор|покупател|customer|buyer|organi[sz]|company",
        "text": r"предмет|наименовани|ключев|поиск|название|text|title|keyword|subject|query|search|name|^q$",
    }
    best: dict[str, str] = {}
    target = LIST_URL
    for form in soup.select("form"):
        if str(form.get("method", "get")).lower() != "get":
            continue
        fields: dict[str, str] = {}
        for node in form.select("input[name],select[name]"):
            name = str(node["name"])
            if node.get("type") == "hidden":
                if node.get("value"):
                    fields[name] = str(node["value"])
                continue
            label = (
                text(form.find("label", attrs={"for": str(node["id"])}))
                if node.has_attr("id")
                else ""
            )
            hint = norm(
                " ".join(
                    [
                        label,
                        str(node.get("placeholder", "")),
                        str(node.get("title", "")),
                        name.split("[")[-1].rstrip("]"),
                    ]
                )
            )
            if only_active and node.name == "select":
                opt = next((x for x in node.select("option") if active_status(text(x))), None)
                if opt:
                    fields[name] = str(opt.get("value", text(opt)))
            elif (
                value
                and node.name == "input"
                and node.get("type", "text") in ("text", "search", "number")
            ):
                kind = next(
                    (k for k in ("unp", "buyer", "text") if re.search(patterns[k], hint)), None
                )
                if kind == field and value not in fields.values():
                    fields[name] = value
        if value and value not in fields.values():
            continue
        if fields:
            target = public_url(
                urljoin(LIST_URL, str(form.get("action") or LIST_URL)), ("goszakupki.by",)
            )
            best = fields
            break
    if value and value not in best.values():
        best[{"text": "search", "unp": "unp", "buyer": "customer"}[field]] = value
    return with_params(target, best)


def next_page(soup: BeautifulSoup, url: str) -> str | None:
    for node in soup.select("a[rel~=next], .pagination a, .pager a, a.next, li.next a"):
        if not node.get("href") or node.find_parent(class_="disabled"):
            continue
        if (
            "next" in node.get_attribute_list("rel")
            or "next" in node.get_attribute_list("class")
            or node.find_parent(class_="next")
            or re.match("след|далее|[›»→>]", norm(text(node)))
        ):
            target = urljoin(url, str(node["href"]))
            return (
                with_params(url, dict(parse_qsl(urlsplit(target).query)))
                if urlsplit(target).path == urlsplit(url).path
                else target
            )
    marker = soup.select_one(".pagination .active, .pagination [aria-current=page]")
    if marker and marker.get_text(strip=True).isdigit():
        nxt = soup.select_one(".pagination")
        if nxt:
            for a in nxt.select("a[href]"):
                if text(a) == str(int(text(marker)) + 1):
                    target = urljoin(url, str(a["href"]))
                    return (
                        with_params(url, dict(parse_qsl(urlsplit(target).query)))
                        if urlsplit(target).path == urlsplit(url).path
                        else target
                    )
    return None


class GoszakupkiParser(BaseTenderParser):
    portal = Portal.GOSZAKUPKI
    host = "goszakupki.by"

    async def _render(self, url: str) -> BeautifulSoup:
        page = await self.new_page()
        try:
            response = await page.goto(url, wait_until="domcontentloaded")
            public_url(page.url, (self.host,))
            try:
                await page.locator(
                    "table tbody tr,form input[type=search],.empty,dl dt,.form-group"
                ).first.wait_for(state="attached", timeout=self.settings.timeout_seconds * 1000)
            except PlaywrightTimeout:
                self.log.info("Проверяю содержимое страницы после ожидания JS")
            soup = BeautifulSoup(await page.content(), "lxml")
            if challenged(soup):
                raise ChallengeError("Портал требует ручного подтверждения CAPTCHA")
            if response and response.status >= 400:
                raise PortalError(f"Госзакупки HTTP {response.status}")
            await self.copy_cookies()
            return soup
        finally:
            await page.close()

    async def _load(self, url: str) -> BeautifulSoup:
        for _ in range(6):
            public_url(url, (self.host,))
            try:
                response = await self.http.get(
                    url,
                    headers={"User-Agent": next(self.agents), "Accept-Language": "ru-BY,ru;q=0.9"},
                    follow_redirects=False,
                )
            except httpx.ConnectError:
                return await self._render(url)
            if response.is_redirect:
                url = urljoin(url, response.headers["location"])
                continue
            soup = BeautifulSoup(
                response.content, "lxml", from_encoding=response.charset_encoding or "utf-8"
            )
            if response.status_code == 403 or challenged(soup):
                return await self._render(url)
            response.raise_for_status()
            if (
                not soup.select_one("table tr, form input, dl dt,.form-group")
                and not EMPTY.search(norm(text(soup)))
                and (soup.select_one("script") or "javascript" in norm(text(soup)))
            ):
                return await self._render(url)
            return soup
        raise PortalError("Слишком много перенаправлений реестра")

    async def search_urls(self, field: str, value: str, only_active: bool) -> list[str]:
        initial = await self._load(LIST_URL)
        url = search_url(initial, field, value, only_active)
        visited: set[str] = set()
        result: dict[str, None] = {}
        while url:
            public_url(url, (self.host,))
            if url in visited:
                raise PortalError("Повтор страницы результатов")
            if len(visited) >= self.settings.max_pages:
                self.report("поиск", PortalError("Достигнут предел страниц. Уточните фильтр"))
                break
            visited.add(url)
            if url == LIST_URL:
                soup = initial
            else:
                await self.pause()
                soup = await self._load(url)
            links = anchors(soup, url)
            if not links:
                if EMPTY.search(norm(text(soup))):
                    break
                raise PortalError("Не распознана таблица Госзакупок")
            if not any(x not in result for x in links):
                raise PortalError("Сервер повторил выдачу Госзакупок")
            result.update(dict.fromkeys(links))
            url = next_page(soup, url) or ""
        return list(result)

    async def fetch_tender_details(self, tender_url: str) -> ParsedTender:
        public_url(tender_url, (self.host,))

        async def fetch() -> ParsedTender:
            soup = await self._load(tender_url)
            try:
                return html_card(soup, self.portal, tender_url)
            except IncompleteCard:
                if not soup.select_one("script"):
                    raise
                return html_card(await self._render(tender_url), self.portal, tender_url)

        return await self.retry(fetch)
