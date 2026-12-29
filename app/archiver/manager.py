"""Потоковая загрузка, проверка и публикация полного комплекта документов."""

import asyncio
import hashlib
import html
import re
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import IO
from urllib.parse import unquote_to_bytes, urljoin

import httpx

from app.core.config import MINSK, ArchiveMode, Settings
from app.database.models import TenderDocument
from app.database.schemas import Priced
from app.database.types import DownloadState
from app.parsers.base import (
    Network,
    ParsedDocLink,
    ParsedLot,
    ParsedTender,
    PortalError,
    public_url,
)


class ArchiveError(RuntimeError):
    """Архив не опубликован."""


def safe_name(raw: str, limit: int = 110) -> str:
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*\u202a-\u202e\u2066-\u2069]', "_", raw).strip(" .")
    if re.fullmatch(r"(?i)(?:con|prn|aux|nul|com[1-9]|lpt[1-9]|conin\$|conout\$)(?:\..*)?", name):
        name = "_" + name
    if len(name) > limit:
        ext = Path(name).suffix[:15]
        name = name[: limit - len(ext)].rstrip(" .") + ext
    return name.rstrip(" .") or "document"


def original_name(headers: httpx.Headers, fallback: str) -> str:
    raw = next((v for k, v in headers.raw if k.lower() == b"content-disposition"), b"")
    try:
        value = raw.decode("utf8")
    except UnicodeDecodeError:
        value = raw.decode("cp1251", errors="replace")
    encoded = re.search(r"""filename\*\s*=\s*"?([^']*)'[^']*'([^";]+)""", value, re.I)
    if encoded:
        charset = encoded[1].casefold() or "utf-8"
        if charset in ("utf-8", "utf8", "windows-1251", "cp1251", "iso-8859-1"):
            return unquote_to_bytes(encoded[2].strip()).decode(charset, errors="replace")
    plain = re.search(r'filename\s*=\s*(?:"([^"]+)"|([^;]+))', value, re.I)
    if plain:
        name = (plain[1] or plain[2]).strip()
        if re.search("%[0-9a-f]{2}", name, re.I):
            return unquote_to_bytes(name).decode("utf8", errors="replace")
        return name
    return fallback


def short_buyer(name: str) -> str:
    quoted = re.findall(r'[«"]([^»"]+)[»"]', name)
    if len(name) > 48 and quoted:
        name = quoted[-1]
    return safe_name(name, 48)


@dataclass(frozen=True)
class StoredFile:
    source_id: str
    name: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ArchiveResult:
    folder: Path | None
    archive: Path | None
    files: tuple[StoredFile, ...]

    def location(self, file: StoredFile) -> Path:
        if self.folder:
            return self.folder / file.name
        return Path(f"{self.archive}!/{file.name}")


def reserve_name(raw: str, used: set[str]) -> str:
    name = safe_name(raw)
    path = Path(name)
    index = 1
    while name.casefold() in used:
        index += 1
        name = f"{path.stem} ({index}){path.suffix}"
    used.add(name.casefold())
    return name


def human_date(value: datetime | None) -> str:
    return value.astimezone(MINSK).strftime("%d.%m.%Y %H:%M:%S") + " (Минск)" if value else "—"


