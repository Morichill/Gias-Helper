"""Версии закупок, восстановление и отказ от перезаписи при ошибке."""

import os
import sqlite3
import unittest
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core.market import MarketSource
from app.core.procurement import PriceEvidence, ProcurementDraft, ProcurementLine
from app.core.procurement_library import AUTO_HISTORY, ProcurementLibrary
from app.core.purchase_spec import PurchaseSpec, SpecRow

# isort: split
from PySide6.QtWidgets import QApplication, QFileDialog

from app.ui.procurement import ProcurementPage
from app.ui.procurement_library import LibraryDialog


def draft(n: int) -> ProcurementDraft:
    line = ProcurementLine(
        method="median", basis="Доставка включена",
        spec=PurchaseSpec(
            subject=f"Бумага A{n}", unit="пачка", quantity="25",
            requirements=(SpecRow(parameter="Вес", requirement="80 г/м²"),),
        ),
        evidence=(PriceEvidence(source=MarketSource(
            kind="quote", title="Бумага", origin="Продавец", unit="пачка",
            amount=Decimal("3.45"), quantity=Decimal(1),
        )),),
    )
    return ProcurementDraft(lines=(line,))


class LibraryCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.library = ProcurementLibrary(self.root / "procurement-library.sqlite3")


class LibraryTests(LibraryCase):
    def test_equal_titles_are_independent_versions_and_reopen(self) -> None:
        self.library.save(draft(4), "  Январь  2027 ")
        self.library.save(draft(3), "Январь 2027")
        other = ProcurementLibrary(self.library.path)
        latest, previous = other.entries()
        self.assertEqual(latest.title, previous.title)
        self.assertEqual(other.load(previous), draft(4))
        self.assertEqual(other.load(latest), draft(3))
        self.assertEqual((latest.ready, latest.amount), (1, "86,25"))
        other.remove(latest)
        self.assertEqual(self.library.entries(), [previous])

    def test_bounded_history_and_pinned_snapshot(self) -> None:
        self.library.save(draft(3), "Январь")
        first = self.library.save(draft(4), "Бумага", reason="До удаления")
        self.assertEqual(self.library.save(draft(4), "Бумага", reason="До удаления"), first)
        self.library.rename(self.library.entries()[0], "На согласование")
        for i in range(AUTO_HISTORY + 3):
            self.library.save(draft(10 + i), str(i), reason="До замены")
        entries = self.library.entries()
        self.assertEqual(len(entries), AUTO_HISTORY + 2)
        self.assertEqual([x.title for x in entries if not x.automatic], ["На согласование", "Январь"])
        self.assertEqual(self.library.load(entries[-2]), draft(4))

    def test_concurrent_change_does_not_remove_other_version(self) -> None:
        self.library.save(draft(4), "Первая")
        entry = self.library.entries()[0]
        other = ProcurementLibrary(self.library.path)
        other.rename(entry, "Вторая")
        with self.assertRaisesRegex(ValueError, "другом окне"):
            self.library.remove(entry)
        other.remove(other.entries()[0])
        other.save(draft(5), "Первая")
        with self.assertRaises(ValueError):
            self.library.load(entry)

    def test_reject_empty_and_invalid_records(self) -> None:
        with self.assertRaises(ValueError):
            self.library.save(draft(4), " ")
        with self.assertRaises(ValueError):
            self.library.save(ProcurementDraft(), "Пусто")
        self.library.save(draft(4), "Запись")
        with closing(sqlite3.connect(self.library.path)) as db, db:
            db.execute("UPDATE copies SET payload = ?", (b"{broken",))
        with self.assertRaisesRegex(ValueError, "повреждена"):
            self.library.load(self.library.entries()[0])

    def test_metadata_marks_partial_total(self) -> None:
        purchase = ProcurementDraft(lines=(*draft(4).lines, ProcurementLine()))
        self.library.save(purchase, "Проект")
        entry, = self.library.entries()
        self.assertEqual((entry.ready, entry.positions), (1, 2))
        self.assertIn("часть", entry.amount)


class LibraryWidgets(LibraryCase):
    app: object

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        super().setUp()
        self.page = ProcurementPage(self.root / "purchase-spec.json")
        self.addCleanup(self.page.deleteLater)
        self.page.restore_draft()
        self.page.present(draft(4))
        self.addCleanup(self.page.timer.stop)

    def test_restore_deleted_position_from_history_with_latest_changes(self) -> None:
        self.page.editor.subject.setText("Архивная бумага А4")
        with patch.object(self.page, "confirm", return_value=True):
            self.page.remove_line()
        self.assertFalse(self.page.lines)
        history, = self.library.entries()
        self.assertTrue(history.automatic)
        restored = self.library.load(history)
        self.assertEqual(restored.lines[0].spec.subject, "Архивная бумага А4")
        self.page.replace_draft(restored, "Восстановление")
        self.page.flush_draft()
        self.assertIsNotNone(self.page.store)
        assert self.page.store
        self.assertEqual(self.page.store.read(), restored)

    def test_error_on_backup_never_clears_the_draft(self) -> None:
        with (
            patch.object(self.page, "confirm", return_value=True),
            patch.object(ProcurementLibrary, "save", side_effect=OSError("Нет места")),
        ):
            self.page.reset()
            self.assertEqual(self.page.current(), draft(4))
            self.assertIn("Нет места", self.page.status.text())

    def test_open_invalid_file_does_not_change_draft_or_history(self) -> None:
        path = self.root / "wrong.json"
        path.write_text("not a draft", encoding="utf-8")
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
            self.page.open_file()
        self.assertEqual(self.library.entries(), [])
        self.assertEqual(self.page.current(), draft(4))

    def test_dialog_saves_filters_and_loads_by_subject(self) -> None:
        self.library.save(draft(3), "Для склада", reason="До замены")
        dialog = LibraryDialog(self.page, self.library, draft(4))
        dialog.title.setText("Для офиса")
        dialog.store.click()
        self.assertEqual(dialog.table.rowCount(), 2)
        dialog.scope.setCurrentIndex(1)
        self.assertEqual(dialog.table.rowCount(), 1)
        dialog.search.setText("бумага A3")
        self.assertFalse(dialog.open_button.isEnabled())
        dialog.scope.setCurrentIndex(0)
        self.assertEqual(dialog.table.rowCount(), 1)
        dialog.open_entry()
        self.assertEqual(dialog.chosen, draft(3))
