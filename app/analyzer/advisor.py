"""Локальная сводка. Оценка — эвристика приоритета проверки, не прогноз прибыли."""

import re
from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal

from .models import Coverage, Evidence, Factor, Position, Report, Source
from .positions import extract_positions
from .rules import findings


def normal(text: str) -> str:
    return " ".join(text.lower().replace("ё", "е").split())


def rank(e: Evidence) -> tuple[bool, bool, bool, bool, bool, int]:
    return (
        e.scope in ("Пример заполнения", "Услуга организатора", "Проект договора"),
        e.ocr,
        not bool(e.value or e.negated),
        e.scope != "Перепродажа",
        not e.source.lower().endswith(".xlsx"),
        len(e.quote),
    )


def short_money(amount: Decimal) -> str:
    return f"{amount:,.2f}".replace(",", " ").replace(".", ",") + " BYN"


def score(
    report: Report,
    keywords: Iterable[str],
    competitors: int | None,
    low: Decimal | None,
    high: Decimal | None,
) -> None:
    terms = list(dict.fromkeys(normal(t) for t in keywords if t.strip()))
    contents = normal(report.title + " " + " ".join(p.name for p in report.positions))
    hits = [k for k in terms if k in contents]
    report.factors = [Factor(name="Начальная оценка", points=50, reason="Середина шкалы")]

    def add(name: str, points: int, reason: str) -> None:
        report.factors.append(Factor(name=name, points=points, reason=reason))

    if not terms:
        add("Товар", 0, "Ключевые слова не заданы")
    elif not hits:
        add("Товар", -15, "Нет совпадения с названием или позициями")
    else:
        add("Товар", 15 + round(5 * len(hits) / len(terms)), "Совпали " + ", ".join(hits))
    budget = report.budget_byn
    if budget is None:
        add("Бюджет", 0, "Нет подтверждённой стоимости в BYN")
    elif (low is not None and budget < low) or (high is not None and budget > high):
        add("Бюджет", -15, short_money(budget) + " вне диапазона профиля")
    elif low is not None or high is not None:
        add("Бюджет", 12, short_money(budget) + " в диапазоне профиля")
    else:
        add(
            "Бюджет",
            10 if budget >= 100000 else 5 if budget >= 10000 else 0,
            short_money(budget) + " на всю закупку, маржа неизвестна",
        )
    delays = [
        f
        for f in report.findings
        if f.days is not None
        and not f.negated
        and not f.ocr
        and f.scope not in ("Услуга организатора", "Пример заполнения")
    ]
    primary = [f for f in delays if f.scope != "Проект договора"]
    if delays:
        worst = max(primary or delays, key=lambda e: e.days or 0)
        days = worst.days or 0
        points = (
            -20 if days > 90 else -14 if days > 60 else -9 if days > 30 else -4 if days > 14 else 2
        )
        add(
            "Оплата",
            points,
            f"{worst.value} · наибольший найденный срок расчёта · {worst.scope.lower()}",
        )
        report.actions.append(
            f"Проверьте оборотные средства на срок до {worst.value}. Сопоставьте вариант оплаты с вашим статусом и проектом договора."
        )
    else:
        add("Оплата", 0, "Срок расчёта за товар не подтверждён")
    if competitors is None:
        add("Конкуренция", 0, "Число участников неизвестно")
    else:
        add(
            "Конкуренция",
            10 if competitors <= 2 else 3 if competitors <= 5 else -5 if competitors <= 9 else -12,
            f"Участников по данным карточки — {competitors}",
        )
    report.score = max(1, min(100, sum(f.points for f in report.factors)))


