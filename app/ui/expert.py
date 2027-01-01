"""Рабочее место эксперта по текущей закупке. Файлы обрабатываются локально."""

from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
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

from app.analyzer.readers import InputFile
from app.analyzer.service import tender_documents
from app.core.config import data_directory
from app.core.expert import (
    Criterion,
    Finding,
    ItemReview,
    Offer,
    Result,
    Review,
    compare,
    key,
    new_review,
)
from app.core.expert_auto import scan_documents, signature
from app.core.expert_import import Extract, pasted, read_documents
from app.core.expert_report import COLORS, HEADINGS, NOTE, expert_docx, expert_xlsx, summary, values
from app.database.models import Tender

from .backend import Backend
from .files import JsonDraftStore, atomic_write


def caption(text: str, role: str = "muted") -> QLabel:
    widget = QLabel(text, textFormat=Qt.TextFormat.PlainText, wordWrap=True)
    widget.setObjectName(role)
    return widget


def action(text: str, slot: Callable[[], None], role: str = "") -> QPushButton:
    button = QPushButton(text)
    button.setAutoDefault(False)
    button.setObjectName(role)
    button.clicked.connect(slot)
    return button


def selector(title: str) -> QComboBox:
    combo = QComboBox()
    combo.setAccessibleName(title)
    combo.setMinimumContentsLength(12)
    combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    return combo


def grid(names: tuple[str, ...]) -> QTableWidget:
    table = QTableWidget(0, len(names))
    table.setHorizontalHeaderLabels(names)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(42)
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.horizontalHeader().setStretchLastSection(True)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    return table


