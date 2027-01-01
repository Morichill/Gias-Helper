"""Подбор источников и расчёт ориентира для покупателя."""

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import ValidationError
from PySide6.QtCore import QItemSelectionModel, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.core.config import MINSK
from app.core.market import (
    KINDS,
    MarketSource,
    MarketStudy,
    document_label,
    filter_market_sources,
    market_csv,
    normalized_unit,
    unique_market_sources,
)
from app.core.market_transfer import initial_spec

from .files import atomic_write
from .market_draft import DraftStore, MarketDraft
from .market_transfer import MarketTransferDialog
from .procurement import ProcurementPage


def source_table() -> QTableWidget:
    headers = (
        "Вид",
        "Название",
        "Сумма",
        "BYN / ед.",
        "Количество",
        "Источник",
        "Дата",
        "Лот",
        "ОКРБ",
        "Участие в расчёте",
    )
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(35)
    table.setAlternatingRowColors(True)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    for column, width in enumerate((150, 178, 104, 92, 96, 162, 88, 48, 85, 146)):
        table.setColumnWidth(column, width)
    return table


def populate(table: QTableWidget, sources: list[MarketSource]) -> None:
    table.setRowCount(len(sources))
    for row, source in enumerate(sources):
        values = (
            document_label(source.title) if source.kind == "document" else KINDS[source.kind],
            source.title,
            f"{source.amount:.2f} {source.currency}" if source.amount is not None else "—",
            f"{source.unit_price:.2f}" if source.unit_price is not None else "—",
            f"{source.quantity.normalize():f} {source.unit}"
            if source.quantity is not None
            else "—",
            source.origin,
            str(source.on_date or ""),
            source.lot,
            source.okrb,
            source.calculation_note,
        )
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            item.setToolTip(source.date_description if column == 6 else value)
            if 2 <= column <= 4:
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            table.setItem(row, column, item)


