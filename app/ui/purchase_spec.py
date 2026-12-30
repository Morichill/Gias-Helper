"""Подготовка задания из карточки товара в разделе покупателя."""

from collections.abc import Callable
from html import escape
from typing import cast

from PySide6.QtCore import QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.config import MINSK
from app.core.product_card import FactOrigin, plain_text, product_origin
from app.core.purchase_spec import (
    MAX_REQUIREMENTS,
    QUANTITY,
    PurchaseSpec,
    SpecRow,
    listing_source,
    pasted_requirements,
)
from app.core.text import norm

ORIGINS = {"schema": "Карточка", "table": "Таблица сайта", "manual": "Вручную"}


def action(layout: QHBoxLayout, text: str, slot: Callable[[], None], primary: bool = False) -> QPushButton:
    button = QPushButton(text)
    if primary:
        button.setObjectName("primary")
    button.clicked.connect(slot)
    layout.addWidget(button)
    return button


def line_edit(caption: str, limit: int, value: str = "") -> QLineEdit:
    field = QLineEdit(value, placeholderText=caption)
    field.setAccessibleName(caption)
    field.setMaxLength(limit)
    return field


def dialog_buttons(dialog: QDialog, layout: QVBoxLayout | QFormLayout) -> QDialogButtonBox:
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
    )
    buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Применить")
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    if isinstance(layout, QFormLayout):
        layout.addRow(buttons)
    else:
        layout.addWidget(buttons)
    return buttons


