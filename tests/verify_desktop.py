"""Проверка PySide6 на локальной копии базы с закупкой № 4991996."""

import argparse
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from icalendar import Calendar
from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from app.core.calendar_events import export_ics
from app.database.types import utc_now
from app.ui.window import Window, configure_app


def wait(app: QApplication, condition: Callable[[], bool], seconds: int = 20) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise TimeoutError("Не получен ожидаемый результат интерфейса")
        app.processEvents()
        time.sleep(0.025)
    app.processEvents()


def exercise(app: QApplication, window: Window, output: Path, live: bool) -> None:
    def cell(col: int) -> str:
        item = window.feed_table.item(0, col)
        return item.text() if item else ""

    wait(app, lambda: window.feed_table.rowCount() > 0 and bool(window.calendar.events))
    assert window.tabs.count() == 6
    window.search.setText("4991996")
    wait(
        app,
        lambda: window.feed_table.rowCount() == 1 and cell(0) == "4991996",
    )
    window.feed_table.selectRow(0)
    wait(app, lambda: window.row is not None)
    if window.report is None:
        window.reanalyze()
    wait(app, lambda: window.report is not None and cell(5) == "60", 90)
    assert window.report is not None
    assert len(window.report.coverage) == 34
    assert cell(5) == "60"
    assert "4991996" in window.preview_number.text()
    assert "60/100" in window.preview_stats.text()
    window.change_workflow(2)
    wait(app, lambda: cell(6) == "В работе" and "В работе" in window.preview_stats.text())
    output.mkdir(parents=True, exist_ok=True)
    window.grab().save(str(output / "dashboard.png"))
    window.show_analysis()
    index = window.evidence_filter.findData("delay")
    window.evidence_filter.setCurrentIndex(index)
    assert "120 календарных дней" in window.evidence.toPlainText()
    window.grab().save(str(output / "analysis.png"))
    with TemporaryDirectory() as temporary:
        bid_export = Path(temporary) / "Заявка.txt"

        def fill_bid() -> None:
            dialog = window.bid_dialog
            if dialog is not None:
                dialog.lots.item(0).setCheckState(Qt.CheckState.Checked)
                dialog.decision.setCurrentIndex(dialog.decision.findData("prepare"))
                dialog.price.setText("1000,01")
                dialog.costs.setText("800,01")
                dialog.checks["requirements"].setChecked(True)
                dialog.notes.setPlainText("Проверить срок доставки")
                dialog.grab().save(str(output / "bid.png"))
                with patch.object(QFileDialog, "getSaveFileName", return_value=(str(bid_export), "")):
                    dialog.export.click()
                dialog.save.click()

        QTimer.singleShot(0, fill_bid)
        window.bid_button.click()
        assert window.row and window.row.bid_plan
        assert window.row.bid_plan["notes"] == "Проверить срок доставки"
        assert "1/5" in window.bid_button.text()
        assert "200.00 BYN" in bid_export.read_text(encoding="utf-8-sig")
    window.tabs.setCurrentWidget(window.market)
    window.market.query.setText("4991996")
    window.market.local.click()
    wait(app, window.market.local.isEnabled)
    assert any(source.kind == "document" for source in window.market.results)
    assert any(source.kind == "budget" for source in window.market.results)
    window.market.filter.setCurrentIndex(1)
    window.market.results_table.selectAll()
    window.market.add_selected()
    assert window.market.sources and all(source.kind == "budget" for source in window.market.sources)
    window.market.subject.setText("Сравнение лотов закупки № 4991996")
    window.grab().save(str(output / "market.png"))
    with TemporaryDirectory() as temporary:
        target = Path(temporary) / "Конъюнктура.txt"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")):
            window.market.export_study()
        assert "4991996" in target.read_text(encoding="utf-8-sig")
    window.navigation.setCurrentRow(2)
    assert window.tabs.currentIndex() == 2
    window.calendar.calendar.setSelectedDate(QDate(2027, 1, 15))
    assert "4991996" in window.calendar.list.item(0).text()
    window.grab().save(str(output / "calendar.png"))
    destination = output / "Сроки закупок.ics"
    export_ics(window.calendar.events, destination)
    events = Calendar.from_ical(destination.read_bytes()).walk("VEVENT")
    assert any(
        "4991996" in str(e["SUMMARY"]) and e.decoded("DTSTART").utcoffset().total_seconds() == 0
        for e in events
    )
    window.tabs.setCurrentIndex(3)
    assert window.navigation.currentRow() == 3
    assert window.profile_table.rowCount() > 0
    window.grab().save(str(output / "profiles.png"))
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
    window.grab().save(str(output / "settings.png"))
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
    print("Шесть разделов, подготовка заявки, поиск цен и документов, расписание и ICS проверены.")
    print("Системный трей доступен:", window.tray.isVisible())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--live", action="store_true")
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
