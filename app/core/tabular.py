"""Подготовка текстовых ячеек для CSV, открываемых в электронных таблицах."""

import csv
from collections.abc import Iterable
from io import StringIO


def spreadsheet_cell(value: str) -> str:
    stripped = value.lstrip()
    if value.startswith(("\t", "\r", "\n")) or stripped.startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def csv_text(headers: Iterable[str], rows: Iterable[Iterable[str]]) -> str:
    output = StringIO(newline="")
    writer = csv.writer(output, delimiter=";")
    writer.writerow(headers)
    writer.writerows(map(spreadsheet_cell, row) for row in rows)
    return output.getvalue()
