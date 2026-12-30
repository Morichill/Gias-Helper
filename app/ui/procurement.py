"""Подготовка закупки с несколькими позициями и обоснованием цены."""

from decimal import Decimal
from html import escape
from pathlib import Path
from typing import Literal

from PySide6.QtCore import QMimeData, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent, QTextCursor
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.core.procurement import (
    MAX_LINES,
    ProcurementDraft,
    ProcurementLine,
    calculate_line,
    comparison_parameters,
    link_key,
    load_procurement,
    merge_evidence,
    pick_query,
    product_links,
)
from app.core.procurement_report import price_text, procurement_docx
from app.core.procurement_search import Comparison, ImportedProduct
from app.core.product_card import ProductCard, plain_text
from app.core.purchase_spec import PurchaseSpec, prepare_purchase_spec

from .files import JsonDraftStore, atomic_write
from .procurement_prices import PriceReviewPage
from .purchase_spec import PurchaseSpecEditor, action

MAX_DRAFT_BYTES = 16 * 1024**2


class LinkList(QPlainTextEdit):
    dropped_links = Signal()

    @staticmethod
    def public_urls(source: QMimeData) -> tuple[str, ...]:
        urls = source.urls()
        if urls and all(url.scheme() in ("http", "https") for url in urls):
            return tuple(url.toString() for url in urls)
        if not urls and source.hasText():
            lines = source.text().split()
            if lines and all(line.lower().startswith(("http://", "https://")) for line in lines):
                return tuple(lines)
        return ()

    def append_links(self, urls: tuple[str, ...]) -> None:
        self.moveCursor(QTextCursor.MoveOperation.End)
        self.insertPlainText(("\n" if self.toPlainText().strip() else "") + "\n".join(urls))

    def insertFromMimeData(self, source: QMimeData) -> None:
        if urls := self.public_urls(source):
            self.append_links(urls)
        else:
            super().insertFromMimeData(source)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self.public_urls(event.mimeData()):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if self.public_urls(event.mimeData()):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if urls := self.public_urls(event.mimeData()):
            self.append_links(urls)
            event.acceptProposedAction()
            self.dropped_links.emit()
        else:
            super().dropEvent(event)


