"""Табличные выгрузки с числовыми суммами и безопасным текстом из внешних источников."""

from datetime import date
from decimal import Decimal
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

Value = str | Decimal | int | date | None
MONEY = '#,##0.00;[Red]-#,##0.00;0.00'
UNITS = '#,##0.00####'
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
BODY_FONT = Font(name="Calibri", size=11, color="193749")
HEADER_FILL = PatternFill("solid", fgColor="145953")
STRIPE_FILL = PatternFill("solid", fgColor="EDF5F6")
TEXT_ALIGNMENT = Alignment(vertical="center", wrap_text=True)
NUMBER_ALIGNMENT = Alignment(vertical="center")


class ReportSheet:
    def __init__(
        self, book: Workbook, name: str, columns: tuple[tuple[str, int], ...],
        formats: dict[int, str], freeze: str = "C2",
    ) -> None:
        self.sheet: Worksheet = book.create_sheet(name)
        self.sheet.freeze_panes = freeze
        self.sheet.sheet_view.showGridLines = False
        self.sheet.print_title_rows = "1:1"
        self.formats = formats
        self.row_count = 0
        self.widths = [width for _, width in columns]
        for col, width in enumerate(self.widths, 1):
            self.sheet.column_dimensions[get_column_letter(col)].width = width
        self.add(*(title for title, _ in columns), emphasis=True)

    def add(self, *values: Value, emphasis: bool = False) -> None:
        if len(values) != len(self.widths):
            raise ValueError("Количество значений отличается от числа столбцов.")
        self.row_count += 1
        row = self.row_count
        height = 1
        for col, value in enumerate(values, 1):
            cell = self.sheet.cell(row, col)
            if isinstance(value, Decimal) and len(value.as_tuple().digits) > 15:
                # Excel не гарантирует сохранность цифр после пятнадцатой значащей.
                value = format(value, "f")
            if isinstance(value, str):
                text = ILLEGAL_CHARACTERS_RE.sub("", value)
                if len(text) > 32767:
                    raise ValueError("Превышен лимит текста ячейки Excel в 32 767 символов.")
                cell.value = text
                cell.data_type = "s"
                height = max(height, sum(1 + len(line) // (self.widths[col - 1] - 3) for line in text.splitlines()))
            else:
                cell.value = value
                if isinstance(value, date):
                    cell.number_format = "dd.mm.yyyy"
                elif col in self.formats:
                    cell.number_format = self.formats[col]
            cell.font = HEADER_FONT if emphasis else BODY_FONT
            cell.alignment = TEXT_ALIGNMENT if isinstance(value, str) else NUMBER_ALIGNMENT
            if emphasis or row % 2 == 0:
                cell.fill = HEADER_FILL if emphasis else STRIPE_FILL
        self.sheet.row_dimensions[row].height = min(405, 16 * height + 12)

    def filter(self) -> None:
        self.sheet.auto_filter.ref = self.sheet.dimensions


def new_book() -> Workbook:
    book = Workbook()
    active = book.active
    assert active is not None
    book.remove(active)
    return book


def serialize_book(book: Workbook) -> bytes:
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()
