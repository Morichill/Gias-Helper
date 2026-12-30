"""Атомарная запись экспортов и локальных черновиков."""

from pathlib import Path
from typing import Generic, TypeVar

from pydantic import BaseModel
from PySide6.QtCore import QIODevice, QLockFile, QSaveFile

Draft = TypeVar("Draft", bound=BaseModel)


def atomic_write(path: Path, content: bytes) -> None:
    file = QSaveFile(str(path))
    if not file.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError(file.errorString())
    if file.write(content) != len(content):
        file.cancelWriting()
        raise OSError(file.errorString())
    if not file.commit():
        raise OSError(file.errorString())


class JsonDraftStore(Generic[Draft]):
    def __init__(self, path: Path, model: type[Draft]) -> None:
        self.path = path
        self.model = model
        self._baseline: bytes | None = None

    def _read_bytes(self) -> bytes | None:
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return None

    def read(self) -> Draft | None:
        self._baseline = self._read_bytes()
        return self.model.model_validate_json(self._baseline) if self._baseline is not None else None

    def write(self, draft: Draft) -> None:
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
