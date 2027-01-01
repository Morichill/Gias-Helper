"""Выбор позиции закупки и проверка отобранных в исследовании источников."""

from html import escape

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.market import KINDS, MarketSource
from app.core.market_transfer import TransferPreview, preview_transfer
from app.core.procurement import MAX_LINES, ProcurementLine
from app.core.procurement_report import display_unit_price
from app.core.purchase_spec import PurchaseSpec

from .purchase_spec import line_edit


class MarketTransferDialog(QDialog):
    def __init__(
        self, parent: QWidget, sources: tuple[MarketSource, ...], lines: tuple[ProcurementLine, ...],
        current: int, defaults: PurchaseSpec,
    ) -> None:
        super().__init__(parent)
        self.sources = sources
        self.lines = lines
        self.defaults = defaults
        self.setWindowTitle("Источники для обоснования цены")
        size = self.screen().availableGeometry()
        self.resize(min(910, size.width() - 24), min(565, size.height() - 32))
        layout = QVBoxLayout(self)
        self.destination = QComboBox()
        self.destination.setAccessibleName("Куда перенести выбранные источники")
        self.destination.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        for index, line in enumerate(lines):
            title = line.spec.subject or (line.spec.source.title if line.spec.source else "Без названия")
            self.destination.addItem(f"{index + 1}. {title} · {line.spec.unit or 'нет единицы'}", index)
        if len(lines) < MAX_LINES:
            self.destination.addItem("Создать новую позицию", -1)
        if 0 <= current < len(lines):
            self.destination.setCurrentIndex(current)
        form = QFormLayout()
        form.addRow("Позиция", self.destination)
        self.subject = line_edit("Общее наименование товара", 240, defaults.subject)
        self.quantity = line_edit("Сколько закупить", 32, defaults.quantity)
        self.unit = line_edit("Единица", 32, defaults.unit)
        details = QHBoxLayout()
        details.addWidget(self.subject, 4)
        details.addWidget(self.quantity, 2)
        details.addWidget(self.unit, 1)
        self.details = details
        self.form = form
        form.addRow("Новая позиция", details)
        layout.addLayout(form)

        self.table = QTableWidget(len(sources), 4)
        self.table.setHorizontalHeaderLabels(("Источник", "Вид", "За ед., BYN", "После переноса"))
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(52)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in ((1, 150), (2, 114), (3, 184)):
            self.table.setColumnWidth(col, width)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setAccessibleName("Предварительная сверка цен и документов")
        for row, source in enumerate(sources):
            amount = source.unit_price
            for col, text in enumerate((
                f"{source.origin}\n{source.title}", KINDS[source.kind],
                f"{display_unit_price(amount)}\nза {source.unit}" if amount is not None else "—",
            )):
                item = QTableWidgetItem(text)
                item.setToolTip(f"<qt>{escape(text)}</qt>")
                self.table.setItem(row, col, item)
        layout.addWidget(self.table, 1)
        self.confirm = QCheckBox("Сверил условия и единицы. Включить подходящие цены в расчёт")
        layout.addWidget(self.confirm)
        self.note = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        layout.addWidget(self.note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.transfer = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.transfer.setObjectName("primary")
        self.transfer.setText("Перенести")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.destination.currentIndexChanged.connect(self.change_position)
        for field in (self.subject, self.quantity, self.unit):
            field.textChanged.connect(self.change_position)
        self.confirm.toggled.connect(self.update_preview)
        self.change_position()

    @property
    def target(self) -> int:
        return int(self.destination.currentData())

    def change_position(self) -> None:
        self.form.setRowVisible(self.details, self.target == -1)
        self.confirm.setChecked(False)
        self.update_preview()

    def update_preview(self) -> None:
        if self.target == -1:
            line = ProcurementLine(spec=PurchaseSpec(
                subject=self.subject.text(), unit=self.unit.text(), quantity=self.quantity.text(),
                okrb=self.defaults.okrb,
            ))
        else:
            line = self.lines[self.target]
        self.preview: TransferPreview = preview_transfer(line, self.sources, confirm=self.confirm.isChecked())
        for row, label in enumerate(self.preview.verdicts):
            self.table.setItem(row, 3, QTableWidgetItem(label))
        new_count = len(self.preview.additions)
        eligible = sum(s in ("В расчёте", "Ждёт подтверждения") for s in self.preview.verdicts)
        accepted = sum(item.source.included for item in self.preview.additions)
        self.confirm.setEnabled(eligible > 0)
        self.transfer.setEnabled(not self.preview.error)
        self.note.setText(self.preview.error or (
            f"Новых источников — {new_count} · Повторов — {len(self.sources) - new_count} · "
            f"Войдут в расчёт — {accepted}. Документы сохранятся для справки."
        ))
