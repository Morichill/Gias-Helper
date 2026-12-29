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
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.core.bid import CHECKS, DECISIONS, BidPlan, parse_amount
from app.core.config import MINSK
from app.database.models import Tender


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
        self.pending = False
        self.setWindowTitle(f"Подготовка заявки · № {tender.external_id}")
        available = self.screen().availableGeometry()
        self.resize(min(690, available.width() - 16), min(650, available.height() - 40))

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
        for number in lot_numbers:
            item = QListWidgetItem(f"Лот {number}", self.lots)
            item.setData(Qt.ItemDataRole.UserRole, number)
            item.setCheckState(
                Qt.CheckState.Checked if number in plan.lots else Qt.CheckState.Unchecked
            )
        form.addRow("Лоты", self.lots if lot_numbers else QLabel("В карточке нет номеров лотов"))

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
        form.addRow(
            QLabel(
                "Введите общие суммы по выбранным лотам на одной основе учёта налогов.",
                wordWrap=True,
            )
        )
        self.estimate = QLabel()
        form.addRow(self.estimate)

        self.checks = {key: QCheckBox(name) for key, name in CHECKS.items()}
        for key, toggle in self.checks.items():
            toggle.setChecked(not revised and key in plan.checked)
            form.addRow(toggle)
        self.lots.itemChanged.connect(self.reset_checks)
        self.price.textChanged.connect(self.reset_price_check)
        self.costs.textChanged.connect(self.reset_price_check)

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

    def reset_checks(self) -> None:
        for toggle in self.checks.values():
            toggle.setChecked(False)

    def reset_price_check(self) -> None:
        self.checks["price"].setChecked(False)
        self.checks["package"].setChecked(False)

    def get_amounts(self) -> BidPlan:
        return BidPlan(
            revision=self.tender.revision,
            price=parse_amount(self.price.text()),
            costs=parse_amount(self.costs.text()),
        )

    def update_estimate(self) -> None:
        try:
            self.estimate.setText(self.get_amounts().estimate)
        except (InvalidOperation, ValidationError):
            self.estimate.setText("Введите неотрицательные суммы с точностью до копейки.")

    def draft(self) -> BidPlan | None:
        selected = tuple(
            item.data(Qt.ItemDataRole.UserRole)
            for index in range(self.lots.count())
            if (item := self.lots.item(index)).checkState() == Qt.CheckState.Checked
        )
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
                "lots": selected,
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
        price = f"{plan.price:.2f} BYN" if plan.price is not None else "Не указана"
        costs = f"{plan.costs:.2f} BYN" if plan.costs is not None else "Не указаны"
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
            "",
            *(f"[{'x' if key in plan.checked else ' '}] {name}" for key, name in CHECKS.items()),
            "",
            "Заметки",
            plan.notes,
        ]
        try:
            Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
        except OSError as exc:
            QMessageBox.warning(self, "Не удалось экспортировать", str(exc))