class DocumentEditor(QDialog):
    def __init__(self, parent: "ExpertDialog", offer: Offer | None, *, specification: bool) -> None:
        super().__init__(parent)
        self.owner = parent
        self.item = parent.item
        self.specification = specification
        self.setWindowTitle("Задание на закупку" if specification else "Предложение участника")
        self.resize(min(1020, parent.width()), min(710, parent.height()))
        self.pending = ""
        self.price_refs: dict[str, str] = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(21, 17, 21, 15)
        root.setSpacing(12)
        root.addWidget(caption(self.windowTitle(), "panelTitle"))
        root.addWidget(caption(self.item.label))
        if not specification:
            fields = QGridLayout()
            for column, title in enumerate(("Участник", "Товар или модель", "Стоимость и валюта")):
                fields.addWidget(caption(title), 0, column)
            self.supplier = QLineEdit(
                offer.supplier if offer else "", placeholderText="Название или номер участника"
            )
            self.product = QLineEdit(
                offer.product if offer else "", placeholderText="Предлагаемый товар"
            )
            self.price = selector("Предлагаемая стоимость")
            self.price.setEditable(True)
            price_entry = self.price.lineEdit()
            assert price_entry is not None
            price_entry.setPlaceholderText("Например, 250 BYN за партию")
            if offer and offer.price:
                self.price_refs[offer.price] = offer.price_source
                self.price.addItem(offer.price)
            for col, field in enumerate((self.supplier, self.product, self.price)):
                fields.addWidget(field, 1, col)
                fields.setColumnStretch(col, 1)
            root.addLayout(fields)
        line = QHBoxLayout()
        self.archive = selector("Вложения закупки")
        for file in parent.files:
            self.archive.addItem(file.name)
        hints = (
            ("задани", "техническ", "специфик", "zadani", "specif", "тз.")
            if specification
            else (
                "предложен",
                "заявк",
                "оферт",
                "predlo",
                "offer",
                "заява",
            )
        )
        for index, file in enumerate(parent.files):
            if any(word in file.name.casefold() for word in hints):
                self.archive.setCurrentIndex(index)
                break
        if not parent.files:
            self.archive.addItem("Нет вложений в архиве")
        self.archive.setEnabled(bool(parent.files))
        line.addWidget(self.archive, 1)
        self.load = action("Из архива", self.from_archive)
        self.local = action("Из файла…", self.from_file)
        self.paste = action("Вставить текст", self.from_text)
        self.load.setEnabled(bool(parent.files))
        for button in (self.load, self.local, self.paste):
            line.addWidget(button)
        root.addLayout(line)
        self.notice = caption(
            "Загрузите документ или заполните таблицу вручную. Проверьте принадлежность строк к позиции."
        )
        root.addWidget(self.notice)
        self.table = grid(
            ("Параметр", "Требование" if specification else "Предложено", "Документ и пункт")
        )
        self.table.setColumnWidth(0, 206)
        self.table.setColumnWidth(1, 295)
        self.table.setAccessibleName("Редактируемые параметры документа")
        root.addWidget(self.table, 1)
        self.raw = QPlainTextEdit(readOnly=True)
        self.raw.setMaximumHeight(160)
        self.raw.hide()
        root.addWidget(self.raw)
        foot = QHBoxLayout()
        self.show_raw = action(
            "Текст документа", lambda: self.raw.setVisible(not self.raw.isVisible())
        )
        self.show_raw.hide()
        foot.addWidget(action("+ Строка", self.add_row))
        foot.addWidget(action("Убрать строки", self.remove_rows))
        foot.addWidget(self.show_raw)
        foot.addStretch()
        foot.addWidget(action("Отмена", self.reject))
        self.save = action(
            "Применить" if specification else "Сохранить предложение", self.commit, "primary"
        )
        foot.addWidget(self.save)
        root.addLayout(foot)
        for fact in self.item.requirements if specification else offer.facts if offer else ():
            self.append(fact)
        if not specification and not offer:
            for requirement in self.item.requirements:
                self.append(Criterion(name=requirement.name))
        if not self.table.rowCount():
            self.add_row()
        parent.worker.completed.connect(self.completed)
        parent.worker.failed.connect(self.failed)

    def append(self, fact: Criterion) -> None:
        index = self.table.rowCount()
        self.table.insertRow(index)
        for column, value in enumerate((fact.name, fact.value, fact.source)):
            cell = QTableWidgetItem(value)
            cell.setToolTip(value)
            if column == 1:
                cell.setData(Qt.ItemDataRole.UserRole, fact)
            self.table.setItem(index, column, cell)

    def add_row(self) -> None:
        index = self.table.rowCount()
        self.table.insertRow(index)
        for column in range(3):
            self.table.setItem(index, column, QTableWidgetItem(""))
        self.table.setCurrentCell(index, 0)
        self.table.setFocus()

    def remove_rows(self) -> None:
        for index in sorted(
            (i.row() for i in self.table.selectionModel().selectedRows()), reverse=True
        ):
            self.table.removeRow(index)

    def from_text(self) -> None:
        data, accepted = QInputDialog.getMultiLineText(
            self,
            "Импорт текста",
            "По одному параметру в строке, например «Мощность: 50 Вт».\nМожно вставить столбцы из Excel.",
            "",
        )
        if accepted and data.strip():
            self.apply_extract(pasted(data, self.item, not self.specification))

    def from_file(self) -> None:
        names, _ = QFileDialog.getOpenFileNames(
            self, "Документы одной позиции", "", "Документы (*.docx *.xlsx *.pdf *.zip *.rar)"
        )
        if names:
            self.request([InputFile(Path(n).name, Path(n)) for n in names])

    def from_archive(self) -> None:
        self.request([self.owner.files[self.archive.currentIndex()]])

    def request(self, files: list[InputFile]) -> None:
        self.pending = "expert:" + uuid4().hex
        self.notice.setText(
            "Читаем документы… Если потребуется распознавание скана, это займёт время."
        )
        for control in (self.load, self.local, self.paste, self.save):
            control.setEnabled(False)
        self.owner.worker.submit(
            self.pending, read_documents, files, self.item, not self.specification, self.owner.ocr
        )

    def ready(self) -> None:
        self.pending = ""
        self.load.setEnabled(bool(self.owner.files))
        for control in (self.local, self.paste, self.save):
            control.setEnabled(True)

    def failed(self, name: str, message: str) -> None:
        if name == self.pending:
            self.ready()
            self.notice.setText("Не удалось прочитать документ. " + message)

    def completed(self, name: str, data: object) -> None:
        if name == self.pending and isinstance(data, Extract):
            self.ready()
            self.apply_extract(data)

    def cell(self, row: int, column: int) -> QTableWidgetItem:
        item = self.table.item(row, column)
        assert item is not None
        return item

    def apply_extract(self, data: Extract) -> None:
        if not self.specification:
            if data.mixed:
                self.raw.setPlainText(data.text)
                self.show_raw.show()
                self.raw.show()
                self.notice.setText(
                    "Найдено несколько участников или товаров. Вставьте строки одного предложения отдельно."
                )
                return
            if data.supplier and self.supplier.text() and data.supplier != self.supplier.text():
                self.notice.setText("В документе другой участник. Добавьте отдельное предложение.")
                return
            if data.supplier:
                self.supplier.setText(data.supplier)
            if data.product and not self.product.text():
                self.product.setText(data.product)
            before = self.price.currentText()
            self.price_refs.update(data.prices)
            self.price.clear()
            self.price.addItems(list(self.price_refs))
            if before or len(self.price_refs) != 1:
                self.price.setEditText(before)
        imported = {key(f.name) for f in data.facts}
        for i in reversed(range(self.table.rowCount())):
            name = self.cell(i, 0).text().strip()
            if not self.cell(i, 1).text() and (not name or key(name) in imported):
                self.table.removeRow(i)
        for fact in data.facts:
            self.append(fact)
        self.table.resizeRowsToContents()
        self.raw.setPlainText(data.text)
        self.show_raw.setVisible(bool(data.text))
        self.raw.setVisible(bool(data.text and not data.facts))
        self.notice.setText(
            f"Извлечено параметров — {len(data.facts)}. "
            + (
                " ".join(data.issues[:2])
                or "Сверьте значения с оригиналом и удалите лишние строки."
            )
        )
        self.notice.setToolTip("\n".join(data.issues))

    def criteria(self) -> tuple[Criterion, ...]:
        result = []
        for i in range(self.table.rowCount()):
            name, value, source = (self.cell(i, j).text().strip() for j in range(3))
            if not value and not name:
                continue
            if not name or (self.specification and not value):
                raise ValueError(
                    f"Строка {i + 1}. Укажите параметр и требование или удалите строку."
                )
            if not value:
                continue
            old = self.cell(i, 1).data(Qt.ItemDataRole.UserRole)
            changed = old and (old.name, old.value) != (name, value)
            if changed and old.source == source and source != "Ручной ввод":
                source += " · исправлено вручную"
            result.append(
                Criterion(
                    name=name,
                    value=value,
                    source=source or "Ручной ввод",
                    ocr=bool(old and old.ocr and not changed),
                    indirect=bool(old and old.indirect and not changed),
                    warning=old.warning if old and not changed else "",
                )
            )
        return tuple(result)

    def commit(self) -> None:
        try:
            self.facts = self.criteria()
            if self.specification:
                if not self.facts:
                    raise ValueError("Добавьте хотя бы одно требование.")
            else:
                if not self.supplier.text().strip():
                    raise ValueError("Укажите участника или номер предложения.")
                price = self.price.currentText().strip()
                self.offer = Offer(
                    supplier=self.supplier.text(),
                    product=self.product.text(),
                    price=price,
                    price_source=self.price_refs.get(price, "Ручной ввод") if price else "",
                    facts=self.facts,
                )
        except ValueError as exc:
            self.notice.setText(str(exc))
            return
        self.accept()


