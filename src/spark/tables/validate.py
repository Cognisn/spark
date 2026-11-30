"""Checking a table definition against the vocabulary in :mod:`spark.tables.schema`.

:func:`validate` checks a definition's structure: its fields, every column (name, cell
type, format keys and values, hidden), and its one source of rows (inline rows, a file
of the conversation, or an earlier tool result with closed field paths). Every refusal
is a :class:`TableRefused` whose message names what is wrong and what is allowed, so
the model can correct the definition and try again. Names quoted back in a message are
neutralised as plain text first.

The rows themselves are filled and coerced to the column types later
(:mod:`spark.tables.snapshot`); here an inline row only has to have the right shape.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final, TypeAlias

from spark.files.titles import clean_text
from spark.tables.schema import (
    CELL_TYPES,
    COLUMN_FIELDS,
    DATE_STYLES,
    DEFINITION_FIELDS,
    FILE_FIELDS,
    FORMATS,
    LIMITS,
    PATH_RULE,
    RESULT_FIELDS,
    SOURCES,
)

__all__ = [
    "Column",
    "Definition",
    "FileSource",
    "InlineRows",
    "Path",
    "ResultSource",
    "Source",
    "TableRefused",
    "parse_path",
    "plain",
    "validate",
]

Path: TypeAlias = tuple[str | int, ...]
# A segment of a field path: no dots, wildcards, brackets, parentheses, quotes,
# operators or white space at either end; at most LIMITS.path_segment characters.
_SEGMENT: Final = re.compile(r"[^.*\[\](){}$?=<>!&|'\"`\\\s](?:[^.*\[\](){}$?=<>!&|'\"`\\]*)")
_TOOL_ID: Final = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_TOOL_NAME: Final = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


class TableRefused(ValueError):
    """The definition cannot be drawn; the message says what to change."""


@dataclass(frozen=True)
class Column:
    """A checked column: its key (``c0``, ``c1`` by position), name, type and format."""

    key: str
    name: str
    type: str
    format: Mapping[str, Any] = field(default_factory=dict)
    hidden: bool = False

    def stored(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "type": self.type}
        if self.format:
            out["format"] = dict(self.format)
        if self.hidden:
            out["hidden"] = True
        return out


@dataclass(frozen=True)
class InlineRows:
    """Rows written in the definition, one tuple of cells per row in column order."""

    rows: tuple[tuple[Any, ...], ...]


@dataclass(frozen=True)
class FileSource:
    """A CSV or Excel file of the conversation; ``fields`` maps a column to a heading."""

    file_id: int
    sheet: str | None = None
    fields: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ResultSource:
    """An earlier tool result of the conversation, named by its tool use id or its tool.

    ``items`` is the path to the list of items (empty: the result is the list);
    ``fields`` maps a column to the path of its value in each item (a column not named
    takes the path of its own name).
    """

    tool_use_id: str | None
    tool: str | None
    items: Path = ()
    fields: Mapping[str, Path] = field(default_factory=dict)


Source: TypeAlias = InlineRows | FileSource | ResultSource


@dataclass(frozen=True)
class Definition:
    columns: tuple[Column, ...]
    source: Source

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name == name), None)


def plain(value: Any, limit: int = 60) -> str:
    """``value`` as short plain text, for quoting back in a message."""
    return clean_text(value, limit=limit) or "(blank)"


def _listed(values: Any) -> str:
    return ", ".join(str(v) for v in values)


def _object(value: Any, what: str, allowed: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TableRefused(f"{what} is an object with the fields: {_listed(allowed)}.")
    for key in value:
        if key not in allowed:
            raise TableRefused(
                f"{plain(key)} is not a {what} field; the fields are: {_listed(allowed)}."
            )
    return value


def parse_path(value: Any, what: str) -> Path:
    """A closed field path: keys separated by dots, list positions as numbers."""
    if not isinstance(value, str):
        raise TableRefused(f"{what} is a field path. {PATH_RULE}")
    if value == "":
        return ()
    parts = value.split(".")
    if len(parts) > LIMITS.path_depth:
        raise TableRefused(f"{what} has at most {LIMITS.path_depth} parts. {PATH_RULE}")
    out: list[str | int] = []
    for part in parts:
        if (
            not part
            or len(part) > LIMITS.path_segment
            or not _SEGMENT.fullmatch(part)
            or part != part.strip()
        ):
            raise TableRefused(f"{what} ({plain(value)}) is not a field path. {PATH_RULE}")
        out.append(int(part) if part.isdigit() else part)
    return tuple(out)


def _format(index: int, name: str, kind: str, value: Any) -> dict[str, Any]:
    where = f"Column {index} ({plain(name)})"
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise TableRefused(f"{where}: format must be an object of format keys.")
    allowed = FORMATS[kind]
    if value and not allowed:
        raise TableRefused(f"{where}: a {kind} column takes no format keys.")
    out: dict[str, Any] = {}
    for key, item in value.items():
        if key not in allowed:
            raise TableRefused(f"{where}: {kind} format keys are: {_listed(allowed)}.")
        if key == "decimals":
            if (
                isinstance(item, bool)
                or not isinstance(item, int)
                or not 0 <= item <= LIMITS.decimals_max
            ):
                raise TableRefused(
                    f"{where}: decimals is a whole number from 0 to {LIMITS.decimals_max}."
                )
        elif key == "unit":
            if not isinstance(item, str) or len(clean_text(item, limit=LIMITS.unit + 1)) > (
                LIMITS.unit
            ):
                raise TableRefused(
                    f"{where}: unit is text of at most {LIMITS.unit} characters, such as '%' "
                    "or 'kg'."
                )
            item = clean_text(item, limit=LIMITS.unit)
        elif key in ("unit_before", "thousands"):
            if not isinstance(item, bool):
                raise TableRefused(f"{where}: {key} is true or false.")
        elif key == "style":
            if item not in DATE_STYLES:
                raise TableRefused(f"{where}: style is one of: {_listed(DATE_STYLES)}.")
        out[key] = item
    return out


def _columns(value: Any) -> tuple[Column, ...]:
    if not isinstance(value, list) or not value:
        raise TableRefused(
            "columns is required: a list of columns, each {name, type, format, hidden}; "
            f"type is one of: {_listed(CELL_TYPES)}."
        )
    if len(value) > LIMITS.columns:
        raise TableRefused(
            f"A table has at most {LIMITS.columns} columns (this one has {len(value)}); "
            "leave out the ones that are not needed."
        )
    columns: list[Column] = []
    seen: set[str] = set()
    for index, raw in enumerate(value, 1):
        if not isinstance(raw, dict):
            raise TableRefused(
                f"Column {index} must be an object with the fields: {_listed(COLUMN_FIELDS)}."
            )
        for key in raw:
            if key not in COLUMN_FIELDS:
                raise TableRefused(
                    f"Column {index}: {plain(key)} is not a column field; the fields are: "
                    f"{_listed(COLUMN_FIELDS)}."
                )
        name_value = raw.get("name")
        name = clean_text(name_value, limit=LIMITS.column_name + 1)
        if not isinstance(name_value, str) or not name:
            raise TableRefused(f"Column {index} needs a name: short plain text.")
        if len(name) > LIMITS.column_name:
            raise TableRefused(
                f"Column {index}: the name is longer than {LIMITS.column_name} characters."
            )
        if name.casefold() in seen:
            raise TableRefused(f"Two columns are named {plain(name)}; give each its own name.")
        seen.add(name.casefold())
        kind = raw.get("type")
        if kind not in CELL_TYPES:
            raise TableRefused(
                f"Column {index} ({plain(name)}): type is one of: {_listed(CELL_TYPES)}; "
                "there are no link or HTML cells."
            )
        if kind == "buttons":
            raise TableRefused(
                f"Column {index} ({plain(name)}): buttons cells are reserved and not "
                "available yet; leave the column out."
            )
        if "buttons" in raw:
            raise TableRefused(
                f"Column {index} ({plain(name)}): buttons belongs to a buttons column only."
            )
        hidden = raw.get("hidden", False)
        if not isinstance(hidden, bool):
            raise TableRefused(f"Column {index} ({plain(name)}): hidden is true or false.")
        fmt = _format(index, name, str(kind), raw.get("format"))
        columns.append(Column(f"c{index - 1}", name, str(kind), fmt, hidden))
    if all(c.hidden for c in columns):
        raise TableRefused("Every column is hidden; at least one column must be shown.")
    return tuple(columns)


def _scalar(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _inline(value: Any, columns: tuple[Column, ...]) -> InlineRows:
    if not isinstance(value, list):
        raise TableRefused("rows is a list of rows, each a list of cells in column order.")
    if len(value) > LIMITS.rows:
        raise TableRefused(
            f"The table has more than {LIMITS.rows:,} rows; a table takes at most "
            f"{LIMITS.rows:,}. Filter or summarise first."
        )
    width = len(columns)
    rows: list[tuple[Any, ...]] = []
    for number, row in enumerate(value, 1):
        if not isinstance(row, list):
            raise TableRefused(f"Row {number} must be a list of {width} cells, in column order.")
        if len(row) != width:
            raise TableRefused(f"Row {number} has {len(row)} cells; it needs {width}.")
        for column, cell in zip(columns, row, strict=True):
            if column.type == "tags" and isinstance(cell, list):
                if not all(_scalar(t) and not isinstance(t, bool) for t in cell):
                    raise TableRefused(
                        f"Row {number}, {plain(column.name)}: tags are a list of text."
                    )
            elif not _scalar(cell):
                raise TableRefused(
                    f"Row {number}, {plain(column.name)}: a cell is text, a number, true, "
                    "false or null (a list of text in a tags column)."
                )
        rows.append(tuple(row))
    return InlineRows(tuple(rows))


def _field_map(value: Any, columns: tuple[Column, ...], where: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise TableRefused(f"{where}.fields is an object: {{column name: field}}.")
    names = {c.name for c in columns}
    out: dict[str, str] = {}
    for key, item in value.items():
        if key not in names:
            raise TableRefused(
                f"{where}.fields names {plain(key)}, which is not a column; the columns are: "
                f"{_listed(sorted(names))}."
            )
        if not isinstance(item, str) or not item.strip():
            raise TableRefused(f"{where}.fields.{plain(key)} must be text.")
        out[key] = item
    return out


def _file(value: Any, columns: tuple[Column, ...]) -> FileSource:
    body = _object(value, "file", FILE_FIELDS)
    file_id = body.get("file_id")
    if isinstance(file_id, bool) or not isinstance(file_id, int) or file_id < 1:
        raise TableRefused("file.file_id is the file's number, as listed in the conversation.")
    sheet = body.get("sheet")
    if sheet is not None and not isinstance(sheet, str):
        raise TableRefused("file.sheet is the name of a sheet of an Excel workbook.")
    return FileSource(file_id, sheet, _field_map(body.get("fields"), columns, "file"))


def _result(value: Any, columns: tuple[Column, ...]) -> ResultSource:
    body = _object(value, "tool_result", RESULT_FIELDS)
    use_id, tool = body.get("tool_use_id"), body.get("tool")
    if (use_id is None) == (tool is None):
        raise TableRefused(
            "Name the result by tool_use_id or by tool, not both"
            if use_id is not None
            else "Name the result by tool_use_id or by tool (its latest result)."
        )
    if use_id is not None and (not isinstance(use_id, str) or not _TOOL_ID.fullmatch(use_id)):
        raise TableRefused("tool_result.tool_use_id is the id of an earlier tool call.")
    if tool is not None and (not isinstance(tool, str) or not _TOOL_NAME.fullmatch(tool)):
        raise TableRefused("tool_result.tool is the name of a tool called earlier.")
    items = parse_path(body.get("items", ""), "tool_result.items")
    raw_fields = body.get("fields")
    if raw_fields is not None and not isinstance(raw_fields, dict):
        raise TableRefused("tool_result.fields is an object: {column name: field path}.")
    names = {c.name for c in columns}
    fields: dict[str, Path] = {}
    for key, item in (raw_fields or {}).items():
        if key not in names:
            raise TableRefused(
                f"tool_result.fields names {plain(key)}, which is not a column; the columns "
                f"are: {_listed(sorted(names))}."
            )
        path = parse_path(item, f"tool_result.fields.{plain(key)}")
        if not path:
            raise TableRefused(f"tool_result.fields.{plain(key)} is empty. {PATH_RULE}")
        fields[key] = path
    return ResultSource(use_id, tool, items, fields)


def validate(value: Any) -> Definition:
    """A checked definition; raises :class:`TableRefused` with what to change."""
    if not isinstance(value, dict):
        raise TableRefused(
            "The definition must be an object with columns and one of: " f"{_listed(SOURCES)}."
        )
    for key in value:
        if key not in DEFINITION_FIELDS:
            raise TableRefused(
                f"{plain(key)} is not a definition field; the fields are: "
                f"{_listed(DEFINITION_FIELDS)}."
            )
    columns = _columns(value.get("columns"))
    given = [name for name in SOURCES if name in value]
    if not given:
        raise TableRefused(f"Give the rows in one of: {_listed(SOURCES)}.")
    if len(given) > 1:
        raise TableRefused(f"Give the rows in only one of: {_listed(SOURCES)}.")
    source: Source
    if given[0] == "rows":
        source = _inline(value["rows"], columns)
    elif given[0] == "file":
        source = _file(value["file"], columns)
    else:
        source = _result(value["tool_result"], columns)
    return Definition(columns, source)
