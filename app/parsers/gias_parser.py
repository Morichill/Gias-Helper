"""ГИАС. Форма реестра, JSON публичных запросов и резервное чтение таблиц."""

import re
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from playwright.async_api import Page, Response
from playwright.async_api import TimeoutError as PlaywrightTimeout
from pydantic import ValidationError

from app.core.config import GIAS_URL, MINSK
from app.database.types import Portal

from .base import (
    BaseTenderParser,
    IncompleteCard,
    ParsedDocLink,
    ParsedLot,
    ParsedTender,
    PortalError,
    public_url,
)
from .html import attachments, date, document, html_card

REGISTRY = GIAS_URL + "purchase/current"
REGIONS = {
    1: "Брестская обл.",
    2: "Витебская обл.",
    3: "Гомельская обл.",
    4: "Гродненская обл.",
    5: "Минская обл.",
    6: "Могилевская обл.",
    7: "г. Минск",
}
CURRENCIES = {"933": "BYN", "643": "RUB", "840": "USD", "978": "EUR"}
CARD_LINK = 'tbody a[href*="/purchase/current/"]'
RESULT = CARD_LINK + ", .ant-empty, .ant-table-placeholder"


def gias_card(payload: dict[str, Any], url: str, soup: BeautifulSoup) -> ParsedTender:
    org = payload.get("organizator") or {}
    if not payload.get("lots") or "links" not in payload or not org.get("name"):
        raise IncompleteCard("В ответе ГИАС отсутствуют лоты, документы или заказчик")
    code = str(payload.get("codeCurrencyToEtp") or "933")
    currency = CURRENCIES.get(code, code)
    positions: Counter[str] = Counter()
    lots = []
    times = []
    for item in payload["lots"]:
        key = str(item["lotNumber"])
        positions[key] += 1
        if trading := date(item.get("tradeDateTime")):
            times.append(trading)
        unit = item.get("unit")
        codes = item.get("codeOKPB")
        period = [date(item.get(k)) for k in ("deliveryLotDateFrom", "deliveryLotDateTo")]
        lots.append(
            ParsedLot.model_validate(
                dict(
                    lot_number=key,
                    position=positions[key],
                    name=item["titleLot"],
                    quantity=item.get("volume"),
                    unit=unit.get("name") if isinstance(unit, dict) else unit,
                    okrb_code=", ".join(map(str, codes)) if isinstance(codes, list) else codes,
                    amount=item.get("price"),
                    currency=currency,
                    delivery_place=item.get("deliveryLot"),
                    delivery_terms=" — ".join(
                        t.astimezone(MINSK).strftime("%d.%m.%Y") for t in period if t
                    )
                    or None,
                )
            )
        )
    docs: dict[str, ParsedDocLink] = {}

    def add_links(obj: Any) -> None:
        if isinstance(obj, list):
            for entry in obj:
                add_links(entry)
        elif isinstance(obj, dict):
            if obj.get("link"):
                link = urljoin(url, obj["link"])
                docs[link] = document(
                    link, obj.get("name") or "", str(obj.get("dtUpdate") or "") or None
                )
            for k in ("links", "document", "documents", "files", "attachments"):
                if obj.get(k):
                    add_links(obj[k])

    for key in ("links", "events", "requests", "lots", "contracts", "oneSourcePurchase"):
        add_links(payload.get(key))
    for link, doc in attachments(soup, url).items():
        docs.setdefault(link, doc)
    total = payload.get("sumLot")
    return ParsedTender.model_validate(
        dict(
            portal=Portal.GIAS,
            external_id=str(payload["publicPurchaseNumber"]),
            title=payload["title"],
            buyer_name=org["name"],
            buyer_unp=org.get("unp") or None,
            contacts=payload.get("contactOrganizer"),
            procedure=payload.get("tenderFormName"),
            portal_status=payload["stateName"],
            amount=total.get("sumLot") if isinstance(total, dict) else total,
            currency=currency,
            region=REGIONS.get(int(payload.get("region") or 0)),
            description=payload.get("notes"),
            published_at=date(payload.get("public_datetime") or payload.get("dtCreate")),
            source_updated_at=date(
                payload.get("last_update_public_datetime") or payload.get("dtUpdate")
            ),
            submission_deadline=date(payload.get("requestDate")),
            auction_at=min(times, default=None),
            clarification_deadline=date(payload.get("clarificationDeadline")),
            url=url,
            lots=lots,
            documents=list(docs.values()),
        )
    )


async def json_response(response: Response) -> dict[str, Any]:
    if response.status >= 500 or response.status in (408, 429):
        raise TimeoutError(f"ГИАС HTTP {response.status}")
    if not response.ok:
        raise PortalError(f"ГИАС HTTP {response.status}")
    try:
        body = await response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


