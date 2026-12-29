"""Показ различий между сохранёнными редакциями."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.config import MINSK
from app.core.revisions import RevisionChange, compare_revisions
from app.database.models import Tender, TenderRevision
from app.database.schemas import TenderData


class RevisionsDialog(QDialog):
    def __init__(self, row: Tender, history: list[TenderRevision], parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Редакции закупки · № {row.external_id}")
        self.resize(930, 600)
        self.history = history
        self.changes: list[RevisionChange] = []
        layout = QVBoxLayout(self)
        title = QLabel(row.title, wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        title.setObjectName("panelTitle")
        layout.addWidget(title)
        bar = QHBoxLayout()
        self.before, self.after = QComboBox(), QComboBox()
        for revision in history:
            text = f"Редакция {revision.revision} · {revision.observed_at.astimezone(MINSK):%d.%m.%Y %H:%M}"
            self.before.addItem(text)
            self.after.addItem(text)
        if len(history) >= 2:
            seen = row.follow_up.get("seen_revision") if row.follow_up else None
            previous = next((i for i, item in enumerate(history[1:], 1) if item.revision == seen), 1)
            self.before.setCurrentIndex(previous)
        bar.addWidget(QLabel("Было"))
        bar.addWidget(self.before, 1)
        bar.addWidget(QLabel("Стало"))
        bar.addWidget(self.after, 1)
        layout.addLayout(bar)
        self.status = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.status.setObjectName("muted")
        layout.addWidget(self.status)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Раздел", "Поле", "Было", "Стало"])
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        for column in (0, 1):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for column in (2, 3):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        self.table.setAlternatingRowColors(True)
        self.table.itemSelectionChanged.connect(self.render_detail)
        layout.addWidget(self.table, 1)
        self.detail = QPlainTextEdit(readOnly=True, placeholderText="Выберите строку для просмотра полного текста.")
        self.detail.setMaximumHeight(145)
        layout.addWidget(self.detail)
        close = QPushButton("Закрыть")
        close.clicked.connect(self.accept)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        self.before.currentIndexChanged.connect(self.refresh_comparison)
        self.after.currentIndexChanged.connect(self.refresh_comparison)
        self.refresh_comparison()

    def refresh_comparison(self) -> None:
        self.changes = []
        if len(self.history) < 2:
            message = "Для сравнения нужны две сохранённые редакции."
        elif self.before.currentIndex() <= self.after.currentIndex():
            message = "В поле «Было» выберите более раннюю редакцию."
        else:
            before = self.history[self.before.currentIndex()]
            after = self.history[self.after.currentIndex()]
            self.changes = compare_revisions(
                TenderData.model_validate(before.snapshot), TenderData.model_validate(after.snapshot),
            )
            message = (
                f"Изменений в полях карточки, лотах и документах: {len(self.changes)}"
                if self.changes else "Поля карточки, лоты и документы совпадают."
            )
        self.status.setText(message)
        self.table.setRowCount(len(self.changes))
        for row, change in enumerate(self.changes):
            for col, value in enumerate((change.section, change.attribute, change.before, change.after)):
                self.table.setItem(row, col, QTableWidgetItem(value.split("\n", 1)[0][:130]))
        self.render_detail()

    def render_detail(self) -> None:
        index = self.table.currentRow()
        if 0 <= index < len(self.changes):
            change = self.changes[index]
            self.detail.setPlainText(f"Было\n{change.before}\n\nСтало\n{change.after}")
        else:
            self.detail.clear()
