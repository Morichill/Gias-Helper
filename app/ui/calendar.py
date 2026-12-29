"""Месячный календарь, сроки выбранного дня и экспорт ICS."""

from datetime import date, datetime
from pathlib import Path

from PySide6.QtCore import QDate, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QTextCharFormat
from PySide6.QtWidgets import (
    QCalendarWidget,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.core.calendar_events import FOLLOW_UP, Deadline, export_ics
from app.core.config import MINSK


class CalendarTab(QWidget):
    opened = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.events: list[Deadline] = []
        self.marked: set[QDate] = set()
        layout = QHBoxLayout(self)
        self.calendar = QCalendarWidget()
        self.calendar.setGridVisible(True)
        self.calendar.setMinimumHeight(300)
        self.calendar.selectionChanged.connect(self.refresh)
        layout.addWidget(self.calendar, 3, Qt.AlignmentFlag.AlignTop)
        side = QVBoxLayout()
        line = QHBoxLayout()
        self.scope = QComboBox()
        self.scope.addItems(["Выбранный день", "Все предстоящие"])
        self.scope.currentIndexChanged.connect(self.refresh)
        line.addWidget(self.scope)
        save = QPushButton("Экспорт .ics")
        save.clicked.connect(self.save)
        line.addWidget(save)
        side.addLayout(line)
        self.heading = QLabel()
        side.addWidget(self.heading)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.itemDoubleClicked.connect(
            lambda item: self.opened.emit(item.data(Qt.ItemDataRole.UserRole))
        )
        side.addWidget(self.list, 1)
        side.addWidget(QLabel("Красный · < 24 ч   Жёлтый · до 3 дней   Зелёный · > 3 дней"))
        layout.addLayout(side, 4)
        self.clock = QTimer(self)
        self.clock.timeout.connect(self.refresh)
        self.clock.start(60_000)

    def populate(self, events: list[Deadline]) -> None:
        self.events = events
        self.refresh()

    def refresh(self) -> None:
        for day in self.marked:
            self.calendar.setDateTextFormat(day, QTextCharFormat())
        self.marked.clear()
        now = datetime.now(MINSK)
        qdate = self.calendar.selectedDate()
        selected = date(qdate.year(), qdate.month(), qdate.day())
        self.heading.setText(
            "Предстоящие сроки" if self.scope.currentIndex() else selected.strftime("%d.%m.%Y")
        )
        self.list.clear()
        for e in reversed(self.events):
            local = e.time.astimezone(MINSK)
            day = QDate(local.year, local.month, local.day)
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(e.color(now)))
            fmt.setFontWeight(700)
            self.calendar.setDateTextFormat(day, fmt)
            self.marked.add(day)
        for e in self.events:
            local = e.time.astimezone(MINSK)
            if (local.date() != selected) if self.scope.currentIndex() == 0 else (local <= now):
                continue
            if e.kind == FOLLOW_UP:
                when = local.strftime("%d.%m") if self.scope.currentIndex() else "На весь день"
            else:
                when = local.strftime("%d.%m %H:%M" if self.scope.currentIndex() else "%H:%M")
            item = QListWidgetItem(f"{when}  ·  {e.caption}\n№ {e.number}  {e.title}")
            item.setData(Qt.ItemDataRole.UserRole, e.tender_id)
            item.setForeground(QColor(e.color(now)))
            self.list.addItem(item)
        if not self.list.count():
            item = QListWidgetItem("На этот период событий нет")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list.addItem(item)

    def save(self) -> None:
        if not self.events:
            QMessageBox.information(self, "Календарь", "В календаре пока нет событий")
            return
        file, _ = QFileDialog.getSaveFileName(
            self, "Экспорт всех сроков", "Сроки закупок.ics", "iCalendar (*.ics)"
        )
        if file:
            try:
                path = Path(file)
                export_ics(
                    self.events, path if path.suffix.casefold() == ".ics" else Path(file + ".ics")
                )
            except OSError as exc:
                QMessageBox.warning(self, "Не удалось экспортировать", str(exc))
