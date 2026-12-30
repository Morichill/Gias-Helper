"""Подготовка задания из карточки товара в разделе покупателя."""

from collections.abc import Callable
from html import escape
from pathlib import Path
from typing import Literal, cast

from pydantic import ValidationError
from PySide6.QtCore import QSignalBlocker, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QDragEnterEvent, QDragMoveEvent, QDropEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.config import MINSK
from app.core.product_card import FactOrigin, ProductCard, plain_text, product_origin
from app.core.product_http import MAX_URL, product_url
from app.core.purchase_spec import (
    MAX_REQUIREMENTS,
    QUANTITY,
    PurchaseSpec,
    SpecRow,
    docx_bytes,
    listing_source,
    pasted_requirements,
    prepare_purchase_spec,
)
from app.core.text import norm

from .files import JsonDraftStore, atomic_write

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


class ProductLinkEdit(QLineEdit):
    link_dropped = Signal()

    @staticmethod
    def link(event: QDropEvent) -> QUrl | None:
        links = event.mimeData().urls()
        if len(links) == 1 and links[0].scheme() in ("http", "https"):
            return links[0]
        return None

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self.link(event):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if self.link(event):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if link := self.link(event):
            self.setText(link.toString(QUrl.ComponentFormattingOption.FullyEncoded))
            event.acceptProposedAction()
            self.link_dropped.emit()
        else:
            super().dropEvent(event)


