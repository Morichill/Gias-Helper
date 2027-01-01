"""Предварительный расчёт снижения без изменения исходной заявки."""

from decimal import Decimal
from functools import partial
from html import escape
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.bid import BidScenario, OfferResult

from .files import atomic_write


def money(value: Decimal) -> str:
    return f"{value:,.2f}".replace(",", "\u202f").replace(".", ",")


def flag_risk(label: QLabel, warning: bool) -> None:
    if label.property("risk") != warning:
        label.setProperty("risk", warning)
        label.style().unpolish(label)
        label.style().polish(label)


def offer_cells(result: OfferResult) -> tuple[str, ...]:
    return (
        money(result.profit), f"{money(result.margin)} %" if result.margin is not None else "—",
        money(result.floor), money(result.reserve), result.status,
    )


def show_values(table: QTableWidget, row: int, start: int, values: tuple[str, ...], bold: bool = False) -> None:
    for col, value in enumerate(values, start):
        item = QTableWidgetItem(value)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        item.setToolTip(f"<qt>{escape(value)}</qt>")
        if 0 < col < table.columnCount() - 1:
            item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        caution = col == table.columnCount() - 1 and value in ("Убыток", "Ниже цели", "Нулевая цена")
        if caution:
            item.setForeground(QColor("#973c22"))
            item.setBackground(QColor("#fff0e4"))
        if bold or caution:
            font = item.font()
            font.setBold(True)
            item.setFont(font)
        table.setItem(row, col, item)


class BidScenarioDialog(QDialog):
    def __init__(self, parent: QWidget, title: str, original: BidScenario) -> None:
        super().__init__(parent)
        self.original = original
        self.title = title
        self.limit = original.discount_limit()
        self.setWindowTitle("Снижение цены предложения")
        available = self.screen().availableGeometry()
        self.resize(min(1080, available.width() - 32), min(535, available.height() - 48))
        root = QVBoxLayout(self)
        root.addWidget(QLabel(title, wordWrap=True, textFormat=Qt.TextFormat.PlainText))
        target = original.total.target
        basis = "Безубыточность" if target is None else f"Целевая маржа {money(target)} %"
        limit = (f"Предел снижения {money(self.limit)} %" if self.limit is not None
                 else "Проверьте исходные цены до снижения")
        hint = QLabel(f"{basis}  ·  {limit}", wordWrap=True)
        hint.setObjectName("panelTitle")
        root.addWidget(hint)
        controls = QHBoxLayout()
        controls.addWidget(QLabel("Снижение"))
        self.percent = QDoubleSpinBox()
        self.percent.setAccessibleName("Снижение от исходных цен в процентах")
        self.percent.setRange(0, 100)
        self.percent.setDecimals(2)
        self.percent.setSingleStep(0.5)
        self.percent.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
        self.percent.setSuffix(" %")
        controls.addWidget(self.percent)
        for percent in (0, 1, 3, 5, 10):
            button = QPushButton(f"{percent} %")
            button.setAutoDefault(False)
            button.clicked.connect(partial(self.percent.setValue, float(percent)))
            controls.addWidget(button)
        if self.limit is not None:
            boundary = QPushButton("До предела")
            boundary.clicked.connect(partial(self.percent.setValue, float(self.limit)))
            boundary.setAutoDefault(False)
            controls.addWidget(boundary)
        controls.addStretch()
        root.addLayout(controls)
        self.table = QTableWidget(1 + len(original.lots), 9)
        self.table.setAccessibleName("Прибыль и запас цены после снижения, суммы в BYN")
        self.table.setHorizontalHeaderLabels((
            "Лот", "Было", "Новая цена", "Затраты", "Прибыль", "Маржа", "Минимум", "Запас", "Результат",
        ))
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(58)
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        root.addWidget(self.table, 1)
        self.message = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.message.setObjectName("deadline")
        root.addWidget(self.message)
        explanation = QLabel(
            "Суммы в BYN. Запас — разница между новой ценой и минимумом. "
            "Предел рассчитан с шагом 0,01 % с учётом округления цен каждого лота до копеек.",
            wordWrap=True,
        )
        explanation.setObjectName("muted")
        root.addWidget(explanation)
        bottom = QHBoxLayout()
        sheet = QPushButton("Выгрузить XLSX")
        sheet.clicked.connect(self.export)
        bottom.addWidget(sheet)
        bottom.addStretch()
        close = QPushButton("Закрыть")
        close.clicked.connect(self.reject)
        bottom.addWidget(close)
        self.apply_button = QPushButton("Перенести цены в заявку")
        self.apply_button.setObjectName("primary")
        self.apply_button.clicked.connect(self.confirm_prices)
        bottom.addWidget(self.apply_button)
        root.addLayout(bottom)
        self.percent.valueChanged.connect(self.update_scenario)
        self.update_scenario()

    @property
    def discount(self) -> Decimal:
        return Decimal(str(self.percent.value()))

    def update_scenario(self) -> None:
        self.trial = self.original.discount(self.discount)
        total = self.trial.total
        show_values(self.table, 0, 0, (
            "Итого", money(self.original.total.price), money(total.price), money(total.costs),
            *offer_cells(total),
        ), True)
        for i, ((lot, before), (_, after)) in enumerate(zip(self.original.lots, self.trial.lots, strict=True), 1):
            show_values(self.table, i, 0, (
                lot, money(before.price), money(after.price), money(after.costs), *offer_cells(after),
            ))
        saving = self.original.total.price - total.price
        text = f"Снижение на {money(saving)} BYN  ·  Прибыль {money(total.profit)} BYN"
        if risky := self.trial.at_risk:
            text += "  ·  Проверьте лоты " + ", ".join(risky[:5])
            if len(risky) > 5:
                text += f" и ещё {len(risky) - 5}"
        elif not total.acceptable:
            text += "  ·  " + total.status
        self.message.setText(text)
        flag_risk(self.message, bool(self.trial.at_risk) or not total.acceptable)
        self.apply_button.setEnabled(saving > 0 and total.price > 0 and all(r.price > 0 for _, r in self.trial.lots))

    def confirm_prices(self) -> None:
        warning = ""
        if self.trial.at_risk or not self.trial.total.acceptable:
            warning = "Цена ниже минимума. "
        if QMessageBox.question(
            self, "Перенос расчёта",
            f"{warning}Заменить цены в черновике заявки на сумму {money(self.trial.total.price)} BYN? "
            "Отметки проверки цены и пакета будут сняты.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self.accept()

    def export(self) -> None:
        from app.core.bid_report import bid_xlsx

        path, _ = QFileDialog.getSaveFileName(self, "Расчёт заявки", "Расчёт заявки.xlsx", "Excel (*.xlsx)")
        if not path:
            return
        target = Path(path)
        if target.suffix.casefold() != ".xlsx":
            target = Path(path + ".xlsx")
            if target.exists() and QMessageBox.question(
                self, "Перезапись файла", "Заменить существующий файл?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
        try:
            atomic_write(target, bid_xlsx(self.title, self.original, self.discount))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Не удалось сохранить расчёт", str(exc))
