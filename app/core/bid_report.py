"""Выгрузка исходного и пробного предложения по каждому лоту."""

from decimal import Decimal

from app.core.bid import BidScenario, OfferResult
from app.core.sheets import MONEY, UNITS, ReportSheet, new_book, serialize_book


def bid_xlsx(title: str, original: BidScenario, discount: Decimal) -> bytes:
    book = new_book()
    trial = original.discount(discount)
    sheet = ReportSheet(book, "Предложение", (
        ("Лот", 20), ("Исходная цена, BYN", 21), ("Новая цена, BYN", 21), ("Затраты, BYN", 19),
        ("Прибыль, BYN", 19), ("Маржа, %", 14), ("Минимум, BYN", 20), ("Запас, BYN", 19),
        ("Результат", 25),
    ), dict.fromkeys((2, 3, 4, 5, 6, 7, 8), MONEY), "B2")

    def add(lot: str, before: OfferResult, after: OfferResult, total: bool = False) -> None:
        margin = Decimal(format(after.margin, ".2f")) if after.margin is not None else None
        sheet.add(
            lot, before.price, after.price, after.costs, after.profit, margin,
            after.floor, after.reserve, after.status, emphasis=total,
        )

    for (lot, before), (_, after) in zip(original.lots, trial.lots, strict=True):
        add(lot, before, after)
    if original.lots:
        sheet.filter()
    add("Вся заявка", original.total, trial.total, True)
    inputs = ReportSheet(book, "Условия", (("Параметр", 38), ("Значение", 76)), {}, "A2")
    inputs.add("Закупка", title)
    inputs.add("Снижение цены, %", discount)
    target = original.total.target
    inputs.add("Целевая маржа, %", target if target is not None else "Не задана. Минимум равен затратам.")
    limit = original.discount_limit()
    inputs.add("Предел снижения при шаге 0,01%, %", limit if limit is not None else "Проверьте исходные цены")
    if trial.lots:
        inputs.add("Лоты ниже минимума или с нулевой ценой", ", ".join(trial.at_risk) or "Нет")
    inputs.add("Расчёт цены", "Снижение рассчитано от исходной цены. По каждому лоту цена округлена до копеек.")
    inputs.add("Минимум", "Затраты / (1 − целевая маржа / 100), с округлением вверх до копейки.")
    inputs.add("Запас", "Новая цена за вычетом минимума. Отрицательная величина показывает недостающую сумму.")
    inputs.add("Маржа", "Отношение прибыли к новой цене в процентах. Для нулевой цены не рассчитывается.")
    if original.shared_costs:
        inputs.add("Общие затраты", "Распределены пропорционально прямым затратам. При нулевых прямых затратах — поровну.")
        for item in original.shared_costs:
            inputs.add("Статья общих затрат", item.description)
    costing = original.lots or (("Вся заявка", original.total),)
    if any(result.cost_items for _, result in costing):
        costs = ReportSheet(book, "Смета", (
            ("Лот", 20), ("Статья затрат", 46), ("Количество", 17), ("Ставка, BYN", 21), ("Сумма, BYN", 23),
        ), {3: UNITS, 4: MONEY, 5: MONEY}, "B2")
        for lot, offer in costing:
            if offer.cost_items:
                for item in offer.cost_items:
                    costs.add(lot, item.name, item.quantity, item.rate, item.amount)
            else:
                costs.add(lot, "Общая сумма без расшифровки", 1, offer.costs, offer.costs)
        costs.filter()
        costs.add("Итого", "Затраты по заявке", None, None, original.total.costs, emphasis=True)
    return serialize_book(book)
