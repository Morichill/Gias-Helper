"""Проверка установленного приложения без порталов, сети и пользовательской базы."""

import json
import os
import sys
import time
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from zipfile import ZipFile

from playwright.async_api import async_playwright

from app.analyzer.models import Block, Source
from app.analyzer.ocr import recognize
from app.core.expert_auto import discover
from app.core.expert_report import expert_docx, expert_xlsx
from app.core.market import MarketSource
from app.core.procurement import PriceEvidence, ProcurementDraft, ProcurementLine
from app.core.procurement_report import procurement_docx
from app.core.product_card import parse_product_page
from app.core.product_http import ProductPage
from app.core.purchase_spec import PurchaseSpec, docx_bytes, prepare_purchase_spec
from app.database.models import Tender
from app.database.types import Portal, utc_now

# isort: split
from PySide6.QtWidgets import QApplication

from app.ui.expert import ExpertDialog
from app.ui.window import Window, configure_app


def verify_ocr() -> str:
    # Формируем страницу с текстом штатными средствами Qt. Проверка не требует сканов.
    from tempfile import TemporaryDirectory

    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QFont, QFontDatabase, QPainter, QPdfWriter

    # Плагин offscreen на Windows может создать PDF с квадратами вместо кириллицы.
    if os.name == "nt" and QApplication.platformName() == "offscreen":
        font = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "arial.ttf"
        if "Arial" not in QFontDatabase.families() and font.is_file():
            QFontDatabase.addApplicationFont(str(font))

    with TemporaryDirectory() as work:
        path = Path(work) / "sample.pdf"
        writer = QPdfWriter(str(path))
        writer.setResolution(96)
        painter = QPainter(writer)
        painter.setFont(QFont("Arial", 32))
        painter.drawText(QRectF(15, 35, 650, 160), "ПРОВЕРКА ЗАКУПКИ")
        painter.end()
        del writer
        return recognize(path.read_bytes(), 0)


def verify_purchase_spec(window: Window) -> bool:
    page = ProductPage(
        "https://catalog.example.com/paper",
        b'<script type="application/ld+json">{"@type":"Product","name":"Sample A4",'
        b'"additionalProperty":[{"name":"Format","value":"A4"}]}</script>',
    )
    card, = parse_product_page(page, utc_now())
    draft = prepare_purchase_spec(card, PurchaseSpec(subject="Офисная бумага", quantity="2", unit="уп."))
    with ZipFile(BytesIO(docx_bytes(draft))) as document:
        body = document.read("word/document.xml").decode("utf-8")
    spec = window.market.procurement
    spec.present(ProcurementDraft(lines=(ProcurementLine(spec=draft),)))
    return (
        window.market.views.indexOf(spec) >= 0
        and spec.current().lines[0].spec == draft
        and all(value in body for value in ("Офисная бумага", "Format", "A4"))
        and "catalog.example.com" not in body
    )


def verify_procurement(window: Window) -> bool:
    page = window.market.procurement
    initial = page.current().lines[0].spec
    price = PriceEvidence(source=MarketSource(
        kind="quote", title="Контрольный товар", origin="Контрольный поставщик",
        amount=Decimal("3.25"), quantity=Decimal(1), unit="уп.", included=True,
    ))
    item = ProcurementLine(spec=initial, evidence=(price,))
    second = item.model_copy(update={"spec": initial.model_copy(update={"subject": "Бумага цветная"})})
    draft = ProcurementDraft(lines=(item, second))
    page.present(draft)
    page.views.setCurrentIndex(1)
    page.prices.basis.setText("Контроль условий сопоставимости")
    page.selector.setCurrentIndex(1)
    with ZipFile(BytesIO(procurement_docx(page.current()))) as document:
        body = document.read("word/document.xml").decode("utf-8")
    return all(value in body for value in (
        "Офисная бумага", "Бумага цветная", "Контроль условий сопоставимости", "Итого — 13,00 BYN",
    ))


def verify_quotation_workflow(window: Window) -> bool:
    from openpyxl import load_workbook

    from app.core.procurement_library import default_name
    from app.core.procurement_xlsx import procurement_xlsx
    from app.core.quotations import import_quotes
    from app.core.quote_workbook import quotation_template, read_quotation

    page = window.market.procurement
    draft = page.current()
    book = load_workbook(BytesIO(quotation_template(draft)))
    book["Поставщик"]["B2"] = "Контрольный поставщик"
    book["Поставщик"]["B3"] = utc_now().date()
    for row in (2, 3):
        book["Цены"].cell(row, 6, 8)
    filled = BytesIO()
    book.save(filled)
    result = import_quotes(draft, (read_quotation(draft, filled.getvalue()),), approved=True)
    if result.changed != 2 or page.library is None:
        return False
    page.library.save(result.updated, default_name(result.updated))
    entry, = page.library.entries()
    restored = page.library.load(entry)
    report = load_workbook(BytesIO(procurement_xlsx(restored)), read_only=True)
    try:
        return restored == result.updated and report["Предложения"]["C2"].value == 16
    finally:
        report.close()


def verify_bid_costs() -> bool:
    from openpyxl import load_workbook

    from app.core.bid import BidPlan, LotQuote
    from app.core.bid_costs import CostItem
    from app.core.bid_report import bid_xlsx

    items = (CostItem(name="Доставка", rate=Decimal("3.45"), quantity=Decimal(2)),)
    plan = BidPlan(
        revision=1, lots=("1", "2"), by_lot=True, shared_costs=items,
        quotes=(
            LotQuote(lot="1", price=Decimal(20), costs=Decimal(10)),
            LotQuote(lot="2", price=Decimal(20), costs=Decimal(5)),
        ),
    )
    scenario = plan.scenario()
    if scenario is None:
        return False
    report = load_workbook(BytesIO(bid_xlsx("Контрольная заявка", scenario, Decimal(5))), read_only=True)
    try:
        sheet = report["Смета"]
        return bool(
            sheet["B3"].value == "Доля общих затрат" and sheet["E3"].value == 4.6
            and sheet["E6"].value == 21.9
        )
    finally:
        report.close()


