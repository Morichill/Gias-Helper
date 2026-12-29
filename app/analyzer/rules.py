"""Проверяемые выдержки из первоисточников. Разные варианты договоров не объединяются."""

import re
from collections.abc import Iterator

from .models import Evidence, Source
from .positions import lots_in
from .readers import clean

LABELS = {
    "bid": "Обеспечение заявки",
    "performance": "Обеспечение исполнения договора",
    "delay": "Отсрочка платежа",
    "payment": "Расчёты и аккредитив",
    "advance": "Предоплата",
    "treasury": "Казначейство",
    "fee": "Плата за участие",
    "delivery": "Сроки поставки",
    "place": "Место поставки",
    "installation": "Монтаж и пусконаладка",
    "license": "Лицензии",
    "certificate": "Сертификаты и соответствие",
    "preference": "Преференции",
    "experience": "Опыт работы",
    "registry": "Список недобросовестных поставщиков",
    "registration": "Регистрационные удостоверения",
    "special": "Особые обязательства",
}
PATTERNS = {
    "bid": r"аукционн\w* обеспечени\w*|обеспечени\w* (?:аукционн\w* )?(?:заяв\w*|предложени\w*)|тендерн\w* (?:обеспечени\w*|гаранти\w*)",
    "performance": r"обеспечени\w* (?:надлежащ\w* )?(?:исполнени\w*|выполнени\w*|договора|контракта)",
    "delay": r"отсрочк\w*(?: (?:платеж\w*|оплат\w*))?|окончательн\w* расч[её]т\w*|срок\w* (?:оплат\w*|платеж\w*)|оплат[аыу](?=[: —-])",
    "payment": r"услови\w* оплат\w*|порядок расч[её]т\w*|аккредитив\w*",
    "advance": r"предоплат\w*|предварительн\w* оплат\w*|аванс(?:а|ом|ов\w*|ировани\w*)?\b",
    "treasury": r"казначей\w*",
    "fee": r"плат[аыу] за (?:участие|услуг\w*)|цен[аы] услуг\w* организатора|плата взимается",
    "delivery": r"срок\w* (?:и условия )?(?:поставк\w*|доставк\w*|выполнения работ)|(?:поставить|поставк[аи]|доставк[аи]) (?:в |до |не позднее)|график постав\w*",
    "place": r"(?:место|адрес|пункт)\s+(?:поставк\w*|доставк\w*|назначения|выполнения работ)|склад\w* (?:покупателя|заказчика)|(?:DAP|DDP)\b",
    "installation": r"монтаж\w*|пуско[- ]?налад\w*|ввод\w* в эксплуатацию",
    "license": r"лицензи\w*|специальн\w* разрешени\w*",
    "certificate": r"сертификат\w*|декларац\w* (?:о )?соответств\w*|СТБ\b|ТР\s*(?:ТС|ЕАЭС)\b",
    "preference": r"преференциальн\w* поправк\w*|преференци\w*",
    "experience": r"опыт\w* (?:работ\w*|постав\w*|исполнени\w*|выполнени\w*|реализаци\w*)|аналогичн\w* договор\w*",
    "registry": r"(?:реестр\w*|спис(?:ок|к\w*)) (?:недобросовестн\w* (?:участник\w*|поставщик\w*)|поставщик\w*.{0,80}?не допускаем\w*)|\bРНП\b",
    "registration": r"регистрационн\w* удостоверени\w*",
    "special": r"перестерилизаци\w*|обязательств\w* замен\w*|гарантийн\w* срок\w*|остаточн\w* срок\w* годности",
}
RULES = {k: re.compile(r"\b(?:" + v + ")", re.I) for k, v in PATTERNS.items()}
DAYS = re.compile(
    r"(?<![\d.])(\d{1,3})[»”\"]?(?:-х)?(?:\s*\([а-яё ]{2,50}\))?\s*(календарн\w*|банковск\w*|рабоч\w*)?\s*(?:дней|дня|день|дн\b)",
    re.I,
)
PERCENT = re.compile(r"(?<![\d.])(\d{1,3}(?:[,.]\d+)?)\s*(?:%|процент\w*)", re.I)
ABSENT = re.compile(
    r"(?:не (?:требу\w*|предусмотр\w*|установ\w*|предоставля\w*|нуж\w*|применя\w*)|отсутствует|\|\s*нет\b|:\s*нет\b)",
    re.I,
)


def segments(value: str) -> Iterator[str]:
    for s in re.split(r"(?<=[.!?])\s+(?=[А-ЯЁA-Z\d])|;\s+", clean(value)):
        if len(s) < 4:
            continue
        for offset in range(0, len(s), 850):
            yield s[max(offset - 100, 0) : offset + 950]


