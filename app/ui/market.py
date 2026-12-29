"""Подбор источников и расчёт ориентира для покупателя."""

from collections.abc import Callable
from datetime import date
from pathlib import Path

from pydantic import ValidationError
from PySide6.QtCore import QIODevice, QSaveFile, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.core.market import KINDS, MarketSource, MarketStudy, document_label, normalized_unit


def source_table() -> QTableWidget:
    headers = (
        "Вид",
        "Название",
        "Источник",
        "Дата",
        "Лот",
        "ОКРБ",
        "Сумма",
        "Количество",
        "BYN / ед.",
    )
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    for column, width in enumerate((154, 242, 240, 100, 54, 95, 106, 100, 105)):
        table.setColumnWidth(column, width)
    return table


def populate(table: QTableWidget, sources: list[MarketSource]) -> None:
    table.setRowCount(len(sources))
    for row, source in enumerate(sources):
        values = (
            document_label(source.title) if source.kind == "document" else KINDS[source.kind],
            source.title,
            source.origin,
            str(source.on_date or ""),
            source.lot,
            source.okrb,
            f"{source.amount:.2f} {source.currency}" if source.amount is not None else "—",
            f"{source.quantity.normalize():f} {source.unit}"
            if source.quantity is not None
            else "—",
            f"{source.unit_price:.2f}" if source.unit_price is not None else "—",
        )
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            item.setToolTip(value)
            table.setItem(row, column, item)


