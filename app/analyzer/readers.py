"""Чтение вложений из каталогов, ZIP и RAR без распаковки имён из архива на диск."""

import hashlib
import io
import os
import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import rarfile

from .models import Block, Source
from .ocr import recognize, recognize_image

MIB = 1024**2
MAX_FILE = 64 * MIB
MAX_TOTAL = 384 * MIB
MAX_FILES = 300
MAX_CHARS = 12_000_000
SKIP = {"passport_tendera.txt", "passport_tendera.html", "analysis.html", "analysis.json"}


@dataclass(frozen=True)
class InputFile:
    name: str
    path: Path
    member: str = ""
    digest: str = ""

    def read(self) -> bytes:
        if self.member:
            with zipfile.ZipFile(self.path) as z:
                info = z.getinfo(self.member)
                if info.file_size > MAX_FILE:
                    raise ValueError("Размер документа превышает 64 МиБ")
                data = z.read(info)
        else:
            if self.path.stat().st_size > MAX_FILE:
                raise ValueError("Размер документа превышает 64 МиБ")
            data = self.path.read_bytes()
        if self.digest and hashlib.sha256(data).hexdigest() != self.digest:
            raise ValueError("SHA-256 отличается от сохранённой копии")
        return data


def inputs(path: Path) -> list[InputFile]:
    if path.is_dir():
        return [
            InputFile(f.name, f)
            for f in sorted(path.iterdir())
            if f.is_file() and not f.is_symlink() and f.name.lower() not in SKIP
        ]
    if path.suffix.casefold() == ".zip":
        with zipfile.ZipFile(path) as archive:
            members = [
                i.filename
                for i in archive.infolist()
                if not i.is_dir() and Path(i.filename).name.lower() not in SKIP
            ]
            if len(set(members)) != len(members):
                raise ValueError("В ZIP повторяются имена документов")
            return [InputFile(n, path, n) for n in members]
    return [InputFile(path.name, path)]


def clean(text: str) -> str:
    return " ".join(text.replace("\u00ad", "").replace("\u200b", "").split())


def office_limit(data: bytes) -> None:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if (
            len(archive.infolist()) > 8000
            or sum(i.file_size for i in archive.infolist()) > 192 * MIB
        ):
            raise ValueError("Превышен лимит распаковки Office")


def _word(container: Any, prefix: str = "") -> Iterator[Block]:
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    p = table = 0
    for element in container.iter_inner_content():
        if isinstance(element, Paragraph):
            p += 1
            if line := clean(element.text):
                yield Block(location=f"{prefix}абз. {p}", text=line)
        elif isinstance(element, Table):
            table += 1
            for index, row in enumerate(element.rows, 1):
                cells = []
                seen = set()
                for cell in row.cells:
                    if cell._tc in seen:
                        continue
                    seen.add(cell._tc)
                    cells.append(clean(cell.text))
                    if cell.tables:
                        for nested in _word(cell, f"{prefix}табл. {table}, стр. {index} / "):
                            if "табл." in nested.location.split("/")[-1]:
                                yield nested
                if any(cells):
                    yield Block(
                        location=f"{prefix}табл. {table}, строка {index}", text=" | ".join(cells)
                    )


def word(data: bytes) -> Iterator[Block]:
    import docx

    office_limit(data)
    document = docx.Document(io.BytesIO(data))
    yield from _word(document)
    for index, section in enumerate(document.sections, 1):
        for label, container in (("верх", section.header), ("низ", section.footer)):
            if not container.is_linked_to_previous:
                yield from _word(container, f"колонтитул {index} ({label}), ")


def excel(data: bytes) -> Iterator[Block]:
    import openpyxl

    office_limit(data)
    book = openpyxl.load_workbook(
        io.BytesIO(data), read_only=True, data_only=True, keep_links=False
    )
    try:
        remaining = 500_000
        for sheet in book:
            if (sheet.max_column or 0) > 512 or (sheet.max_row or 0) > 100000:
                raise ValueError("Превышен лимит размера листа Excel")
            for number, row in enumerate(sheet.iter_rows(values_only=True), 1):
                remaining -= max(1, len(row))
                if remaining < 0:
                    raise ValueError("Превышен лимит ячеек Excel")
                cells = [clean(str(c)) if c is not None else "" for c in row]
                if any(cells):
                    yield Block(
                        location=f"{sheet.title}, строка {number}",
                        text=" | ".join(cells).rstrip(" |"),
                    )
    finally:
        book.close()


def pdf(data: bytes, source: Source, ocr: bool) -> Iterator[Block]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        raise ValueError("PDF защищён паролем")
    if len(reader.pages) > 500:
        raise ValueError("Более 500 страниц PDF")
    for number, page in enumerate(reader.pages, 1):
        location = f"стр. {number}"
        try:
            text = page.extract_text()
        except Exception:
            text = ""
        scanned = len(re.sub(r"\W", "", text)) < 18
        recognized = False
        if scanned and ocr:
            try:
                result = recognize(data, number - 1)
                if len(result.strip()) > len(text.strip()):
                    text = result
                    recognized = True
            except Exception as exc:
                source.issues.append(f"{location} · OCR недоступен ({type(exc).__name__})")
        if scanned and not recognized:
            source.issues.append(f"{location} · мало текста, проверьте изображение")
        if text.strip():
            yield Block(location=location, text=text.strip(), ocr=recognized)


