"""Сохранённые закупки и восстановление версий перед заменой рабочего черновика."""

from html import escape

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.config import MINSK
from app.core.procurement import ProcurementDraft
from app.core.procurement_library import (
    AUTO_HISTORY,
    MAX_NAME,
    ProcurementLibrary,
    SavedProcurement,
    default_name,
)
from app.core.text import norm

from .purchase_spec import action


class LibraryDialog(QDialog):
    def __init__(self, parent: QWidget, library: ProcurementLibrary, draft: ProcurementDraft) -> None:
        super().__init__(parent)
        self.library = library
        self.draft = draft
        self.chosen: ProcurementDraft | None = None
        self.entries: list[SavedProcurement] = []
        self.rows: list[SavedProcurement] = []
        self.setWindowTitle("Библиотека закупок")
        area = self.screen().availableGeometry()
        self.resize(min(890, area.width() - 24), min(598, area.height() - 48))
        layout = QVBoxLayout(self)
        heading = QLabel("Сохранённые закупки")
        heading.setObjectName("panelTitle")
        layout.addWidget(heading)
        self.note = QLabel(
            f"Именованные копии хранятся до удаления. Сохраняются также последние {AUTO_HISTORY} "
            "автоматических копий перед заменой или очисткой черновика и удалением позиций.",
            wordWrap=True,
        )
        self.note.setObjectName("muted")
        layout.addWidget(self.note)

        save = QHBoxLayout()
        self.title = QLineEdit(placeholderText="Название текущей закупки")
        self.title.setAccessibleName("Имя копии текущего черновика")
        self.title.setMaxLength(MAX_NAME)
        self.title.setText(default_name(draft) if draft.lines else "")
        self.title.setEnabled(bool(draft.lines))
        save.addWidget(self.title, 1)
        self.store = action(save, "Сохранить текущую копию", self.save_current, primary=True)
        self.store.setEnabled(bool(draft.lines))
        self.title.returnPressed.connect(self.save_current)
        layout.addLayout(save)

        controls = QHBoxLayout()
        self.search = QLineEdit(placeholderText="Найти по названию закупки или товару")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("Поиск по закупкам")
        self.scope = QComboBox()
        self.scope.setAccessibleName("Вид сохранённых копий")
        self.scope.addItems(("Все копии", "Именованные", "Автоматические"))
        controls.addWidget(self.search, 1)
        controls.addWidget(self.scope)
        action(controls, "Обновить", lambda: self.reload())
        layout.addLayout(controls)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(("Закупка", "Сохранена", "Готово", "Сумма, BYN"))
        self.table.setAccessibleName("Версии закупок")
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(50)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in ((1, 150), (2, 78), (3, 150)):
            self.table.setColumnWidth(column, width)
        layout.addWidget(self.table, 1)
        self.details = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.details.setObjectName("muted")
        layout.addWidget(self.details)
        self.status = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        self.rename = action(buttons, "Переименовать", self.rename_entry)
        self.remove = action(buttons, "Удалить", self.remove_entry)
        buttons.addStretch()
        action(buttons, "Закрыть", self.reject)
        self.open_button = action(buttons, "Открыть копию", self.open_entry, primary=True)
        layout.addLayout(buttons)
        self.search.textChanged.connect(self.filter_entries)
        self.scope.currentIndexChanged.connect(self.filter_entries)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.table.cellActivated.connect(lambda _r, _c: self.open_entry())
        self.reload()

    def reload(self, focus: int | None = None) -> None:
        self.status.clear()
        try:
            self.entries = self.library.entries()
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))
            self.entries = []
        self.filter_entries()
        if focus is not None:
            for row, entry in enumerate(self.rows):
                if entry.key == focus:
                    self.table.setCurrentCell(row, 0)
                    break

    def filter_entries(self) -> None:
        terms = norm(self.search.text()).split()
        scope = self.scope.currentIndex()
        self.rows = [
            entry for entry in self.entries
            if (not scope or entry.automatic == (scope == 2))
            and all(term in norm(f"{entry.title} {entry.subjects}") for term in terms)
        ]
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(self.rows))
            self.table.clearSelection()
            for row, entry in enumerate(self.rows):
                name = f"{entry.title}\n{entry.reason or 'Именованная копия'}"
                values = (name, entry.saved_at.astimezone(MINSK).strftime("%d.%m.%Y %H:%M"),
                          f"{entry.ready} / {entry.positions}", entry.amount)
                for col, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setToolTip(f"<qt>{escape(value)}</qt>")
                    if col in (2, 3):
                        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    self.table.setItem(row, col, item)
            if self.rows:
                self.table.setCurrentCell(0, 0)
                self.table.selectRow(0)
        self.selection_changed()

    def selected(self) -> SavedProcurement | None:
        row = self.table.currentRow()
        if self.table.selectionModel().hasSelection() and 0 <= row < len(self.rows):
            return self.rows[row]
        return None

    def selection_changed(self) -> None:
        entry = self.selected()
        for button in (self.open_button, self.rename, self.remove):
            button.setEnabled(entry is not None)
        self.rename.setText("Сохранить под именем" if entry and entry.automatic else "Переименовать")
        if entry:
            subjects = " · ".join(entry.subjects.splitlines())
            self.details.setText(subjects[:200] + ("…" if len(subjects) > 200 else ""))
        else:
            self.details.setText("По вашему запросу копий нет." if self.entries else "Библиотека пока пуста.")

    def save_current(self) -> None:
        try:
            key = self.library.save(self.draft, self.title.text())
        except (ValueError, OSError) as exc:
            self.status.setText(str(exc))
            return
        self.search.clear()
        self.scope.setCurrentIndex(0)
        self.reload(key)
        self.status.setText("Сохранена новая версия. Предыдущие копии остались в библиотеке.")

    def open_entry(self) -> None:
        if entry := self.selected():
            try:
                self.chosen = self.library.load(entry)
            except (OSError, ValueError) as exc:
                self.status.setText(str(exc))
                return
            self.accept()

    def rename_entry(self) -> None:
        if entry := self.selected():
            title, ok = QInputDialog.getText(self, self.rename.text(), "Название закупки", text=entry.title)
            if ok:
                try:
                    self.library.rename(entry, title)
                except (OSError, ValueError) as exc:
                    self.status.setText(str(exc))
                    return
                self.search.clear()
                self.scope.setCurrentIndex(0)
                self.reload(entry.key)

    def remove_entry(self) -> None:
        entry = self.selected()
        if entry is None or QMessageBox.question(
            self, "Удаление копии", f"Удалить из библиотеки копию «{entry.title}»? Рабочий черновик сохранится.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.library.remove(entry)
        except (ValueError, OSError) as exc:
            self.status.setText(str(exc))
            return
        self.reload()
