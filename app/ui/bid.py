"""Подготовка заявки по выбранной закупке."""

from decimal import InvalidOperation
from pathlib import Path

from pydantic import ValidationError
from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.bid import CHECKS, DECISIONS, BidPlan, LotQuote, parse_amount
from app.core.config import MINSK
from app.database.models import Tender

from .files import atomic_write


class BidDialog(QDialog):
    save_requested = Signal(object)

    def __init__(
        self, parent: QWidget, tender: Tender, lot_numbers: list[str], portal: str
    ) -> None:
        super().__init__(parent)
        self.tender = tender
        self.portal = portal
        self.original = (
            BidPlan.model_validate(tender.bid_plan) if tender.bid_plan is not None else None
        )
        plan = self.original or BidPlan(revision=tender.revision)
        self.quote_lines = {quote.lot: quote for quote in plan.quotes}
        self.pending = False
        self.setWindowTitle(f"Подготовка заявки · № {tender.external_id}")
        available = self.screen().availableGeometry()
        self.resize(min(740, available.width() - 16), min(720, available.height() - 40))

        layout = QVBoxLayout(self)
        self.form_scroll = QScrollArea(widgetResizable=True)
        content = QWidget()
        form = QFormLayout(content)
        self.form_scroll.setWidget(content)
        layout.addWidget(self.form_scroll)
        title = QLabel(tender.title, textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        form.addRow(title)
        deadline = tender.submission_deadline
        self.deadline = (
            deadline.astimezone(MINSK).strftime("%d.%m.%Y %H:%M (Минск)")
            if deadline
            else "Не указан"
        )
        form.addRow("Приём заявок", QLabel(self.deadline))
        revised = plan.revision != tender.revision
        if revised:
            notice = QLabel(
                f"Опубликована редакция № {tender.revision}. Сверьте условия, лоты и расчёт заново.",
                wordWrap=True,
            )
            notice.setObjectName("deadline")
            form.addRow(notice)

        self.decision = QComboBox()
        for key, name in DECISIONS.items():
            self.decision.addItem(name, key)
        self.decision.setCurrentIndex(self.decision.findData(plan.decision))
        form.addRow("Решение", self.decision)
        self.lots = QListWidget()
        self.lots.setFixedHeight(86)
        self.lots.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.lots.setTextElideMode(Qt.TextElideMode.ElideRight)
        lot_titles = {lot.lot_number: lot.name for lot in reversed(tender.lots)}
        for number in lot_numbers:
            lot_name = lot_titles.get(number)
            item = QListWidgetItem(
                f"Лот {number} · {lot_name}" if lot_name else f"Лот {number}", self.lots,
            )
            item.setToolTip(item.text())
            item.setData(Qt.ItemDataRole.UserRole, number)
            item.setCheckState(
                Qt.CheckState.Checked if number in plan.lots else Qt.CheckState.Unchecked
            )
        form.addRow("Лоты", self.lots if lot_numbers else QLabel("В карточке нет номеров лотов"))

        price_mode = QHBoxLayout()
        self.by_lot = QCheckBox("Считать по лотам")
        self.by_lot.setChecked(plan.by_lot and bool(lot_numbers))
        self.by_lot.setEnabled(bool(lot_numbers))
        price_mode.addWidget(self.by_lot)
        self.edit_quotes = QPushButton("Цены и затраты по лотам…")
        self.edit_quotes.clicked.connect(self.open_quotes)
        price_mode.addWidget(self.edit_quotes)
        price_mode.addStretch()
        form.addRow("Расчёт", price_mode)
        self.price = QLineEdit()
        self.costs = QLineEdit()
        for field, amount, name in (
            (self.price, plan.price, "Цена предложения, BYN"),
            (self.costs, plan.costs, "Полные затраты, BYN"),
        ):
            field.setPlaceholderText("0,00")
            if amount is not None:
                field.setText(format(amount, ".2f"))
            field.textChanged.connect(self.update_estimate)
            form.addRow(name, field)
        self.margin = QLineEdit(
            "" if plan.target_margin is None else format(plan.target_margin, "f"),
            placeholderText="Необязательно, от 0 до 99,99",
        )
        self.margin.textChanged.connect(self.update_estimate)
        form.addRow("Целевая маржа, %", self.margin)
        self.estimate = QLabel(wordWrap=True)
        self.estimate.setObjectName("deadline")
        form.addRow(self.estimate)

        self.checks = {key: QCheckBox(name) for key, name in CHECKS.items()}
        for key, toggle in self.checks.items():
            toggle.setChecked(not revised and key in plan.checked)
            form.addRow(toggle)
        self.lots.itemChanged.connect(self.lots_changed)
        self.price.textChanged.connect(self.reset_price_check)
        self.costs.textChanged.connect(self.reset_price_check)
        self.margin.textChanged.connect(self.reset_price_check)
        self.by_lot.toggled.connect(self.reset_price_check)
        self.by_lot.toggled.connect(self.update_estimate)
        self.by_lot.toggled.connect(lambda checked: form.setRowVisible(self.price, not checked))
        self.by_lot.toggled.connect(lambda checked: form.setRowVisible(self.costs, not checked))
        form.setRowVisible(self.price, not self.by_lot.isChecked())
        form.setRowVisible(self.costs, not self.by_lot.isChecked())

        self.notes = QPlainTextEdit(plan.notes)
        self.notes.setPlaceholderText("Следующий шаг, вопросы заказчику, ссылки на документы")
        self.notes.setFixedHeight(100)
        form.addRow("Заметки", self.notes)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        self.save = QPushButton("Сохранить")
        self.export = QPushButton("Экспорт в TXT")
        if tender.url.startswith("https://"):
            portal_button = QPushButton("Открыть на портале")
            self.buttons.addButton(portal_button, QDialogButtonBox.ButtonRole.ActionRole)
            portal_button.clicked.connect(self.open_portal)
        self.buttons.addButton(self.save, QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.addButton(self.export, QDialogButtonBox.ButtonRole.ActionRole)
        self.buttons.rejected.connect(self.reject)
        self.save.clicked.connect(self.request_save)
        self.export.clicked.connect(self.export_plan)
        layout.addWidget(self.buttons)
        self.update_estimate()

    def open_portal(self) -> None:
        if not QDesktopServices.openUrl(QUrl(self.tender.url)):
            QMessageBox.warning(self, "Не удалось открыть портал", self.tender.url)

    def lots_changed(self) -> None:
        for toggle in self.checks.values():
            toggle.setChecked(False)
        self.update_estimate()

    def reset_price_check(self) -> None:
        self.checks["price"].setChecked(False)
        self.checks["package"].setChecked(False)

    def get_amounts(self) -> BidPlan:
        selected = self.selected_lots()
        by_lot = self.by_lot.isChecked()
        return BidPlan(
            revision=self.tender.revision,
            lots=selected,
            price=None if by_lot else parse_amount(self.price.text()),
            costs=None if by_lot else parse_amount(self.costs.text()),
            by_lot=by_lot,
            quotes=tuple(self.quote_lines[lot] for lot in selected if lot in self.quote_lines),
            target_margin=parse_amount(self.margin.text()),
        )

    def update_estimate(self) -> None:
        self.edit_quotes.setEnabled(self.by_lot.isChecked() and bool(self.selected_lots()))
        try:
            text = self.get_amounts().estimate
        except (InvalidOperation, ValidationError):
            text = "Укажите суммы с точностью до копейки и маржу от 0 до 99,99%."
        self.estimate.setText(text)
        self.estimate.setMinimumHeight(22 + self.estimate.fontMetrics().lineSpacing() * (text.count("\n") + 1))

    def selected_lots(self) -> tuple[str, ...]:
        return tuple(
            item.data(Qt.ItemDataRole.UserRole)
            for index in range(self.lots.count())
            if (item := self.lots.item(index)).checkState() == Qt.CheckState.Checked
        )

    def open_quotes(self) -> None:
        selected = self.selected_lots()
        if not selected:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Цена предложения и полные затраты по лотам")
        dialog.resize(580, 420)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Введите суммы в BYN на одной основе учёта налогов.", wordWrap=True))
        table = QTableWidget(len(selected), 3)
        table.setHorizontalHeaderLabels(["Лот", "Цена, BYN", "Затраты, BYN"])
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(38)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        fields = {}
        for index, lot in enumerate(selected):
            number = QTableWidgetItem(lot)
            number.setFlags(number.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(index, 0, number)
            previous = self.quote_lines.get(lot, LotQuote(lot=lot))
            price, costs = QLineEdit(), QLineEdit()
            for col, field, value in ((1, price, previous.price), (2, costs, previous.costs)):
                field.setPlaceholderText("0,00")
                if value is not None:
                    field.setText(format(value, ".2f"))
                table.setCellWidget(index, col, field)
            fields[lot] = price, costs
        layout.addWidget(table)
        error = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        layout.addWidget(error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Применить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        layout.addWidget(buttons)
        buttons.rejected.connect(dialog.reject)

        def apply() -> None:
            updated = {}
            for lot, (price, costs) in fields.items():
                try:
                    updated[lot] = LotQuote(
                        lot=lot, price=parse_amount(price.text()), costs=parse_amount(costs.text()),
                    )
                except (InvalidOperation, ValidationError):
                    error.setText(f"Лот {lot}. Проверьте сумму и точность до копейки.")
                    return
            self.quote_lines.update(updated)
            self.reset_price_check()
            self.update_estimate()
            dialog.accept()

        buttons.accepted.connect(apply)
        dialog.exec()

    def draft(self) -> BidPlan | None:
        try:
            amounts = self.get_amounts()
        except (InvalidOperation, ValidationError):
            QMessageBox.warning(self, "Проверьте суммы", self.estimate.text())
            return None
        if len(self.notes.toPlainText().strip()) > 12000:
            QMessageBox.warning(self, "Заметки", "Допускается до 12 000 символов.")
            return None
        return BidPlan.model_validate(
            {
                **amounts.model_dump(),
                "decision": self.decision.currentData(),
                "checked": tuple(key for key, toggle in self.checks.items() if toggle.isChecked()),
                "notes": self.notes.toPlainText(),
            }
        )

    def request_save(self) -> None:
        if plan := self.draft():
            self.set_pending(True)
            self.save_requested.emit(plan)

    def set_pending(self, pending: bool) -> None:
        self.pending = pending
        self.buttons.setEnabled(not pending)
        self.form_scroll.setEnabled(not pending)

    def reject(self) -> None:
        if not self.pending:
            super().reject()

    def export_plan(self) -> None:
        plan = self.draft()
        if plan is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Экспорт подготовки заявки", "Подготовка заявки.txt", "Текст (*.txt)"
        )
        if not path:
            return
        total_price, total_costs = plan.total("price"), plan.total("costs")
        price = f"{total_price:.2f} BYN" if total_price is not None else "Не указана"
        costs = f"{total_costs:.2f} BYN" if total_costs is not None else "Не указаны"
        breakdown = [
            f"Лот {quote.lot} · цена {quote.price if quote.price is not None else '—'} BYN"
            f" · затраты {quote.costs if quote.costs is not None else '—'} BYN"
            for quote in plan.quotes
        ] if plan.by_lot else []
        lines = [
            f"{self.portal} · № {self.tender.external_id} · редакция {plan.revision}",
            self.tender.title,
            self.tender.url,
            f"Приём заявок · {self.deadline}",
            f"Решение · {DECISIONS[plan.decision]}",
            f"Лоты · {', '.join(plan.lots) or 'Не выбраны'}",
            f"Цена предложения · {price}",
            f"Полные затраты · {costs}",
            plan.estimate,
            *breakdown,
            "",
            *(f"[{'x' if key in plan.checked else ' '}] {name}" for key, name in CHECKS.items()),
            "",
            "Заметки",
            plan.notes,
        ]
        destination = Path(path)
        if destination.suffix.casefold() != ".txt":
            destination = Path(path + ".txt")
        try:
            atomic_write(destination, ("\n".join(lines) + "\n").encode("utf-8-sig"))
        except OSError as exc:
            QMessageBox.warning(self, "Не удалось экспортировать", str(exc))
