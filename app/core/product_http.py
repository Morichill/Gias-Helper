"""Загрузка общедоступной карточки товара без исполнения её кода."""

import asyncio
import re
import socket
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address, ip_address
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

MAX_URL = 2048
MAX_PAGE = 4 * 1024 * 1024
MAX_REDIRECTS = 4
REDIRECTS = {301, 302, 303, 307, 308}
HTML_TYPES = {"text/html", "application/xhtml+xml"}
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
IP = IPv4Address | IPv6Address


@dataclass(frozen=True)
class ProductPage:
    url: str
    html: bytes
    encoding: str | None = None


def product_url(raw: str) -> str:
    value = raw.strip()
    if not value or len(value) > MAX_URL or "\\" in value or any(
        char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value
    ):
        raise ValueError("Вставьте одну полную публичную ссылку на товар.")
    try:
        parts = urlsplit(value)
        hostname = (parts.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
        port = parts.port
    except (ValueError, UnicodeError) as exc:
        raise ValueError("Не удалось прочитать адрес товара.") from exc
    labels = hostname.split(".")
    default_ports = {"https": 443, "http": 80}
    if (
        parts.scheme not in default_ports
        or parts.username is not None
        or port not in (None, default_ports[parts.scheme])
        or len(hostname) > 253
        or len(labels) < 2
        or not re.fullmatch(r"[a-z][a-z0-9-]*", labels[-1])
        or not all(DNS_LABEL.fullmatch(label) for label in labels)
    ):
        raise ValueError("Используйте публичный адрес сайта на HTTP или HTTPS.")
    return urlunsplit((parts.scheme, hostname, parts.path or "/", parts.query, ""))


def usable_address(address: IP) -> bool:
    if not address.is_global or address.is_multicast or address.is_reserved:
        return False
    if isinstance(address, IPv6Address):
        # Public DNS must not connect through v4 translation or transition addresses.
        return address.packed[0] & 0xE0 == 0x20 and address.sixtofour is None
    return True


async def public_addresses(url: str) -> list[IP]:
    parts = urlsplit(url)
    try:
        resolved = await asyncio.get_running_loop().getaddrinfo(
            parts.netloc, 443 if parts.scheme == "https" else 80,
            type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP,
        )
    except OSError as exc:
        raise ValueError("Сайт товара не найден в DNS.") from exc
    addresses = list(dict.fromkeys(ip_address(item[4][0]) for item in resolved))
    if not addresses or not all(usable_address(address) for address in addresses):
        raise ValueError("Ссылка ведёт на адрес, недоступный для публичного импорта.")
    return addresses


async def read_response(response: httpx.Response, url: str) -> ProductPage | str:
    if response.status_code in REDIRECTS:
        location = response.headers.get("location", "")
        if not location:
            raise ValueError("Сайт отправил перенаправление без адреса.")
        target = product_url(urljoin(url, location))
        if url.startswith("https:") and target.startswith("http:"):
            raise ValueError("Сайт перенаправил с HTTPS на незащищённый HTTP.")
        return target
    if response.status_code != 200:
        raise ValueError(f"Сайт не выдал карточку товара (HTTP {response.status_code}).")
    media_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type not in HTML_TYPES:
        raise ValueError("Ссылка должна открывать HTML-страницу товара.")
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise ValueError("Сайт не выдал HTML в запрошенном формате.")
    length = response.headers.get("content-length", "")
    if length.isascii() and length.isdecimal() and (
        len(length) > 12 or int(length) > MAX_PAGE
    ):
        raise ValueError("Страница товара слишком велика для импорта.")
    content = bytearray()
    async for chunk in response.aiter_raw(64 * 1024):
        if len(content) + len(chunk) > MAX_PAGE:
            raise ValueError("Страница товара слишком велика для импорта.")
        content.extend(chunk)
    return ProductPage(url, bytes(content), response.charset_encoding)


async def read_at_address(url: str, address: IP) -> ProductPage | str:
    target = httpx.URL(url)
    # Pin the TCP address to the vetted DNS answer. Certificate checks use the website host.
    async with httpx.AsyncClient(
        trust_env=False, follow_redirects=False, timeout=httpx.Timeout(8, connect=3),
    ) as client, client.stream(
        "GET", target.copy_with(host=str(address)),
        headers={
            "Host": target.raw_host.decode("ascii"),
            "Accept": "text/html, application/xhtml+xml",
            "Accept-Encoding": "identity",
            "Accept-Language": "ru,be;q=0.9,en;q=0.7",
            "User-Agent": "RB-Tender-Monitor/1.3 (product page import)",
        },
        extensions={"sni_hostname": target.host},
    ) as response:
        return await read_response(response, url)


async def download_product_page(raw: str) -> ProductPage:
    url = product_url(raw)
    seen: set[str] = set()
    try:
        async with asyncio.timeout(25):
            for _ in range(MAX_REDIRECTS + 1):
                if url in seen:
                    break
                seen.add(url)
                for address in (await public_addresses(url))[:4]:
                    try:
                        result = await read_at_address(url, address)
                        break
                    except (httpx.ConnectError, httpx.ConnectTimeout):
                        continue
                else:
                    raise ValueError("Не удалось подключиться к сайту товара.")
                if isinstance(result, ProductPage):
                    return result
                url = result
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise ValueError("Сайт не ответил вовремя. Можно вставить характеристики вручную.") from exc
    except httpx.HTTPError as exc:
        raise ValueError("Сайт прервал загрузку карточки товара.") from exc
    raise ValueError("Сайт перенаправляет слишком много раз.")