class PurchaseSpecEditor(QWidget):
    price_added = Signal(object)
    archive_requested = Signal(str)
    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.saved = PurchaseSpec()
        root = QVBoxLayout(self)
        self.status = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)

        source_row = QHBoxLayout()
        self.source_details = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.source_details.setMinimumWidth(0)
        source_row.addWidget(self.source_details, 1)
        self.open_source = action(source_row, "Источник", self.visit_source)
        self.add_price = action(source_row, "Цена в подборку", self.transfer_price)
        action(source_row, "Вставить данные", self.paste_rows)
        action(source_row, "Найти в архиве", self.search_archive)
        root.addLayout(source_row)

        subject_row = QHBoxLayout()
        self.subject = line_edit("Общее наименование предмета закупки", 240)
        self.quantity = line_edit("Количество", 32)
        self.quantity.setMaximumWidth(105)
        self.unit = line_edit("Ед. изм.", 32)
        self.unit.setMaximumWidth(105)
        self.okrb = line_edit("Код ОКРБ", 32)
        self.okrb.setMaximumWidth(120)
        for field in (self.subject, self.quantity, self.unit, self.okrb):
            subject_row.addWidget(field, 1 if field is self.subject else 0)
            field.textChanged.connect(self.schedule_draft)
        root.addLayout(subject_row)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(("В ТЗ", "Параметр", "Требование", "Источник"))
        self.table.setAccessibleName("Требования к товару")
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(1, 200)
        self.table.itemChanged.connect(self.schedule_draft)
        self.table.itemSelectionChanged.connect(self.update_row_actions)
        root.addWidget(self.table, 1)

        rows = QHBoxLayout()
        self.add_button = action(rows, "Добавить строку", self.add_row)
        self.remove_button = action(rows, "Удалить строку", self.remove_rows)
        self.rows_label = QLabel(textFormat=Qt.TextFormat.PlainText)
        rows.addWidget(self.rows_label, 1)
        self.terms_button = action(rows, "Поставка и приёмка", self.edit_terms)
        root.addLayout(rows)
        root.addWidget(self.status)
        self.present(PurchaseSpec())

    def current(self) -> PurchaseSpec:
        requirements = []
        for index in range(self.table.rowCount()):
            mark, name, value, source = (self.table.item(index, column) for column in range(4))
            assert mark is not None and name is not None and value is not None and source is not None
            requirements.append(SpecRow(
                parameter=plain_text(name.text(), 140),
                requirement=plain_text(value.text(), 800),
                included=mark.checkState() == Qt.CheckState.Checked,
                origin=cast(FactOrigin, source.data(Qt.ItemDataRole.UserRole)),
            ))
        return PurchaseSpec(
            source=self.saved.source, subject=self.subject.text(), quantity=self.quantity.text(),
            unit=self.unit.text(), okrb=self.okrb.text(), delivery=self.saved.delivery,
            acceptance=self.saved.acceptance, warranty=self.saved.warranty,
            requirements=tuple(requirements),
        )

    def present(self, draft: PurchaseSpec) -> None:
        self.saved = draft
        fields = (self.subject, self.quantity, self.unit, self.okrb)
        with QSignalBlocker(self.table), QSignalBlocker(self.subject), QSignalBlocker(self.quantity), \
                QSignalBlocker(self.unit), QSignalBlocker(self.okrb):
            for field, value in zip(fields, (draft.subject, draft.quantity, draft.unit, draft.okrb), strict=True):
                field.setText(value)
            self.table.setRowCount(0)
            for rule in draft.requirements:
                self.insert_row(rule)
        self.status.clear()
        self.refresh_source()
        self.update_row_actions()

    def refresh_source(self) -> None:
        source = self.saved.source
        self.source_details.setVisible(source is not None)
        self.open_source.setVisible(bool(source and source.url))
        self.add_price.setVisible(bool(source and source.price and source.url))
        if source is None:
            self.source_details.clear()
            return
        price = f" · {source.price.amount:.2f} {source.price.currency}" if source.price else ""
        date = source.observed_at.astimezone(MINSK).strftime("%d.%m.%Y")
        self.source_details.setText(f"{plain_text(source.title, 130)} · {product_origin(source)} · {date}{price}")
        details = (source.title, source.brand, source.model, source.sku, source.url)
        self.source_details.setToolTip("<qt>" + "<br>".join(escape(value) for value in details if value) + "</qt>")

    def insert_row(self, value: SpecRow) -> None:
        with QSignalBlocker(self.table):
            index = self.table.rowCount()
            self.table.insertRow(index)
            mark = QTableWidgetItem()
            mark.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            mark.setCheckState(Qt.CheckState.Checked if value.included else Qt.CheckState.Unchecked)
            origin = QTableWidgetItem(ORIGINS[value.origin])
            origin.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
            origin.setData(Qt.ItemDataRole.UserRole, value.origin)
            for column, item in enumerate((mark, QTableWidgetItem(value.parameter), QTableWidgetItem(value.requirement), origin)):
                self.table.setItem(index, column, item)

    def update_row_actions(self) -> None:
        count = self.table.rowCount()
        active = sum(
            mark.checkState() == Qt.CheckState.Checked for row in range(count)
            if (mark := self.table.item(row, 0)) is not None
        )
        self.add_button.setEnabled(count < MAX_REQUIREMENTS)
        self.remove_button.setEnabled(bool(self.table.selectedItems()))
        self.rows_label.setText(f"В задании {active} из {count}")

    def add_row(self) -> None:
        if self.table.rowCount() >= MAX_REQUIREMENTS:
            return
        with QSignalBlocker(self.table):
            self.insert_row(SpecRow())
        index = self.table.rowCount() - 1
        self.table.setCurrentCell(index, 1)
        if item := self.table.item(index, 1):
            self.table.editItem(item)
        self.schedule_draft()

    def remove_rows(self) -> None:
        indexes = sorted({item.row() for item in self.table.selectedItems()}, reverse=True)
        with QSignalBlocker(self.table):
            for index in indexes:
                self.table.removeRow(index)
        self.schedule_draft()

    def paste_rows(self) -> None:
        text, accepted = QInputDialog.getMultiLineText(
            self, "Вставка характеристик", "По одному параметру в строке. Формат «параметр: значение» или две колонки из таблицы.",
        )
        if not accepted:
            return
        rows = self.current().requirements
        existing = {(norm(item.parameter), norm(item.requirement)) for item in rows}
        new = [rule for rule in pasted_requirements(text) if (
            norm(rule.parameter), norm(rule.requirement),
        ) not in existing]
        new = new[:MAX_REQUIREMENTS - len(rows)]
        if not new:
            self.status.setText("Новых строк для вставки нет.")
            return
        with QSignalBlocker(self.table):
            for rule in new:
                self.insert_row(rule)
        self.status.setText(f"Добавлено строк вручную — {len(new)}.")
        self.schedule_draft()

    def edit_terms(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Условия закупки")
        layout = QFormLayout(dialog)
        fields: dict[str, QPlainTextEdit] = {}
        for key, label in (
            ("delivery", "Место и срок поставки"),
            ("warranty", "Гарантия"),
            ("acceptance", "Приёмка и документы"),
        ):
            field = QPlainTextEdit(getattr(self.saved, key))
            field.setFixedHeight(75)
            field.setTabChangesFocus(True)
            layout.addRow(label, field)
            fields[key] = field
        dialog.resize(600, 330)
        dialog_buttons(dialog, layout)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.saved = self.saved.model_copy(update={
                key: field.toPlainText().strip()[:1600] for key, field in fields.items()
            })
            self.schedule_draft()

    def visit_source(self) -> None:
        if self.saved.source and self.saved.source.url:
            if not QDesktopServices.openUrl(QUrl(self.saved.source.url)):
                self.status.setText("Открыть страницу в браузере не удалось.")

    def search_archive(self) -> None:
        if subject := self.subject.text().strip():
            self.archive_requested.emit(subject)
        else:
            self.status.setText("Укажите общее наименование товара для поиска в архиве.")

    def transfer_price(self) -> None:
        card = self.saved.source
        if card is None or card.price is None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Цена из каталога")
        layout = QFormLayout(dialog)
        layout.addRow(QLabel(
            f"Цена страницы — {card.price.amount:.2f} {card.price.currency}. "
            "Укажите объём товара за эту цену.",
            wordWrap=True,
        ))
        pack = line_edit("Например, 1", 32)
        measure = line_edit("Например, упаковка", 32)
        layout.addRow("Количество за цену", pack)
        layout.addRow("Единица измерения", measure)
        dialog_buttons(dialog, layout)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                quantity = QUANTITY.validate_python(pack.text().strip().replace(",", "."))
                source = listing_source(card, quantity, measure.text())
            except ValueError:
                self.status.setText("Введите положительное количество за указанную цену и единицу измерения.")
                return
            self.price_added.emit(source)

    def schedule_draft(self) -> None:
        self.update_row_actions()
        self.changed.emit()
