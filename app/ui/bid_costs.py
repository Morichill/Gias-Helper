"""Расшифровка затрат в одной заявке или лоте."""

from decimal import Decimal, InvalidOperation

from pydantic import ValidationError
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.bid import OfferResult, parse_amount
from app.core.bid_costs import MAX_COST_ROWS, CostItem, total_costs

from .bid_scenario import flag_risk, money
from .purchase_spec import action


def parse_row(name: str, quantity: str, rate: str) -> CostItem:
    try:
        if not name.strip():
            raise ValueError("Укажите статью затрат.")
        cost = parse_amount(rate)
        if cost is None:
            raise ValueError("Заполните ставку в BYN.")
        return CostItem.model_validate({
            "name": name, "quantity": quantity.strip().replace(",", "."), "rate": cost,
        })
    except (InvalidOperation, ValidationError) as exc:
        raise ValueError("Проверьте количество, ставку до копейки и длину названия.") from exc


def clipboard_costs(text: str) -> tuple[CostItem, ...]:
    rows = [line for line in text.splitlines() if line.strip()]
    if not 1 <= len(rows) <= MAX_COST_ROWS:
        raise ValueError(f"Скопируйте от 1 до {MAX_COST_ROWS} строк с тремя столбцами.")
    result = []
    for i, line in enumerate(rows, 1):
        parts = line.split("\t")
        if len(parts) != 3:
            raise ValueError(f"Строка {i}. Нужны три столбца — статья, количество и ставка.")
        try:
            result.append(parse_row(parts[0], parts[1], parts[2]))
        except ValueError as exc:
            raise ValueError(f"Строка {i}. {exc}") from exc
    return tuple(result)


class CostDialog(QDialog):
    def __init__(
        self, parent: QWidget, title: str, items: tuple[CostItem, ...], current: Decimal | None,
        price: Decimal | None, target: Decimal | None, *, allow_empty: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Смета затрат")
        area = self.screen().availableGeometry()
        self.resize(min(815, area.width() - 24), min(535, area.height() - 48))
        self.price = price
        self.target = target
        self.allow_empty = allow_empty
        self.items = items
        self.amount: Decimal | None = None
        root = QVBoxLayout(self)
        heading = QLabel(title, wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        heading.setObjectName("panelTitle")
        root.addWidget(heading)
        note = QLabel(
            "Для фиксированной суммы укажите количество 1. Вставляйте из таблицы три столбца без заголовков "
            "в порядке «Статья», «Количество», «Ставка».",
            wordWrap=True,
        )
        note.setObjectName("muted")
        root.addWidget(note)
        controls = QHBoxLayout()
        self.add = action(controls, "Добавить статью", self.add_row)
        action(controls, "Вставить из таблицы", self.paste)
        controls.addStretch()
        self.remove = action(controls, "Убрать строку", self.remove_row)
        root.addLayout(controls)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(("Статья затрат", "Количество", "Ставка, BYN", "Сумма, BYN"))
        self.table.setAccessibleName("Расходы по статьям")
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        for col, width in ((1, 120), (2, 134), (3, 140)):
            self.table.setColumnWidth(col, width)
        root.addWidget(self.table, 1)
        self.message = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        root.addWidget(self.message)
        self.summary = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.summary.setObjectName("deadline")
        root.addWidget(self.summary)
        bottom = QHBoxLayout()
        self.flatten = action(bottom, "Оставить только сумму", self.use_amount)
        self.flatten.setVisible(not allow_empty)
        bottom.addStretch()
        action(bottom, "Отмена", self.reject)
        self.apply_button = action(bottom, "Применить смету", self.accept, primary=True)
        root.addLayout(bottom)
        if items:
            for item in items:
                self.insert(item)
        elif current is not None:
            self.insert(CostItem(name="Исходные затраты", rate=current))
        else:
            self.insert(None)
        self.table.itemChanged.connect(self.recalculate)
        self.table.currentCellChanged.connect(self.selection_changed)
        self.table.setCurrentCell(0, 0)
        self.recalculate()

    def insert(self, item: CostItem | None) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        values = (
            item.name if item else "", format(item.quantity.normalize(), "f") if item else "1",
            f"{item.rate:.2f}" if item else "", "",
        )
        for col, value in enumerate(values):
            cell = QTableWidgetItem(value)
            if col:
                cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if col == 3:
                cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, col, cell)

    def selection_changed(self) -> None:
        self.remove.setEnabled(self.table.currentRow() >= 0)
        self.add.setEnabled(self.table.rowCount() < MAX_COST_ROWS)

    def add_row(self) -> None:
        if self.table.rowCount() >= MAX_COST_ROWS:
            return
        with QSignalBlocker(self.table):
            self.insert(None)
        self.table.setCurrentCell(self.table.rowCount() - 1, 0)
        self.table.setFocus()
        self.recalculate()

    def remove_row(self) -> None:
        if self.table.currentRow() >= 0:
            with QSignalBlocker(self.table):
                self.table.removeRow(self.table.currentRow())
            self.recalculate()

    def field(self, row: int, column: int) -> str:
        cell = self.table.item(row, column)
        return cell.text() if cell else ""

    def paste(self) -> None:
        try:
            added = clipboard_costs(QApplication.clipboard().text())
            blank = (self.table.rowCount() == 1 and not self.field(0, 0) and not self.field(0, 2))
            if self.table.rowCount() - int(blank) + len(added) > MAX_COST_ROWS:
                raise ValueError(f"В смете может быть до {MAX_COST_ROWS} строк.")
        except ValueError as exc:
            self.message.setText(str(exc))
            return
        with QSignalBlocker(self.table):
            if blank:
                self.table.setRowCount(0)
            for item in added:
                self.insert(item)
        self.table.setCurrentCell(self.table.rowCount() - len(added), 0)
        self.recalculate()

    def recalculate(self) -> None:
        self.selection_changed()
        parsed: list[CostItem] = []
        error = ""
        with QSignalBlocker(self.table):
            for row in range(self.table.rowCount()):
                cell = self.table.item(row, 3)
                assert cell is not None
                try:
                    value = parse_row(*(self.field(row, col) for col in range(3)))
                except ValueError as exc:
                    error = error or f"Строка {row + 1}. {exc}"
                    cell.setText("Проверить")
                    cell.setForeground(QColor("#9a3412"))
                else:
                    parsed.append(value)
                    cell.setText(money(value.amount))
                    cell.setForeground(QColor("#07554c"))
        self.amount = None
        if not parsed and not error and not self.allow_empty:
            error = "Добавьте хотя бы одну статью."
        if not error:
            try:
                self.amount = total_costs(parsed)
            except ValueError:
                error = "Сумма сметы превышает допустимую сумму заявки."
        self.items = tuple(parsed) if not error else ()
        self.message.setText(error)
        self.apply_button.setEnabled(not error)
        self.flatten.setEnabled(not error)
        self.summary.setVisible(self.amount is not None)
        if self.amount is None:
            return
        text = f"Затраты {money(self.amount)} BYN"
        if self.price is not None:
            result = OfferResult(self.price, self.amount, self.target)
            text += f"  ·  Прибыль {money(result.profit)} BYN  ·  Минимум {money(result.floor)} BYN"
            flag_risk(self.summary, not result.acceptable)
        self.summary.setText(text)

    def use_amount(self) -> None:
        if self.amount is not None and QMessageBox.question(
            self, "Оставить сумму", "Убрать расшифровку и перенести только итог в поле затрат?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self.items = ()
            self.accept()
