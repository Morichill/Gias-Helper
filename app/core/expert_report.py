"""Рабочее заключение и таблица сверки по всем заполненным позициям закупки."""

import re
from collections import Counter
from collections.abc import Iterator
from datetime import datetime
from io import BytesIO
from typing import TYPE_CHECKING

from app.core.config import MINSK
from app.core.expert import Finding, ItemReview, Offer, Result, Review, compare, verdict
from app.core.purchase_spec import serialize_docx, spec_document

if TYPE_CHECKING:
    from openpyxl.worksheet.worksheet import Worksheet

HEADINGS = ("Параметр", "Задание", "Предложено", "Оценка", "Обоснование")
COLORS = {Result.MATCH: "067262", Result.MISMATCH: "AF3F32", Result.CHECK: "8F5A00"}
NOTE = "Предварительная сверка по внесённым параметрам. Проверьте полноту задания и оригиналы документов. Решение принимает комиссия."


def reviewed(review: Review) -> Iterator[tuple[ItemReview, Offer, list[Finding]]]:
    for item in review.items:
        if item.requirements:
            for offer in item.offers:
                yield item, offer, compare(item, offer)


def summary(rows: list[Finding]) -> str:
    counts = Counter(f.result for f in rows)
    overview = "    ·    ".join(f"{r.value}  {counts[r]}" for r in Result)
    if any(r.preliminary for r in rows):
        diff = sum(r.preliminary == Result.MISMATCH for r in rows)
        overview += f"    /    Возможных расхождений по числам  {diff}"
    return overview


def values(row: Finding) -> tuple[str, ...]:
    return (
        row.requirement.name,
        row.requirement.value or "—",
        row.offered or "—",
        row.result.value,
        row.reason,
    )


def clean(value: str) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", value)


def metadata(review: Review) -> str:
    return (
        f"{review.portal.upper()} · № {review.number} · редакция {review.revision} · "
        f"{datetime.now(MINSK):%d.%m.%Y}"
    )


def expert_docx(review: Review) -> bytes:
    from docx.enum.section import WD_ORIENT
    from docx.oxml import OxmlElement
    from docx.shared import Cm, Pt, RGBColor

    if not any(item.offers and item.requirements for item in review.items):
        raise ValueError("Добавьте задание и предложение для одной позиции.")
    document = spec_document("Экспертное заключение")
    section = document.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = Cm(29.7), Cm(21)
    section.left_margin = section.right_margin = Cm(1.6)
    section.top_margin = section.bottom_margin = Cm(1.6)
    section.footer.paragraphs[0].text = clean(f"Проект    /    {metadata(review)}")
    document.add_paragraph(clean(f"{metadata(review)}\n{review.title}\nЗаказчик — {review.buyer}"))
    document.add_paragraph(NOTE)
    if review.scan_log:
        document.add_paragraph(clean("Последний автоматический поиск · " + review.scan_log[0]))
    for idx, (item, offer, rows) in enumerate(reviewed(review)):
        heading = document.add_heading(clean(item.label), 1)
        if idx:
            heading.paragraph_format.page_break_before = True
        document.add_paragraph(
            clean(f"{offer.supplier}   /   {offer.product or 'Товар не указан'}"), "Heading 2"
        )
        price = offer.price or "не указана"
        if offer.price and offer.price_source:
            price += f"  ({offer.price_source})"
        document.add_paragraph(clean(f"Стоимость — {price}"))
        document.add_paragraph(f"Итог по параметрам — {verdict(rows).value}.   {summary(rows)}")
        table = document.add_table(rows=1, cols=len(HEADINGS))
        table.style = "Light Shading Accent 1"
        table.autofit = False
        widths = (3.4, 4.5, 4.5, 3.8, 10.1)
        table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        for col, text in enumerate(HEADINGS):
            table.columns[col].width = Cm(widths[col])
            cell = table.rows[0].cells[col]
            cell.width = Cm(widths[col])
            cell.text = text
        for finding in rows:
            cells = table.add_row().cells
            for col, text in enumerate(values(finding)):
                cell = cells[col]
                cell.width = Cm(widths[col])
                run = cell.paragraphs[0].add_run(clean(text))
                run.font.size = Pt(10)
                if col == 3:
                    run.bold = True
                    run.font.color.rgb = RGBColor.from_string(COLORS[finding.result])
                if col in (1, 2):
                    ref = finding.requirement.source if col == 1 else finding.source
                    if ref:
                        citation = cell.add_paragraph().add_run(clean(ref))
                        citation.font.size = Pt(8)
                        citation.font.color.rgb = RGBColor.from_string("425968")
    document.add_paragraph(
        "Эксперт ____________________________     Подпись ______________     Дата ______________"
    )
    return serialize_docx(document)


