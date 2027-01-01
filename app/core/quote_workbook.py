"""Публичный шаблон запроса и чтение ответов без выполнения формул и внешних связей."""

from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any
from zipfile import BadZipFile, ZipFile

from defusedxml.common import DefusedXmlException  # type: ignore[import-untyped]
from openpyxl import load_workbook
from openpyxl.styles import PatternFill
from openpyxl.worksheet.worksheet import Worksheet
from pydantic import TypeAdapter, ValidationError

from app.core.config import MINSK
from app.core.market import MarketSource
from app.core.procurement import PriceEvidence, ProcurementDraft, request_id
from app.core.purchase_spec import QUANTITY
from app.core.quotations import Quotation
from app.core.sheets import MONEY, UNITS, ReportSheet, new_book, serialize_book
from app.database.schemas import Money
from app.database.types import utc_now

MAX_FILE = 5 * 1024**2
MAX_EXPANDED = 24 * 1024**2
AMOUNT = TypeAdapter(Money)
INFO = (
    ("Поставщик", "Укажите наименование организации или ИП."),
    ("Дата предложения", "Обязательно. Введите дату в формате ДД.ММ.ГГГГ."),
    ("Действительно до", "Необязательно. Последний день действия предложения."),
    ("Номер предложения", "Необязательно. Укажите номер письма или счёта."),
    ("Общие условия", "Уточните налоги, доставку и другие условия цены."),
)
PRICES = ("№", "Позиция", "Количество", "Ед.", "ОКРБ", "Сумма за весь объём, BYN", "Модель и условия")
REQUIREMENTS = ("Позиция №", "Параметр", "Требование")
FILL = PatternFill("solid", fgColor="FFF1CF")


def requirements(draft: ProcurementDraft) -> Iterator[tuple[int, str, str]]:
    for i, line in enumerate(draft.lines, 1):
        for row in line.spec.selected:
            yield i, row.parameter, row.requirement
        spec = line.spec
        for key, value in (("Поставка", spec.delivery), ("Приёмка", spec.acceptance), ("Гарантия", spec.warranty)):
            if value:
                yield i, key, value


def validate_request(draft: ProcurementDraft) -> None:
    if not draft.lines:
        raise ValueError("Добавьте позиции, чтобы сформировать запрос.")
    for i, line in enumerate(draft.lines, 1):
        try:
            line.spec.require_export_data()
        except ValueError as exc:
            raise ValueError(f"Позиция {i} · {exc}") from exc


def quotation_template(draft: ProcurementDraft) -> bytes:
    validate_request(draft)
    book = new_book()
    fields = ReportSheet(book, "Поставщик", (
        ("Запрос цен", 27), ("Заполните жёлтые поля", 45), ("Пояснение", 60),
    ), {}, "B2")
    for row, (label, text) in enumerate(INFO, 2):
        fields.add(label, None, text)
        cell = fields.sheet.cell(row, 2)
        cell.fill = FILL
        if row in (3, 4):
            cell.number_format = "dd.mm.yyyy"
        elif row == 5:
            cell.number_format = "@"
        fields.sheet.row_dimensions[row].height = 58 if row == 6 else 42
    fields.add("Как ответить", "1. Заполните данные поставщика и дату.",
               "2. Изучите лист «Требования». Впишите суммы в BYN за весь объём каждой позиции на листе «Цены».")
    fields.add("Частичное предложение", "Не предлагаете позицию — оставьте сумму пустой.",
               "3. Не меняйте исходные строки. Используйте значения без формул. Сохраните ответ в формате XLSX.")
    prices = ReportSheet(book, "Цены", tuple(zip(PRICES, (7, 37, 17, 12, 16, 23, 45), strict=True)),
                         {3: UNITS, 6: MONEY})
    for i, line in enumerate(draft.lines, 1):
        spec = line.spec
        prices.add(i, spec.subject, spec.require_export_data(), spec.unit, spec.okrb, None, None)
        prices.sheet.row_dimensions[i + 1].height = max(48, prices.sheet.row_dimensions[i + 1].height or 0)
        for col in (6, 7):
            prices.sheet.cell(i + 1, col).fill = FILL
    details = ReportSheet(book, "Требования", tuple(zip(REQUIREMENTS, (14, 35, 83), strict=True)), {}, "B2")
    for n, label, value in requirements(draft):
        details.add(n, label, value)
    details.filter()
    return serialize_book(book)


def _values(sheet: Worksheet, width: int, limit: int) -> list[list[Any]]:
    # Ограничиваем и объявленный размер, и фактически читаемые строки.
    if (sheet.max_row or 0) > limit + 100 or (sheet.max_column or 0) > width + 15:
        raise ValueError(f"Лист «{sheet.title}» отличается от шаблона по размеру.")
    rows: list[list[Any]] = []
    for row in sheet.iter_rows(max_col=width, max_row=limit + 100):
        values = []
        for cell in row:
            if cell.data_type in ("f", "e"):
                raise ValueError(f"Лист «{sheet.title}», {cell.coordinate}. Замените формулу или ошибку значением.")
            values.append(cell.value)
        rows.append(values)
    while rows and all(value is None for value in rows[-1]):
        rows.pop()
    return rows


def _text(value: object, field: str, limit: int = 480) -> str:
    text = str(value).strip() if value is not None else ""
    if len(text) > limit:
        raise ValueError(f"Поле «{field}» длиннее {limit} символов.")
    return text


