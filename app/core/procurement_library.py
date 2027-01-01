"""Личная библиотека версий закупок. Открытие создаёт редактируемую копию."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.core.config import MINSK
from app.core.procurement import ProcurementDraft, load_procurement, price_total, review_line
from app.core.procurement_report import price_text
from app.database.types import utc_now

AUTO_HISTORY = 12
MAX_DRAFT_BYTES = 16 * 1024**2
MAX_NAME = 120


@dataclass(frozen=True)
class SavedProcurement:
    key: int
    title: str
    saved_at: datetime
    reason: str
    positions: int
    ready: int
    amount: str
    subjects: str

    @property
    def automatic(self) -> bool:
        return bool(self.reason)


def default_name(draft: ProcurementDraft) -> str:
    subjects = [line.spec.subject for line in draft.lines if line.spec.subject]
    if subjects:
        return subjects[0][:MAX_NAME]
    return "Закупка " + utc_now().astimezone(MINSK).strftime("%d.%m.%Y")


def valid_name(value: str) -> str:
    name = " ".join(value.split())
    if not name or len(name) > MAX_NAME:
        raise ValueError(f"Укажите название от 1 до {MAX_NAME} символов.")
    return name


class ProcurementLibrary:
    """Снимки отделены от автосохранения текущей работы и основной базы порталов."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=1.5)) as db, db:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS copies(
                        id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
                        saved_at TEXT NOT NULL, reason TEXT NOT NULL,
                        positions INTEGER NOT NULL, ready INTEGER NOT NULL,
                        amount TEXT NOT NULL, subjects TEXT NOT NULL, payload BLOB NOT NULL
                    )
                """)
                yield db
        except sqlite3.Error as exc:
            raise OSError("Библиотека недоступна. Закройте другие окна или проверьте место на диске.") from exc

    def entries(self) -> list[SavedProcurement]:
        if not self.path.is_file():
            return []
        with self._connect() as db:
            rows = db.execute("""
                SELECT id, title, saved_at, reason, positions, ready, amount, subjects
                FROM copies ORDER BY id DESC
            """)
            return [
                SavedProcurement(key, title, datetime.fromisoformat(saved), reason, count, ready, amount, subjects)
                for key, title, saved, reason, count, ready, amount, subjects in rows
            ]

    def save(self, draft: ProcurementDraft, name: str, *, reason: str = "") -> int:
        if not draft.lines:
            raise ValueError("Добавьте хотя бы одну позицию перед сохранением.")
        name = valid_name(name)
        data = draft.model_dump_json().encode("utf-8")
        if len(data) > MAX_DRAFT_BYTES:
            raise ValueError("Объём снимка превышает 16 МиБ. Сохраните закупку отдельным файлом.")
        reviews = [review_line(line) for line in draft.lines]
        results = [r.result for r in reviews if r.result is not None]
        total = "—"
        if results:
            total = price_text(price_total(results))
            if len(results) != len(reviews):
                total += " (часть)"
        subjects = "\n".join(line.spec.subject or (line.spec.source.title if line.spec.source else "Без названия")
                             for line in draft.lines)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if reason:
                previous = db.execute("SELECT id, payload FROM copies ORDER BY id DESC LIMIT 1").fetchone()
                if previous and previous[1] == data:
                    return int(previous[0])
            cursor = db.execute("""
                INSERT INTO copies(title, saved_at, reason, positions, ready, amount, subjects, payload)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (name, utc_now().isoformat(), reason, len(reviews), sum(r.ready for r in reviews),
                  total, subjects, data))
            if reason:
                db.execute("""
                    DELETE FROM copies WHERE id IN (
                        SELECT id FROM copies WHERE reason <> '' ORDER BY id DESC LIMIT -1 OFFSET ?
                    )
                """, (AUTO_HISTORY,))
            assert cursor.lastrowid is not None
            return cursor.lastrowid

    def load(self, entry: SavedProcurement) -> ProcurementDraft:
        with self._connect() as db:
            row = db.execute("SELECT payload FROM copies WHERE id = ?", (entry.key,)).fetchone()
        if row is None:
            raise ValueError("Копия удалена в другом окне. Обновите список.")
        try:
            return load_procurement(row[0])
        except (ValueError, TypeError, RecursionError) as exc:
            raise ValueError("Копия повреждена. Текущая закупка остаётся открытой.") from exc

    def rename(self, entry: SavedProcurement, title: str) -> None:
        """Присвоение имени сохраняет автоматическую копию в постоянном разделе."""
        with self._connect() as db:
            cursor = db.execute(
                "UPDATE copies SET title = ?, reason = '' WHERE id = ? AND title = ? AND reason = ?",
                (valid_name(title), entry.key, entry.title, entry.reason),
            )
            if cursor.rowcount != 1:
                raise ValueError("Копия изменена в другом окне. Обновите список.")

    def remove(self, entry: SavedProcurement) -> None:
        with self._connect() as db:
            cursor = db.execute(
                "DELETE FROM copies WHERE id = ? AND title = ? AND reason = ?",
                (entry.key, entry.title, entry.reason),
            )
            if cursor.rowcount != 1:
                raise ValueError("Копия изменена в другом окне. Обновите список.")
