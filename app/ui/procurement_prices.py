"""Подтверждение сопоставимости цен по выбранной позиции."""


from html import escape

from pydantic import TypeAdapter
from PySide6.QtCore import QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.market import KINDS, MarketSource
from app.core.procurement import (
    MAX_OFFERS,
    PriceEvidence,
    ProcurementLine,
    calculate_line,
    evidence_key,
    evidence_status,
    merge_evidence,
)
from app.core.procurement_report import price_text
from app.core.purchase_spec import QUANTITY, PurchaseSpec
from app.database.schemas import Money

from .purchase_spec import action, dialog_buttons, line_edit

MONEY = TypeAdapter(Money)


class PriceReviewPage(QWidget):
    changed = Signal()
    search_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.spec = PurchaseSpec()
        self.evidence: tuple[PriceEvidence, ...] = ()
        root = QVBoxLayout(self)
        controls = QHBoxLayout()
        action(controls, "Подобрать аналоги", self.search_requested.emit, primary=True)
        action(controls, "Добавить цену", lambda: self.review(None))
        action(controls, "Уточнить", self.review_current)
        action(controls, "Источник", self.visit)
        controls.addStretch()
        root.addLayout(controls)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(("В расчёт", "Источник", "Сумма", "За объём", "Сопоставимость"))
        self.table.setAccessibleName("Источники цены выбранной позиции")
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column, width in ((2, 110), (3, 110), (4, 192)):
            self.table.setColumnWidth(column, width)
        self.table.itemChanged.connect(self.toggle)
        self.table.cellDoubleClicked.connect(lambda _row, _column: self.review_current())
        root.addWidget(self.table, 1)
        self.basis = line_edit("Условия сопоставимости, налоги и доставка", 1600)
        self.basis.textChanged.connect(lambda _: self.changed.emit())
        root.addWidget(self.basis)
        self.total = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        root.addWidget(self.total)

    def present(self, line: ProcurementLine) -> None:
        self.spec = line.spec
        self.evidence = line.evidence
        with QSignalBlocker(self.basis):
            self.basis.setText(line.basis)
        self.render_prices()

    def current(self, spec: PurchaseSpec) -> ProcurementLine:
        return ProcurementLine(spec=spec, evidence=self.evidence, basis=self.basis.text())

    def render_prices(self) -> None:
        row = self.table.currentRow()
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(self.evidence))
            for index, item in enumerate(self.evidence):
                source = item.source
                mark = QTableWidgetItem()
                mark.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
                mark.setCheckState(Qt.CheckState.Checked if source.included else Qt.CheckState.Unchecked)
                self.table.setItem(index, 0, mark)
                for column, value in enumerate((
                    f"{source.title}\n{source.origin}",
                    f"{price_text(source.amount)} {source.currency}" if source.amount is not None else "—",
                    f"{source.quantity.normalize():f} {source.unit}" if source.quantity is not None else "Уточнить",
                    evidence_status(source, self.spec.unit),
                ), 1):
                    self.table.setItem(index, column, QTableWidgetItem(value))
                self.table.setRowHeight(index, 44)
                description = self.table.item(index, 1)
                assert description is not None
                description.setData(Qt.ItemDataRole.AccessibleDescriptionRole, item.details)
                description.setToolTip(f"<qt>{escape(KINDS[source.kind])} · {escape(item.details)}</qt>")
            if 0 <= row < len(self.evidence):
                self.table.selectRow(row)
        try:
            result = calculate_line(self.current(self.spec))
        except ValueError:
            self.total.setText("Для расчёта подтвердите цену, объём и единицу источника в BYN.")
        else:
            self.total.setText(
                f"Принято цен — {len(result.accepted)} · "
                f"{price_text(result.unit_price, 6)} BYN за {self.spec.unit} · "
                f"Предельная стоимость позиции — {price_text(result.total)} BYN"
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
        if self.table.currentRow() >= 0:
            self.review(self.table.currentRow())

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