class MarketPage(QWidget):
    search_requested = Signal(str, bool, bool)
    cancel_requested = Signal()
    archive_requested = Signal(object)
    filters = {
        "all": "Все источники",
        "prices": "Цены лотов",
        "agreements": "Договоры и проекты",
        "documents": "Все документы",
        "protocols": "Протоколы",
        "comparable": "Цены за единицу",
    }

    def __init__(self, draft_path: Path | None = None) -> None:
        super().__init__()
        self.drafts = DraftStore(draft_path) if draft_path is not None else None
        self.draft_enabled = False
        self.draft_timer = QTimer(self, singleShot=True, interval=500)
        self.draft_timer.timeout.connect(self.flush_draft)
        self.results: list[MarketSource] = []
        self.visible_results: list[MarketSource] = []
        self.sources: list[MarketSource] = []
        layout = QVBoxLayout(self)
        search_panel = QWidget()
        search_layout = QVBoxLayout(search_panel)
        search_layout.setContentsMargins(0, 0, 0, 0)
        searchbar = QHBoxLayout()
        self.query = QLineEdit(
            placeholderText="Название товара, номер закупки, заказчик или код ОКРБ"
        )
        self.query.setMaxLength(180)
        searchbar.addWidget(self.query, 1)
        self.local = QPushButton("В архиве")
        self.online = QPushButton("На порталах")
        self.cancel = QPushButton("Отменить")
        self.cancel.setEnabled(False)
        searchbar.addWidget(self.local)
        searchbar.addWidget(self.online)
        searchbar.addWidget(self.cancel)
        search_layout.addLayout(searchbar)
        self.query.returnPressed.connect(self.local.click)
        self.local.clicked.connect(lambda: self.search(False))
        self.online.clicked.connect(lambda: self.search(True))
        self.cancel.clicked.connect(self.cancel_search)
        self.content_search = QCheckBox("Искать в тексте архивных документов")
        self.content_search.setToolTip("Использует распознанный текст из локального архива.")
        search_layout.addWidget(self.content_search)
        self.status = QLabel(
            "Введите запрос или откройте исследование из карточки закупки.", wordWrap=True
        )
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        search_layout.addWidget(self.status)
        layout.addWidget(search_panel)
        self.views = QTabWidget()
        layout.addWidget(self.views, 1)

        results_page = QWidget()
        results_layout = QVBoxLayout(results_page)
        line = QHBoxLayout()
        self.filter = QComboBox()
        self.filter.setAccessibleName("Вид источника")
        for value, name in self.filters.items():
            self.filter.addItem(name, value)
        line.addWidget(self.filter)
        self.period = QComboBox()
        self.period.setAccessibleName("Период источников")
        self.period.addItem("Все даты", 0)
        for days in (90, 180, 365):
            self.period.addItem(f"За {days} дней", days)
        line.addWidget(self.period)
        self.okrb = QLineEdit(placeholderText="Префикс ОКРБ")
        self.okrb.setAccessibleName("Префикс кода ОКРБ")
        self.okrb.setMaxLength(40)
        self.okrb.setMaximumWidth(140)
        self.okrb.setClearButtonEnabled(True)
        line.addWidget(self.okrb)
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
        self.period.currentIndexChanged.connect(self.render_results)
        self.okrb.textChanged.connect(self.render_results)
        self.result_detail = QPlainTextEdit(readOnly=True)
        self.result_detail.setFixedHeight(38)
        self.result_detail.setAccessibleName("Фрагмент найденного документа")
        self.result_detail.setTabChangesFocus(True)
        details = QHBoxLayout()
        details.addWidget(self.result_detail, 1)
        self.open_result_archive = QPushButton("Открыть архивную копию")
        self.open_result_archive.clicked.connect(lambda: self.open_archive(self.results_table, self.visible_results))
        self.open_result_archive.setEnabled(False)
        details.addWidget(self.open_result_archive)
        self.transfer_result = QPushButton("В закупку…")
        self.transfer_result.setEnabled(False)
        self.transfer_result.clicked.connect(lambda: self.transfer_sources(False))
        details.addWidget(self.transfer_result)
        results_layout.addLayout(details)
        self.results_table.itemSelectionChanged.connect(self.result_selected)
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
        for field in (self.amount, self.unit, self.subject):
            field.textChanged.connect(self.schedule_draft)
        self.study_table = source_table()
        line = QHBoxLayout()
        self.control(line, "Добавить цену или документ", self.add_manual)
        self.control(
            line, "Открыть источник", lambda: self.open_source(self.study_table, self.sources)
        )
        self.open_study_archive = QPushButton("Архивная копия")
        self.open_study_archive.clicked.connect(lambda: self.open_archive(self.study_table, self.sources))
        self.open_study_archive.setEnabled(False)
        line.addWidget(self.open_study_archive)
        self.toggle = QPushButton("Исключить из расчёта")
        self.toggle.clicked.connect(self.toggle_selected)
        self.toggle.setEnabled(False)
        line.addWidget(self.toggle)
        self.control(line, "Удалить", self.remove_selected)
        line.addStretch()
        study_layout.addLayout(line)
        self.study_table.itemSelectionChanged.connect(self.update_toggle)
        study_layout.addWidget(self.study_table, 1)
        self.estimates = QLabel(wordWrap=True)
        self.estimates.setTextFormat(Qt.TextFormat.PlainText)
        study_layout.addWidget(self.estimates)
        self.draft_status = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.draft_status.setObjectName("muted")
        self.draft_status.hide()
        study_layout.addWidget(self.draft_status)
        files = QHBoxLayout()
        self.transfer_study = QPushButton("В закупку…")
        self.transfer_study.setObjectName("primary")
        self.transfer_study.setEnabled(False)
        self.transfer_study.clicked.connect(lambda: self.transfer_sources(True))
        files.addWidget(self.transfer_study)
        files.addStretch()
        self.control(files, "Открыть подборку", self.load_study)
        self.control(files, "Сохранить", self.save_study)
        self.control(files, "Отчёт TXT", self.export_study)
        self.control(files, "Таблица CSV", self.export_csv)
        study_layout.addLayout(files)
        self.views.addTab(study_page, "Подборка и расчёт")
        spec_path = draft_path.with_name("purchase-spec.json") if draft_path is not None else None
        self.procurement = ProcurementPage(spec_path)
        self.procurement.editor.price_added.connect(self.add_catalog_price)
        self.procurement.editor.archive_requested.connect(self.search_from_spec)
        self.procurement.prices.archive_requested.connect(self.archive_requested.emit)
        self.views.addTab(self.procurement, "Подготовка закупки")
        self.views.currentChanged.connect(
            lambda _: search_panel.setVisible(self.views.currentWidget() is not self.procurement)
        )
        self.render_estimates()

    def transfer_sources(self, from_study: bool) -> None:
        page = self.procurement
        if page.pending:
            self.status.setText("Дождитесь окончания подбора аналогов в закупке или отмените его.")
            return
        table, items = ((self.study_table, self.sources) if from_study
                        else (self.results_table, self.visible_results))
        selected = tuple(items[i] for i in self.selected(table) if 0 <= i < len(items))
        if not selected:
            self.status.setText("Выберите цены или документы в таблице.")
            return
        defaults = (
            initial_spec(selected, self.subject.text(), self.amount.text(), self.unit.text())
            if from_study else initial_spec(selected)
        )
        draft = page.current()
        dialog = MarketTransferDialog(self, selected, draft.lines, page.index, defaults)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            position = dialog.target
            lines = list(draft.lines)
            line = dialog.preview.apply()
            if position == -1:
                position = len(lines)
                lines.append(line)
            else:
                lines[position] = line
            page.present(draft.model_copy(update={"lines": tuple(lines)}), position)
            self.views.setCurrentWidget(page)
            page.views.setCurrentWidget(page.prices)
            page.prices.table.setCurrentCell(len(dialog.preview.original.evidence), 1)
            page.edited()
            page.message(
                f"Источники из исследования — {len(dialog.preview.additions)}. "
                "Сверьте требования и цены перед выгрузкой."
            )
        dialog.deleteLater()

    def add_catalog_price(self, source: MarketSource) -> None:
        if self.append_sources([source]):
            self.views.setCurrentIndex(1)
            self.status.setText("Цена каталога в подборке. Сверьте условия, затем добавьте её в расчёт.")

    def search_from_spec(self, subject: str) -> None:
        if self.query.isEnabled():
            self.query.setText(subject)
            self.search(False)
        else:
            self.views.setCurrentIndex(0)

    def restore_draft(self) -> None:
        if self.drafts is None:
            return
        try:
            draft = self.drafts.read()
        except (OSError, ValidationError):
            self.draft_notice("Не удалось прочитать локальный черновик. Подборку можно сохранить в JSON.")
            return
        if draft is not None:
            self.sources = unique_market_sources(draft.sources)
            self.subject.setText(draft.subject)
            self.unit.setText(draft.unit)
            self.amount.setText(draft.quantity)
            self.update_study()
            self.draft_notice("Восстановлен локальный черновик.")
        self.draft_enabled = True

    def draft_notice(self, message: str) -> None:
        self.draft_status.setText(message)
        self.draft_status.show()

    def schedule_draft(self) -> None:
        if self.draft_enabled:
            self.draft_timer.start()

    def flush_draft(self) -> None:
        if not self.draft_enabled or self.drafts is None:
            return
        self.draft_timer.stop()
        draft = MarketDraft(
            subject=self.subject.text(), quantity=self.amount.text(),
            unit=self.unit.text(), sources=tuple(self.sources),
        )
        try:
            self.drafts.write(draft)
        except OSError as exc:
            self.draft_notice(f"{exc} Подборку можно сохранить в JSON.")
        else:
            self.draft_notice("Черновик сохранён автоматически.")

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
        self.cancel.setEnabled(True)
        self.query.setEnabled(False)
        self.content_search.setEnabled(False)
        self.views.setCurrentIndex(0)
        self.status.setText(f"Поиск {'на порталах' if online else 'в архиве'} · {query}")
        self.search_requested.emit(query, online, not online and self.content_search.isChecked())

    def cancel_search(self) -> None:
        self.cancel.setEnabled(False)
        self.status.setText("Отменяем поиск…")
        self.cancel_requested.emit()

    def show_results(self, sources: list[MarketSource], message: str) -> None:
        self.results = sources
        self.status.setText(message)
        self.local.setEnabled(True)
        self.online.setEnabled(True)
        self.cancel.setEnabled(False)
        self.query.setEnabled(True)
        self.content_search.setEnabled(True)
        self.render_results()

    def render_results(self) -> None:
        days = self.period.currentData()
        since = datetime.now(MINSK).date() - timedelta(days=days - 1) if days else None
        self.visible_results = filter_market_sources(
            self.results, self.filter.currentData(), since, self.okrb.text(),
        )
        self.results_table.clearSelection()
        populate(self.results_table, self.visible_results)
        self.result_selected()

    def result_selected(self) -> None:
        count = f"Показано {len(self.visible_results)} из {len(self.results)}"
        source = self.current_source(self.results_table, self.visible_results)
        detail = (source.excerpt or source.calculation_note) if source else ""
        self.open_result_archive.setEnabled(bool(source and source.archive))
        self.transfer_result.setEnabled(bool(self.selected(self.results_table)))
        if source and source.excerpt:
            self.result_detail.setFixedHeight(84)
            self.result_detail.setPlainText(f"{count}\n{detail}")
        else:
            self.result_detail.setFixedHeight(38)
            self.result_detail.setPlainText(f"{count} · {detail}" if detail else count)

    def selected(self, table: QTableWidget) -> list[int]:
        return sorted(index.row() for index in table.selectionModel().selectedRows())

    def current_source(self, table: QTableWidget, sources: list[MarketSource]) -> MarketSource | None:
        index = table.currentRow()
        return sources[index] if table.selectionModel().hasSelection() and 0 <= index < len(sources) else None

    def open_source(self, table: QTableWidget, sources: list[MarketSource]) -> None:
        source = self.current_source(table, sources)
        if source and source.url and not QDesktopServices.openUrl(QUrl(source.url)):
            QMessageBox.warning(self, "Не удалось открыть источник", source.url)

    def open_archive(self, table: QTableWidget, sources: list[MarketSource]) -> None:
        source = self.current_source(table, sources)
        if source and source.archive:
            self.archive_requested.emit(source.archive)

    def add_selected(self) -> None:
        indexes = self.selected(self.results_table)
        if indexes and self.append_sources([self.visible_results[i] for i in indexes]):
            self.views.setCurrentIndex(1)

    def append_sources(self, items: list[MarketSource]) -> bool:
        combined = unique_market_sources([*self.sources, *items])
        if len(combined) > 1000:
            QMessageBox.warning(self, "Подборка", "В подборке может быть до 1000 источников.")
            return False
        self.sources = combined
        self.update_study()
        return True

    def remove_selected(self) -> None:
        excluded = set(self.selected(self.study_table))
        self.sources = [source for i, source in enumerate(self.sources) if i not in excluded]
        self.update_study()

    def toggle_selected(self) -> None:
        selected = [
            index for index in self.selected(self.study_table) if self.sources[index].kind != "document"
        ]
        if not selected:
            return
        include = not any(self.sources[index].included for index in selected)
        for index in selected:
            self.sources[index] = self.sources[index].model_copy(update={"included": include})
        self.update_study()
        selection = self.study_table.selectionModel()
        for index in selected:
            selection.select(
                self.study_table.model().index(index, 0),
                QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
            )

    def update_toggle(self) -> None:
        current = self.current_source(self.study_table, self.sources)
        self.transfer_study.setEnabled(bool(self.selected(self.study_table)))
        self.open_study_archive.setEnabled(bool(current and current.archive))
        prices = [
            self.sources[index] for index in self.selected(self.study_table)
            if 0 <= index < len(self.sources) and self.sources[index].kind != "document"
        ]
        self.toggle.setEnabled(bool(prices))
        self.toggle.setText(
            "Вернуть в расчёт" if prices and not any(source.included for source in prices)
            else "Исключить из расчёта"
        )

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
        fields["on_date"].setText(datetime.now(MINSK).date().isoformat())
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
                        "date_basis": "record" if data["on_date"] else None,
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
            if self.append_sources([source]):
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
        if not lines:
            return ["Добавьте источники с ценой, количеством и единицей измерения."]
        eligible = sum(source.calculation_note == "В расчёте" for source in unique_market_sources(study.sources))
        if eligible < len(study.sources):
            lines.append(f"Источники в расчёте: {eligible} из {len(study.sources)}.")
        return lines

    def render_estimates(self) -> None:
        try:
            self.estimates.setText("\n".join(self.summary(self.study())))
        except ValidationError:
            self.estimates.setText("Проверьте количество и объём подборки.")

    def update_study(self) -> None:
        self.study_table.clearSelection()
        populate(self.study_table, self.sources)
        self.update_toggle()
        self.render_estimates()
        self.schedule_draft()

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
        self.sources = unique_market_sources(study.sources)
        self.subject.setText(study.subject)
        self.unit.setText(study.unit)
        self.amount.setText(f"{study.quantity:f}" if study.quantity is not None else "")
        self.update_study()

    def save_study(self) -> None:
        self.write_study("json")

    def export_study(self) -> None:
        self.write_study("txt")

    def export_csv(self) -> None:
        self.write_study("csv")

    def write_study(self, kind: Literal["json", "txt", "csv"]) -> None:
        try:
            study = self.study()
        except ValidationError:
            QMessageBox.warning(self, "Подборка", "Проверьте количество и объём подборки.")
            return
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Сохранить исследование",
            f"Конъюнктура.{kind}",
            {"txt": "Текст (*.txt)", "json": "Подборка (*.json)", "csv": "Таблица (*.csv)"}[kind],
        )
        if not filename:
            return
        if kind == "json":
            content = study.model_dump_json(indent=2)
        elif kind == "csv":
            content = market_csv(study)
        else:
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
                        source.date_description,
                        f"Сумма {source.amount if source.amount is not None else '—'} {source.currency} · Количество {source.quantity if source.quantity is not None else '—'} {source.unit}",
                        f"Условия · {source.terms or 'не указаны'}",
                        source.calculation_note,
                        source.excerpt,
                        source.url,
                        "",
                    ]
                )
            content = "\n".join(lines)
        path = Path(filename)
        if path.suffix.casefold() != f".{kind}":
            path = Path(filename + f".{kind}")
        payload = content.encode("utf-8" if kind == "json" else "utf-8-sig")
        try:
            atomic_write(path, payload)
        except OSError as exc:
            QMessageBox.warning(self, "Не удалось сохранить", str(exc))
