"""Файлы для подачи заявки и архив из проверенных исходных копий."""

import hashlib
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from stat import S_ISREG
from tempfile import NamedTemporaryFile
from typing import IO
from zipfile import ZIP_DEFLATED, ZipFile

from pydantic import Field, field_validator

from app.database.schemas import Input

MAX_FILES = 80
MAX_BYTES = 192 * 1024**2
CHUNK = 1024**2


def valid_filename(value: str) -> str:
    if (
        not value.strip() or value != value.strip()
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', value) or value.endswith(".")
        or re.fullmatch(r"(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", value.split(".", 1)[0], re.I)
    ):
        raise ValueError("Имя файла должно подходить для Windows и Linux.")
    return value


class BidFile(Input):
    path: str = Field(min_length=1, max_length=4096)
    name: str = Field(min_length=1, max_length=255)
    size: int = Field(ge=1, le=MAX_BYTES)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    revision: int = Field(ge=1)

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        return valid_filename(value)


def digest_file(path: Path, size: int, output: IO[bytes] | None = None) -> str:
    digest = hashlib.sha256()
    remaining = size
    if not path.is_file():
        raise OSError("Файл отсутствует или недоступен.")
    with path.open("rb") as stream:
        status = os.fstat(stream.fileno())
        if not S_ISREG(status.st_mode) or status.st_size != size:
            raise OSError("Размер файла изменился.")
        while remaining:
            part = stream.read(min(CHUNK, remaining))
            if not part:
                raise OSError("Файл изменился во время чтения.")
            remaining -= len(part)
            digest.update(part)
            if output is not None:
                output.write(part)
        if stream.read(1):
            raise OSError("Файл изменился во время чтения.")
    return digest.hexdigest()


def capture_file(path: Path, revision: int) -> BidFile:
    original = path.resolve(strict=True)
    name = valid_filename(original.name)
    size = original.stat().st_size
    if not 1 <= size <= MAX_BYTES:
        raise ValueError("Выберите непустой файл размером до 192 МиБ.")
    return BidFile(path=str(original), name=name, size=size, sha256=digest_file(original, size), revision=revision)


def validate_files(files: tuple[BidFile, ...]) -> None:
    if len(files) > MAX_FILES or sum(f.size for f in files) > MAX_BYTES:
        raise ValueError("В пакет входит до 80 файлов общим объёмом до 192 МиБ.")
    names = {f.name.casefold() for f in files}
    if len(names) != len(files):
        raise ValueError("В пакете не может быть файлов с одинаковыми именами. Уточните названия.")
    if any(not Path(f.path).is_absolute() for f in files):
        raise ValueError("У файла должен быть полный путь.")


def add_files(current: tuple[BidFile, ...], paths: Iterable[Path], revision: int) -> tuple[BidFile, ...]:
    sources = {Path(file.path).resolve(): file for file in current}
    for path in paths:
        item = capture_file(path, revision)
        sources[Path(item.path)] = item
        validate_files(tuple(sources.values()))
    return tuple(sources.values())


@dataclass(frozen=True)
class FileReview:
    file: BidFile
    issue: str

    @property
    def ready(self) -> bool:
        return not self.issue


def review_files(files: tuple[BidFile, ...], current_revision: int) -> tuple[FileReview, ...]:
    results = []
    for file in files:
        if file.revision != current_revision:
            issue = "Сверьте с новой редакцией"
        else:
            try:
                current = digest_file(Path(file.path), file.size)
                issue = "" if current == file.sha256 else "Изменилось содержимое"
            except OSError:
                issue = "Файл изменён или недоступен"
        results.append(FileReview(file, issue))
    return tuple(results)


def write_bid_zip(path: Path, files: tuple[BidFile, ...], revision: int) -> None:
    """Сохранить архив только после проверки всех байтов в процессе записи."""
    validate_files(files)
    if not files:
        raise ValueError("Добавьте хотя бы один файл.")
    destination = path.resolve()
    if any(Path(f.path).resolve() == destination for f in files):
        raise ValueError("Выберите другое имя архива, чтобы сохранить исходный файл.")
    with NamedTemporaryFile(prefix=".bid-", suffix=".zip", dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
    try:
        with ZipFile(pending, "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
            for file in files:
                if file.revision != revision:
                    raise ValueError(f"{file.name} · сверьте с новой редакцией и подтвердите файл.")
                try:
                    with archive.open(file.name, "w") as entry:
                        checksum = digest_file(Path(file.path), file.size, entry)
                except OSError as exc:
                    raise OSError(f"{file.name} · {exc}") from exc
                if checksum != file.sha256:
                    raise ValueError(f"{file.name} · содержимое изменилось. Проверьте и подтвердите файл.")
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)