def verify_bid_package(work: Path) -> bool:
    from app.core.bid_package import capture_file, write_bid_zip

    sample = work / "Заявка.txt"
    archive_path = work / "files.zip"
    sample.write_text("Предложение", encoding="utf-8")
    write_bid_zip(archive_path, (capture_file(sample, revision=1),), revision=1)
    with ZipFile(archive_path) as archive:
        return archive.namelist() == [sample.name] and archive.read(sample.name) == sample.read_bytes()


def verify_expert(window: Window) -> bool:
    row = Tender(
        external_id="TEST", portal=Portal.GIAS, revision=1, title="Проверка бумаги",
        buyer_name="Учебный пример", fingerprint="sample", lots=[], documents=[],
    )
    dialog = ExpertDialog(row, window.worker, False, window)
    review = discover(dialog.review, [
        Source(name="Задание.docx", parent="", blocks=[
            Block(location="абз. 1", text="Плотность: не менее 80 г/м²"),
        ]),
        Source(name="Заявка.pdf", parent="", blocks=[
            Block(location="стр. 1", text="Участник: Тест\nПлотность: 75 г/м²\nСтоимость: 240 BYN"),
        ]),
    ])
    dialog.save_item(review.items[0])
    with ZipFile(BytesIO(expert_docx(dialog.review))) as document:
        body = document.read("word/document.xml").decode("utf-8")
    with ZipFile(BytesIO(expert_xlsx(dialog.review))) as book:
        return (
            dialog.table.rowCount() == 1
            and "на 5 г/м²" in body and "240 BYN" in body
            and "xl/worksheets/sheet1.xml" in book.namelist()
        )


async def browser() -> str:
    async with async_playwright() as driver:
        chromium = await driver.chromium.launch(headless=True)
        try:
            page = await chromium.new_page()
            await page.set_content("<main>RB Tender Monitor</main>")
            assert await page.locator("main").text_content() == "RB Tender Monitor"
            return chromium.version
        finally:
            await chromium.close()


def run_smoke(output: Path) -> int:
    app = QApplication([])
    configure_app(app)
    status: dict[str, Any] = {
        "frozen": getattr(sys, "frozen", False),
        "python_executable": sys.executable,
    }
    with TemporaryDirectory(ignore_cleanup_errors=True) as work:
        window = Window(Path(work), start_worker=False)
        window.show()

        async def verify() -> dict[str, Any]:
            import subprocess
            from asyncio import to_thread

            from sqlalchemy import text

            async with window.worker.db.read() as session:
                version = await session.scalar(text("select version_num from alembic_version"))
            browser_version = await browser()
            if "RB_BUNDLED_7ZIP" in os.environ:
                await to_thread(
                    subprocess.run,
                    [os.environ["RB_BUNDLED_7ZIP"], "i"],
                    check=True,
                    capture_output=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            return {"schema": version, "chromium": browser_version}

        def complete(name: str, result: object) -> None:
            if name == "smoke":
                assert isinstance(result, dict)
                status.update(result)
                status["tabs"] = window.tabs.count()
                status["seller"] = window.bid_button.text() == "Подготовить заявку"
                status["buyer"] = window.tabs.indexOf(window.market) >= 0
                status["portfolio"] = window.tabs.indexOf(window.portfolio) >= 0
                try:
                    status["purchase_spec"] = verify_purchase_spec(window)
                    status["procurement_price"] = status["purchase_spec"] and verify_procurement(window)
                    status["quotations"] = status["procurement_price"] and verify_quotation_workflow(window)
                    status["bid_costs"] = verify_bid_costs()
                    status["bid_package"] = verify_bid_package(Path(work))
                    status["expert"] = verify_expert(window)
                    status["ocr"] = verify_ocr()
                    if "ЗАКУПК" not in status["ocr"].upper():
                        raise ValueError("Русский OCR не распознал тестовую строку")
                except Exception as exc:
                    status["error"] = str(exc)
                window.exit_app()

        def failed(name: str, message: str) -> None:
            if name in ("smoke", "startup"):
                status["error"] = message
                window.exit_app()

        window.worker.failed.disconnect(window.failure)
        window.worker.failed.connect(failed)
        window.worker.ready.connect(lambda: window.worker.submit("smoke", verify))
        window.worker.completed.connect(complete)
        deadline = time.monotonic() + 300
        window.worker.start()
        while window.worker.isRunning() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.025)
        app.processEvents()
        if not window.exiting or window.worker.isRunning():
            status["error"] = "Таймаут проверки"
            window.exit_app()
            cleanup_deadline = time.monotonic() + 20
            while window.worker.isRunning() and time.monotonic() < cleanup_deadline:
                app.processEvents()
                time.sleep(0.025)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
    return int(
        "error" in status
        or status.get("tabs") != 7
        or not status.get("chromium")
        or not status.get("seller")
        or not status.get("buyer")
        or not status.get("portfolio")
        or not status.get("purchase_spec")
        or not status.get("procurement_price")
        or not status.get("quotations")
        or not status.get("bid_costs")
        or not status.get("bid_package")
        or not status.get("expert")
    )