def write_row(sheet: "Worksheet", index: int, data: tuple[str, ...], widths: tuple[int, ...]) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    lines = 1
    for col, text in enumerate(data, 1):
        content = clean(text)
        if len(content) > 32767:
            raise ValueError("Для ячейки Excel слишком много текста. Выгрузите заключение DOCX.")
        cell = sheet.cell(index, col)
        cell.value = content
        cell.data_type = (
            "s"  # Названия и значения из документов никогда не исполняются как формулы.
        )
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        color = "FFFFFF" if index == 1 else "23384A"
        if index == 1:
            sheet.column_dimensions[get_column_letter(col)].width = widths[col - 1]
            cell.fill = PatternFill("solid", fgColor="163D46")
        elif index % 2 == 0:
            cell.fill = PatternFill("solid", fgColor="EFF6F5")
        if content in COLORS:
            color = COLORS[Result(content)]
        cell.font = Font(name="Calibri", size=11, color=color, bold=index == 1 or content in COLORS)
        lines = max(
            lines,
            sum(1 + len(line) // max(1, widths[col - 1] - 5) for line in content.splitlines()),
        )
    sheet.row_dimensions[index].height = min(405, 20 * lines + 12)


def expert_xlsx(review: Review) -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Сверка"
    sheet.freeze_panes = "D2"
    sheet.sheet_view.showGridLines = False
    widths: tuple[int, ...] = (12, 32, 25, 28, 24, 26, 26, 26, 22, 53, 38, 38, 37)
    preliminary = any(
        f.ocr or f.indirect
        for item in review.items
        for fields in (item.requirements, *(offer.facts for offer in item.offers))
        for f in fields
    )
    if preliminary:
        widths = (*widths, 24)
    write_row(
        sheet,
        1,
        (
            "Лот",
            "Позиция",
            "Участник",
            "Товар",
            "Стоимость",
            *HEADINGS,
            "Источник задания",
            "Источник предложения",
            "Источник цены",
            *(("По числам (предварительно)",) if preliminary else ()),
        ),
        widths,
    )
    index = 1
    for item, offer, rows in reviewed(review):
        for finding in rows:
            index += 1
            write_row(
                sheet,
                index,
                (
                    item.lot,
                    f"{item.position}. {item.title}",
                    offer.supplier,
                    offer.product,
                    offer.price or "Не указана",
                    *values(finding),
                    finding.requirement.source,
                    finding.source,
                    offer.price_source,
                    *(
                        (finding.preliminary.value if finding.preliminary else "Нет расчёта",)
                        if preliminary
                        else ()
                    ),
                ),
                widths,
            )
    if index == 1:
        raise ValueError("Добавьте задание и предложение для одной позиции.")
    sheet.auto_filter.ref = sheet.dimensions
    details = book.create_sheet("Закупка")
    for idx, row in enumerate(
        (
            ("Закупка", metadata(review)),
            ("Предмет", review.title),
            ("Заказчик", review.buyer),
            ("Статус", NOTE),
        ),
        1,
    ):
        write_row(details, idx, row, (20, 92))
    if review.scan_log:
        log = book.create_sheet("Документы")
        for idx, line in enumerate(("Последний автоматический поиск", *review.scan_log), 1):
            write_row(log, idx, (line,), (110,))
    output = BytesIO()
    book.save(output)
    return output.getvalue()