def advise(report: Report, expired: bool) -> None:
    main = [
        f
        for f in report.findings
        if f.scope not in ("Услуга организатора", "Пример заполнения") and not f.ocr
    ]

    def pick(kind: str) -> Evidence | None:
        return next((e for e in main if e.kind == kind), None)

    for special in main:
        if (
            special.kind == "special"
            and special.lots
            and re.search("перестерилиз|замен", special.trigger, re.I)
        ):
            report.actions.append(
                "Лоты "
                + ", ".join(special.lots)
                + " · проверьте особые обязательства по замене изделий и подтверждающим документам."
            )
            break
    for k, label in (
        ("bid", "Обеспечение заявки"),
        ("performance", "Обеспечение исполнения договора"),
    ):
        f = pick(k)
        if f:
            value = f.value or ("не требуется" if f.negated else "уточните форму, сумму и срок")
            report.actions.append(f"{label} — {value}. Сверьте с последней редакцией документа.")
    if fee := next((e for e in main if e.kind == "fee" and e.value), None):
        report.actions.append(
            f"Учтите плату за участие {fee.value}. Проверьте НДС и порядок взимания за каждый лот."
        )
    if any(f.kind == "advance" and f.scope == "Услуга организатора" for f in report.findings):
        report.actions.append(
            "Предоплата услуги организатора относится к расходам участника. Условия оплаты товара проверьте отдельно."
        )
    for key, action in [
        ("treasury", "Уточните процедуру расчётов через казначейство."),
        (
            "registration",
            "Сверьте регистрационные удостоверения с наименованиями всех предложенных изделий.",
        ),
        ("certificate", "Сверьте применимые сертификаты, декларации и сроки их действия."),
        ("experience", "Подготовьте подтверждение опыта аналогичных поставок."),
        ("registry", "Проверьте отсутствие участника в указанном списке поставщиков."),
        (
            "installation",
            "Уточните, входят ли монтаж и пусконаладка в цену по вашему варианту договора.",
        ),
        ("license", "Проверьте, на кого возложено получение лицензий и какие из них применимы."),
        ("delivery", "Сопоставьте график поставки с заявками покупателя и сроком производства."),
        ("place", "Проверьте адреса, условия доставки и расходы на перевозку."),
    ]:
        if any(f.kind == key and not f.negated for f in main):
            report.actions.append(action)
    if pref := pick("preference"):
        rate = f" {pref.value}" if pref.value else ""
        report.actions.append(
            f"Проверьте применимость преференции{rate} и основания для её подтверждения по каждому лоту."
        )
    if not report.coverage:
        report.warnings.append("Нет доступных файлов документации.")
    if any(c.issues for c in report.coverage):
        report.warnings.append("Часть документов требует ручной проверки. См. перечень источников.")
    if any(c.ocr_pages for c in report.coverage):
        report.warnings.append("Результаты OCR сверяйте со сканами. Они исключены из скоринга.")
    if any(f.scope == "Проект договора" for f in report.findings):
        report.warnings.append(
            "В комплекте есть варианты договоров. Выберите применимый к поставщику и условиям поставки."
        )
    if expired:
        report.recommendation = (
            "Срок подачи истёк. Используйте анализ для сравнения с будущими закупками."
        )
        return
    if not report.coverage or any(c.issues for c in report.coverage):
        decision = "До решения об участии проверьте комплектность документации."
    elif report.score >= 75:
        decision = "Рекомендуем подготовить предложение после проверки обязательных условий."
    elif report.score >= 50:
        decision = "Рассмотрите участие после расчёта затрат и проверки условий оплаты."
    else:
        decision = "Низкий приоритет. Сначала проверьте соответствие товара и экономику поставки."
    payment = next((x for x in report.actions if "оборотные средства" in x), "")
    report.recommendation = decision + " " + (payment or "Сверьте требования с оригиналами.")


def analyze(
    sources: list[Source],
    *,
    title: str = "",
    number: str = "",
    url: str = "",
    keywords: Iterable[str] = (),
    budget: Decimal | None = None,
    competitors: int | None = None,
    low: Decimal | None = None,
    high: Decimal | None = None,
    deadline: datetime | None = None,
    catalog: Iterable[Position] = (),
) -> Report:
    report = Report(
        title=title,
        number=number,
        url=url,
        budget_byn=budget,
        deadline=deadline.isoformat() if deadline else "",
    )
    items: list[Position] = []
    for src in sources:
        report.coverage.append(
            Coverage(
                name=src.name,
                parent=src.parent,
                chars=sum(len(b.text) for b in src.blocks),
                ocr_pages=sum(b.ocr for b in src.blocks),
                issues=src.issues,
            )
        )
        report.findings.extend(findings(src))
        items.extend(extract_positions(src))
        if src.name.lower().endswith(".xlsx"):
            text = "\n".join(b.text for b in src.blocks)
            if not report.title and (
                m := re.search(r"(?im)^наименование закупки\s*\| *(.+)", text)
            ):
                report.title = m[1]
            if report.budget_byn is None and (
                m := re.search(
                    r"(?im)^предельная стоимость закупки *\| *([\d ,.]+)\nвалюта закупки *\|[^\n]*BYN",
                    text,
                )
            ):
                report.budget_byn = Decimal(m[1].replace(" ", "").replace(",", "."))
    catalog = list(catalog)
    # Таблица закупки имеет приоритет над распознанной строкой PDF. Комплектация остаётся отдельной.
    primary = [
        p for p in items if not p.component and p.source.lower().endswith((".xlsx", ".docx"))
    ]
    for row in catalog:
        same = [p for p in primary if p.lot == row.lot]
        if not same:
            primary.append(row)
        elif len(same) == 1:
            item = same[0]
            if (
                item.quantity is not None
                and row.quantity is not None
                and item.quantity != row.quantity
            ) or (item.okrb and row.okrb and item.okrb != row.okrb):
                report.warnings.append(
                    f"Лот {row.lot} · количество или ОКРБ в документе расходится с карточкой. Сверьте вручную."
                )
    ids = {p.lot for p in primary}
    if not primary:
        primary = [p for p in items if not p.component]
    else:
        primary.extend(
            p
            for p in items
            if p.source.lower().endswith(".pdf") and p.lot not in ids and not p.component
        )
    seen = set()
    for p in [*primary, *(i for i in items if i.component)]:
        key = (p.lot, p.name, p.quantity, p.unit, p.okrb, p.component)
        if key not in seen:
            report.positions.append(p)
            seen.add(key)
    report.findings.sort(key=rank)
    if not report.title:
        report.title = primary[0].name if primary else "Предмет закупки не указан"
    count = len({p.lot for p in primary if p.lot})
    report.summary = f"{report.title} · лотов с позициями — {count}"
    if report.budget_byn is not None:
        report.summary += " · " + short_money(report.budget_byn)
    score(report, keywords, competitors, low, high)
    advise(report, deadline is not None and deadline <= datetime.now(deadline.tzinfo))
    return report
