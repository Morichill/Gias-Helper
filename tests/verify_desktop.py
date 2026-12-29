"""Проверка PySide6 на локальной копии базы с закупкой № 4991996."""

import argparse
import asyncio
import csv
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from icalendar import Calendar
from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QLineEdit,
    QMessageBox,
    QTableWidget,
    QWidget,
)

from app.core.calendar_events import export_ics
from app.database.models import Tender, TenderRevision
from app.database.schemas import TenderData
from app.database.types import utc_now
from app.ui.market_draft import DraftStore
from app.ui.revisions import RevisionsDialog
from app.ui.window import Window, configure_app


def wait(app: QApplication, condition: Callable[[], bool], seconds: int = 20) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise TimeoutError("Не получен ожидаемый результат интерфейса")
        app.processEvents()
        time.sleep(0.025)
    app.processEvents()


def capture(app: QApplication, widget: QWidget, output: Path, name: str) -> None:
    app.processEvents()
    app.processEvents()
    assert widget.grab().save(str(output / name))


def verify_portfolio(app: QApplication, window: Window, output: Path) -> None:
    def fill_tracking() -> None:
        dialog = window.tracking_dialog
        assert dialog is not None
        dialog.priority.setCurrentIndex(dialog.priority.findData("high"))
        dialog.tags.setText("Медицина, Минск")
        dialog.action.setText("Сверить сроки поставки и комплект заявки")
        dialog.has_due.setChecked(True)
        dialog.due.setDate(QDate(2027, 1, 15))
        dialog.notes.setPlainText("Уточнить у логиста срок поставки и стоимость доставки.")
        dialog.save.click()

    QTimer.singleShot(0, fill_tracking)
    window.analysis_track.click()
    wait(app, lambda: any(entry.tracking.action for entry in window.portfolio.entries))
    window.tabs.setCurrentWidget(window.portfolio)
    window.portfolio.search.setText("медицина 4991996")
    assert window.portfolio.table.rowCount() == 1
    window.portfolio.table.selectRow(0)
    assert window.portfolio.edit.isEnabled()
    capture(app, window, output, "portfolio.png")
    if window.portfolio.side.isVisible():
        assert window.portfolio.table.geometry().right() < window.portfolio.side.geometry().left()
    with TemporaryDirectory() as work:
        target = Path(work) / "Портфель.csv"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")):
            window.portfolio.export_view()
        with target.open(encoding="utf-8-sig", newline="") as stream:
            row, = csv.DictReader(stream, delimiter=";")
        assert row["Личный срок"] == "2027-01-15" and row["Номер"] == "4991996"


def verify_revisions(app: QApplication, window: Window, output: Path) -> None:
    captured: list[tuple[Tender, list[TenderRevision]]] = []

    def remember(name: str, result: tuple[Tender, list[TenderRevision]]) -> None:
        if name == "desktop-history":
            captured.append(result)

    entry, = window.portfolio.visible_entries
    window.worker.completed.connect(remember)
    try:
        window.worker.submit("desktop-history", window.worker.revision_history, entry.tender.id)
        wait(app, lambda: bool(captured))
    finally:
        window.worker.completed.disconnect(remember)
    row, versions = captured[0]
    original = versions[0]
    card = TenderData.model_validate(original.snapshot)
    # Это демонстрационная редакция сохранённой карточки, портал не меняется.
    modified = card.model_copy(update={"portal_status": "Разъяснения опубликованы (пример)"})
    newer = TenderRevision(
        tender_id=row.id, revision=original.revision + 1, observed_at=utc_now(),
        snapshot=modified.model_dump(mode="json"),
    )
    dialog = RevisionsDialog(row, [newer, *versions], window)
    try:
        dialog.show()
        app.processEvents()
        assert any(change.attribute == "Статус на портале" for change in dialog.changes)
        dialog.table.selectRow(0)
        capture(app, dialog, output, "revisions.png")
    finally:
        dialog.close()


def verify_search_cancellation(app: QApplication, window: Window) -> None:
    started = Event()
    cancelled = Event()

    async def delayed_search(*args: object) -> tuple[list[object], str]:
        started.set()
        try:
            await asyncio.sleep(600)
        finally:
            cancelled.set()
        return [], ""

    previous = window.market.results
    with patch.object(window.worker, "market", side_effect=delayed_search):
        window.market.online.click()
        wait(app, started.is_set)
        window.market.cancel.click()
        wait(app, lambda: cancelled.is_set() and window.market.local.isEnabled())
    assert window.market.status.text() == "Поиск отменён"
    assert window.market.results == previous