class GiasParser(BaseTenderParser):
    portal = Portal.GIAS
    host = "gias.by"

    async def search_urls(self, field: str, value: str, only_active: bool) -> list[str]:
        page = await self.new_page()
        try:
            return await self._registry(page, field, value, only_active)
        finally:
            await page.close()

    async def _registry(self, page: Page, field: str, value: str, only_active: bool) -> list[str]:
        seen: list[Response] = []

        def capture(response: Response) -> None:
            if response.request.resource_type in ("xhr", "fetch") and urlsplit(
                response.url
            ).path.endswith("/search/purchases"):
                seen.append(response)

        page.on("response", capture)
        await page.goto(REGISTRY, wait_until="domcontentloaded")
        await page.locator(RESULT).first.wait_for()

        async def change(action: Callable[[], Awaitable[None]]) -> None:
            before = await page.locator(CARD_LINK).evaluate_all("els=>els.map(e=>e.href)")
            seen.clear()
            try:
                async with page.expect_response(
                    lambda r: urlsplit(r.url).path.endswith("/search/purchases"),
                    timeout=min(12000, self.settings.timeout_seconds * 1000),
                ):
                    await action()
            except PlaywrightTimeout:
                # После смены адреса API не принимаем старую таблицу за новый ответ.
                await page.wait_for_function(
                    """([sel,old]) => document.querySelector('.ant-empty,.ant-table-placeholder')
                    || (document.querySelector(sel) && JSON.stringify([...document.querySelectorAll(sel)].map(e=>e.href)) !== JSON.stringify(old))""",
                    arg=[CARD_LINK, before],
                )
            await page.locator(".ant-spin-spinning").first.wait_for(state="hidden")
            await page.locator(RESULT).first.wait_for()

        if only_active:
            expand = page.get_by_text(re.compile("^Расширенн?ый поиск")).first
            if await expand.is_visible():
                await expand.click()
            status = (
                page.locator("label[for=purchaseState]")
                .locator("../..")
                .locator(".ant-select-selection")
                .first
            )
            if await status.is_visible():
                await status.click()
                choice = (
                    page.locator(".ant-select-dropdown:visible li")
                    .filter(has_text="Подача предложений")
                    .first
                )
                await change(choice.click)
                await page.keyboard.press("Escape")
        if value:
            if field == "buyer":
                await (
                    page.locator("th")
                    .filter(has_text="Наименование заказчика")
                    .locator("i.anticon-filter")
                    .first.click()
                )
                popup = page.locator(".ant-dropdown:visible").first
                await popup.locator("input").first.fill(value)
                button = popup.get_by_role("button", name="Поиск").first
            else:
                # На ГИАС общий поиск индексирует также УНП.
                entry = page.locator("#contextTextSearch, input[placeholder='Поиск']:visible").first
                await entry.fill(value)
                button = page.locator("button.ant-input-search-button").first
            await change(button.click)
        output: dict[str, None] = {}
        for index in range(self.settings.max_pages):
            payload = await json_response(seen[-1]) if seen else {}
            rows = payload.get("content")
            urls = []
            if isinstance(rows, list) and all(
                isinstance(r, dict) and r.get("purchaseGiasId") for r in rows
            ):
                urls = [REGISTRY + "/" + r["purchaseGiasId"] for r in rows]
            else:
                urls = await page.locator(CARD_LINK).evaluate_all("els=>els.map(e=>e.href)")
            if not urls:
                if (
                    rows == []
                    or await page.locator(".ant-empty,.ant-table-placeholder").first.is_visible()
                ):
                    break
                raise PortalError("Не распознана таблица ГИАС")
            if all(link in output for link in urls):
                raise PortalError("ГИАС повторил предыдущую страницу")
            output.update(dict.fromkeys(urls))
            if payload.get("totalPages") is not None and index + 1 >= int(payload["totalPages"]):
                break
            nxt = page.locator(
                ".ant-pagination-next:not(.ant-pagination-disabled):not([aria-disabled=true])"
            ).first
            if not await nxt.is_visible():
                if int(payload.get("totalPages", 0)) > index + 1:
                    raise PortalError("ГИАС не отобразил кнопку следующей страницы")
                break
            if index + 1 == self.settings.max_pages:
                self.report("поиск", PortalError("Достигнут предел страниц. Уточните фильтр"))
                break
            await self.pause()
            await change(nxt.click)
        return list(output)

    async def fetch_tender_details(self, tender_url: str) -> ParsedTender:
        public_url(tender_url, (self.host,))
        key = urlsplit(tender_url).fragment.rstrip("/").split("/")[-1]

        async def fetch() -> ParsedTender:
            page = await self.new_page()
            responses: list[Response] = []

            def capture(response: Response) -> None:
                if response.request.resource_type in ("xhr", "fetch") and urlsplit(
                    response.url
                ).path.endswith("/purchase/" + key):
                    responses.append(response)

            page.on("response", capture)
            try:
                await page.goto(tender_url, wait_until="domcontentloaded")
                await page.locator(".ant-form-item-control strong, table tbody tr").first.wait_for()
                await page.locator(".ant-spin-spinning").first.wait_for(state="hidden")
                soup = BeautifulSoup(await page.content(), "lxml")
                if responses:
                    body = await json_response(responses[-1])
                    if body.get("purchaseGiasId") == key and "lots" in body and "links" in body:
                        try:
                            return gias_card(body, tender_url, soup)
                        except (KeyError, TypeError, ValidationError, IncompleteCard) as exc:
                            self.log.warning(
                                "Изменился формат ГИАС (%s). Читаю DOM", type(exc).__name__
                            )
                return html_card(soup, self.portal, tender_url)
            finally:
                await page.close()

        return await self.retry(fetch)