class ExpertDialog(QDialog):
    def __init__(self, row: Tender, worker: Backend, ocr: bool, parent: QWidget) -> None:
        super().__init__(parent)
        self.worker, self.ocr = worker, ocr
        self.files = [f for f in tender_documents(row) if f.digest]
        self.additions: list[InputFile] = []
        self.setWindowTitle("Эксперт при выборе")
        self.resize(
            min(1330, self.screen().availableGeometry().width() - 32),
            min(818, self.screen().availableGeometry().height() - 64),
        )
        self.base = new_review(row)
        self.review = self.base
        self.pending = ""
        self.first_show = True
        directory = data_directory(worker.directory) / "expert"
        directory.mkdir(parents=True, exist_ok=True)
        token = sha256(
            f"{row.portal.value}/{row.external_id}/{row.fingerprint}".encode()
        ).hexdigest()[:32]
        self.store = JsonDraftStore(directory / f"{token}-{row.revision}.json", Review)
        saved = self.store.read()
        if saved:
            if (saved.number, saved.revision, saved.portal) != (
                row.external_id,
                row.revision,
                row.portal.value,
            ):
                raise ValueError("Черновик относится к другой закупке или редакции.")
            self.review = saved
            if not saved.scan_signature:
                # Старые черновики не различали ручные и импортированные строки.
                self.review = saved.model_copy(
                    update={
                        "items": tuple(
                            item.model_copy(
                                update={
                                    "edited_requirements": item.requirements != base.requirements
                                    or item.edited_requirements,
                                    "edited_offers": bool(item.offers) or item.edited_offers,
                                }
                            )
                            for item, base in zip(saved.items, self.base.items, strict=True)
                        )
                    }
                )
        root = QVBoxLayout(self)
        root.setContentsMargins(23, 18, 23, 17)
        root.setSpacing(12)
        top = QHBoxLayout()
        top.addWidget(caption(self.windowTitle(), "screenTitle"))
        top.addStretch()
        reference = caption(f"Закупка № {row.external_id}   /   Редакция {row.revision}", "number")
        reference.setWordWrap(False)
        top.addWidget(reference)
        root.addLayout(top)
        title = caption(row.title)
        title.setMaximumHeight(44)
        title.setToolTip(f"{row.title}\n{row.buyer_name}")
        root.addWidget(title)
        scan = QHBoxLayout()
        self.overview = caption(
            "Нет скачанных документов. Задание и предложения можно добавить вручную."
        )
        if self.review.scan_log:
            self.overview.setText(self.review.scan_log[0])
        elif self.files:
            self.overview.setText("Поиск задания и предложений в документах закупки")
        scan.addWidget(self.overview, 1)
        self.protocol = action("Документы", self.show_protocol)
        self.protocol.setEnabled(bool(self.review.scan_log))
        scan.addWidget(self.protocol)
        self.choose_files = action("Сверить файлы…", self.scan_files)
        self.choose_files.setToolTip(
            "Выберите документы одной закупки. Эксперт проверит их вместе с архивом и сам определит роли файлов."
        )
        scan.addWidget(self.choose_files)
        self.rescan = action("Сверить заново", self.start_scan)
        self.rescan.setToolTip(
            "Повторить поиск в документах. Изменённые вручную задание или список предложений сохраняются."
        )
        self.rescan.setEnabled(bool(self.files))
        scan.addWidget(self.rescan)
        root.addLayout(scan)
        line = QHBoxLayout()
        self.lots = selector("Лот и позиция")
        self.lots.addItems([i.label for i in self.review.items])
        line.addWidget(self.lots, 1)
        self.spec = action("Задание", lambda: self.edit(specification=True))
        self.add = action("+ Предложение", lambda: self.edit(), "primary")
        line.addWidget(self.spec)
        line.addWidget(self.add)
        root.addLayout(line)
        card = QFrame()
        card.setObjectName("card")
        body = QVBoxLayout(card)
        body.setContentsMargins(14, 14, 14, 12)
        body.setSpacing(11)
        filters = QHBoxLayout()
        self.offers = selector("Предложение участника")
        self.filter = selector("Оценка параметра")
        self.filter.addItem("Все оценки")
        for status in Result:
            self.filter.addItem(status.value, status.value)
        self.filter.addItem("Возможные расхождения по числам", "preliminary")
        self.change = action("Изменить", lambda: self.edit(index=self.offer_index))
        self.remove = action("Удалить", self.remove_offer)
        filters.addWidget(self.offers, 2)
        filters.addWidget(self.change)
        filters.addWidget(self.remove)
        filters.addStretch()
        filters.addWidget(self.filter, 1)
        body.addLayout(filters)
        self.counts = caption("", "number")
        body.addWidget(self.counts)
        self.table = grid(("Участник и товар", *HEADINGS, "Стоимость"))
        self.table.setAccessibleName("Сверка предложений с заданием")
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        head = self.table.horizontalHeader()
        head.setStretchLastSection(False)
        head.setMinimumSectionSize(78)
        head.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.reflow = QTimer(self, singleShot=True, interval=75)
        self.reflow.timeout.connect(self.table.resizeRowsToContents)
        head.sectionResized.connect(lambda: self.reflow.start())
        self.table.itemSelectionChanged.connect(self.selection)
        self.table.cellDoubleClicked.connect(lambda i, col: self.edit(index=self.visible[i][0]))
        body.addWidget(self.table, 1)
        self.empty = caption("", "empty")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.addWidget(self.empty, 1)
        self.sources = QPlainTextEdit(readOnly=True)
        self.sources.setAccessibleName("Основания сверки")
        self.sources.setFixedHeight(95)
        self.sources.setObjectName("references")
        body.addWidget(self.sources)
        root.addWidget(card, 1)
        self.note = caption(NOTE)
        root.addWidget(self.note)
        foot = QHBoxLayout()
        self.status = caption("Черновик сохраняется на этом компьютере")
        foot.addWidget(self.status, 1)
        self.excel = action("Таблица Excel", lambda: self.export("xlsx"))
        self.word = action("Заключение Word", lambda: self.export("docx"), "primary")
        for button in (self.excel, self.word):
            button.setToolTip(
                "Все позиции и участники с заданием и предложением, независимо от фильтра"
            )
            foot.addWidget(button)
        foot.addWidget(action("Закрыть", self.reject))
        root.addLayout(foot)
        self.lots.currentIndexChanged.connect(self.refresh)
        self.offers.currentIndexChanged.connect(self.render_rows)
        self.filter.currentIndexChanged.connect(self.render_rows)
        self.worker.completed.connect(self.scanned)
        self.worker.failed.connect(self.scan_failed)
        self.finished.connect(self.stop_waiting)
        self.card = card
        self.refresh()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self.first_show:
            self.first_show = False
            if self.files and signature(self.files, self.ocr) != self.review.scan_signature:
                self.start_scan()

    def scan_files(self) -> None:
        names, _ = QFileDialog.getOpenFileNames(
            self,
            "Дополнительные документы этой закупки",
            "",
            "Документы (*.docx *.xlsx *.pdf *.png *.jpg *.jpeg *.zip *.rar *.html *.htm *.txt)",
        )
        if names:
            self.additions = [InputFile(Path(n).name, Path(n)) for n in names]
            self.start_scan()

    def start_scan(self) -> None:
        files = self.files + self.additions
        if self.pending or not files:
            return
        self.pending = "expert:" + uuid4().hex
        for control in (
            self.card,
            self.lots,
            self.spec,
            self.add,
            self.excel,
            self.word,
            self.rescan,
            self.choose_files,
            self.protocol,
        ):
            control.setEnabled(False)
        self.overview.setText(
            f"Ищем задание, участников и цены в документах закупки… Файлов {len(files)}."
        )
        if not self.visible:
            self.empty.setText("Читаем документы и сопоставляем товары по лотам и позициям…")
        self.worker.submit(self.pending, scan_documents, self.base, files, self.ocr, self.review)

    def stop_waiting(self) -> None:
        self.pending = ""

    def scan_ready(self) -> None:
        self.pending = ""
        for control in (self.card, self.lots, self.spec, self.rescan, self.choose_files):
            control.setEnabled(True)
        self.protocol.setEnabled(bool(self.review.scan_log))
        self.refresh()

    def scan_failed(self, name: str, message: str) -> None:
        if self.pending and name == self.pending:
            self.scan_ready()
            self.overview.setText("Не удалось выполнить автоматическую сверку. " + message[:200])

    def scanned(self, name: str, data: object) -> None:
        if not self.pending or name != self.pending or not isinstance(data, Review):
            return
        if self.additions:
            # Не храним пути к личным файлам и не перечитываем их без выбора пользователя.
            data = data.model_copy(
                update={
                    "scan_signature": signature(self.files, self.ocr),
                    "scan_log": (
                        *data.scan_log,
                        "Для повторной проверки после закрытия окна выберите дополнительные файлы заново.",
                    ),
                }
            )
        try:
            self.store.write(data)
        except OSError as exc:
            self.scan_failed(name, str(exc))
            return
        current = (self.item.lot, self.item.position)
        self.review = data
        with QSignalBlocker(self.lots):
            self.lots.clear()
            self.lots.addItems([i.label for i in data.items])
            self.lots.setCurrentIndex(
                next(
                    (
                        i
                        for i, item in enumerate(data.items)
                        if (item.lot, item.position) == current
                    ),
                    0,
                )
            )
        self.overview.setText(data.scan_log[0])
        self.status.setText("Сверка сохранена на этом компьютере")
        if not self.item.offers:
            with QSignalBlocker(self.lots):
                self.lots.setCurrentIndex(
                    next((i for i, item in enumerate(data.items) if item.offers), 0)
                )
        self.scan_ready()

    def show_protocol(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Документы закупки")
        dialog.resize(780, 490)
        layout = QVBoxLayout(dialog)
        layout.addWidget(caption("Результаты последнего поиска", "screenTitle"))
        details = QPlainTextEdit(readOnly=True)
        details.setPlainText("\n\n".join(self.review.scan_log))
        layout.addWidget(details)
        layout.addWidget(action("Закрыть", dialog.accept))
        dialog.exec()
        dialog.deleteLater()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if hasattr(self, "table"):
            wide = self.width() >= 1190
            widths = (
                (154, 145, 147, 143, 148, 260, 128) if wide else (116, 97, 101, 100, 138, 200, 105)
            )
            self.table.setHorizontalHeaderItem(
                0, QTableWidgetItem("Участник и товар" if wide else "Участник")
            )
            for col, width in enumerate(widths):
                if col != 5:
                    self.table.setColumnWidth(col, width)

    @property
    def item(self) -> ItemReview:
        return self.review.items[self.lots.currentIndex()]

    @property
    def offer_index(self) -> int:
        return self.offers.currentIndex() - 1

    def refresh(self) -> None:
        self.lots.setToolTip(self.item.label)
        self.spec.setText(f"Задание · {len(self.item.requirements)}")
        self.add.setEnabled(bool(self.item.requirements))
        with QSignalBlocker(self.offers), QSignalBlocker(self.filter):
            self.offers.clear()
            self.offers.addItem(f"Все предложения · {len(self.item.offers)}")
            for offer in self.item.offers:
                self.offers.addItem(
                    " · ".join(filter(None, (offer.supplier, offer.product, offer.price)))
                )
            self.filter.setCurrentIndex(0)
        enabled = any(i.requirements and i.offers for i in self.review.items)
        self.word.setEnabled(enabled)
        self.excel.setEnabled(enabled)
        self.render_rows()

    def render_rows(self) -> None:
        self.visible: list[tuple[int, Finding]] = []
        self.change.setEnabled(self.offer_index >= 0)
        self.remove.setEnabled(self.offer_index >= 0)
        all_rows = []
        for i, offer in enumerate(self.item.offers):
            if self.offer_index not in (-1, i):
                continue
            for finding in compare(self.item, offer):
                all_rows.append(finding)
                selected = self.filter.currentData()
                if selected in (None, finding.result.value) or (
                    selected == "preliminary" and finding.preliminary == Result.MISMATCH
                ):
                    self.visible.append((i, finding))
        overview = summary(all_rows) if all_rows else "Параметры задания"
        if all_rows and self.filter.currentData():
            overview = f"Показано {len(self.visible)} из {len(all_rows)}     /     {overview}"
        self.counts.setText(overview)
        self.table.setRowCount(0)
        self.table.setRowCount(len(self.visible))
        for index, (i, finding) in enumerate(self.visible):
            offer = self.item.offers[i]
            name = "\n".join(filter(None, (offer.supplier, offer.product)))
            # Длинное наименование показываем один раз в начале каждой группы.
            first = index == 0 or self.visible[index - 1][0] != i
            for col, value in enumerate(
                (name if first else offer.supplier, *values(finding), offer.price or "—")
            ):
                cell = QTableWidgetItem(value)
                if col == 4:
                    cell.setForeground(QBrush(QColor("#" + COLORS[finding.result])))
                    font = cell.font()
                    font.setBold(True)
                    cell.setFont(font)
                cell.setToolTip(name if col == 0 else value)
                self.table.setItem(index, col, cell)
        self.table.setVisible(bool(self.visible))
        self.sources.setVisible(bool(self.visible))
        self.empty.setVisible(not self.visible)
        if self.visible:
            self.table.resizeRowsToContents()
            self.reflow.start()
            self.table.selectRow(0)
        elif all_rows:
            self.empty.setText("Для выбранной оценки нет строк.")
        else:
            criteria = "\n".join(f"{r.name} — {r.value}" for r in self.item.requirements[:5])
            self.empty.setText(
                (criteria[:380] + "\n\n" if criteria else "")
                + "Откройте «Задание» и проверьте требования к товару.\nЗатем добавьте предложение каждого участника."
            )

    def selection(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self.visible):
            index, finding = self.visible[row]
            offer = self.item.offers[index]
            self.sources.setPlainText(
                f"{finding.requirement.name} — {finding.reason}\n"
                f"Задание — {finding.requirement.source}\n"
                f"Предложение — {finding.source or 'значение не найдено'}\n"
                f"Стоимость — {offer.price_source or 'не указана'}"
            )

    def save_item(self, item: ItemReview) -> None:
        items = list(self.review.items)
        items[self.lots.currentIndex()] = item
        draft = self.review.model_copy(update={"items": tuple(items)})
        try:
            self.store.write(draft)
        except OSError as exc:
            QMessageBox.warning(self, "Черновик не сохранён", str(exc))
            return
        self.review = draft
        if self.review.scan_log:
            self.overview.setText(
                "Ручные изменения сохранены. Итоги поиска доступны в разделе «Документы»."
            )
        self.status.setText("Черновик сохранён локально")
        self.refresh()

    def edit(self, index: int = -1, *, specification: bool = False) -> None:
        offers = list(self.item.offers)
        editor = DocumentEditor(
            self, offers[index] if index >= 0 else None, specification=specification
        )
        try:
            if editor.exec() != QDialog.DialogCode.Accepted:
                return
            if specification:
                self.save_item(
                    self.item.model_copy(
                        update={"requirements": editor.facts, "edited_requirements": True}
                    )
                )
            else:
                if index < 0:
                    offers.append(editor.offer)
                else:
                    offers[index] = editor.offer
                self.save_item(
                    self.item.model_copy(update={"offers": tuple(offers), "edited_offers": True})
                )
        finally:
            editor.deleteLater()

    def remove_offer(self) -> None:
        index = self.offer_index
        if index < 0:
            return
        offers = list(self.item.offers)
        if (
            QMessageBox.question(
                self, "Удалить предложение", f"Убрать предложение «{offers[index].supplier}»?"
            )
            == QMessageBox.StandardButton.Yes
        ):
            offers.pop(index)
            self.save_item(
                self.item.model_copy(update={"offers": tuple(offers), "edited_offers": True})
            )

    def export(self, extension: str) -> None:
        name, _ = QFileDialog.getSaveFileName(
            self,
            "Все проверенные позиции",
            f"Экспертиза-{self.review.number}.{extension}",
            f"{extension.upper()} (*.{extension})",
        )
        if not name:
            return
        try:
            content = expert_xlsx(self.review) if extension == "xlsx" else expert_docx(self.review)
            atomic_write(Path(name), content)
            self.status.setText(f"Сохранено · {Path(name).name}")
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Ошибка выгрузки", str(exc))