def exercise(app: QApplication, window: Window, output: Path, live: bool) -> None:
    def cell(col: int) -> str:
        item = window.feed_table.item(0, col)
        return item.text() if item else ""

    wait(app, lambda: window.feed_table.rowCount() > 0 and bool(window.calendar.events))
    assert window.tabs.count() == 7
    window.search.setText("4991996")
    wait(
        app,
        lambda: window.feed_table.rowCount() == 1 and cell(0) == "4991996",
    )
    window.feed_table.selectRow(0)
    wait(app, lambda: window.row is not None)
    if window.report is None:
        print("Анализируем архив закупки № 4991996", flush=True)
        window.reanalyze()
    try:
        wait(app, lambda: window.report is not None and cell(5) == "60", 360)
    except TimeoutError as exc:
        score = window.report.score if window.report is not None else "отчёта нет"
        raise TimeoutError(f"Фактическая оценка {score}, в ленте {cell(5)}. {window.logs.toPlainText()}") from exc
    assert window.report is not None
    assert len(window.report.coverage) == 34
    assert cell(5) == "60"
    assert "4991996" in window.preview_number.text()
    assert "60/100" in window.preview_stats.text()
    window.buyer_history.click()
    wait(app, lambda: window.buyer_scope_label.isVisible() and window.feed_table.rowCount() == 1)
    window.reset_feed_filters()
    assert not window.buyer_scope_label.isVisible()
    window.search.setText("4991996")
    window.change_workflow(2)
    wait(app, lambda: cell(6) == "В работе" and "В работе" in window.preview_stats.text())
    output.mkdir(parents=True, exist_ok=True)
    capture(app, window, output, "dashboard.png")
    window.show_analysis()
    index = window.evidence_filter.findData("delay")
    window.evidence_filter.setCurrentIndex(index)
    assert "120 календарных дней" in window.evidence.toPlainText()
    capture(app, window, output, "analysis.png")
    with TemporaryDirectory() as temporary:
        bid_export = Path(temporary) / "Заявка.txt"

        def fill_bid() -> None:
            dialog = window.bid_dialog
            if dialog is not None:
                dialog.lots.item(0).setCheckState(Qt.CheckState.Checked)
                dialog.decision.setCurrentIndex(dialog.decision.findData("prepare"))
                dialog.price.setText("1000,01")
                dialog.costs.setText("800,01")
                dialog.margin.setText("25")
                assert "до цели не хватает" in dialog.estimate.text()
                dialog.checks["requirements"].setChecked(True)
                dialog.notes.setPlainText("Проверить срок доставки")
                capture(app, dialog, output, "bid.png")

                def set_lot_quote() -> None:
                    editor = QApplication.activeModalWidget()
                    assert isinstance(editor, QDialog)
                    prices = editor.findChild(QTableWidget)
                    assert prices is not None
                    price, costs = prices.cellWidget(0, 1), prices.cellWidget(0, 2)
                    assert isinstance(price, QLineEdit) and isinstance(costs, QLineEdit)
                    price.setText("1000,01")
                    costs.setText("800,01")
                    capture(app, editor, output, "bid-lots.png")
                    buttons = editor.findChild(QDialogButtonBox)
                    assert buttons is not None
                    buttons.button(QDialogButtonBox.StandardButton.Ok).click()

                dialog.by_lot.setChecked(True)
                QTimer.singleShot(0, set_lot_quote)
                dialog.edit_quotes.click()
                dialog.checks["requirements"].setChecked(True)
                with patch.object(QFileDialog, "getSaveFileName", return_value=(str(bid_export), "")):
                    dialog.export.click()
                dialog.save.click()

        QTimer.singleShot(0, fill_bid)
        window.bid_button.click()
        assert window.row and window.row.bid_plan
        assert window.row.bid_plan["notes"] == "Проверить срок доставки"
        assert window.row.bid_plan["by_lot"] is True
        assert "1/5" in window.bid_button.text()
        assert "200.00 BYN" in bid_export.read_text(encoding="utf-8-sig")
    verify_portfolio(app, window, output)
    verify_revisions(app, window, output)
    window.tabs.setCurrentWidget(window.market)
    window.market.query.setText("4991996")
    window.market.local.click()
    wait(app, window.market.local.isEnabled)
    assert any(source.kind == "document" for source in window.market.results)
    assert any(source.kind == "budget" for source in window.market.results)
    wide_market = window.size()
    window.resize(980, wide_market.height())
    app.processEvents()
    price_visible = next(
        col for col in range(window.market.results_table.columnCount())
        if (header := window.market.results_table.horizontalHeaderItem(col)) is not None
        and header.text() == "BYN / ед."
    )
    table = window.market.results_table
    assert table.columnViewportPosition(price_visible) + table.columnWidth(price_visible) <= table.viewport().width()
    window.resize(wide_market)
    window.market.filter.setCurrentIndex(1)
    window.market.results_table.selectAll()
    window.market.add_selected()
    assert window.market.sources and all(source.kind == "budget" for source in window.market.sources)
    window.market.subject.setText("Сравнение лотов закупки № 4991996")
    window.market.study_table.selectRow(0)
    window.market.toggle.click()
    assert not window.market.sources[0].included
    capture(app, window, output, "market.png")
    with TemporaryDirectory() as temporary:
        target = Path(temporary) / "Конъюнктура.txt"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")):
            window.market.export_study()
        assert "4991996" in target.read_text(encoding="utf-8-sig")
        target = Path(temporary) / "Источники.csv"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")):
            window.market.export_csv()
        assert "Исключён вручную" in target.read_text(encoding="utf-8-sig")
    window.market.content_search.setChecked(True)
    window.market.query.setText("перестерилизац")
    window.market.filter.setCurrentIndex(0)
    window.market.local.click()
    wait(app, window.market.local.isEnabled)
    assert any(source.excerpt for source in window.market.results)
    index = next(i for i, source in enumerate(window.market.visible_results) if source.excerpt)
    window.market.results_table.selectRow(index)
    capture(app, window, output, "market-search.png")
    assert window.market.open_result_archive.isEnabled()
    with patch.object(QDesktopServices, "openUrl", return_value=True) as opened:
        window.market.open_result_archive.click()
        wait(app, lambda: opened.called)
        assert opened.call_args.args[0].isLocalFile()
    verify_search_cancellation(app, window)
    window.market.flush_draft()
    directory = window.worker.directory
    assert directory is not None
    draft = DraftStore(directory / "market-draft.json").read()
    assert draft and draft.subject == window.market.subject.text() and draft.sources
    window.navigation.setCurrentRow(2)
    assert window.tabs.currentIndex() == 2
    window.calendar.calendar.setSelectedDate(QDate(2027, 1, 15))
    assert "4991996" in window.calendar.list.item(0).text()
    capture(app, window, output, "calendar.png")
    destination = output / "Сроки закупок.ics"
    export_ics(window.calendar.events, destination)
    events = Calendar.from_ical(destination.read_bytes()).walk("VEVENT")
    assert any(
        "4991996" in str(e["SUMMARY"]) and e.decoded("DTSTART").utcoffset().total_seconds() == 0
        for e in events
    )
    assert any(e.decoded("DTSTART") == QDate(2027, 1, 15).toPython() for e in events)
    window.tabs.setCurrentIndex(3)
    assert window.navigation.currentRow() == 3
    assert window.profile_table.rowCount() > 0
    capture(app, window, output, "profiles.png")
    window.tabs.setCurrentIndex(4)
    window.form.schedule.setChecked(True)
    window.form.pattern.setCurrentIndex(1)
    window.form.times.setText("09:00; 14:00")
    window.save_settings()
    wait(
        app,
        lambda: bool(
            window.settings
            and window.settings.schedule.enabled
            and "Выключено" not in window.meta.text()
        ),
    )
    assert window.settings and len(window.settings.schedule.daily_times) == 2
    capture(app, window, output, "settings.png")
    window.focus_search()
    assert window.tabs.currentIndex() == 0
    wide_size = window.size()
    window.resize(980, wide_size.height())
    assert not window.preview.isVisible()
    assert window.analysis_button.isEnabled()
    window.resize(wide_size)
    assert window.preview.isVisible()
    window.search.setText("нет-этой-закупки-4991996")
    wait(app, lambda: window.feed_table.rowCount() == 0)
    assert window.feed_empty.isVisible()
    assert not window.workflow.isEnabled()
    if window.can_hide():
        window.close()
        assert not window.isVisible()
    if live:

        async def make_due() -> None:
            window.worker.scheduler.scheduler.get_jobs()[0].modify(next_run_time=utc_now())

        window.worker.submit("verify_schedule", make_due)
        wait(app, lambda: window.running, 20)
        wait(app, lambda: not window.running, 180)
        assert window.statusBar().currentMessage() == "Новых закупок: 0 · ошибок: 0", (
            window.logs.toPlainText()
        )
        assert "Цикл завершён" in window.logs.toPlainText()
    if window.can_hide():
        window.restore()
        wait(app, window.isVisible)
    print("Семь разделов, портфель, редакции, расчёт заявки по лотам, рынок, расписание и ICS проверены.")
    print("Системный трей доступен:", window.tray.isVisible())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--wide", action="store_true", help="Снимки рабочего окна при размере 1440×900.")
    args = parser.parse_args()
    app = QApplication([])
    configure_app(app)
    with TemporaryDirectory() as work:
        root = Path(work)
        source = sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)
        copy = sqlite3.connect(root / "monitor.sqlite3")
        with copy:
            source.backup(copy)
        source.close()
        copy.close()
        window = Window(root)
        if args.wide:
            window.resize(1440, 900)
        window.show()
        try:
            with patch.object(
                QMessageBox,
                "warning",
                side_effect=lambda parent, title, message: print(
                    f"{title} · {message}", flush=True
                ),
            ):
                exercise(app, window, args.output, args.live)
        finally:
            window.exit_app()
            wait(app, lambda: not window.worker.isRunning(), 180)


if __name__ == "__main__":
    main()
