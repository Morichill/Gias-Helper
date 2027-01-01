"""Предварительная проверка и сопоставление предложений по единому запросу."""

from decimal import Decimal
from html import escape

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.procurement import ProcurementDraft
from app.core.procurement_report import price_text
from app.core.quotations import Quotation, VendorPrices, compare_vendors, import_quotes

from .purchase_spec import action


def amount(value: Decimal | None) -> str:
    return price_text(value) if value is not None else "—"


def sheet(headers: tuple[str, ...], rows: int) -> QTableWidget:
    table = QTableWidget(rows, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(46)
    table.horizontalHeader().setMinimumSectionSize(88)
    table.setAlternatingRowColors(True)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    return table


def cell(value: str, *, numeric: bool = False, highlight: bool = False) -> QTableWidgetItem:
    item = QTableWidgetItem(value)
    item.setToolTip(f"<qt>{escape(value)}</qt>")
    if numeric:
        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    if highlight:
        item.setBackground(QColor("#ddf5eb"))
        item.setForeground(QColor("#07554c"))
        font = item.font()
        font.setBold(True)
        item.setFont(font)
    return item


class QuoteImportDialog(QDialog):
    def __init__(
        self, parent: QWidget, draft: ProcurementDraft, responses: tuple[Quotation, ...],
    ) -> None:
        super().__init__(parent)
        self.draft = draft
        self.responses = responses
        self.setWindowTitle("Ответы поставщиков")
        available = self.screen().availableGeometry()
        self.resize(min(975, available.width() - 24), min(605, available.height() - 36))
        root = QVBoxLayout(self)
        self.heading = QLabel(wordWrap=True)
        self.heading.setObjectName("panelTitle")
        root.addWidget(self.heading)
        self.table = sheet(("Поставщик", "Позиция", "Было, BYN", "Ответ, BYN", "Действует до", "Действие"),
                           sum(len(r.prices) for r in responses))
        self.table.setAccessibleName("Изменения в источниках цен")
        for column in (0, 1):
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        for column, width in ((2, 112), (3, 112), (4, 120), (5, 135)):
            self.table.setColumnWidth(column, width)
        root.addWidget(self.table, 1)
        self.info = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.info.setObjectName("muted")
        self.info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.info)
        self.replace = QCheckBox("Заменить прошлые ответы этих поставщиков более свежими или исправленными")
        self.approve = QCheckBox("Проверил условия. Включить новые и заменённые цены в расчёт")
        root.addWidget(self.replace)
        root.addWidget(self.approve)
        self.summary = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        root.addWidget(self.summary)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.apply_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.apply_button.setObjectName("primary")
        self.apply_button.setText("Добавить ответы")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self.table.currentCellChanged.connect(self.describe)
        self.approve.toggled.connect(self.preview)
        self.replace.toggled.connect(self.reconsider)
        self.preview()
        self.table.setCurrentCell(0, 0)
        self.describe()

    def reconsider(self) -> None:
        self.approve.setChecked(False)
        self.preview()

    def preview(self) -> None:
        self.change = import_quotes(self.draft, self.responses, approved=self.approve.isChecked(),
                                    replace=self.replace.isChecked())
        self.heading.setText(
            f"Поставщиков — {len(self.responses)}  ·  Предложенных цен — {len(self.change.changes)}"
        )
        for row, edit in enumerate(self.change.changes):
            entry = edit.offered
            source = entry.source
            values = (
                source.origin, f"{edit.index + 1}. {source.title}",
                amount(edit.previous.source.amount if edit.previous else None), amount(source.amount),
                entry.valid_until.strftime("%d.%m.%Y") if entry.valid_until else "Не указан", edit.status,
            )
            for col, value in enumerate(values):
                self.table.setItem(row, col, cell(value, numeric=col in (2, 3)))
        affected = self.change.changed
        self.replace.setEnabled(any(c.status in ("Уже есть цена", "Заменить") for c in self.change.changes))
        self.approve.setEnabled(bool(affected))
        self.apply_button.setEnabled(bool(affected))
        self.summary.setText(
            f"Новых цен — {affected - self.change.replaces} · Замен — {self.change.replaces} · "
            f"Без переноса — {len(self.change.changes) - affected}. "
            "Просроченные, более ранние и повторные ответы останутся за пределами импорта."
        )
        self.describe()

    def describe(self) -> None:
        row = self.table.currentRow()
        if row >= 0:
            entry = self.change.changes[row].offered
            source = entry.source
            self.info.setText(" · ".join(filter(None, (
                source.origin, entry.details, source.on_date.strftime("%d.%m.%Y") if source.on_date else "",
                f"За {source.quantity.normalize():f} {source.unit}" if source.quantity is not None else "",
                source.terms,
            ))))