def terms(kind: str, line: str, m: re.Match[str]) -> tuple[str, int | None, bool]:
    tail = line[m.end() : m.end() + 210]
    tail = re.split(
        r",\s*(?=обеспечени|отсрочк|предоплат|аванс|монтаж|лицензи|сертификат|срок поставки)",
        tail,
        flags=re.I,
    )[0]
    around = line[max(0, m.start() - 38) : m.start()].rsplit(",", 1)[-1] + m[0] + tail[:100]
    absent = bool(ABSENT.search(around)) and kind not in ("registry", "special")
    if kind == "delay":
        after = re.split(r"срок\w* поставки|просрочк|штраф|возврат|пени", tail, flags=re.I)[0]
        if day := DAYS.search(after):
            days = int(day[1])
            return day[0].replace("»", "").replace('"', ""), days, absent
    if kind in ("bid", "performance", "advance", "preference"):
        percent = PERCENT.search(tail)
        if not percent:
            percent = re.search(
                r"(\d{1,3}(?:[,.]\d+)?)\s*(?:%|процент\w*)\s*$", line[: m.start()], re.I
            )
        if not percent:
            percent = re.match(r"[, ]*%\s*\|\s*(\d+(?:[,.]\d+)?)", tail)
        if percent:
            return percent[1] + "%", None, absent or float(percent[1].replace(",", ".")) == 0
        if money := re.search(r"[\d ]+(?:[,.]\d+)?\s*(?:BYN|руб\w*|USD|EUR|RUB)\b", tail, re.I):
            return money[0].strip(), None, absent
    if kind == "delivery":
        dates = re.findall(r"\b\d\d\.\d\d\.\d{4}\b", tail)
        if dates:
            return " — ".join(dates[:2]), None, absent
        if day := DAYS.search(tail):
            return day[0], None, absent
    if kind == "place" and "|" in tail:
        return tail.split("|", 1)[1].strip()[:150], None, absent
    return "", None, absent


def findings(source: Source) -> Iterator[Evidence]:
    current: tuple[str, ...] = ()
    previous = ""
    seen: set[tuple[str, str, tuple[str, ...]]] = set()
    name = source.name.casefold()
    service = bool(re.search("contract_organizer|счет.фактур|scheta_na_oplatu", name))
    scope = (
        "Услуга организатора"
        if service
        else "Проект договора"
        if re.search(r"контракт|проект.*договор|договор|kontrakt|contract", name)
        else "Закупка"
    )
    if re.search("пример|primer|образец", name):
        scope = "Пример заполнения"
    sample_table = ""
    for b in source.blocks:
        raw = clean(b.text)
        table = b.location.rsplit(",", 1)[0]
        if table.startswith("табл.") and re.search(r"пример.*заполнения", raw, re.I):
            sample_table = table
        if re.match(r"^\d\d\.\d\d\.\d{4} \| \d+\.\d+", raw):
            continue
        if b.location.startswith("стр."):
            raw = re.sub(r"(?i)(?<!^)\s+(?=лот\s*(?:№\s*)?\d+\b)", "\n", raw)
        parts = raw.splitlines()
        for part in parts:
            if re.match(r"^лот\s*(?:№|N)?\s*\d", part, re.I):
                current = lots_in(part[:60])
            elif re.match(r"^(общие (?:условия|требования)|все лоты)", part, re.I):
                current = ()
            if (
                previous
                and RULES["preference"].search(previous)
                and re.match(r"^(?:в размере )?(?:15|25)\s*(%|процент)", part, re.I)
            ):
                part = previous[-120:] + " " + part
            if re.match(r"^(?:бел\.?\s*руб|BYN)", part, re.I) and re.search(
                "услуг.*организатора", previous, re.I
            ):
                part = previous + " " + part
            if re.match(r"^в течение", part, re.I) and re.search(
                r"(?:готовности принять товар|предварительной оплаты|открытия аккредитива)",
                part,
                re.I,
            ):
                delivery_context = True
            else:
                delivery_context = False
            previous = part
            for line in segments(part):
                targets = lots_in(line) or current
                for kind, rule in RULES.items():
                    match = rule.search(line)
                    if kind == "delivery" and not match and delivery_context:
                        match = re.match("в течение", line, re.I)
                    if not match:
                        continue
                    value, days, absent = terms(kind, line, match)
                    if (
                        kind == "delay"
                        and days is None
                        and not match[0].lower().startswith("отсроч")
                    ):
                        continue
                    if kind == "delay" and re.search(
                        "просрочк|неустойк|пени за|возмеща", line, re.I
                    ):
                        continue
                    if kind == "fee" and (
                        price := re.search(r"BYN[^|]{0,40}\|\s*(\d+[,.\d]*)", line, re.I)
                    ):
                        value = price[1] + " BYN"
                    local_scope = (
                        "Пример заполнения"
                        if (sample_table and table == sample_table)
                        or re.match("пример", line, re.I)
                        else scope
                    )
                    if re.search(
                        r"(?:оплат\w*|аванс\w*) (?:стоимости )?услуг\w* (?:оператора|организатора)",
                        line,
                        re.I,
                    ):
                        local_scope = "Услуга организатора"
                    if re.search(r"товара не собственного производства", line, re.I):
                        local_scope = "Перепродажа"
                    start = max(0, match.start() - 130)
                    quote = (
                        ("…" if start else "")
                        + line[start : match.end() + 420]
                        + ("…" if len(line) > match.end() + 420 else "")
                    )
                    signature = (kind, quote, targets)
                    if signature in seen:
                        continue
                    seen.add(signature)
                    yield Evidence(
                        kind=kind,
                        quote=quote,
                        source=source.name,
                        location=b.location,
                        trigger=match[0],
                        lots=targets,
                        scope=local_scope,
                        value=value,
                        days=days,
                        negated=absent,
                        ocr=b.ocr,
                    )
