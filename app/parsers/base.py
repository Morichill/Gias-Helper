"""Общие типы, жизненный цикл браузера, повторы запросов и отбор полных карточек."""

import asyncio
import logging
import random
import re
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime
from itertools import cycle
from typing import Self, TypeVar
from urllib.parse import urlsplit

import httpx
from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright
from playwright.async_api import Error as BrowserError
from pydantic import field_validator

from app.core.config import MINSK, Settings, data_directory
from app.database.schemas import DocumentData, LotData, TenderData
from app.database.types import Portal

T = TypeVar("T")
AGENTS = tuple(
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
    for major in (148, 149, 150)
)


class PortalError(RuntimeError):
    """Портал не подтвердил корректность ответа."""


class ChallengeError(PortalError):
    """Портал требует участия пользователя."""


class IncompleteCard(PortalError):
    """В ответе недостаёт данных для обновления базы."""


def public_url(
    url: str, hosts: Iterable[str] = ("gias.by", "goszakupki.by", "zakupki.butb.by")
) -> str:
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.port not in (443, None)
        or not any(host == h or host.endswith("." + h) for h in hosts)
        or "\\" in url
        or any(ord(c) < 32 for c in url)
    ):
        raise PortalError("Ссылка ведёт за пределы разрешённых порталов")
    return url


class ParsedDocLink(DocumentData):
    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        return public_url(value)


class ParsedLot(LotData):
    """Позиция с исходной стоимостью и независимым эквивалентом BYN."""


class ParsedTender(TenderData):
    lots: tuple[ParsedLot, ...]
    documents: tuple[ParsedDocLink, ...]

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        return public_url(value)

    @property
    def searchable(self) -> str:
        return norm(
            " ".join(
                [
                    self.title,
                    self.description or "",
                    *(f"{lot.name} {lot.description or ''}" for lot in self.lots),
                ]
            )
        )

    @property
    def active(self) -> bool:
        if self.submission_deadline and self.submission_deadline <= datetime.now(MINSK):
            return False
        return active_status(self.portal_status)


def norm(value: str) -> str:
    return " ".join(value.casefold().replace("ё", "е").split())


def active_status(value: str) -> bool:
    return bool(
        re.match(
            r"^(?:идет )?(?:прием|подача) (?:ценовых )?(?:предложени|заяв)|^активн|^объявлен",
            norm(value),
        )
    )


class Network:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.log = logging.getLogger(type(self).__name__)
        self.agents = cycle(random.sample(AGENTS, len(AGENTS)))

    async def pause(self) -> None:
        await asyncio.sleep(random.uniform(self.settings.min_delay, self.settings.max_delay))

    async def retry(self, action: Callable[[], Awaitable[T]]) -> T:
        for attempt in range(self.settings.retries + 1):
            await self.pause()
            try:
                return await action()
            except (httpx.TransportError, httpx.HTTPStatusError, BrowserError, TimeoutError) as exc:
                delay = min(60.0, 2.0 ** min(attempt, 6) + random.random())
                if isinstance(exc, httpx.HTTPStatusError):
                    if exc.response.status_code not in (408, 425, 429, 500, 502, 503, 504):
                        raise
                    after = exc.response.headers.get("retry-after", "")
                    if after.isdigit():
                        delay = max(delay, float(after))
                if attempt >= self.settings.retries:
                    raise
                self.log.warning(
                    "Сбой %s. Повтор %s через %.1f с", type(exc).__name__, attempt + 1, delay
                )
                await asyncio.sleep(delay)
        raise RuntimeError("Некорректное число повторов")


class BaseTenderParser(Network, ABC):
    portal: Portal
    host: str

    def __init__(
        self, settings: Settings | None = None, *, client: httpx.AsyncClient | None = None
    ) -> None:
        super().__init__(settings or Settings(archive_root=data_directory() / "archives"))
        self.http = client or httpx.AsyncClient(timeout=self.settings.timeout_seconds)
        self._own_client = client is None
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self.context: BrowserContext | None = None
        self.errors: list[str] = []

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        try:
            if self._browser:
                await self._browser.close()
        finally:
            if self._pw:
                await self._pw.stop()
            if self._own_client:
                await self.http.aclose()
            self.context = self._browser = self._pw = None

    async def new_page(self) -> Page:
        if not self.context:
            if not self._pw:
                self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(headless=True)
            self.context = await self._browser.new_context(
                locale="ru-RU", timezone_id="Europe/Minsk", user_agent=next(self.agents)
            )
            self.context.set_default_timeout(1000 * self.settings.timeout_seconds)
        return await self.context.new_page()

    async def copy_cookies(self) -> None:
        if self.context:
            for c in await self.context.cookies():
                if c["domain"].lstrip(".").endswith(self.host):
                    self.http.cookies.set(c["name"], c["value"], domain=c["domain"], path=c["path"])

    async def search_tenders(
        self,
        keywords: list[str],
        buyer_unps: list[str],
        buyer_names: list[str],
        only_active: bool = True,
        *,
        max_cards: int | None = None,
        match_keywords: bool = True,
    ) -> list[ParsedTender]:
        self.errors.clear()
        terms = [norm(k) for k in keywords if k.strip()]
        names = [norm(k) for k in buyer_names if k.strip()]
        unps = [k.strip() for k in buyer_unps if k.strip()]
        # Любой термин, любой заказчик. Пересечение проверяется по полной карточке.
        queries = (
            [("text", k) for k in terms]
            or [("unp", u) for u in unps] + [("buyer", n) for n in names]
            or [("text", "")]
        )
        found: dict[str, ParsedTender] = {}
        visited: set[str] = set()
        for field, value in dict.fromkeys(queries):
            try:

                async def run_query(f: str = field, v: str = value) -> list[str]:
                    return await self.search_urls(f, v, only_active)

                urls = await self.retry(run_query)
            except Exception as exc:
                self.report("поиск", exc)
                continue
            for url in urls:
                if url in visited:
                    continue
                if max_cards is not None and len(visited) >= max_cards:
                    break
                visited.add(url)
                try:
                    card = await self.fetch_tender_details(url)
                except Exception as exc:
                    self.report("карточка", exc)
                    continue
                if only_active and not card.active:
                    continue
                if match_keywords and terms and not any(k in card.searchable for k in terms):
                    continue
                if (
                    (unps or names)
                    and card.buyer_unp not in unps
                    and not any(n in norm(card.buyer_name) for n in names)
                ):
                    continue
                found[card.external_id] = card
        if self.errors and not found:
            raise PortalError(self.errors[0])
        return list(found.values())

    def report(self, stage: str, exc: Exception) -> None:
        detail = str(exc) if isinstance(exc, PortalError) else type(exc).__name__
        if isinstance(exc, BrowserError):
            code = re.search(r"net::ERR_[A-Z_]+", str(exc))
            if code:
                detail = code[0]
            elif "Executable doesn't exist" in str(exc):
                detail = "Установите Chromium через playwright install chromium --only-shell"
        elif isinstance(exc, httpx.HTTPStatusError):
            detail = f"HTTP {exc.response.status_code}"
        message = f"{self.portal.value} / {stage}: {detail[:300]}"
        self.log.warning(message)
        self.errors.append(message)

    @abstractmethod
    async def search_urls(self, field: str, value: str, only_active: bool) -> list[str]:
        """Вернуть ссылки по одному условию, обойдя страницы выдачи."""

    @abstractmethod
    async def fetch_tender_details(self, tender_url: str) -> ParsedTender:
        """Получить полную карточку или сообщить о незавершённой загрузке."""
