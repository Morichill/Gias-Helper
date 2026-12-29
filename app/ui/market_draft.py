"""Автосохранение последнего исследования в каталоге данных приложения."""

from pathlib import Path

from PySide6.QtCore import QLockFile

from app.core.market import MarketSource
from app.database.schemas import Input

from .files import atomic_write


class MarketDraft(Input):
    subject: str = ""
    quantity: str = ""
    unit: str = ""
    sources: tuple[MarketSource, ...] = ()


class DraftStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._baseline: bytes | None = None

    def _read_bytes(self) -> bytes | None:
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return None

    def read(self) -> MarketDraft | None:
        self._baseline = self._read_bytes()
        return MarketDraft.model_validate_json(self._baseline) if self._baseline is not None else None

    def write(self, draft: MarketDraft) -> None:
        lock = QLockFile(str(self.path) + ".lock")
        if not lock.tryLock(0):
            raise OSError("Черновик сейчас сохраняется в другом окне.")
        try:
            if self._read_bytes() != self._baseline:
                raise OSError("Черновик изменился в другом окне.")
            data = draft.model_dump_json().encode("utf-8")
            if data != self._baseline:
                atomic_write(self.path, data)
                self._baseline = data
        finally:
            lock.unlock()