class PurchaseSpecPage(QWidget):
    import_requested = Signal(str)
    cancel_requested = Signal()
    price_added = Signal(object)
    archive_requested = Signal(str)

    def __init__(self, draft_path: Path | None) -> None:
        super().__init__()
        self.store = JsonDraftStore(draft_path, PurchaseSpec) if draft_path is not None else None
        self.saved = PurchaseSpec()
        self.autosave = False
        self.pending = False
        self.timer = QTimer(self, singleShot=True, interval=500)
        self.timer.timeout.connect(self.flush_draft)

        root = QVBoxLayout(self)
        title = QLabel("Техническое задание по ссылке")
        title.setObjectName("panelTitle")
        root.addWidget(title)
        row = QHBoxLayout()
        self.url = ProductLinkEdit(placeholderText="Публичная ссылка на карточку товара")
        self.url.setAccessibleName("Публичная ссылка на карточку товара")
        self.url.setMaxLength(MAX_URL * 2)
        self.url.setClearButtonEnabled(True)
        row.addWidget(self.url, 1)
        self.load_button = action(row, "Загрузить товар", self.load_product, primary=True)
        self.cancel_button = action(row, "Отменить", self.cancel_import)
        self.cancel_button.hide()
        self.manual_button = action(row, "Вставить данные", self.paste_rows)
        self.url.returnPressed.connect(self.load_product)
        self.url.link_dropped.connect(self.load_product)
        root.addLayout(row)
        self.status = QLabel(
            "Вставьте ссылку, проверьте характеристики и заполните реквизиты закупки.",
            textFormat=Qt.TextFormat.PlainText, wordWrap=True,
        )
        self.status.setObjectName("muted")
        root.addWidget(self.status)

        source_row = QHBoxLayout()
        self.source_details = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.source_details.setMinimumWidth(0)
        source_row.addWidget(self.source_details, 1)
        self.open_source = action(source_row, "Источник", self.visit_source)
        self.add_price = action(source_row, "Цена в подборку", self.transfer_price)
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
        action(rows, "Найти в архиве", self.search_archive)
        root.addLayout(rows)
        self.draft_notice = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.draft_notice.setObjectName("muted")
        self.draft_notice.hide()
        root.addWidget(self.draft_notice)

        files = QHBoxLayout()
        self.new_button = action(files, "Новый", self.new_draft)
        self.open_button = action(files, "Открыть", self.open_draft)
        action(files, "Сохранить", lambda: self.write_file("json"))
        self.appendix = QCheckBox("Справка об источнике")
        files.addWidget(self.appendix, 1)
        action(files, "Выгрузить DOCX", lambda: self.write_file("docx"), primary=True)
        root.addLayout(files)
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
        if self.saved.source != draft.source:
            self.appendix.setChecked(False)
        self.saved = draft
        fields = (self.subject, self.quantity, self.unit, self.okrb)
        with QSignalBlocker(self.table), QSignalBlocker(self.subject), QSignalBlocker(self.quantity), \
                QSignalBlocker(self.unit), QSignalBlocker(self.okrb):
            for field, value in zip(fields, (draft.subject, draft.quantity, draft.unit, draft.okrb), strict=True):
                field.setText(value)
            self.table.setRowCount(0)
            for rule in draft.requirements:
                self.insert_row(rule)
        self.url.setText(draft.source.url if draft.source else "")
        self.refresh_source()
        self.update_row_actions()

    def refresh_source(self) -> None:
        source = self.saved.source
        self.source_details.setVisible(source is not None)
        self.open_source.setVisible(bool(source and source.url))
        self.add_price.setVisible(bool(source and source.price and source.url))
        self.appendix.setEnabled(source is not None)
        if source is None:
            self.appendix.setChecked(False)
            self.source_details.clear()
            return
        price = f" · {source.price.amount:.2f} {source.price.currency}" if source.price else ""
        date = source.observed_at.astimezone(MINSK).strftime("%d.%m.%Y")
        self.source_details.setText(f"{plain_text(source.title, 130)} · {product_origin(source)} · {date}{price}")
        details = (source.title, source.brand, source.model, source.sku, source.url)
        self.source_details.setToolTip("<qt>" + "<br>".join(escape(value) for value in details if value) + "</qt>")

    def insert_row(self, value: SpecRow) -> None:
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
        self.add_button.setEnabled(count < MAX_REQUIREMENTS and not self.pending)
        self.remove_button.setEnabled(bool(self.table.selectedItems()) and not self.pending)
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

    def set_pending(self, pending: bool) -> None:
        self.pending = pending
        self.url.setEnabled(not pending)
        self.load_button.setEnabled(not pending)
        self.manual_button.setEnabled(not pending)
        self.new_button.setEnabled(not pending)
        self.open_button.setEnabled(not pending)
        self.table.setEnabled(not pending)
        self.cancel_button.setVisible(pending)
        self.cancel_button.setEnabled(pending)
        self.update_row_actions()

    def load_product(self) -> None:
        if self.pending:
            return
        try:
            url = product_url(self.url.text())
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if self.table.rowCount() and QMessageBox.question(
            self, "Загрузить другой товар", "Заменить строки требований характеристиками из новой карточки?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self.set_pending(True)
        self.status.setText("Загружаем карточку товара…")
        self.import_requested.emit(url)

    def cancel_import(self) -> None:
        self.cancel_button.setEnabled(False)
        self.status.setText("Отменяем загрузку…")
        self.cancel_requested.emit()

    def import_failed(self, message: str) -> None:
        self.set_pending(False)
        self.status.setText(message)

    def show_products(self, options: list[ProductCard]) -> None:
        self.set_pending(False)
        if not options:
            self.status.setText("Загрузка отменена.")
            return
        card = options[0]
        if len(options) > 1:
            names = [
                f"{index}. {candidate.title} · {candidate.model or candidate.sku or len(candidate.facts)}"
                for index, candidate in enumerate(options, 1)
            ]
            selected, accepted = QInputDialog.getItem(
                self, "Выбор товара", "На странице несколько карточек. Укажите нужную.", names, editable=False,
            )
            if not accepted:
                self.status.setText("Карточка не выбрана. Открытый черновик сохранён.")
                return
            card = options[names.index(selected)]
        draft = prepare_purchase_spec(card, self.current())
        self.present(draft)
        if card.facts:
            self.status.setText(f"Импортировано {len(card.facts)} характеристик. Уточните требования и отметьте нужные строки.")
        else:
            self.status.setText("Карточка загружена. В ней нет распознанных характеристик, добавьте строки вручную.")
        self.schedule_draft()
        self.subject.setFocus()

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

    def restore_draft(self) -> None:
        if self.store is None:
            return
        try:
            draft = self.store.read()
        except (OSError, ValueError):
            self.notice("Черновик не прочитан. Сохраните работу в отдельный JSON.")
            return
        if draft is not None:
            self.present(draft)
            self.notice("Локальный черновик восстановлен.")
        self.autosave = True

    def notice(self, message: str) -> None:
        self.draft_notice.setText(message)
        self.draft_notice.setVisible(bool(message))

    def schedule_draft(self) -> None:
        self.update_row_actions()
        if self.autosave:
            self.timer.start()

    def flush_draft(self) -> None:
        self.timer.stop()
        if self.store is None or not self.autosave:
            return
        try:
            self.store.write(self.current())
        except (OSError, ValueError) as exc:
            self.notice(f"Черновик не сохранён. {exc}")
        else:
            self.notice("Черновик сохранён автоматически.")

    def confirm_replace(self) -> bool:
        if self.pending:
            return False
        if self.current() == PurchaseSpec():
            return True
        return QMessageBox.question(
            self, "Открытое задание", "Заменить текущее задание? Сохраните его в JSON, если нужно вернуться к нему.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def new_draft(self) -> None:
        if self.confirm_replace():
            self.present(PurchaseSpec())
            self.status.setText("Вставьте ссылку на товар или добавьте требования вручную.")
            self.schedule_draft()

    def open_draft(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Открыть задание", "", "Задание (*.json)")
        if not path or not self.confirm_replace():
            return
        try:
            with Path(path).open("rb") as stream:
                data = stream.read(1024 * 1024 + 1)
            if len(data) > 1024 * 1024:
                raise ValueError("Файл задания превышает 1 МБ.")
            draft = PurchaseSpec.model_validate_json(data)
        except (OSError, ValidationError, ValueError):
            self.status.setText("Файл задания не удалось прочитать. Открытый черновик сохранён.")
            return
        self.present(draft)
        self.status.setText("Задание открыто.")
        self.schedule_draft()

    def write_file(self, kind: Literal["docx", "json"]) -> None:
        draft = self.current()
        try:
            if kind == "docx":
                content = docx_bytes(draft, include_source=self.appendix.isChecked())
            else:
                content = draft.model_dump_json(indent=2).encode("utf-8")
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        caption = "Задание Word (*.docx)" if kind == "docx" else "Черновик задания (*.json)"
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить задание", f"Техническое задание.{kind}", caption)
        if not path:
            return
        target = Path(path)
        if target.suffix.casefold() != f".{kind}":
            target = target.with_name(f"{target.name}.{kind}")
            if target.exists() and QMessageBox.question(
                self, "Перезапись файла", "Файл с этим именем уже существует. Заменить его?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
        try:
            atomic_write(target, content)
        except OSError as exc:
            self.status.setText(f"Не удалось сохранить задание. {exc}")
        else:
            self.status.setText(f"Сохранено — {target.name}")