def passport(folder: Path, t: ParsedTender, files: list[StoredFile]) -> None:
    def cost(obj: Priced) -> str:
        amount = obj.amount
        return (
            f"{amount:,.2f} {obj.currency}".replace(",", " ").replace(".", ",")
            if amount is not None
            else "—"
        )

    fields = [
        ("Портал", t.portal.name),
        ("Номер закупки", t.external_id),
        ("Заказчик", t.buyer_name),
        ("УНП", t.buyer_unp),
        ("Контакты", t.contacts),
        ("Процедура", t.procedure),
        ("Статус", t.portal_status),
        ("Бюджет", cost(t)),
        ("Опубликовано", human_date(t.published_at)),
        ("Подать до", human_date(t.submission_deadline)),
        ("Торги", human_date(t.auction_at)),
        ("Разъяснения до", human_date(t.clarification_deadline)),
    ]
    columns = [
        "Лот",
        "Предмет",
        "ОКРБ",
        "Количество",
        "Ед.",
        "Стоимость",
        "Место поставки",
        "Сроки",
    ]

    def lot_order(lot: ParsedLot) -> tuple[int, str, int]:
        return (
            int(lot.lot_number) if lot.lot_number.isdigit() else 0,
            lot.lot_number,
            lot.position,
        )

    rows = [
        [
            lot.lot_number,
            lot.name,
            lot.okrb_code,
            str(lot.quantity) if lot.quantity is not None else None,
            lot.unit,
            cost(lot),
            lot.delivery_place,
            lot.delivery_terms,
        ]
        for lot in sorted(t.lots, key=lot_order)
    ]
    lines = [
        t.title,
        t.url,
        "",
        *(f"{key}: {value or '—'}" for key, value in fields),
        "",
        "ЛОТЫ",
        " | ".join(columns),
        *(" | ".join(x or "—" for x in row) for row in rows),
        "",
        "ДОКУМЕНТЫ",
        *(f"{item.name} ({item.size} байт)" for item in files),
    ]
    if not files:
        lines.append("Вложений нет")
    (folder / "PASSPORT_TENDERA.txt").write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    esc = html.escape
    info = "".join(f"<dt>{esc(k)}</dt><dd>{esc(v or '—')}</dd>" for k, v in fields)
    head = "".join(f"<th>{esc(k)}</th>" for k in columns)
    body = "".join(
        "<tr>" + "".join(f"<td>{esc(v or '—')}</td>" for v in row) + "</tr>" for row in rows
    )
    docs = "".join(f"<li>{esc(item.name)} <small>{item.size:,} байт</small></li>" for item in files)
    page = f"""<!doctype html><html lang="ru"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
    <title>Закупка {esc(t.external_id)}</title>
    <style>body{{margin:4vw auto;padding:0 4vw;max-width:1080px;font:16px/1.5 'Segoe UI',sans-serif;color:#142c40;overflow-wrap:anywhere}}
    header{{border-top:5px solid #08786e;padding-top:1rem}}h1{{line-height:1.15;font-size:1.8rem}}
    dl{{display:grid;grid-template-columns: minmax(110px,22%) 1fr}}dt,dd,td,th{{padding:8px;margin:0;border-bottom:1px solid #d6e0e7}}
    dt,small{{color:#536b7d}}dd{{font-weight:600}}table{{border-collapse:collapse;width:100%;font-size:14px}}
    th{{background:#174357;color:white;text-align:left}}td{{vertical-align:top}}tr:nth-child(even){{background:#f0f7f7}}
    a,h2{{color:#006d65}}section{{overflow-x:auto}}li{{margin:6px 0}}@media print{{body{{font-size:11pt}}}}</style>
    <header>{t.portal.name} / {esc(t.external_id)}<h1>{esc(t.title)}</h1>
    <a href="{esc(public_url(t.url))}" rel="noreferrer">Открыть карточку закупки ↗</a></header>
    <dl>{info}</dl><h2>Лоты · {len(rows)}</h2><section><table><thead><tr>{head}</tr></thead>
    <tbody>{body}</tbody></table></section><h2>Документы · {len(files)}</h2>
    <ul>{docs or "<li>Вложений нет</li>"}</ul></html>"""
    (folder / "PASSPORT_TENDERA.html").write_text(page, encoding="utf8")


def reuse_file(old: TenderDocument, target: Path, max_bytes: int) -> str | None:
    if old.state != DownloadState.DOWNLOADED or not old.local_path or not old.sha256:
        return None

    def copy(stream: IO[bytes]) -> None:
        with target.open("wb") as out:
            while chunk := stream.read(131072):
                if out.tell() + len(chunk) > max_bytes:
                    raise ArchiveError("Превышен размер файла")
                out.write(chunk)

    try:
        location = Path(old.local_path).as_posix()
        if "!/" in location:
            path, member = location.rsplit("!/", 1)
            with zipfile.ZipFile(path) as src, src.open(member) as inner:
                copy(inner)
            name = member
        else:
            with Path(old.local_path).open("rb") as src_file:
                copy(src_file)
            name = Path(old.local_path).name
        with target.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() == old.sha256:
                return name
    except (OSError, KeyError, zipfile.BadZipFile):
        return None
    return None


