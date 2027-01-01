"""Подготовка заявки по выбранной закупке."""

from decimal import Decimal, InvalidOperation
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

from app.core.bid import CHECKS, DECISIONS, BidPlan, LotQuote, OfferResult, parse_amount
from app.core.bid_costs import CostItem, allocate_costs, total_costs
from app.core.bid_package import review_files
from app.core.config import MINSK
from app.database.models import Tender

from .bid_costs import CostDialog
from .bid_package import BidPackageDialog
from .bid_scenario import BidScenarioDialog, flag_risk, offer_cells, show_values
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
        self.cost_items = plan.cost_items
        self.shared_costs = plan.shared_costs
        self.files = plan.files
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
        self.edit_quotes = QPushButton("Цены по лотам…")
        self.edit_quotes.clicked.connect(self.open_quotes)
        price_mode.addWidget(self.edit_quotes)
        self.scenario_button = QPushButton("Снижение цены…")
        self.scenario_button.clicked.connect(self.open_scenario)
        price_mode.addWidget(self.scenario_button)
        price_mode.addStretch()
        form.addRow("Расчёт", price_mode)
        self.price = QLineEdit()
        self.costs = QLineEdit()
        self.costs.setReadOnly(bool(self.cost_items))
        costs_row = QHBoxLayout()
        costs_row.addWidget(self.costs, 1)
        self.cost_button = QPushButton()
        self.cost_button.setText(self.cost_caption(self.cost_items))
        self.cost_button.clicked.connect(self.open_costs)
        costs_row.addWidget(self.cost_button)
        for field, amount, name in (
            (self.price, plan.price, "Цена предложения, BYN"),
            (self.costs, plan.costs, "Полные затраты, BYN"),
        ):
            field.setPlaceholderText("0,00")
            if amount is not None:
                field.setText(format(amount, ".2f"))
            field.textChanged.connect(self.update_estimate)
            if field is self.costs:
                form.addRow(name, costs_row)
            else:
                form.addRow(name, field)
        self.margin = QLineEdit(
            "" if plan.target_margin is None else format(plan.target_margin, "f"),
            placeholderText="Необязательно, от 0 до 99,99",
        )
        self.margin.textChanged.connect(self.update_estimate)
        form.addRow("Целевая маржа, %", self.margin)
        self.estimate = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.estimate.setObjectName("deadline")
        form.addRow(self.estimate)

        self.progress = QLabel()
        self.progress.setObjectName("panelTitle")
        form.addRow(self.progress)
        self.checks = {key: QCheckBox(name) for key, name in CHECKS.items()}
        for key, toggle in self.checks.items():
            toggle.setChecked(not revised and key in plan.checked)
            toggle.toggled.connect(self.update_progress)
            form.addRow(toggle)
        self.update_progress()
        package_row = QHBoxLayout()
        self.package_button = QPushButton()
        self.package_button.clicked.connect(self.open_package)
        package_row.addWidget(self.package_button)
        self.package_status = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.package_status.setObjectName("muted")
        package_row.addWidget(self.package_status, 1)
        form.addRow(package_row)
        self.update_package_label()
        self.lots.itemChanged.connect(self.lots_changed)
        self.price.textChanged.connect(self.reset_price_check)
        self.costs.textChanged.connect(self.reset_price_check)
        self.margin.textChanged.connect(self.reset_price_check)
        self.by_lot.toggled.connect(self.reset_price_check)
        self.by_lot.toggled.connect(self.update_estimate)
        self.by_lot.toggled.connect(lambda checked: form.setRowVisible(self.price, not checked))
        self.by_lot.toggled.connect(lambda checked: form.setRowVisible(costs_row, not checked))
        form.setRowVisible(self.price, not self.by_lot.isChecked())
        form.setRowVisible(costs_row, not self.by_lot.isChecked())

        self.notes = QPlainTextEdit(plan.notes)
        self.notes.setPlaceholderText("Следующий шаг, вопросы заказчику, ссылки на документы")
        self.notes.setFixedHeight(100)
        form.addRow("Заметки", self.notes)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        self.save = QPushButton("Сохранить")
        self.save.setObjectName("primary")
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

    def update_progress(self) -> None:
        completed = sum(box.isChecked() for box in self.checks.values())
        self.progress.setText(f"Проверка заявки  ·  {completed} из {len(self.checks)}")

    def update_package_label(self) -> None:
        self.package_button.setText(f"Файлы для подачи · {len(self.files)}" if self.files else "Файлы для подачи…")
        count = sum(file.revision != self.tender.revision for file in self.files)
        self.package_status.setText(f"Сверьте с новой редакцией · файлов {count}" if count else "")

    def open_package(self) -> None:
        dialog = BidPackageDialog(self, self.tender.external_id, self.tender.revision, self.files)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.files != self.files:
            self.files = dialog.files
            self.checks["package"].setChecked(False)
            self.update_package_label()
        dialog.deleteLater()

    def get_amounts(self) -> BidPlan:
        selected = self.selected_lots()
        by_lot = self.by_lot.isChecked()
        return BidPlan(
            revision=self.tender.revision,
            lots=selected,
            price=None if by_lot else parse_amount(self.price.text()),
            costs=(total_costs(self.cost_items) if self.cost_items else None) if by_lot else parse_amount(self.costs.text()),
            cost_items=self.cost_items,
            shared_costs=self.shared_costs,
            files=self.files,
            by_lot=by_lot,
            quotes=tuple(self.quote_lines[lot] for lot in selected if lot in self.quote_lines),
            target_margin=parse_amount(self.margin.text()),
        )

    def update_estimate(self) -> None:
        self.edit_quotes.setEnabled(self.by_lot.isChecked() and bool(self.selected_lots()))
        available = False
        warn = False
        try:
            plan = self.get_amounts()
            text = plan.describe(localized=True)
            scenario = plan.scenario()
            available = scenario is not None
            warn = scenario is not None and (not scenario.total.acceptable or bool(scenario.at_risk))
        except (InvalidOperation, ValidationError):
            warn = True
            text = "Укажите суммы с точностью до копейки и маржу от 0 до 99,99%."
        flag_risk(self.estimate, warn)
        self.scenario_button.setEnabled(available)
        self.scenario_button.setToolTip(
            "Проверить прибыль при снижении цен" if available else "Заполните цену и затраты для расчёта"
        )
        self.estimate.setText(text)
        self.estimate.setMinimumHeight(22 + self.estimate.fontMetrics().lineSpacing() * (text.count("\n") + 1))

    def selected_lots(self) -> tuple[str, ...]:
        return tuple(
            item.data(Qt.ItemDataRole.UserRole)
            for index in range(self.lots.count())
            if (item := self.lots.item(index)).checkState() == Qt.CheckState.Checked
        )

    @staticmethod
    def cost_caption(items: tuple[CostItem, ...]) -> str:
        return f"Смета · {len(items)}" if items else "Составить смету…"

    @staticmethod
    def edit_costs(
        parent: QWidget, title: str, items: tuple[CostItem, ...], costs: QLineEdit,
        price: QLineEdit, target: Decimal | None,
    ) -> tuple[CostItem, ...] | None:
        try:
            current = parse_amount(costs.text())
            offered = parse_amount(price.text())
            if current is not None:
                CostItem(name="Затраты", rate=current)
        except (InvalidOperation, ValidationError):
            QMessageBox.warning(parent, "Проверьте суммы", "Исправьте цену и затраты перед заполнением сметы.")
            return None
        dialog = CostDialog(parent, title, items, current, offered, target)
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted or dialog.amount is None:
                return None
            costs.setReadOnly(bool(dialog.items))
            costs.setText(format(dialog.amount, ".2f"))
            return dialog.items
        finally:
            dialog.deleteLater()

    def open_costs(self) -> None:
        try:
            target = parse_amount(self.margin.text())
            if target is not None and target >= 100:
                raise InvalidOperation
        except InvalidOperation:
            self.margin.setFocus()
            self.margin.selectAll()
            return
        items = self.edit_costs(
            self, f"Заявка № {self.tender.external_id}", self.cost_items, self.costs, self.price, target,
        )
        if items is not None:
            if self.cost_items != items:
                self.reset_price_check()
            self.cost_items = items
            self.cost_button.setText(self.cost_caption(items))
            self.update_estimate()

    def open_scenario(self) -> None:
        plan = self.get_amounts()
        scenario = plan.scenario()
        if scenario is None:
            return
        dialog = BidScenarioDialog(self, f"№ {self.tender.external_id} · {self.tender.title}", scenario)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            if plan.by_lot:
                for lot, result in dialog.trial.lots:
                    self.quote_lines[lot] = self.quote_lines[lot].model_copy(update={"price": result.price})
            else:
                self.price.setText(format(dialog.trial.total.price, ".2f"))
            self.reset_price_check()
            self.update_estimate()
        dialog.deleteLater()

    def open_quotes(self) -> None:
        selected = self.selected_lots()
        if not selected:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Цена предложения и полные затраты по лотам")
        dialog.resize(min(1020, self.screen().availableGeometry().width() - 32), 420)
        layout = QVBoxLayout(dialog)
        try:
            target = parse_amount(self.margin.text())
            if target is not None and target >= 100:
                raise InvalidOperation
        except InvalidOperation:
            self.margin.setFocus()
            self.margin.selectAll()
            return
        basis = "безубыточности" if target is None else f"маржи {target} %"
        layout.addWidget(QLabel(
            f"Прямые затраты вводятся по лотам. Прибыль, маржа и запас учитывают долю общих затрат. "
            f"Запас — разница между ценой и минимумом для {basis}.",
            wordWrap=True,
        ))
        table = QTableWidget(len(selected), 8)
        table.setAccessibleName("Цена и прибыльность каждого лота")
        table.setHorizontalHeaderLabels(["Лот", "Цена", "Прямые\nзатраты", "Прибыль", "Маржа", "Минимум", "Запас", "Результат"])
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(38)
        table.horizontalHeader().setMinimumSectionSize(74)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        table.setAlternatingRowColors(True)
        fields: dict[str, tuple[QLineEdit, QLineEdit]] = {}
        estimates: dict[str, tuple[CostItem, ...]] = {}
        shared_items = self.shared_costs
        shared = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        shared.setObjectName("muted")

        def recalculate() -> None:
            quotes: dict[str, LotQuote] = {}
            for lot, (price, costs) in fields.items():
                try:
                    quotes[lot] = LotQuote(lot=lot, price=parse_amount(price.text()), costs=parse_amount(costs.text()))
                except (InvalidOperation, ValidationError):
                    continue
            direct = {lot: quote.costs for lot, quote in quotes.items() if quote.costs is not None}
            total = total_costs(shared_items)
            waiting = bool(total) and len(direct) != len(selected)
            shares = {} if waiting or not total else allocate_costs(total, direct)
            for row, lot in enumerate(selected):
                quote = quotes.get(lot)
                detail = ""
                if quote is None:
                    detail = "Проверьте сумму"
                elif quote.price is None or quote.costs is None:
                    detail = "Заполните суммы"
                elif waiting:
                    detail = "Ждём все затраты"
                portion = shares.get(lot, Decimal(0))
                cells: tuple[str, ...]
                if detail:
                    cells = ("—", "—", "—", "—", detail)
                else:
                    assert quote is not None and quote.price is not None and quote.costs is not None
                    cells = offer_cells(OfferResult(quote.price, quote.costs + portion, target))
                show_values(table, row, 3, cells)
                fields[lot][1].setToolTip(f"Доля общих затрат — {portion:.2f} BYN" if portion else "")
            info = f"Общие затраты — {total:.2f} BYN" if shared_items else "Общие затраты не заданы"
            if waiting:
                info += ". Заполните прямые затраты по всем лотам для распределения."
            elif shared_items:
                info += ". Доли пропорциональны прямым затратам. При нулевых затратах — поровну."
            shared.setText(info)

        for index, lot in enumerate(selected):
            number = QTableWidgetItem(lot)
            number.setFlags(number.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(index, 0, number)
            previous = self.quote_lines.get(lot, LotQuote(lot=lot))
            estimates[lot] = previous.cost_items
            price, costs = QLineEdit(), QLineEdit()
            costs.setReadOnly(bool(previous.cost_items))
            for col, field, value in ((1, price, previous.price), (2, costs, previous.costs)):
                field.setPlaceholderText("0,00")
                field.setAccessibleName(f"Лот {lot}. " + ("Цена" if col == 1 else "Затраты"))
                field.setAlignment(Qt.AlignmentFlag.AlignRight)
                if value is not None:
                    field.setText(format(value, ".2f"))
                table.setCellWidget(index, col, field)
                field.textChanged.connect(recalculate)
            fields[lot] = price, costs
        layout.addWidget(table)
        tools = QHBoxLayout()
        estimate = QPushButton("Смета по выбранному лоту…")
        tools.addWidget(estimate)
        estimate_status = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        tools.addWidget(estimate_status, 1)
        overhead = QPushButton("Общие затраты…")
        tools.addWidget(overhead)
        layout.addLayout(tools)
        layout.addWidget(shared)

        def update_selection() -> None:
            row = table.currentRow()
            estimate.setEnabled(row >= 0)
            if row >= 0:
                lot = selected[row]
                count = len(estimates[lot])
                estimate_status.setText(f"Лот {lot} · " + (f"Статей затрат — {count}" if count else "Затраты одной суммой"))

        def edit() -> None:
            row = table.currentRow()
            if row < 0:
                return
            lot = selected[row]
            price, costs = fields[lot]
            rows = self.edit_costs(dialog, f"Затраты по лоту № {lot}", estimates[lot], costs, price, target)
            if rows is not None:
                estimates[lot] = rows
                update_selection()

        def edit_shared() -> None:
            nonlocal shared_items
            editor = CostDialog(dialog, "Общие затраты по выбранным лотам", shared_items, None, None, None,
                                allow_empty=True)
            try:
                if editor.exec() == QDialog.DialogCode.Accepted:
                    shared_items = editor.items
                    recalculate()
            finally:
                editor.deleteLater()

        table.currentCellChanged.connect(update_selection)
        estimate.clicked.connect(edit)
        overhead.clicked.connect(edit_shared)
        table.setCurrentCell(0, 0)
        recalculate()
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
                        cost_items=estimates[lot],
                    )
                except (InvalidOperation, ValidationError):
                    error.setText(f"Лот {lot}. Проверьте сумму и точность до копейки.")
                    return
            if shared_items != self.shared_costs or any(self.quote_lines.get(key) != value for key, value in updated.items()):
                self.shared_costs = shared_items
                self.quote_lines.update(updated)
                self.reset_price_check()
                self.update_estimate()
            dialog.accept()

        buttons.accepted.connect(apply)
        dialog.exec()
        dialog.deleteLater()

    def draft(self) -> BidPlan | None:
        try:
            amounts = self.get_amounts()
        except (InvalidOperation, ValidationError):
            QMessageBox.warning(self, "Проверьте суммы", self.estimate.text())
            return None
        if len(self.notes.toPlainText().strip()) > 12000:
            QMessageBox.warning(self, "Заметки", "Допускается до 12 000 символов.")
            return None
        if self.checks["package"].isChecked() and any(
            not result.ready for result in review_files(self.files, self.tender.revision)
        ):
            self.checks["package"].setChecked(False)
            self.package_status.setText("Файлы изменились или недоступны. Проверьте список.")
            QMessageBox.warning(self, "Проверьте пакет", self.package_status.text())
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
        breakdown = []
        if plan.by_lot:
            results = dict(plan.lot_estimates())
            for lot in plan.lots:
                quote = self.quote_lines.get(lot, LotQuote(lot=lot))
                line = (
                    f"Лот {lot} · цена {quote.price if quote.price is not None else '—'} BYN"
                    f" · прямые затраты {quote.costs if quote.costs is not None else '—'} BYN"
                )
                if result := results.get(lot):
                    line += f" · прибыль {result.profit:.2f} BYN · минимум {result.floor:.2f} BYN · {result.status}"
                    if quote.costs is not None and result.costs != quote.costs:
                        line += f" · доля общих затрат {result.costs - quote.costs:.2f} BYN"
                breakdown.append(line)
                breakdown.extend(f"    {item.description}" for item in quote.cost_items)
            if plan.shared_costs:
                breakdown.extend(("", "Общие затраты", *(item.description for item in plan.shared_costs)))
        else:
            breakdown.extend(f"    {item.description}" for item in plan.cost_items)
        if (scenario := plan.scenario()) and (limit := scenario.discount_limit()) is not None:
            breakdown.append(f"Предел снижения при шаге 0,01% · {limit:.2f}%")
        if plan.files:
            breakdown.extend(("", "Файлы для подачи", *(item.name for item in plan.files), ""))
        lines = [
            f"{self.portal} · № {self.tender.external_id} · редакция {plan.revision}",
            self.tender.title,
            self.tender.url,
            f"Приём заявок · {self.deadline}",
            f"Решение · {DECISIONS[plan.decision]}",
            f"Лоты · {', '.join(plan.lots) or 'Не выбраны'}",
            f"Цена предложения · {price}",
            f"Полные затраты · {costs}",
            plan.describe(localized=True),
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
