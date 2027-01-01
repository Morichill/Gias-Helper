"""Портфель закупок, личные задачи и просмотр редакций."""

from datetime import date, datetime
from html import escape
from pathlib import Path
from typing import cast

from pydantic import ValidationError
from PySide6.QtCore import QDate, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QResizeEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from app.core.config import MINSK
from app.core.portfolio import (
    PORTFOLIO_STATES,
    PRIORITIES,
    URGENCY_LABELS,
    FollowUp,
    PortfolioEntry,
    PortfolioScope,
    portfolio_csv,
    portfolio_view,
)
from app.database.models import Tender
from app.database.types import Workflow

from .files import atomic_write

SCOPE_LABELS = {
    "active": "Активные",
    "attention": "Сегодня и просрочено",
    "changed": "Есть изменения",
    "high": "Высокий приоритет",
    "bid_review": "Заявки на проверку",
    "bid_done": "Проверенные заявки",
    "all": "Все, включая архив",
}


class FollowUpDialog(QDialog):
    save_requested = Signal(object)
    review_requested = Signal(int)

    def __init__(self, row: Tender, parent: QWidget) -> None:
        super().__init__(parent)
        self.row = row
        self.previous = FollowUp.model_validate(row.follow_up) if row.follow_up is not None else None
        self.setWindowTitle(f"Портфель · № {row.external_id}")
        self.resize(620, 430)
        original = self.previous or FollowUp(seen_revision=row.revision)
        layout = QVBoxLayout(self)
        heading = QLabel(row.title, wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        heading.setObjectName("panelTitle")
        layout.addWidget(heading)
        details = QFormLayout()
        layout.addLayout(details)
        self.priority = QComboBox()
        for value, label in PRIORITIES.items():
            self.priority.addItem(label, value)
        self.priority.setCurrentIndex(self.priority.findData(original.priority))
        details.addRow("Приоритет", self.priority)
        self.tags = QLineEdit(", ".join(original.tags), placeholderText="Например, медицина, Минск")
        self.tags.setMaxLength(400)
        details.addRow("Метки через запятую", self.tags)
        self.action = QLineEdit(original.action, placeholderText="Например, запросить условия поставки")
        self.action.setMaxLength(180)
        details.addRow("Следующее действие", self.action)
        date_controls = QHBoxLayout()
        self.has_due = QCheckBox("Указать дату")
        self.has_due.setChecked(original.due is not None)
        self.due = QDateEdit()
        self.due.setCalendarPopup(True)
        self.due.setDisplayFormat("dd.MM.yyyy")
        self.due.setDate(
            QDate(original.due.year, original.due.month, original.due.day)
            if original.due else QDate.currentDate().addDays(1)
        )
        self.due.setEnabled(self.has_due.isChecked())
        self.has_due.toggled.connect(self.due.setEnabled)
        date_controls.addWidget(self.has_due)
        date_controls.addWidget(self.due)
        date_controls.addStretch()
        details.addRow("Личный срок", date_controls)
        self.notes = QPlainTextEdit(original.notes, placeholderText="Договорённости, вопросы, условия")
        self.notes.setTabChangesFocus(True)
        details.addRow("Заметки", self.notes)
        self.acknowledge = QCheckBox(f"Отметить редакцию {row.revision} просмотренной")
        if original.seen_revision < row.revision:
            layout.addWidget(self.acknowledge)
            changes = QPushButton("Сравнить редакции")
            changes.clicked.connect(lambda: self.review_requested.emit(row.id))
            layout.addWidget(changes, 0, Qt.AlignmentFlag.AlignLeft)
        else:
            self.acknowledge.hide()
        self.message = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.message.setObjectName("muted")
        layout.addWidget(self.message)
        footer = QHBoxLayout()
        footer.addStretch()
        self.cancel = QPushButton("Отмена")
        self.cancel.clicked.connect(self.reject)
        footer.addWidget(self.cancel)
        self.save = QPushButton("Сохранить в портфель")
        self.save.setObjectName("primary")
        self.save.clicked.connect(self.submit)
        footer.addWidget(self.save)
        layout.addLayout(footer)

    def submit(self) -> None:
        seen = self.previous.seen_revision if self.previous else self.row.revision
        selected = self.due.date()
        try:
            value = FollowUp(
                seen_revision=self.row.revision if self.acknowledge.isChecked() else seen,
                priority=self.priority.currentData(),
                tags=tuple(self.tags.text().split(",")),
                action=self.action.text().strip(),
                due=date(selected.year(), selected.month(), selected.day()) if self.has_due.isChecked() else None,
                notes=self.notes.toPlainText().strip(),
            )
        except ValidationError:
            self.message.setText("Проверьте метки и заметки. До 12 меток по 30 символов и 4000 символов в заметках.")
            return
        self.message.setText("Сохраняется…")
        self.save.setEnabled(False)
        self.cancel.setEnabled(False)
        self.save_requested.emit(value)

    def restore(self, error: str) -> None:
        self.message.setText(error)
        self.save.setEnabled(True)
        self.cancel.setEnabled(True)

    def reject(self) -> None:
        if self.save.isEnabled():
            super().reject()


class PortfolioPage(QWidget):
    opened = Signal(int)
    edited = Signal(object)
    removed = Signal(object)
    revisions_requested = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.entries: list[PortfolioEntry] = []
        self.visible_entries: list[PortfolioEntry] = []
        layout = QVBoxLayout(self)
        highlights = QHBoxLayout()
        self.counters = {}
        for key, text in (
            ("total", "Закупок в выборке"),
            ("due", "Сегодня и просрочено"),
            ("revised", "Новые редакции"),
        ):
            card = QFrame()
            card.setObjectName("card")
            panel = QVBoxLayout(card)
            panel.setContentsMargins(15, 11, 15, 11)
            panel.setSpacing(3)
            caption = QLabel(text)
            caption.setObjectName("muted")
            number = QLabel("0")
            number.setObjectName("metricValue")
            panel.addWidget(caption)
            panel.addWidget(number)
            highlights.addWidget(card, 1)
            self.counters[key] = number
        layout.addLayout(highlights)

        tools = QHBoxLayout()
        self.search = QLineEdit(placeholderText="Номер, заказчик, метка или действие")
        self.search.setAccessibleName("Поиск по портфелю")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refresh_view)
        tools.addWidget(self.search, 1)
        self.scope = QComboBox()
        self.scope.setAccessibleName("Какие закупки показать")
        for value, label in SCOPE_LABELS.items():
            self.scope.addItem(label, value)
        self.scope.currentIndexChanged.connect(self.refresh_view)
        tools.addWidget(self.scope)
        self.stage = QComboBox()
        self.stage.setAccessibleName("Этап закупки")
        self.stage.addItem("Все этапы")
        for value, label in PORTFOLIO_STATES.items():
            self.stage.addItem(label, value.value)
        self.stage.currentIndexChanged.connect(self.stage_changed)
        tools.addWidget(self.stage)
        layout.addLayout(tools)

        self.overview = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.overview.setObjectName("muted")
        layout.addWidget(self.overview)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Закупка", "Следующее действие", "Ближайший срок", "Этап", "Приоритет"])
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(62)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self.update_selection)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self.open_entry())
        area = QHBoxLayout()
        area.addWidget(self.table, 1)
        self.side = QFrame()
        self.side.setObjectName("card")
        self.side.setFixedWidth(252)
        sidebar = QVBoxLayout(self.side)
        sidebar.setContentsMargins(15, 16, 15, 16)
        self.summary = QTextBrowser(openLinks=False)
        self.summary.setObjectName("portfolioPreview")
        self.summary.setMinimumHeight(260)
        sidebar.addWidget(self.summary)
        area.addWidget(self.side, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(area, 1)
        self.details = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.details.setObjectName("muted")
        layout.addWidget(self.details)
        actions = QHBoxLayout()
        self.edit = QPushButton("Изменить карточку")
        self.edit.setObjectName("primary")
        self.edit.clicked.connect(self.edit_entry)
        self.open = QPushButton("Открыть закупку")
        self.open.clicked.connect(self.open_entry)
        self.history = QPushButton("Редакции")
        self.history.clicked.connect(self.open_history)
        self.remove = QPushButton("Убрать из портфеля")
        self.remove.clicked.connect(self.remove_entry)
        self.export = QPushButton("Экспорт CSV")
        self.export.clicked.connect(self.export_view)
        for button in (self.edit, self.open, self.history, self.remove):
            actions.addWidget(button)
        actions.addStretch()
        actions.addWidget(self.export)
        layout.addLayout(actions)
        self.clock = QTimer(self)
        self.clock.timeout.connect(self.refresh_view)
        self.clock.start(60_000)
        self.refresh_view()

    def stage_changed(self) -> None:
        if self.stage.currentData() == "archived" and self.scope.currentData() == "active":
            self.scope.setCurrentIndex(self.scope.findData("all"))
        else:
            self.refresh_view()

    def selected(self) -> PortfolioEntry | None:
        row = self.table.currentRow()
        if self.table.selectionModel().hasSelection() and 0 <= row < len(self.visible_entries):
            return self.visible_entries[row]
        return None

    def populate(self, entries: list[PortfolioEntry]) -> None:
        self.entries = entries
        self.refresh_view()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.side.setVisible(event.size().width() >= 1080)
        self.details.setVisible(self.side.isHidden() or self.selected() is None)

    def refresh_view(self) -> None:
        selected = self.selected()
        now = datetime.now(MINSK)
        state = self.stage.currentData()
        scope = cast(PortfolioScope, self.scope.currentData())
        self.visible_entries = portfolio_view(
            self.entries, self.search.text(), Workflow(state) if state else None, scope, now,
        )
        due_count = sum(entry.urgency(now) in ("overdue", "today") for entry in self.visible_entries)
        changed_count = sum(entry.changed for entry in self.visible_entries)
        self.counters["total"].setText(str(len(self.visible_entries)))
        self.counters["due"].setText(str(due_count))
        self.counters["revised"].setText(str(changed_count))
        to_review = sum(
            e.bid.status == "bid_review" and e.tender.workflow in (Workflow.NEW, Workflow.IN_PROGRESS)
            for e in self.visible_entries
        )
        self.overview.setText(
            f"Показано {len(self.visible_entries)} из {len(self.entries)}  ·  Заявок на проверку — {to_review}"
        )
        self.table.blockSignals(True)
        try:
            self.table.clearContents()
            self.table.clearSelection()
            self.table.setRowCount(len(self.visible_entries))
            restore = None
            for index, entry in enumerate(self.visible_entries):
                tender, tracking = entry.tender, entry.tracking
                if selected is not None and tender.id == selected.tender.id:
                    restore = index
                urgency = entry.urgency(now)
                due = entry.deadline
                when = "—"
                if due is not None:
                    moment, kind = due
                    stamp = moment.strftime("%d.%m") if kind == "Личное действие" else moment.strftime("%d.%m %H:%M")
                    when = f"{stamp}  {URGENCY_LABELS[urgency]}\n{kind}"
                values = (
                    f"{tender.title}\n№ {tender.external_id} · {tender.buyer_name}",
                    tracking.action or "—", when,
                    "\n".join(filter(None, (PORTFOLIO_STATES[tender.workflow], entry.bid.label))),
                    PRIORITIES[tracking.priority] + ("\nНовая редакция" if entry.changed else ""),
                )
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setToolTip(value)
                    if column == 2 and urgency in ("overdue", "today"):
                        item.setForeground(QBrush(QColor("#9a3412" if urgency == "today" else "#b42318")))
                    if column == 3 and entry.bid.status == "bid_review":
                        item.setForeground(QBrush(QColor("#9a3412")))
                    self.table.setItem(index, column, item)
            if restore is not None:
                self.table.selectRow(restore)
        finally:
            self.table.blockSignals(False)
        self.export.setEnabled(bool(self.visible_entries))
        self.update_selection()

    def update_selection(self) -> None:
        entry = self.selected()
        for button in (self.edit, self.open, self.history, self.remove):
            button.setEnabled(entry is not None)
        self.details.setVisible(self.side.isHidden() or entry is None)
        if entry is not None:
            tags = ", ".join(entry.tracking.tags)
            notes = " ".join(entry.tracking.notes.split())
            bid = f"Заявка · {entry.bid.label}" if entry.bid.label else ""
            text = " · ".join(filter(None, (bid, tags, notes[:210])))
            self.details.setText(text or f"Редакция {entry.tender.revision} · № {entry.tender.external_id}")
            due = entry.tracking.due
            action = entry.tracking.action or "Действие пока не задано"
            task_date = f"<br>Личный срок {due:%d.%m.%Y}" if due else ""
            self.summary.setHtml(
                f"<h3>№ {escape(entry.tender.external_id)} · {escape(entry.tender.title)}</h3>"
                f"<p>{escape(entry.tender.buyer_name)}</p>"
                f"<p><strong>{escape(bid)}</strong></p>"
                f"<p style='color:#324b95'>{escape(tags)}</p>"
                f"<p><strong>{escape(action)}</strong>{task_date}</p>"
                f"<p>{escape(entry.tracking.notes).replace(chr(10), '<br>')}</p>"
            )
        elif not self.entries:
            self.details.setText("Откройте ленту закупок, выберите карточку и нажмите «В портфель».")
        elif not self.visible_entries:
            self.details.setText("По выбранным условиям закупок нет.")
        else:
            self.details.setText("Выберите закупку, чтобы отредактировать действие или посмотреть редакции.")
        if entry is None:
            self.summary.setPlainText("Выберите закупку")

    def open_entry(self) -> None:
        if (entry := self.selected()) is not None:
            self.opened.emit(entry.tender.id)

    def edit_entry(self) -> None:
        if (entry := self.selected()) is not None:
            self.edited.emit(entry.tender)

    def open_history(self) -> None:
        if (entry := self.selected()) is not None:
            self.revisions_requested.emit(entry.tender.id)

    def remove_entry(self) -> None:
        entry = self.selected()
        if entry is not None and QMessageBox.question(
            self, "Убрать из портфеля",
            f"Убрать закупку № {entry.tender.external_id} вместе с личным действием и заметками?",
        ) == QMessageBox.StandardButton.Yes:
            self.removed.emit(entry)

    def export_view(self) -> None:
        name, _ = QFileDialog.getSaveFileName(self, "Экспорт портфеля", "Портфель.csv", "CSV (*.csv)")
        if not name:
            return
        path = Path(name)
        if path.suffix.casefold() != ".csv":
            path = Path(name + ".csv")
        try:
            atomic_write(path, portfolio_csv(self.visible_entries, datetime.now(MINSK)).encode("utf-8-sig"))
        except OSError as exc:
            QMessageBox.warning(self, "Не удалось экспортировать портфель", str(exc))
