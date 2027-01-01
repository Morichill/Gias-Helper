"""Документ закупки со сводом и проверяемым расчётом."""

from decimal import Decimal

from app.core.market import KINDS
from app.core.procurement import (
    PRICE_METHODS,
    ProcurementDraft,
    calculate_line,
    evidence_verdicts,
    price_total,
)
from app.core.product_card import plain_text
from app.core.purchase_spec import add_product_reference, add_spec, serialize_docx, spec_document


def price_text(value: Decimal, places: int = 2) -> str:
    return f"{value:.{places}f}".replace(".", ",")


def display_unit_price(value: Decimal) -> str:
    """Показывать дополнительные знаки только при дробных ценах за единицу."""
    formatted = price_text(value, 6)
    if value > 0 and formatted == "0,000000":
        return "< 0,000001"
    whole, fraction = formatted.split(",")
    return whole + "," + fraction.rstrip("0").ljust(2, "0")


def procurement_docx(draft: ProcurementDraft, with_prices: bool = True) -> bytes:
    if not draft.lines:
        raise ValueError("Добавьте хотя бы одну позицию закупки.")
    results = []
    for number, line in enumerate(draft.lines, 1):
        try:
            line.spec.require_export_data()
            if with_prices:
                results.append(calculate_line(line))
        except ValueError as exc:
            raise ValueError(f"Позиция {number} · {exc}") from exc

    title = "Техническое задание и обоснование цены" if with_prices else "Техническое задание"
    document = spec_document(title)
    for number, line in enumerate(draft.lines, 1):
        add_spec(document, line.spec, f"Позиция {number}")
    if not with_prices:
        return serialize_docx(document)

    document.add_heading("Обоснование предельной стоимости", 1).paragraph_format.page_break_before = True
    document.add_paragraph(
        "Удельная цена источника равна его сумме в BYN, делённой на указанный объём. "
        "Для каждой позиции метод указан отдельно. Расчётная цена "
        "умножена на объём закупки без промежуточного округления. Сумма каждой позиции округлена "
        "до копеек. Общая стоимость — сумма по позициям."
    )
    if any(line.method == "mean" for line in draft.lines):
        document.add_paragraph("Средняя цена — среднее арифметическое принятых удельных цен.")
    if any(line.method == "median" for line in draft.lines):
        document.add_paragraph(
            "Медиана — центральная цена в упорядоченном ряду принятых удельных цен. "
            "При чётном числе цен взято среднее арифметическое двух центральных."
        )
    document.add_paragraph(
        "Для согласования проверьте сопоставимость объёмов, состав цены, налоги и условия поставки."
    )
    for number, (line, result) in enumerate(zip(draft.lines, results, strict=True), 1):
        selected = dict(result.accepted)
        document.add_heading(f"{number}. {line.spec.subject}", 2)
        if line.basis:
            document.add_paragraph(plain_text(line.basis, 1600))
        document.add_paragraph(
            f"Принято цен — {len(selected)}. {PRICE_METHODS[line.method]} — {price_text(result.unit_price, 6)} BYN "
            f"за {line.spec.unit}. Предельная стоимость позиции — {price_text(result.total)} BYN."
        )
        table = document.add_table(rows=1, cols=3)
        table.style = "Light Shading Accent 1"
        for cell, label in zip(table.rows[0].cells, ("Источник", "Опубликованная цена", "Решение"), strict=True):
            cell.text = label
        statuses = evidence_verdicts(line)
        for index, evidence in enumerate(line.evidence, 1):
            source = evidence.source
            reference, amount, verdict = table.add_row().cells
            reference.text = "\n".join(filter(None, (
                plain_text(source.title, 300), plain_text(source.origin, 200),
                f"{source.on_date:%d.%m.%Y} · {source.date_description}" if source.on_date else "",
                f"Действительно до {evidence.valid_until:%d.%m.%Y}" if evidence.valid_until else "",
                f"Лот {plain_text(source.lot, 90)}" if source.lot else "",
                plain_text(source.url, 2048),
            )))
            amount.text = KINDS[source.kind]
            if source.amount is not None:
                amount.add_paragraph(f"{price_text(source.amount)} {plain_text(source.currency, 3)}")
            if source.quantity is not None and source.unit:
                amount.add_paragraph(f"За {source.quantity.normalize():f} {plain_text(source.unit, 32)}")
            if index in selected:
                verdict.text = f"В расчёте · {price_text(selected[index], 6)} BYN за ед."
            else:
                verdict.text = statuses[index - 1]
            for value in (evidence.details, source.terms, source.excerpt):
                if value:
                    verdict.add_paragraph(plain_text(value, 1100))
    total = price_total(results)
    document.add_heading(f"Итого — {price_text(total)} BYN", 1)
    document.add_heading("Карточки исходных товаров", 1)
    for number, line in enumerate(draft.lines, 1):
        if line.spec.source is not None:
            document.add_heading(f"Позиция {number}", 2)
            add_product_reference(document, line.spec.source, separate=False)
    return serialize_docx(document)