def rar_backend() -> None:
    if os.name != "nt":
        return
    if bundled := os.getenv("RB_BUNDLED_7ZIP"):
        if Path(bundled).is_file():
            rarfile.SEVENZIP_TOOL = bundled
            rarfile.tool_setup(unrar=False, unar=False, bsdtar=False, sevenzip2=False)
            return
    root = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    for attr, exe in (
        ("UNRAR_TOOL", root / "WinRAR/UnRAR.exe"),
        ("SEVENZIP_TOOL", root / "7-Zip/7z.exe"),
    ):
        if exe.is_file():
            setattr(rarfile, attr, str(exe))


def local_text(data: bytes, ext: str) -> Iterator[Block]:
    """Читаем сохранённые публикации без выполнения кода и загрузки ресурсов."""
    if len(data) > 4 * MIB:
        raise ValueError("Публикация превышает 4 МиБ")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1251")
    if ext != ".txt":
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(text, "html.parser")
        for node in soup.select("script,style,noscript,nav"):
            node.decompose()
        for link in soup.select("a[href]"):
            href = str(link["href"])
            if re.match(r"https?://(?:www\.)?goszakupki\.by/", href, re.I):
                link.append(" " + href + " ")
        text = "\n".join(tag.get_text(" ", strip=True) for tag in soup.select("h1,h2,h3,p,li,tr"))
    for i, line in enumerate(text.splitlines(), 1):
        if line.strip():
            yield Block(text=line.strip(), location=f"абз. {i}")


class Reader:
    def __init__(self, ocr: bool = True, *, publications: bool = False) -> None:
        self.ocr = ocr
        self.publications = publications
        self.bytes_left = MAX_TOTAL
        self.files_left = MAX_FILES
        self.chars_left = MAX_CHARS

    def _read(self, name: str, parent: str, data: bytes, depth: int) -> Iterator[Source]:
        source = Source(name=name, parent=parent)
        self.bytes_left -= len(data)
        self.files_left -= 1
        try:
            if self.bytes_left < 0 or self.files_left < 0 or self.chars_left <= 0:
                raise ValueError("Превышен лимит комплекта")
            ext = Path(name).suffix.casefold()
            if ext in (".rar", ".zip"):
                if depth >= 3:
                    raise ValueError("Более трёх уровней вложенности")
                rar_backend()
                package: Any = (rarfile.RarFile if ext == ".rar" else zipfile.ZipFile)(
                    io.BytesIO(data)
                )
                with package:
                    count = 0
                    for member in package.infolist():
                        if member.is_dir() or Path(member.filename).name.lower() in SKIP:
                            continue
                        if self.files_left <= 0 or self.bytes_left <= 0 or self.chars_left <= 0:
                            raise ValueError("Превышен лимит комплекта")
                        nested = f"{name} / {member.filename}"
                        count += 1
                        if member.file_size > min(MAX_FILE, self.bytes_left):
                            self.files_left -= 1
                            yield Source(
                                name=nested,
                                parent=parent,
                                issues=["Вложение превышает лимит распаковки"],
                            )
                            continue
                        try:
                            with package.open(member) as stream:
                                payload = stream.read(member.file_size + 1)
                            if len(payload) != member.file_size:
                                raise ValueError("Некорректный размер вложения")
                        except Exception as exc:
                            self.files_left -= 1
                            yield Source(
                                name=nested,
                                parent=parent,
                                issues=[f"Не удалось прочитать вложение ({type(exc).__name__})"],
                            )
                            continue
                        yield from self._read(nested, parent, payload, depth + 1)
                    if count:
                        return
                    source.issues.append("Архив не содержит документов")
            else:
                blocks: Iterator[Block]
                if ext == ".docx":
                    blocks = word(data)
                elif ext == ".xlsx":
                    blocks = excel(data)
                elif ext == ".pdf":
                    blocks = pdf(data, source, self.ocr)
                elif self.publications and ext in {".txt", ".htm", ".html"}:
                    blocks = local_text(data, ext)
                elif self.publications and ext in {".png", ".jpg", ".jpeg"}:
                    if not self.ocr:
                        raise ValueError("Для скана включите распознавание текста")
                    text = recognize_image(data)
                    if not text.strip():
                        raise ValueError("Не удалось распознать текст скана")
                    blocks = iter([Block(text=text, location="скан", ocr=True)])
                else:
                    raise ValueError(f"Формат {ext} не поддерживается")
                for block in blocks:
                    self.chars_left -= len(block.text)
                    if self.chars_left < 0:
                        raise ValueError("Превышен лимит извлечённого текста")
                    source.blocks.append(block)
                if not source.blocks:
                    source.issues.append("Нет доступного текста")
        except Exception as exc:
            source.issues.append(
                str(exc)[:160]
                if isinstance(exc, ValueError)
                else f"Не удалось разобрать файл ({type(exc).__name__})"
            )
        yield source

    def load(self, files: list[InputFile]) -> list[Source]:
        result = []
        for entry in files:
            if self.files_left <= 0 or self.bytes_left <= 0 or self.chars_left <= 0:
                result.append(
                    Source(
                        name=entry.name,
                        parent=entry.name,
                        issues=["Лимит комплекта исчерпан, анализ неполный"],
                    )
                )
                break
            try:
                data = entry.read()
            except Exception as exc:
                self.files_left -= 1
                result.append(Source(name=entry.name, parent=entry.name, issues=[str(exc)[:160]]))
                continue
            result.extend(self._read(entry.name, entry.name, data, 0))
        return result