class TenderArchiver(Network):
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        super().__init__(settings)
        self.client = client

    async def _download(
        self, http: httpx.AsyncClient, link: ParsedDocLink, tmp: Path, referer: str
    ) -> tuple[str, str, int]:
        url = link.url
        headers = {"User-Agent": next(self.agents), "Referer": referer.split("#")[0]}
        for _ in range(6):
            async with http.stream(
                "GET",
                public_url(url),
                headers=headers,
                follow_redirects=False,
                timeout=self.settings.timeout_seconds,
            ) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["location"])
                    continue
                response.raise_for_status()
                mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
                if response.status_code != 200 or mime in (
                    "text/html",
                    "application/json",
                    "application/xhtml+xml",
                ):
                    raise ArchiveError("Вместо документа получена страница или неполный ответ")
                if (
                    int(response.headers.get("content-length", "0"))
                    > self.settings.max_download_bytes
                ):
                    raise ArchiveError("Вложение превышает ограничение размера")
                size = 0
                digest = hashlib.sha256()
                with tmp.open("wb") as out:
                    async for chunk in response.aiter_bytes(131072):
                        if not size and re.match(
                            rb"\s*(?:\xef\xbb\xbf)?\s*<(?:!doctype html|html|head|body)",
                            chunk,
                            re.I,
                        ):
                            raise ArchiveError("Сервер вернул HTML вместо документа")
                        size += len(chunk)
                        if size > self.settings.max_download_bytes:
                            raise ArchiveError("Вложение превышает ограничение размера")
                        digest.update(chunk)
                        await asyncio.to_thread(out.write, chunk)
                if not size:
                    raise ArchiveError("Пустое вложение")
                return original_name(response.headers, link.filename), digest.hexdigest(), size
        raise PortalError("Слишком много перенаправлений файла")

    @staticmethod
    def make_zip(folder: Path, target: Path) -> None:
        with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for item in sorted(folder.iterdir()):
                z.write(item, item.name)
        with zipfile.ZipFile(target) as z:
            if z.testzip() is not None:
                raise ArchiveError("Ошибка проверки ZIP")

    async def archive(
        self, tender: ParsedTender, previous: tuple[TenderDocument, ...] = ()
    ) -> ArchiveResult:
        if self.client:
            return await self._build(self.client, tender, previous)
        async with httpx.AsyncClient() as client:
            return await self._build(client, tender, previous)

    async def _build(
        self, http: httpx.AsyncClient, t: ParsedTender, previous: tuple[TenderDocument, ...]
    ) -> ArchiveResult:
        root = self.settings.archive_root / datetime.now(MINSK).date().isoformat()
        root.mkdir(parents=True, exist_ok=True)
        stem = f"{t.portal.name}_{safe_name(t.external_id, 42)}_{short_buyer(t.buyer_name)}"
        used = {"passport_tendera.txt", "passport_tendera.html", "analysis.html", "analysis.json"}
        reuse = {x.source_id: x for x in previous}
        files: list[StoredFile] = []
        with tempfile.TemporaryDirectory(dir=root, prefix=".work-") as work:
            scratch = Path(work)
            folder = scratch / "files"
            folder.mkdir()
            tmp = scratch / "download"
            for link in t.documents:
                old = reuse.get(link.source_id)
                cached = None
                if old and (old.url, old.source_version, old.filename) == (
                    link.url,
                    link.source_version,
                    link.filename,
                ):
                    cached = await asyncio.to_thread(
                        reuse_file, old, tmp, self.settings.max_download_bytes
                    )
                if cached and old and old.sha256:
                    raw, sha, size = cached, old.sha256, tmp.stat().st_size
                else:

                    async def download(doc: ParsedDocLink = link) -> tuple[str, str, int]:
                        return await self._download(http, doc, tmp, t.url)

                    raw, sha, size = await self.retry(download)
                name = reserve_name(raw, used)
                tmp.rename(folder / name)
                files.append(StoredFile(link.source_id, name, size, sha))
            await asyncio.to_thread(passport, folder, t, files)
            mode = self.settings.archive_mode
            packed = scratch / "result.zip"
            if mode != ArchiveMode.ONLY_FOLDER:
                await asyncio.to_thread(self.make_zip, folder, packed)
            name = stem
            index = 1
            while (root / name).exists() or (root / (name + ".zip")).exists():
                index += 1
                name = f"{stem} ({index})"
            destination = root / name if mode != ArchiveMode.ONLY_ZIP else None
            archive = root / (name + ".zip") if mode != ArchiveMode.ONLY_FOLDER else None
            if destination:
                folder.rename(destination)
            try:
                if archive:
                    packed.rename(archive)
            except OSError:
                if destination:
                    destination.rename(folder)
                raise
            return ArchiveResult(destination, archive, tuple(files))