class SupplierComparison(QDialog):
    def __init__(self, parent: QWidget, draft: ProcurementDraft) -> None:
        super().__init__(parent)
        self.setWindowTitle("Сравнение подтверждённых предложений")
        area = self.screen().availableGeometry()
        self.resize(min(940, area.width() - 24), min(540, area.height() - 36))
        layout = QVBoxLayout(self)
        vendors = compare_vendors(draft)
        self.note = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.note.setObjectName("panelTitle")
        layout.addWidget(self.note)
        self.table = sheet(
            ("Поставщик", "Покрытие", "Итого, BYN", *(f"№ {i + 1}" for i in range(len(draft.lines)))),
            len(vendors),
        )
        self.table.setAccessibleName("Суммы за запрашиваемый объём по каждому поставщику")
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setMinimumSectionSize(112)
        self.table.setColumnWidth(2, 145)
        for i, line in enumerate(draft.lines):
            header = self.table.horizontalHeaderItem(i + 3)
            assert header is not None
            header.setToolTip(f"<qt>{escape(line.spec.subject)}</qt>")
        layout.addWidget(self.table, 1)
        self.explanation = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        layout.addWidget(self.explanation)
        hint = QLabel(
            "Суммы в BYN за весь объём. Цветом отмечены наименьшие цены по позициям. "
            "Наведите на номер столбца, чтобы увидеть наименование позиции. "
            "В таблицу входят только подтверждённые действующие ответы по шаблону.",
            wordWrap=True,
        )
        hint.setObjectName("muted")
        layout.addWidget(hint)
        buttons = QHBoxLayout()
        buttons.addStretch()
        action(buttons, "Закрыть", self.accept)
        layout.addLayout(buttons)
        self.populate(vendors, draft)

    def populate(self, vendors: tuple[VendorPrices, ...], draft: ProcurementDraft) -> None:
        if not vendors:
            self.note.setText("Нет подтверждённых ответов")
            self.explanation.setText("Загрузите файлы поставщиков и подтвердите сопоставимые цены в позициях.")
            return
        best = [min((value for v in vendors if (value := v.values[i]) is not None), default=None)
                for i in range(len(draft.lines))]
        lowest = vendors[0].total
        for row, vendor in enumerate(vendors):
            self.table.setItem(row, 0, cell(vendor.label))
            self.table.setItem(row, 1, cell(f"{vendor.count} из {len(draft.lines)}"))
            self.table.setItem(row, 2, cell(amount(vendor.total), numeric=True,
                                            highlight=lowest is not None and vendor.total == lowest))
            for col, value in enumerate(vendor.values):
                self.table.setItem(row, col + 3, cell(amount(value), numeric=True,
                                                      highlight=value is not None and value == best[col]))
        self.note.setText(
            f"Минимум по полному предложению — {amount(lowest)} BYN" if lowest is not None
            else "Полных предложений пока нет"
        )
        if all(v is not None for v in best):
            separate = sum((v for v in best if v is not None), Decimal(0))
            self.explanation.setText(
                f"Сумма минимальных цен по позициям — {amount(separate)} BYN. "
                "До выбора поставщиков сверьте возможность частичной поставки и общие расходы."
            )
        else:
            self.explanation.setText("Есть позиции без действующих цен. Суммы неполных предложений не сравниваются.")