class ProcurementPage(QWidget):
    batch_requested = Signal(object)
    analogues_requested = Signal(object, object)
    cancel_requested = Signal(str)

    def __init__(self, legacy_path: Path | None) -> None:
        super().__init__()
        self.legacy_path = legacy_path
        self.store = (
            JsonDraftStore(legacy_path.with_name("procurement-draft.json"), ProcurementDraft) if legacy_path else None
        )
        self.lines: list[ProcurementLine] = []
        self.index = -1
        self.pending = ""
        self.import_problems = ""
        self.autosave = False
        self.timer = QTimer(self, singleShot=True, interval=500)
        self.timer.timeout.connect(self.flush_draft)

        root = QVBoxLayout(self)
        intake = QHBoxLayout()
        self.links = LinkList(placeholderText="Вставьте или перетащите ссылки на товары, по одной в строке")
        self.links.setAccessibleName("Ссылки на товары")
        self.links.setTabChangesFocus(True)
        self.links.setFixedHeight(59)
        self.links.dropped_links.connect(self.import_links)
        intake.addWidget(self.links, 1)
        self.import_button = action(intake, "Загрузить и подобрать", self.import_links, primary=True)
        self.cancel_button = action(intake, "Отменить", self.cancel)
        self.cancel_button.hide()
        root.addLayout(intake)
        self.status = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        root.addWidget(self.status)

        positions = QHBoxLayout()
        self.selector = QComboBox()
        self.selector.setAccessibleName("Позиции закупки")
        self.selector.setMinimumContentsLength(12)
        self.selector.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.selector.currentIndexChanged.connect(self.switch)
        positions.addWidget(self.selector, 1)
        self.add_button = action(positions, "Добавить позицию", self.add_manual)
        self.remove_button = action(positions, "Удалить", self.remove_line)
        root.addLayout(positions)

        self.views = QTabWidget()
        self.editor = PurchaseSpecEditor()
        self.prices = PriceReviewPage()
        self.editor.changed.connect(self.edited)
        self.prices.changed.connect(self.edited)
        self.prices.search_requested.connect(lambda: self.request_comparisons((self.index,)))
        self.views.addTab(self.editor, "Характеристики и условия")
        self.views.addTab(self.prices, "Аналоги и расчёт цены")
        self.views.currentChanged.connect(self.switch_view)
        root.addWidget(self.views, 1)

        self.summary = QLabel(textFormat=Qt.TextFormat.PlainText)
        root.addWidget(self.summary)
        files = QHBoxLayout()
        self.new_button = action(files, "Новый", self.reset)
        self.open_button = action(files, "Открыть", self.open_file)
        self.save_button = action(files, "Сохранить JSON", lambda: self.write_file("json"))
        files.addStretch()
        self.spec_button = action(files, "Только ТЗ", lambda: self.write_file("spec"))
        self.export_button = action(files, "ТЗ и обоснование DOCX", lambda: self.write_file("docx"), primary=True)
        root.addLayout(files)
        self.present(ProcurementDraft())

    def message(self, text: str, details: str = "") -> None:
        self.status.setText(text)
        self.status.setToolTip(f"<qt>{escape(details).replace(chr(10), '<br>')}</qt>" if details else "")

    def caption(self, index: int) -> str:
        spec = self.lines[index].spec
        name = spec.subject or (spec.source.title if spec.source else "Новая позиция")
        return f"{index + 1}. {plain_text(name, 95)}"

    def snapshot(self) -> None:
        if 0 <= self.index < len(self.lines):
            previous = self.lines[self.index]
            updated = self.prices.current(self.editor.current())
            if (
                any(item.source.included for item in updated.evidence)
                and comparison_parameters(previous.spec) != comparison_parameters(updated.spec)
            ):
                updated = updated.model_copy(update={"evidence": tuple(
                    item.model_copy(update={"source": item.source.model_copy(update={"included": False})})
                    for item in updated.evidence
                )})
                self.prices.present(updated)
                self.message("Требования изменились. Подтвердите сопоставимые цены повторно.")
            self.lines[self.index] = updated

    def current(self) -> ProcurementDraft:
        self.snapshot()
        return ProcurementDraft(lines=tuple(self.lines))

    def present(self, draft: ProcurementDraft, index: int = 0) -> None:
        self.lines = list(draft.lines)
        with QSignalBlocker(self.selector):
            self.selector.clear()
            self.selector.addItems([self.caption(i) for i in range(len(self.lines))])
            self.selector.setCurrentIndex(index if self.lines else -1)
        self.index = self.selector.currentIndex()
        self.display()

    def display(self) -> None:
        line = self.lines[self.index] if self.index >= 0 else ProcurementLine()
        self.editor.present(line.spec)
        self.prices.present(line)
        self.controls()
        self.show_summary()

    def switch(self, index: int) -> None:
        self.snapshot()
        self.index = index
        self.display()

    def switch_view(self, index: int) -> None:
        if index == 1 and self.index >= 0:
            self.snapshot()
            self.prices.present(self.lines[self.index])

    def show_summary(self) -> None:
        ready = 0
        total = Decimal(0)
        for line in self.lines:
            try:
                total += calculate_line(line).total
                ready += 1
            except ValueError:
                continue
        label = "Предельная стоимость" if ready == len(self.lines) else "Сумма рассчитанных позиций"
        if ready:
            text = f"{label} — {price_text(total)} BYN · рассчитано {ready} из {len(self.lines)}"
        elif self.lines:
            text = "Для расчёта подтвердите сопоставимые цены по каждой позиции."
        else:
            text = "Добавьте товары по ссылкам или создайте позицию вручную."
        self.summary.setText(text)

    def edited(self) -> None:
        self.snapshot()
        if self.index >= 0:
            self.selector.setItemText(self.index, self.caption(self.index))
        self.show_summary()
        if self.autosave:
            self.timer.start()

    def controls(self) -> None:
        editable = not self.pending
        selected = self.index >= 0
        self.links.setEnabled(editable)
        self.import_button.setEnabled(editable and len(self.lines) < MAX_LINES)
        self.selector.setEnabled(editable and selected)
        self.add_button.setEnabled(editable and len(self.lines) < MAX_LINES)
        self.remove_button.setEnabled(editable and selected)
        self.views.setEnabled(editable and selected)
        self.cancel_button.setVisible(not editable)
        self.cancel_button.setEnabled(not editable)
        self.new_button.setEnabled(editable and selected)
        self.open_button.setEnabled(editable)
        for button in (self.save_button, self.export_button, self.spec_button):
            button.setEnabled(editable and selected)

    def import_links(self) -> None:
        if self.pending:
            return
        try:
            urls = product_links(self.links.toPlainText())
            existing = {link_key(line.spec.source.url) for line in self.current().lines if line.spec.source}
            urls = tuple(url for url in urls if link_key(url) not in existing)
            if len(urls) > MAX_LINES - len(self.lines):
                raise ValueError(f"В закупке может быть до {MAX_LINES} позиций.")
            if not urls:
                raise ValueError("Эти карточки уже добавлены в закупку.")
        except ValueError as exc:
            self.message(str(exc))
            return
        self.pending = "procurement-batch"
        self.message(f"Загружаем карточки · {len(urls)}")
        self.controls()
        self.batch_requested.emit(urls)

    def show_batch(self, products: tuple[ImportedProduct, ...]) -> None:
        from PySide6.QtWidgets import QInputDialog

        self.pending = ""
        if not products:
            self.failed("Загрузка отменена.")
            return
        self.snapshot()
        start = len(self.lines)
        existing = {link_key(line.spec.source.url) for line in self.lines if line.spec.source}
        problems = []
        failed_urls = []
        for item in products:
            if not item.cards:
                problems.append(f"{item.url} · {item.error}")
                failed_urls.append(item.url)
                continue
            card = item.cards[0]
            if len(item.cards) > 1:
                names = [f"{i}. {choice.title} · {choice.model or choice.sku}"
                         for i, choice in enumerate(item.cards, 1)]
                selected, accepted = QInputDialog.getItem(
                    self, "Выбор варианта товара", item.url, names, editable=False,
                )
                if not accepted:
                    continue
                card = item.cards[names.index(selected)]
            key = link_key(card.url)
            if key not in existing:
                self.lines.append(ProcurementLine(spec=prepare_purchase_spec(card, PurchaseSpec())))
                existing.add(key)
        stop = len(self.lines)
        self.links.setPlainText("\n".join(failed_urls))
        self.present(ProcurementDraft(lines=tuple(self.lines)), start if stop > start else max(self.index, 0))
        self.message(f"Добавлено позиций — {stop - start}. Ошибок загрузки — {len(problems)}.", "\n".join(problems))
        self.edited()
        if stop > start:
            self.request_comparisons(tuple(range(start, stop)), "\n".join(problems))

    def request_comparisons(self, indexes: tuple[int, ...], problems: str = "") -> None:
        if self.pending or self.index < 0:
            return
        self.snapshot()
        specs = tuple((index, self.lines[index].spec) for index in indexes if pick_query(self.lines[index].spec))
        if not specs:
            self.message("Укажите общее название товара для поиска аналогов.")
            return
        cards: tuple[ProductCard, ...] = tuple(line.spec.source for line in self.lines if line.spec.source is not None)
        self.pending = "procurement-search"
        self.import_problems = problems
        self.message(f"Подбираем аналогичные товары и закупки · позиций {len(specs)}", problems)
        self.controls()
        self.analogues_requested.emit(specs, cards)

    def show_comparisons(self, results: tuple[tuple[int, Comparison], ...]) -> None:
        self.pending = ""
        if not results:
            self.failed("Подбор аналогов отменён.")
            return
        self.snapshot()
        count = 0
        problems = [self.import_problems] if self.import_problems else []
        for index, result in results:
            line = self.lines[index]
            merged = merge_evidence(line.evidence, result.evidence)
            count += len(merged) - len(line.evidence)
            self.lines[index] = line.model_copy(update={"evidence": merged})
            problems.extend(f"Позиция {index + 1} · {error}" for error in result.errors)
        self.display()
        self.views.setCurrentIndex(1)
        suffix = " Есть ошибки источников. Подробности при наведении." if problems else ""
        self.message(f"Добавлено источников — {count}. Подтвердите сопоставимые цены." + suffix, "\n".join(problems))
        self.edited()

    def cancel(self) -> None:
        if self.pending:
            self.cancel_button.setEnabled(False)
            self.cancel_requested.emit(self.pending)

    def failed(self, text: str) -> None:
        self.pending = ""
        self.controls()
        self.message(text)

    def add_manual(self) -> None:
        self.snapshot()
        self.lines.append(ProcurementLine())
        self.present(ProcurementDraft(lines=tuple(self.lines)), len(self.lines) - 1)
        self.views.setCurrentIndex(0)
        self.editor.subject.setFocus()
        self.edited()

    def confirm(self, title: str, text: str) -> bool:
        return QMessageBox.question(
            self, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def remove_line(self) -> None:
        if self.index < 0 or not self.confirm("Удаление позиции", "Удалить позицию и её подборку цен?"):
            return
        self.snapshot()
        self.lines.pop(self.index)
        self.present(ProcurementDraft(lines=tuple(self.lines)), max(0, min(self.index, len(self.lines) - 1)))
        self.edited()

    def reset(self) -> None:
        if self.confirm("Новая закупка", "Очистить текущий черновик?"):
            self.present(ProcurementDraft())
            self.links.clear()
            self.message("")
            self.edited()

    def restore_draft(self) -> None:
        if self.store is None:
            return
        try:
            draft = self.store.read()
            if draft is None and self.legacy_path and self.legacy_path.is_file():
                draft = load_procurement(self.legacy_path.read_bytes())
        except (OSError, ValueError):
            self.message("Черновик не прочитан. Новую закупку можно сохранить в отдельный JSON.")
            return
        if draft is not None:
            self.present(draft)
        self.autosave = True

    def flush_draft(self) -> None:
        self.timer.stop()
        if self.store and self.autosave:
            try:
                self.store.write(self.current())
            except (OSError, ValueError) as exc:
                self.message(f"Черновик не сохранён. {exc}")

    def open_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Открыть закупку", "", "Черновик закупки (*.json)")
        if not path or (self.lines and not self.confirm("Открытие закупки", "Заменить текущий черновик?")):
            return
        try:
            with Path(path).open("rb") as stream:
                raw = stream.read(MAX_DRAFT_BYTES + 1)
            if len(raw) > MAX_DRAFT_BYTES:
                raise ValueError("Слишком большой файл.")
            self.present(load_procurement(raw))
        except (OSError, ValueError):
            self.message("Файл закупки не удалось открыть. Текущий черновик сохранён.")
            return
        self.links.clear()
        self.edited()

    def write_file(self, kind: Literal["json", "docx", "spec"]) -> None:
        draft = self.current()
        try:
            if kind == "json":
                content = draft.model_dump_json(indent=2).encode("utf-8")
            else:
                content = procurement_docx(draft, with_prices=kind == "docx")
        except ValueError as exc:
            self.message(str(exc))
            return
        extension = "json" if kind == "json" else "docx"
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить закупку", f"Подготовка закупки.{extension}", f"Файл (*.{extension})",
        )
        if not path:
            return
        target = Path(path)
        if target.suffix.lower() != f".{extension}":
            target = target.with_name(f"{target.name}.{extension}")
            if target.exists() and not self.confirm("Перезапись файла", "Заменить существующий файл?"):
                return
        try:
            atomic_write(target, content)
        except OSError as exc:
            self.message(f"Не удалось сохранить файл. {exc}")
        else:
            self.message(f"Сохранено — {target.name}")
