"""Подтверждение сопоставимости цен по выбранной позиции."""


from html import escape

from pydantic import TypeAdapter, ValidationError
from PySide6.QtCore import QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.market import KINDS, MarketSource
from app.core.procurement import (
    MAX_OFFERS,
    PRICE_METHODS,
    PriceEvidence,
    ProcurementLine,
    calculate_line,
    evidence_key,
    evidence_status,
    evidence_verdicts,
    merge_evidence,
)
from app.core.procurement_report import display_unit_price, price_text
from app.core.purchase_spec import QUANTITY, PurchaseSpec
from app.database.schemas import Money

from .purchase_spec import action, dialog_buttons, line_edit

MONEY = TypeAdapter(Money)


class PriceReviewPage(QWidget):
    changed = Signal()
    search_requested = Signal()
    archive_requested = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.spec = PurchaseSpec()
        self.evidence: tuple[PriceEvidence, ...] = ()
        root = QVBoxLayout(self)
        controls = QHBoxLayout()
        action(controls, "Подобрать аналоги", self.search_requested.emit, primary=True)
        action(controls, "Добавить цену", lambda: self.review(None))
        self.edit_button = action(controls, "Уточнить", self.review_current)
        self.link_button = action(controls, "Источник", self.visit)
        self.delete_button = action(controls, "Удалить", self.remove_current)
        controls.addStretch()
        root.addLayout(controls)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(("В расчёт", "Источник", "Сумма", "За объём", "За ед., BYN", "Проверка"))
        self.table.setAccessibleName("Источники цены выбранной позиции")
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column, width in ((2, 108), (3, 92), (4, 110), (5, 162)):
            self.table.setColumnWidth(column, width)
        self.table.itemChanged.connect(self.toggle)
        self.table.currentCellChanged.connect(self.update_buttons)
        self.table.cellDoubleClicked.connect(lambda _row, _column: self.review_current())
        root.addWidget(self.table, 1)
        info = QHBoxLayout()
        self.description = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.description.setObjectName("muted")
        self.description.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info.addWidget(self.description, 1)
        self.archive_button = action(info, "Архивная копия", self.open_archive)
        root.addLayout(info)
        calculation = QHBoxLayout()
        self.method = QComboBox()
        self.method.setAccessibleName("Метод расчёта цены")
        for key, name in PRICE_METHODS.items():
            self.method.addItem(name, key)
        self.method.setToolTip(
            "Средняя цена учитывает все значения поровну. Медиана берёт середину ряда "
            "и меньше зависит от отдельных высоких и низких цен."
        )
        self.method.currentIndexChanged.connect(self.change_method)
        calculation.addWidget(self.method)
        self.basis = line_edit("Обоснование метода, налоги и доставка", 1600)
        self.basis.textChanged.connect(lambda _: self.changed.emit())
        calculation.addWidget(self.basis, 1)
        root.addLayout(calculation)
        self.total = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        root.addWidget(self.total)

    def present(self, line: ProcurementLine) -> None:
        self.spec = line.spec
        self.evidence = line.evidence
        with QSignalBlocker(self.basis), QSignalBlocker(self.method):
            self.basis.setText(line.basis)
            self.basis.setCursorPosition(0)
            self.method.setCurrentIndex(self.method.findData(line.method))
        self.render_prices()

    def current(self, spec: PurchaseSpec) -> ProcurementLine:
        return ProcurementLine(
            spec=spec, evidence=self.evidence, basis=self.basis.text(), method=self.method.currentData(),
        )

    def change_method(self) -> None:
        self.render_prices()
        self.changed.emit()

    def update_buttons(self) -> None:
        row = self.table.currentRow()
        selected = 0 <= row < len(self.evidence)
        source = self.evidence[row].source if selected else None
        self.edit_button.setEnabled(source is not None and source.kind != "document")
        self.delete_button.setEnabled(selected)
        self.link_button.setEnabled(bool(source and source.url))
        self.archive_button.setVisible(bool(source and source.archive))
        self.description.setVisible(selected)
        if source:
            info = " · ".join(filter(None, (
                KINDS[source.kind], f"Лот {source.lot}" if source.lot else "",
                f"{source.on_date:%d.%m.%Y} ({source.date_description.lower()})" if source.on_date else "",
                source.excerpt or self.evidence[row].details,
                f"До {until:%d.%m.%Y}" if (until := self.evidence[row].valid_until) else "",
                source.terms,
            )))
            self.description.setText(info[:155] + ("…" if len(info) > 155 else ""))
            self.description.setToolTip(f"<qt>{escape(info)}</qt>")

    def open_archive(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self.evidence) and (ref := self.evidence[row].source.archive):
            self.archive_requested.emit(ref)

    def remove_current(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        if QMessageBox.question(
            self, "Удаление цены", "Удалить выбранный источник из этой позиции?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self.evidence = self.evidence[:row] + self.evidence[row + 1:]
            self.render_prices()
            self.changed.emit()

    def render_prices(self) -> None:
        row = self.table.currentRow()
        line = self.current(self.spec)
        verdicts = evidence_verdicts(line)
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(self.evidence))
            for index, item in enumerate(self.evidence):
                source = item.source
                mark = QTableWidgetItem()
                flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                if source.kind == "document" or verdicts[index] in ("Запрос изменён", "Срок истёк"):
                    mark.setFlags(flags)
                    mark.setText("—")
                else:
                    mark.setFlags(flags | Qt.ItemFlag.ItemIsUserCheckable)
                    mark.setCheckState(Qt.CheckState.Checked if source.included else Qt.CheckState.Unchecked)
                self.table.setItem(index, 0, mark)
                origin = source.origin
                if len(origin) > 46:
                    origin = origin[:45] + "…"
                caption = (
                    f"{source.title}\n{origin}" if source.kind == "document" else f"{origin}\n{source.title}"
                )
                pack = "—" if source.kind == "document" else "Уточнить"
                if source.quantity is not None:
                    pack = f"{source.quantity.normalize():f} {source.unit}"
                for column, value in enumerate((
                    caption,
                    f"{price_text(source.amount)} {source.currency}" if source.amount is not None else "—",
                    pack,
                    display_unit_price(source.unit_price) if source.unit_price is not None else "—",
                    verdicts[index],
                ), 1):
                    cell = QTableWidgetItem(value)
                    cell.setToolTip(f"<qt>{escape(value)}</qt>")
                    if column in (2, 3, 4):
                        cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    self.table.setItem(index, column, cell)
                self.table.setRowHeight(index, 50)
                description = self.table.item(index, 1)
                assert description is not None
                description.setData(Qt.ItemDataRole.AccessibleDescriptionRole, item.details)
                description.setToolTip(
                    f"<qt>{escape(source.title)}<br>{escape(source.origin)}<br>"
                    f"{escape(KINDS[source.kind])} · {escape(item.details)}</qt>"
                )
            if self.evidence:
                self.table.setCurrentCell(max(0, min(row, len(self.evidence) - 1)), 1)
        self.update_buttons()
        try:
            result = calculate_line(line)
        except ValueError as exc:
            self.total.setText(str(exc))
        else:
            accepted = [price for _, price in result.accepted]
            spread = ""
            if len(accepted) > 1:
                low, high = map(display_unit_price, (min(accepted), max(accepted)))
                spread = f" · Диапазон {low}–{high}"
            self.total.setText(
                f"Принято цен — {len(accepted)}{spread} · "
                f"{display_unit_price(result.unit_price)} BYN за {self.spec.unit} · "
                f"Стоимость позиции — {price_text(result.total)} BYN"
            )

    def toggle(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        index = item.row()
        entry = self.evidence[index]
        checked = item.checkState() == Qt.CheckState.Checked
        source = entry.source.model_copy(update={"included": checked})
        if checked and evidence_status(source, self.spec.unit) != "В расчёте":
            self.review(index, checked=True)
            self.render_prices()
            return
        self.replace(index, entry.model_copy(update={"source": source}))

    def replace(self, index: int, entry: PriceEvidence) -> None:
        rows = list(self.evidence)
        rows[index] = entry
        self.evidence = tuple(rows)
        self.render_prices()
        self.changed.emit()

    def review_current(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self.evidence):
            source = self.evidence[row].source
            if source.kind != "document":
                self.review(row)
            elif source.archive:
                self.open_archive()
            else:
                self.visit()

    def visit(self) -> None:
        row = self.table.currentRow()
        if row >= 0 and (url := self.evidence[row].source.url):
            QDesktopServices.openUrl(QUrl(url))

    def review(self, index: int | None, checked: bool = False) -> None:
        if index is None and len(self.evidence) >= MAX_OFFERS:
            self.total.setText(f"Для позиции можно сохранить до {MAX_OFFERS} источников.")
            return
        entry = self.evidence[index] if index is not None else None
        source = entry.source if entry else None
        if entry and entry.discovery == "response":
            details = [entry.source.origin, entry.source.title, entry.details]
            if entry.source.on_date:
                details.append(f"Дата предложения — {entry.source.on_date:%d.%m.%Y}")
            if entry.valid_until:
                details.append(f"Действительно до {entry.valid_until:%d.%m.%Y}")
            details.extend([entry.source.terms, "Для изменения загрузите исправленный ответ поставщика."])
            notice = QMessageBox(self)
            notice.setWindowTitle("Условия поставщика")
            notice.setTextFormat(Qt.TextFormat.PlainText)
            notice.setText("\n".join(filter(None, details)))
            notice.exec()
            notice.deleteLater()
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Условия сравнения цены")
        layout = QFormLayout(dialog)
        if entry:
            layout.addRow(QLabel(
                f"{KINDS[entry.source.kind]} · {entry.details}", wordWrap=True, textFormat=Qt.TextFormat.PlainText,
            ))
        title = line_edit("Название товара", 240, source.title if source else self.spec.subject)
        origin = line_edit("Поставщик или источник", 180, source.origin if source else "")
        url = line_edit("Адрес подтверждения цены", 2048, source.url if source else "")
        amount = line_edit("Сумма за объём", 32, str(source.amount) if source and source.amount is not None else "")
        currency = line_edit("Код валюты", 3, source.currency if source else "BYN")
        count = line_edit("Например, 1", 32, str(source.quantity) if source and source.quantity is not None else "")
        unit = line_edit("Единица оплачиваемого объёма", 32, source.unit if source and source.unit else self.spec.unit)
        terms = line_edit("НДС, доставка и условия предложения", 500, source.terms if source else "")
        if entry and entry.discovery != "manual":
            for field in (title, origin, url):
                field.setReadOnly(True)
            if source and source.amount is not None:
                amount.setReadOnly(True)
                currency.setReadOnly(True)
        for label, field in (("Товар", title), ("Источник", origin), ("Адрес", url), ("Опубликованная сумма", amount),
                             ("Валюта", currency), ("Количество за сумму", count), ("Единица", unit), ("Условия", terms)):
            layout.addRow(label, field)
        include = QCheckBox("Сопоставимость подтверждена, включить в расчёт")
        include.setChecked(checked or bool(source and source.included))
        layout.addRow(include)
        problem = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        layout.addRow(problem)
        dialog_buttons(dialog, layout)
        dialog.resize(565, 440)
        while dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                updated = self.review_values(source, title, origin, url, amount, currency, count, unit, terms, include)
            except ValidationError:
                problem.setText("Проверьте название, источник, адрес, сумму и количество.")
                continue
            except ValueError as exc:
                problem.setText(str(exc))
                continue
            value = entry.model_copy(update={"source": updated}) if entry else PriceEvidence(
                source=updated, details="Введено покупателем.",
            )
            if any(
                i != index and evidence_key(row.source) == evidence_key(updated)
                for i, row in enumerate(self.evidence)
            ):
                problem.setText("Этот источник уже есть в подборке позиции.")
                continue
            if index is None:
                self.evidence = merge_evidence(self.evidence, (value,))
                self.render_prices()
                self.table.setCurrentCell(len(self.evidence) - 1, 1)
                self.changed.emit()
            else:
                self.replace(index, value)
            break

    def review_values(
        self, source: MarketSource | None, title: QLineEdit, origin: QLineEdit, url: QLineEdit,
        amount: QLineEdit, currency: QLineEdit, count: QLineEdit, unit: QLineEdit, terms: QLineEdit,
        include: QCheckBox,
    ) -> MarketSource:
        values: dict[str, object] = source.model_dump() if source else {"kind": "quote"}
        values.update(
            title=title.text(), origin=origin.text(), url=url.text(), amount=(
                MONEY.validate_python(amount.text().strip().replace(",", ".")) if amount.text().strip() else None
            ), currency=currency.text().strip().upper(), quantity=(
                QUANTITY.validate_python(count.text().strip().replace(",", ".")) if count.text().strip() else None
            ), unit=unit.text(), terms=terms.text(), included=include.isChecked(),
        )
        updated = MarketSource.model_validate(values)
        if updated.included and (status := evidence_status(updated, self.spec.unit)) != "В расчёте":
            raise ValueError(status)
        return updated
