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
from PySide6.QtWidgets import QApplication

from app.analyzer.ocr import recognize
from app.core.market import MarketSource
from app.core.procurement import PriceEvidence, ProcurementDraft, ProcurementLine
from app.core.procurement_report import procurement_docx
from app.core.product_card import parse_product_page
from app.core.product_http import ProductPage
from app.core.purchase_spec import PurchaseSpec, docx_bytes, prepare_purchase_spec
from app.database.types import utc_now
from app.ui.window import Window, configure_app


def verify_ocr() -> str:
    # Формируем страницу с текстом штатными средствами Qt. Проверка не требует сканов.
    from tempfile import TemporaryDirectory

    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QFont, QPainter, QPdfWriter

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
    )
