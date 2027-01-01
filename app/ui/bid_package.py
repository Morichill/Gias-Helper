"""Документы для подачи и проверка их доступности перед созданием ZIP."""

from html import escape
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.bid_package import (
    BidFile,
    add_files,
    capture_file,
    review_files,
    validate_files,
    write_bid_zip,
)

from .purchase_spec import action


class BidPackageDialog(QDialog):
    def __init__(self, parent: QWidget, number: str, revision: int, files: tuple[BidFile, ...]) -> None:
        super().__init__(parent)
        self.files = files
        self.number = number
        self.revision = revision
        self.setWindowTitle("Файлы для подачи")
        area = self.screen().availableGeometry()
        self.resize(min(900, area.width() - 24), min(530, area.height() - 44))
        layout = QVBoxLayout(self)
        heading = QLabel(f"Закупка № {number} · редакция {revision}", textFormat=Qt.TextFormat.PlainText)
        heading.setObjectName("panelTitle")
        layout.addWidget(heading)
        note = QLabel(
            "Добавьте документы для подачи. Программа проверит содержимое и редакцию. "
            "В ZIP войдут только выбранные файлы.",
            wordWrap=True,
        )
        note.setObjectName("muted")
        layout.addWidget(note)
        tools = QHBoxLayout()
        action(tools, "Добавить файлы…", self.add)
        self.replace_button = action(tools, "Заменить…", self.replace)
        self.confirm_button = action(tools, "Подтвердить версию", self.confirm_file)
        self.remove_button = action(tools, "Убрать из списка", self.remove)
        tools.addStretch()
        layout.addLayout(tools)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(("Файл", "КиБ", "Ред.", "Проверка"))
        self.table.setAccessibleName("Документы для подачи заявки")
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in ((1, 84), (2, 65), (3, 224)):
            self.table.setColumnWidth(col, width)
        self.table.currentCellChanged.connect(self.update_selection)
        layout.addWidget(self.table, 1)
        self.details = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.details.setObjectName("muted")
        layout.addWidget(self.details)
        self.message = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        layout.addWidget(self.message)
        bottom = QHBoxLayout()
        self.export_button = action(bottom, "Собрать ZIP…", self.export_zip)
        bottom.addStretch()
        action(bottom, "Отмена", self.reject)
        action(bottom, "Применить список", self.accept, primary=True)
        layout.addLayout(bottom)
        self.populate()

    def populate(self, row: int = 0) -> None:
        reviews = review_files(self.files, self.revision)
        self.table.setRowCount(len(reviews))
        for index, result in enumerate(reviews):
            file = result.file
            values = (
                file.name, f"{file.size / 1024:.1f}".replace(".", ","), str(file.revision),
                result.issue or "Готов к экспорту",
            )
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(f"<qt>{escape(value)}</qt>")
                self.table.setItem(index, col, item)
        if reviews:
            self.table.setCurrentCell(min(row, len(reviews) - 1), 0)
        self.update_selection()
        self.export_button.setEnabled(bool(reviews) and all(r.ready for r in reviews))
        finished = sum(r.ready for r in reviews)
        self.message.setText(f"Файлов готово — {finished} из {len(reviews)}.")

    def update_selection(self) -> None:
        row = self.table.currentRow()
        entry = self.files[row] if 0 <= row < len(self.files) else None
        self.details.setText(entry.path if entry else "Выберите файлы, которые планируете отправить.")
        for button in (self.replace_button, self.confirm_button, self.remove_button):
            button.setEnabled(entry is not None)

    def add(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Выберите файлы для подачи")
        if not paths:
            return
        try:
            self.files = add_files(self.files, (Path(path) for path in paths), self.revision)
        except (OSError, ValueError, RuntimeError) as exc:
            self.message.setText(f"Список не изменился. {exc}")
            return
        self.populate(len(self.files) - 1)

    def replace(self) -> None:
        row = self.table.currentRow()
        if row >= 0:
            path, _ = QFileDialog.getOpenFileName(self, "Выберите новый файл", self.files[row].path)
            if path:
                self.set_file(row, Path(path))

    def confirm_file(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        if QMessageBox.question(
            self, "Подтвердить файл",
            f"Вы проверили содержимое файла и его соответствие редакции {self.revision}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self.set_file(row, Path(self.files[row].path))

    def set_file(self, row: int, path: Path) -> None:
        try:
            entry = capture_file(path, self.revision)
            updated = (*self.files[:row], entry, *self.files[row + 1:])
            validate_files(updated)
        except (OSError, ValueError, RuntimeError) as exc:
            self.message.setText(f"Файл не обновлён. {exc}")
            return
        self.files = updated
        self.populate(row)

    def remove(self) -> None:
        row = self.table.currentRow()
        if row >= 0:
            self.files = self.files[:row] + self.files[row + 1:]
            self.populate(row)

    def export_zip(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Пакет заявки", "Заявка.zip", "Архив ZIP (*.zip)")
        if not path:
            return
        target = Path(path)
        if target.suffix.casefold() != ".zip":
            target = target.with_name(target.name + ".zip")
            if target.exists() and QMessageBox.question(
                self, "Заменить файл", "Сохранить новый архив поверх существующего?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
        try:
            write_bid_zip(target, self.files, self.revision)
        except (OSError, ValueError, RuntimeError) as exc:
            self.populate(max(0, self.table.currentRow()))
            self.message.setText(f"ZIP не сохранён. {exc}")
        else:
            self.message.setText(f"Архив сохранён · {target.name} · файлов {len(self.files)}.")