class MarketPage(QWidget):
    search_requested = Signal(str, bool)
    filters = ("Все источники", "Цены лотов", "Договоры по названию", "Все документы")

    def __init__(self) -> None:
        super().__init__()
        self.results: list[MarketSource] = []
        self.visible_results: list[MarketSource] = []
        self.sources: list[MarketSource] = []
        layout = QVBoxLayout(self)
        searchbar = QHBoxLayout()
        self.query = QLineEdit(
            placeholderText="Название товара, номер закупки, заказчик или код ОКРБ"
        )
        self.query.setMaxLength(180)
        searchbar.addWidget(self.query, 1)
        self.local = QPushButton("В архиве")
        self.online = QPushButton("На порталах")
        searchbar.addWidget(self.local)
        searchbar.addWidget(self.online)
        layout.addLayout(searchbar)
        self.query.returnPressed.connect(self.local.click)
        self.local.clicked.connect(lambda: self.search(False))
        self.online.clicked.connect(lambda: self.search(True))
        self.status = QLabel(
            "Введите запрос или откройте исследование из карточки закупки.", wordWrap=True
        )
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.views = QTabWidget()
        layout.addWidget(self.views, 1)

        results_page = QWidget()
        results_layout = QVBoxLayout(results_page)
        line = QHBoxLayout()
        self.filter = QComboBox()
        self.filter.addItems(self.filters)
        line.addWidget(self.filter)
        line.addStretch()
        self.control(
            line,
            "Открыть источник",
            lambda: self.open_source(self.results_table, self.visible_results),
        )
        self.control(line, "В подборку", self.add_selected)
        results_layout.addLayout(line)
        self.results_table = source_table()
        results_layout.addWidget(self.results_table)
        self.filter.currentIndexChanged.connect(self.render_results)
        self.results_table.cellDoubleClicked.connect(
            lambda _row, _column: self.open_source(self.results_table, self.visible_results)
        )
        self.views.addTab(results_page, "Результаты поиска")

        study_page = QWidget()
        study_layout = QVBoxLayout(study_page)
        line = QHBoxLayout()
        self.subject = QLineEdit(placeholderText="Предмет исследования")
        self.amount = QLineEdit(placeholderText="Требуемое количество")
        self.unit = QLineEdit(placeholderText="Ед. изм.")
        self.amount.setMaximumWidth(170)
        self.unit.setMaximumWidth(120)
        line.addWidget(self.subject, 1)
        line.addWidget(self.amount)
        line.addWidget(self.unit)
        study_layout.addLayout(line)
        for field in (self.amount, self.unit):
            field.textChanged.connect(self.render_estimates)
        line = QHBoxLayout()
        self.control(line, "Добавить цену или документ", self.add_manual)
        self.control(
            line, "Открыть источник", lambda: self.open_source(self.study_table, self.sources)
        )
        self.control(line, "Исключить", self.remove_selected)
        line.addStretch()
        self.control(line, "Открыть подборку", self.load_study)
        self.control(line, "Сохранить", self.save_study)
        self.control(line, "Отчёт TXT", self.export_study)
        study_layout.addLayout(line)
        self.study_table = source_table()
        study_layout.addWidget(self.study_table, 1)
        self.estimates = QLabel(wordWrap=True)
        self.estimates.setTextFormat(Qt.TextFormat.PlainText)
        study_layout.addWidget(self.estimates)
        self.views.addTab(study_page, "Подборка и расчёт")
        self.render_estimates()

    def control(self, layout: QHBoxLayout, title: str, action: Callable[[], None]) -> None:
        button = QPushButton(title)
        button.clicked.connect(action)
        layout.addWidget(button)

    def search(self, online: bool) -> None:
        query = self.query.text().strip()
        if not query:
            self.status.setText("Введите название, номер или код для поиска.")
            return
        self.local.setEnabled(False)
        self.online.setEnabled(False)
        self.query.setEnabled(False)
        self.views.setCurrentIndex(0)
        self.status.setText(f"Поиск {'на порталах' if online else 'в архиве'} · {query}")
        self.search_requested.emit(query, online)

    def show_results(self, sources: list[MarketSource], message: str) -> None:
        self.results = sources
        self.status.setText(message)
        self.local.setEnabled(True)
        self.online.setEnabled(True)
        self.query.setEnabled(True)
        self.render_results()

    def render_results(self) -> None:
        choice = self.filter.currentIndex()
        self.visible_results = [
            source
            for source in self.results
            if choice == 0
            or (choice == 1 and source.kind != "document")
            or (
                choice == 2
                and source.kind == "document"
                and document_label(source.title) != "Документ"
                and document_label(source.title) != "Протокол"
            )
            or (choice == 3 and source.kind == "document")
        ]
        populate(self.results_table, self.visible_results)

    def selected(self, table: QTableWidget) -> list[int]:
        return sorted(index.row() for index in table.selectionModel().selectedRows())

    def open_source(self, table: QTableWidget, sources: list[MarketSource]) -> None:
        if 0 <= table.currentRow() < len(sources) and (url := sources[table.currentRow()].url):
            if not QDesktopServices.openUrl(QUrl(url)):
                QMessageBox.warning(self, "Не удалось открыть источник", url)

    def add_selected(self) -> None:
        indexes = self.selected(self.results_table)
        if indexes:
            self.sources = list(
                dict.fromkeys([*self.sources, *(self.visible_results[i] for i in indexes)])
            )
            self.update_study()
            self.views.setCurrentIndex(1)

    def remove_selected(self) -> None:
        excluded = set(self.selected(self.study_table))
        self.sources = [source for i, source in enumerate(self.sources) if i not in excluded]
        self.update_study()

    def add_manual(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Источник для подборки")
        form = QFormLayout(dialog)
        kind = QComboBox()
        for value in ("quote", "contract", "document"):
            kind.addItem(KINDS[value], value)
        form.addRow("Вид", kind)
        fields = {}
        for key, label in (
            ("title", "Название"),
            ("origin", "Реквизиты источника"),
            ("url", "Ссылка"),
            ("on_date", "Дата ГГГГ-ММ-ДД"),
            ("amount", "Общая сумма, BYN"),
            ("quantity", "Количество"),
            ("unit", "Ед. изм."),
            ("terms", "НДС, доставка и условия"),
        ):
            field = QLineEdit()
            form.addRow(label, field)
            fields[key] = field
        fields["on_date"].setText(date.today().isoformat())
        fields["unit"].setText(self.unit.text())

        def save() -> None:
            data = {key: field.text().strip() for key, field in fields.items()}
            for name in ("amount", "quantity"):
                data[name] = data[name].replace(",", ".")
            source_kind = kind.currentData()
            try:
                source = MarketSource.model_validate(
                    {
                        **data,
                        "kind": source_kind,
                        "on_date": data["on_date"] or None,
                        "amount": data["amount"] or None,
                        "quantity": data["quantity"] or None,
                    }
                )
                if source.kind != "document" and (
                    source.unit_price is None or source.on_date is None
                ):
                    raise ValueError
            except ValueError:
                QMessageBox.warning(
                    dialog,
                    "Проверьте поля",
                    "Укажите название и источник. Для цены нужны дата, положительные сумма и количество, а также единица измерения.",
                )
                return
            self.sources = list(dict.fromkeys([*self.sources, source]))
            self.update_study()
            dialog.accept()

        line = QHBoxLayout()
        self.control(line, "Добавить", save)
        self.control(line, "Отмена", dialog.reject)
        form.addRow(line)
        dialog.exec()

    def study(self) -> MarketStudy:
        return MarketStudy.model_validate(
            {
                "subject": self.subject.text(),
                "unit": self.unit.text(),
                "quantity": self.amount.text().strip().replace(",", ".") or None,
                "sources": self.sources,
            }
        )

    def summary(self, study: MarketStudy) -> list[str]:
        basis = normalized_unit(study.unit)
        lines = []
        for kind, unit, count, low, middle, high in study.estimates():
            total = (
                f" · на {study.quantity:f} {unit}: {middle * study.quantity:,.2f} BYN"
                if study.quantity and unit == basis
                else ""
            )
            lines.append(
                f"{kind}, {unit} · {count} цен · {low:,.2f}–{high:,.2f} BYN/ед. · медиана {middle:,.2f}{total}"
            )
        return lines or ["Добавьте источники с ценой, количеством и единицей измерения."]

    def render_estimates(self) -> None:
        try:
            self.estimates.setText("\n".join(self.summary(self.study())))
        except ValidationError:
            self.estimates.setText("Проверьте количество и объём подборки.")

    def update_study(self) -> None:
        populate(self.study_table, self.sources)
        self.render_estimates()

    def load_study(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "Открыть подборку", "", "Подборка (*.json)")
        if not filename:
            return
        try:
            study = MarketStudy.model_validate_json(Path(filename).read_bytes())
        except (OSError, ValidationError) as exc:
            QMessageBox.warning(self, "Не удалось открыть подборку", str(exc))
            return
        if (self.sources or self.subject.text() or self.amount.text()) and QMessageBox.question(
            self, "Открыть подборку", "Заменить текущую подборку данными из файла?"
        ) != QMessageBox.StandardButton.Yes:
            return
        self.sources = list(study.sources)
        self.subject.setText(study.subject)
        self.unit.setText(study.unit)
        self.amount.setText(f"{study.quantity:f}" if study.quantity is not None else "")
        self.update_study()

    def save_study(self) -> None:
        self.write_study(False)

    def export_study(self) -> None:
        self.write_study(True)

    def write_study(self, report: bool) -> None:
        try:
            study = self.study()
        except ValidationError:
            QMessageBox.warning(self, "Подборка", "Проверьте количество и объём подборки.")
            return
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Сохранить исследование",
            "Конъюнктура.txt" if report else "Конъюнктура.json",
            "Текст (*.txt)" if report else "Подборка (*.json)",
        )
        if not filename:
            return
        content = study.model_dump_json(indent=2)
        if report:
            lines = [
                study.subject,
                "",
                "Рабочий расчёт по подобранным источникам",
                *self.summary(study),
                "",
            ]
            for source in study.sources:
                lines.extend(
                    [
                        f"{KINDS[source.kind]} · {source.title}",
                        f"{source.origin} · {source.on_date or 'дата не указана'} · лот {source.lot or '—'} · ОКРБ {source.okrb or '—'}",
                        f"Сумма {source.amount if source.amount is not None else '—'} {source.currency} · Количество {source.quantity if source.quantity is not None else '—'} {source.unit}",
                        f"Условия · {source.terms or 'не указаны'}",
                        source.url,
                        "",
                    ]
                )
            content = "\n".join(lines)
        file = QSaveFile(filename)
        payload = content.encode("utf-8-sig" if report else "utf-8")
        if (
            not file.open(QIODevice.OpenModeFlag.WriteOnly)
            or file.write(payload) != len(payload)
            or not file.commit()
        ):
            QMessageBox.warning(self, "Не удалось сохранить", file.errorString())
