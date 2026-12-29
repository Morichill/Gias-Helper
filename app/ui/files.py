"""Атомарная запись экспортов и локальных черновиков."""

from pathlib import Path

from PySide6.QtCore import QIODevice, QSaveFile


def atomic_write(path: Path, content: bytes) -> None:
    file = QSaveFile(str(path))
    if not file.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError(file.errorString())
    if file.write(content) != len(content):
        file.cancelWriting()
        raise OSError(file.errorString())
    if not file.commit():
        raise OSError(file.errorString())