def _date(value: object, field: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(value).strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Укажите дату в поле «{field}» в формате ДД.ММ.ГГГГ.")


def _number(value: object) -> str:
    return str(value).strip().replace(",", ".")


def _read_replies(draft: ProcurementDraft, info: list[list[Any]], prices: list[list[Any]],
                  params: list[list[Any]], today: date) -> Quotation:
    if len(info) < 6 or [r[0] for r in info[1:6]] != [v[0] for v in INFO]:
        raise ValueError("Поля листа «Поставщик» изменены. Используйте исходный шаблон.")
    name = _text(info[1][1], "Поставщик", 180)
    if not name:
        raise ValueError("Не указан поставщик.")
    issued = _date(info[2][1], "Дата предложения")
    until = _date(info[3][1], "Действительно до") if info[3][1] is not None else None
    if issued > today or (until is not None and until < issued):
        raise ValueError("Проверьте дату выпуска и срок действия предложения.")
    reference = _text(info[4][1], "Номер предложения", 80)
    terms = _text(info[5][1], "Общие условия", 500)
    expected = [list(REQUIREMENTS), *(list(row) for row in requirements(draft))]
    if params != expected:
        raise ValueError("Требования в ответе отличаются от открытой закупки. Сверьте версию запроса.")
    if len(prices) != len(draft.lines) + 1 or tuple(prices[0]) != PRICES:
        raise ValueError("На листе «Цены» изменены столбцы или количество позиций.")
    offers = []
    for i, (line, row) in enumerate(zip(draft.lines, prices[1:], strict=True)):
        spec = line.spec
        number, title, raw_qty, unit, okrb, raw_sum, note = row
        try:
            quantity = QUANTITY.validate_python(_number(raw_qty))
        except ValidationError as exc:
            raise ValueError(f"Позиция {i + 1}. Проверьте количество.") from exc
        if (
            number != i + 1 or title != spec.subject or unit != spec.unit or (okrb or "") != spec.okrb
            or quantity != spec.require_export_data()
        ):
            raise ValueError(f"Позиция {i + 1} изменилась. Сверьте название, количество, единицу и код ОКРБ.")
        if raw_sum is None:
            continue
        try:
            amount: Decimal = AMOUNT.validate_python(_number(raw_sum))
            if amount <= 0:
                raise ValueError
        except ValueError as exc:
            raise ValueError(f"Цены, F{i + 2}. Нужна положительная сумма в BYN с точностью до копейки.") from exc
        details = f"Ответ на запрос № {reference}." if reference else "Ответ на запрос цены."
        notes = " · ".join(filter(None, (terms, _text(note, "Модель и условия", 500))))
        source = MarketSource(
            kind="quote", title=spec.subject, origin=name, on_date=issued, date_basis="record",
            amount=amount, quantity=quantity, unit=spec.unit, okrb=spec.okrb, currency="BYN",
            terms=notes, included=False,
        )
        offers.append((i, PriceEvidence(
            source=source, details=details, discovery="response", valid_until=until,
            request_id=request_id(spec),
        )))
    if not offers:
        raise ValueError("В ответе нет цен. Проверьте столбец F на листе «Цены».")
    payload = "\n".join(f"{i}:{item.model_dump_json()}" for i, item in offers)
    response_id = sha256(payload.encode()).hexdigest()
    return Quotation(name, tuple((i, item.model_copy(update={"response_id": response_id})) for i, item in offers))


def read_quotation(draft: ProcurementDraft, data: bytes, *, today: date | None = None) -> Quotation:
    validate_request(draft)
    if len(data) > MAX_FILE:
        raise ValueError("Файл ответа превышает 5 МиБ.")
    try:
        with ZipFile(BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members) > 250 or sum(item.file_size for item in members) > MAX_EXPANDED:
                raise ValueError("Превышен допустимый размер распакованного ответа.")
            if any(m.flag_bits & 1 or m.filename.lower().endswith("vbaproject.bin") for m in members):
                raise ValueError("Используйте обычный XLSX без пароля и макросов.")
        book = load_workbook(BytesIO(data), read_only=True, keep_links=False, data_only=False)
        try:
            if sorted(book.sheetnames) != sorted(("Поставщик", "Цены", "Требования")):
                raise ValueError("Ожидается ответ по шаблону с листами «Поставщик», «Цены» и «Требования».")
            info = _values(book["Поставщик"], 3, 8)
            prices = _values(book["Цены"], 7, len(draft.lines) + 1)
            params = _values(book["Требования"], 3, 1 + sum(1 for _ in requirements(draft)))
        finally:
            book.close()
    except ValueError:
        raise
    except (
        BadZipFile, OSError, KeyError, TypeError, IndexError, AttributeError, RuntimeError,
        SyntaxError, DefusedXmlException,
    ) as exc:
        raise ValueError("Не удалось прочитать ответ. Проверьте файл XLSX.") from exc
    return _read_replies(draft, info, prices, params, today or utc_now().astimezone(MINSK).date())


def read_response_file(draft: ProcurementDraft, path: Path) -> Quotation:
    try:
        with path.open("rb") as stream:
            return read_quotation(draft, stream.read(MAX_FILE + 1))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path.name} · {exc}") from exc
