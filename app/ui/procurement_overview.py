"""Проверка всех позиций закупки перед выгрузкой."""

from html import escape

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.procurement import PRICE_METHODS, LineReview, ProcurementLine
from app.core.procurement_report import display_unit_price, price_text

from .purchase_spec import action


class ProcurementOverview(QWidget):
    selected = Signal(int)
    navigate = Signal(int)
    compare_all = Signal()
    export_sheet = Signal()
    request_sheet = Signal()
    import_replies = Signal()
    compare_replies = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.reviews: tuple[LineReview, ...] = ()
        root = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.problems = QCheckBox("Только с замечаниями")
        self.problems.toggled.connect(self.filter_rows)
        controls.addWidget(self.problems)
        controls.addStretch()
        action(controls, "Аналоги для всех", self.compare_all.emit)
        self.offers = QPushButton("Запрос цен")
        menu = QMenu(self.offers)
        menu.addAction("Сохранить шаблон для поставщиков…", self.request_sheet.emit)
        menu.addAction("Загрузить ответы XLSX…", self.import_replies.emit)
        menu.addAction("Сравнить предложения…", self.compare_replies.emit)
        self.offers.setMenu(menu)
        controls.addWidget(self.offers)
        action(controls, "Выгрузить XLSX", self.export_sheet.emit)
        root.addLayout(controls)

        self.table = QTableWidget(0, 6)
        self.table.setAccessibleName("Все позиции и готовность к выгрузке")
        self.table.setHorizontalHeaderLabels(("Позиция", "Объём", "Цен", "За ед., BYN", "Сумма, BYN", "Проверка"))
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(46)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(44)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in enumerate((94, 58, 123, 123, 140), 1):
            self.table.setColumnWidth(column, width)
        self.table.currentCellChanged.connect(self.choose)
        self.table.cellActivated.connect(self.open_row)
        root.addWidget(self.table, 1)
        self.note = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        root.addWidget(self.note)
        actions = QHBoxLayout()
        self.count = QLabel()
        actions.addWidget(self.count)
        actions.addStretch()
        self.spec_button = action(actions, "К заданию", lambda: self.navigate.emit(0))
        self.price_button = action(actions, "К ценам", lambda: self.navigate.emit(1))
        root.addLayout(actions)

    def present(
        self, lines: list[ProcurementLine], reviews: tuple[LineReview, ...], index: int,
    ) -> None:
        self.reviews = reviews
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(lines))
            for row, (line, review) in enumerate(zip(lines, reviews, strict=True)):
                spec, result = line.spec, review.result
                title = spec.subject or (spec.source.title if spec.source else "Без названия")
                issues = [name for name, issue in (("ТЗ", review.spec_issue), ("цену", review.price_issue)) if issue]
                values = (
                    f"{row + 1}. {title}",
                    f"{spec.quantity} {spec.unit}".strip() or "—",
                    f"{len(result.accepted) if result else 0}/{len(line.evidence)}",
                    display_unit_price(result.unit_price) if result else "—",
                    price_text(result.total) if result else "—",
                    "Готово" if review.ready else "Проверить " + " и ".join(issues),
                )
                for col, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    if col in (2, 3, 4):
                        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    hint = {2: "Принято цен / всего источников", 3: PRICE_METHODS[line.method]}.get(col, value)
                    item.setToolTip(f"<qt>{escape(hint)}</qt>")
                    self.table.setItem(row, col, item)
            ready = sum(review.ready for review in reviews)
            self.count.setText(f"Готово к выгрузке — {ready} из {len(lines)}")
            if index >= 0:
                self.table.setCurrentCell(index, 0)
        self.filter_rows()

    def filter_rows(self) -> None:
        for index, review in enumerate(self.reviews):
            self.table.setRowHidden(index, self.problems.isChecked() and review.ready)
        row = self.table.currentRow()
        if row >= 0 and self.table.isRowHidden(row):
            first = next((i for i in range(len(self.reviews)) if not self.table.isRowHidden(i)), -1)
            if first >= 0:
                self.table.setCurrentCell(first, 0)
        self.describe()

    def choose(self, row: int) -> None:
        if row >= 0:
            self.selected.emit(row)
        self.describe()

    def describe(self) -> None:
        row = self.table.currentRow()
        visible = 0 <= row < len(self.reviews) and not self.table.isRowHidden(row)
        self.spec_button.setEnabled(visible)
        self.price_button.setEnabled(visible)
        if not visible:
            self.note.setText("Все позиции проверены. Снимите фильтр, чтобы увидеть всю закупку." if self.reviews else "")
            return
        review = self.reviews[row]
        notes = list(dict.fromkeys(filter(None, (review.spec_issue, review.price_issue))))
        self.note.setText(" ".join(notes) or "Требования заполнены, цена рассчитана.")

    def open_row(self, row: int, column: int) -> None:
        review = self.reviews[row]
        edit_spec = bool(review.spec_issue) or (column in (0, 1) and review.ready)
        self.navigate.emit(0 if edit_spec else 1)
