"""Рабочая ведомость закупки, в том числе для незавершённых черновиков."""

from decimal import Decimal

from app.core.market import KINDS
from app.core.procurement import (
    PRICE_METHODS,
    ProcurementDraft,
    evidence_verdicts,
    price_total,
    review_line,
)
from app.core.purchase_spec import QUANTITY
from app.core.quotations import compare_vendors
from app.core.sheets import MONEY, UNITS, ReportSheet, new_book, serialize_book


def unit_value(value: Decimal | None) -> Decimal | None:
    return Decimal(format(value, ".6f")) if value is not None else None


def procurement_xlsx(draft: ProcurementDraft) -> bytes:
    if not draft.lines:
        raise ValueError("Добавьте хотя бы одну позицию закупки.")
    book = new_book()
    summary = ReportSheet(book, "Закупка", (
        ("№", 7), ("Позиция", 34), ("Количество", 16), ("Ед.", 11), ("Принято цен", 12),
        ("Метод", 18), ("За ед., BYN", 19), ("Сумма, BYN", 20), ("Проверка ТЗ", 38),
        ("Проверка цены", 38), ("Обоснование и условия", 48), ("ОКРБ", 16), ("Карточка товара", 52),
    ), {3: UNITS, 7: UNITS, 8: MONEY})
    sources = ReportSheet(book, "Источники", (
        ("Позиция №", 12), ("Товар", 37), ("Источник", 30), ("Решение", 30),
        ("Сумма", 16), ("Валюта", 10), ("Объём", 16), ("Ед.", 11), ("За ед., BYN", 19),
        ("Вид цены", 27), ("Лот", 12), ("Дата", 15), ("Тип даты", 23),
        ("Условия", 42), ("Сопоставимость", 44), ("Адрес", 54),
        ("Действительно до", 17), ("Фрагмент документа", 52),
    ), {5: MONEY, 7: UNITS, 9: UNITS})
    requirements = ReportSheet(book, "Требования", (
        ("Позиция №", 12), ("Позиция", 36), ("Включено в ТЗ", 16),
        ("Характеристика", 34), ("Значение", 52),
    ), {})
    results = []
    for number, line in enumerate(draft.lines, 1):
        spec = line.spec
        review = review_line(line)
        result = review.result
        if result is not None:
            results.append(result)
        quantity: Decimal | str
        try:
            quantity = QUANTITY.validate_python(spec.quantity.replace(",", "."))
        except ValueError:
            quantity = spec.quantity
        title = spec.subject or (spec.source.title if spec.source else "Без названия")
        summary.add(
            number, title, quantity, spec.unit, len(result.accepted) if result else 0,
            PRICE_METHODS[line.method], unit_value(result.unit_price) if result else None,
            result.total if result else None, review.spec_issue or "Готово", review.price_issue or "Рассчитано",
            line.basis, spec.okrb, spec.source.url if spec.source else "",
        )
        for item, verdict in zip(line.evidence, evidence_verdicts(line), strict=True):
            source = item.source
            if result is None and verdict == "В расчёте":
                verdict = "Ожидает расчёта позиции"
            sources.add(
                number, source.title, source.origin, verdict, source.amount, source.currency,
                source.quantity, source.unit, unit_value(source.unit_price), KINDS[source.kind],
                source.lot, source.on_date, source.date_description, source.terms, item.details, source.url,
                item.valid_until, source.excerpt,
            )
        for row in spec.requirements:
            requirements.add(number, title, "Да" if row.included else "Нет", row.parameter, row.requirement)
        for label, value in (("Поставка", spec.delivery), ("Приёмка", spec.acceptance), ("Гарантия", spec.warranty)):
            if value:
                requirements.add(number, title, "Да", label, value)
    for sheet in (summary, sources, requirements):
        sheet.filter()
    label = "Итого" if len(results) == len(draft.lines) else "Только рассчитанные позиции"
    summary.add(
        "", label, None, "", None, "", None, price_total(results) if results else None,
        f"Рассчитано {len(results)} из {len(draft.lines)}",
        "Цена за единицу показана до 6 знаков. Итог округлён по каждой позиции до копеек.",
        "", "", "", emphasis=True,
    )
    if vendors := compare_vendors(draft):
        labels = tuple((f"{i}. {line.spec.subject}", 24) for i, line in enumerate(draft.lines, 1))
        matrix = ReportSheet(book, "Предложения", (
            ("Поставщик", 34), ("Покрытие", 14), ("Итого, BYN", 21), *labels,
        ), dict.fromkeys(range(3, len(labels) + 4), MONEY))
        for vendor in vendors:
            matrix.add(vendor.label, f"{vendor.count} из {len(labels)}", vendor.total, *vendor.values)
        matrix.filter()
        matrix.add("Минимум по каждой позиции", "", None, *(
            min((v for vendor in vendors if (v := vendor.values[i]) is not None), default=None)
            for i in range(len(labels))
        ), emphasis=True)
    return serialize_book(book)
