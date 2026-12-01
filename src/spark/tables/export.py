"""A table's rows as CSV or Excel, for Download CSV and Download Excel (TB2, TB5).

Either the current view (filtered and sorted, every page) or all rows in the snapshot's
order; hidden columns only when the person chooses them. A buttons column is left out,
unless its ``export`` is ``state``: then its cell is the text the caller read for that
row (``states``: row index, then column key, to text), never a button id. Each column's heading is its
name, with its unit (``Score (%)``) or ``(UTC)`` for a date and time.

No cell can run as a formula:

* in CSV, a text or tags cell that starts with ``=``, ``+``, ``-``, ``@``, a tab or a
  carriage return is written after an apostrophe (numbers are written as numbers);
* in Excel, every text cell is written as a string value, never as a formula, whatever
  it starts with.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
from collections.abc import Mapping, Sequence
from typing import Any, Final

from spark.preview.service import safe_name
from spark.tables.artefact import StoredTable
from spark.tables.validate import Column

__all__ = ["CSV_MIME", "XLSX_MIME", "csv_bytes", "export_name", "headings", "xlsx_bytes"]

CSV_MIME: Final = "text/csv; charset=utf-8"
XLSX_MIME: Final = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
# A spreadsheet runs a cell starting with these as a formula.
_FORMULA: Final = ("=", "+", "-", "@", "\t", "\r")


def export_name(title: str, extension: str) -> str:
    """A download's file name from the table's title."""
    base = safe_name(title) if title.strip() else "table"
    return f"{base}.{extension}"


States = Mapping[int, Mapping[str, str]]


def _columns(table: StoredTable, include_hidden: bool) -> list[tuple[int, Column]]:
    return [
        (n, c)
        for n, c in enumerate(table.columns)
        if (include_hidden or not c.hidden) and (c.type != "buttons" or c.export == "state")
    ]


def _cell(column: Column, index: int, value: Any, states: States | None) -> Any:
    """The value a download writes for a cell: a buttons cell's state text, else the
    value itself."""
    if column.type == "buttons":
        return ((states or {}).get(index) or {}).get(column.key) or None
    return value


def heading(column: Column) -> str:
    unit = column.format.get("unit")
    if column.type == "number" and unit:
        return f"{column.name} ({unit})"
    if column.type == "datetime":
        return f"{column.name} (UTC)"
    return column.name


def headings(table: StoredTable, include_hidden: bool) -> list[str]:
    return [heading(c) for _, c in _columns(table, include_hidden)]


def _text(column: Column, value: Any) -> Any:
    """A cell as the export writes it: a number stays a number, the rest is text."""
    if value is None or value == []:
        return ""
    if column.type == "boolean":
        return "yes" if value else "no"
    if column.type == "tags":
        return "; ".join(str(t) for t in value)
    return value


def _guard(value: Any) -> Any:
    if isinstance(value, str) and value.startswith(_FORMULA):
        return f"'{value}"
    return value


def csv_bytes(
    table: StoredTable,
    indices: Sequence[int],
    *,
    include_hidden: bool,
    states: States | None = None,
) -> bytes:
    """The rows at ``indices`` as CSV (UTF-8 with a byte order mark, for Excel)."""
    columns = _columns(table, include_hidden)
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow([_guard(h) for h in headings(table, include_hidden)])
    for index in indices:
        row = table.rows[index]
        writer.writerow([_guard(_text(c, _cell(c, index, row[n], states))) for n, c in columns])
    return out.getvalue().encode("utf-8-sig")


def _number_format(column: Column) -> str | None:
    if column.type == "number":
        decimals = column.format.get("decimals")
        if decimals is None:
            return None
        whole = "#,##0" if column.format.get("thousands", True) else "0"
        return whole + ("." + "0" * int(decimals) if decimals else "")
    if column.type == "date":
        return "yyyy-mm-dd"
    if column.type == "datetime":
        return "yyyy-mm-dd hh:mm:ss"
    return None


def _excel_value(column: Column, value: Any) -> Any:
    if value is None or value == []:
        return None
    if column.type == "number":
        return value
    if column.type == "date":
        return dt.date.fromisoformat(str(value))
    if column.type == "datetime":
        moment = dt.datetime.fromisoformat(str(value))
        return moment.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return str(_text(column, value))


def xlsx_bytes(
    table: StoredTable,
    indices: Sequence[int],
    *,
    include_hidden: bool,
    states: States | None = None,
) -> bytes:
    """The rows at ``indices`` as an Excel workbook: values only, never formulas."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    columns = _columns(table, include_hidden)
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Table"
    bold = Font(bold=True)
    for place, title in enumerate(headings(table, include_hidden), 1):
        cell = sheet.cell(row=1, column=place)
        cell.value = title
        cell.data_type = "s"
        cell.font = bold
    formats = [_number_format(c) for _, c in columns]
    for line, index in enumerate(indices, 2):
        row = table.rows[index]
        for place, ((n, column), fmt) in enumerate(zip(columns, formats, strict=True), 1):
            value = _excel_value(column, _cell(column, index, row[n], states))
            if value is None:
                continue
            cell = sheet.cell(row=line, column=place)
            cell.value = value
            if isinstance(value, str):
                # openpyxl reads a value starting with "=" as a formula; this is data.
                cell.data_type = "s"
            elif fmt is not None:
                cell.number_format = fmt
    sheet.freeze_panes = "A2"
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()
