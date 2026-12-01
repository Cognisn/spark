"""Checking a table definition against the vocabulary in :mod:`spark.tables.schema`.

:func:`validate` checks a definition's structure: its fields, every column (name, cell
type, format keys and values, hidden), and its one source of rows (inline rows, a file
of the conversation, or an earlier tool result with closed field paths). Every refusal
is a :class:`TableRefused` whose message names what is wrong and what is allowed, so
the model can correct the definition and try again. Names quoted back in a message are
neutralised as plain text first.

The rows themselves are filled and coerced to the column types later
(:mod:`spark.tables.snapshot`); here an inline row only has to have the right shape.

Buttons are checked here for their shape only: a buttons column's list of button
definitions, its ``export`` and ``tags_column``, and the ``table_buttons``. Whether the
sender has each tool and the button policy allows it is checked when the table is made,
through the buttons validator (:mod:`spark.tables.buttons`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final, TypeAlias

from spark.files.titles import clean_text
from spark.tables.schema import (
    BUTTON_EXPORTS,
    CELL_TYPES,
    COLUMN_FIELDS,
    DATE_STYLES,
    DEFINITION_FIELDS,
    FILE_FIELDS,
    FORMATS,
    LIMITS,
    PATH_RULE,
    RESULT_FIELDS,
    SCOPES,
    SOURCES,
    TABLE_BUTTON_FIELDS,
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
# A segment of a field path: at least one character; no dots, wildcards, brackets,
# parentheses, quotes, operators or white space at either end; at most
# LIMITS.path_segment characters.
_SEGMENT: Final = re.compile(r"[^.*\[\](){}$?=<>!&|'\"`\\\s](?:[^.*\[\](){}$?=<>!&|'\"`\\]*)")
_TOOL_ID: Final = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_TOOL_NAME: Final = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_BUTTON_KINDS: Final = ("action", "toggle", "open")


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
    # A buttons column: its button definitions as given (only kind and label once
    # stored), what a download writes for it, and the tags column its toggles refresh.
    buttons: tuple[Mapping[str, Any], ...] = ()
    export: str = "omit"
    tags_column: str | None = None

    def stored(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "type": self.type}
        if self.format:
            out["format"] = dict(self.format)
        if self.hidden:
            out["hidden"] = True
        if self.type == "buttons":
            out["buttons"] = [{"kind": b["kind"], "label": b["label"]} for b in self.buttons]
            if self.export != "omit":
                out["export"] = self.export
            if self.tags_column is not None:
                out["tags_column"] = self.tags_column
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
    table_buttons: tuple[Mapping[str, Any], ...] = ()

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
        if len(part) > LIMITS.path_segment or not _SEGMENT.fullmatch(part) or part != part.strip():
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
        if kind != "buttons":
            for only in ("buttons", "export", "tags_column"):
                if only in raw:
                    raise TableRefused(
                        f"Column {index} ({plain(name)}): {only} belongs to a buttons "
                        "column only."
                    )
        hidden = raw.get("hidden", False)
        if not isinstance(hidden, bool):
            raise TableRefused(f"Column {index} ({plain(name)}): hidden is true or false.")
        if kind == "buttons":
            columns.append(_buttons_column(index, name, raw, hidden))
        else:
            fmt = _format(index, name, str(kind), raw.get("format"))
            columns.append(Column(f"c{index - 1}", name, str(kind), fmt, hidden))
    if all(c.hidden for c in columns):
        raise TableRefused("Every column is hidden; at least one column must be shown.")
    for column in columns:
        if column.tags_column is not None:
            bound = next((c for c in columns if c.name == column.tags_column), None)
            if bound is None or bound.type != "tags" or bound.hidden:
                raise TableRefused(
                    f"{plain(column.name)}: tags_column names a tags column that is shown, "
                    "which shows the list the column's toggles read."
                )
    return tuple(columns)


def _buttons_column(index: int, name: str, raw: Mapping[str, Any], hidden: bool) -> Column:
    where = f"Column {index} ({plain(name)})"
    if hidden:
        raise TableRefused(f"{where}: a buttons column is always shown.")
    if raw.get("format"):
        raise TableRefused(f"{where}: a buttons column takes no format keys.")
    buttons = raw.get("buttons")
    if not isinstance(buttons, list) or not buttons:
        raise TableRefused(
            f"{where}: a buttons column needs buttons, a list of button definitions "
            "(action, toggle or open), as add_buttons takes them."
        )
    if len(buttons) > LIMITS.buttons_per_cell:
        raise TableRefused(f"{where}: at most {LIMITS.buttons_per_cell} buttons a cell.")
    for number, button in enumerate(buttons, 1):
        if (
            not isinstance(button, dict)
            or "kind" not in button
            or not isinstance(button.get("label"), str)
        ):
            raise TableRefused(
                f"{plain(name)}, button {number} must be an object with a kind and a label."
            )
        if button["kind"] not in _BUTTON_KINDS:
            raise TableRefused(
                f"{plain(name)}, button {number}: kind is one of: {_listed(_BUTTON_KINDS)}."
            )
    export = raw.get("export", "omit")
    if export not in BUTTON_EXPORTS:
        raise TableRefused(f"{where}: export is one of: {_listed(BUTTON_EXPORTS)}.")
    tags_column = raw.get("tags_column")
    if tags_column is not None and not isinstance(tags_column, str):
        raise TableRefused(f"{plain(name)}: tags_column names a tags column.")
    return Column(
        f"c{index - 1}",
        name,
        "buttons",
        {},
        False,
        tuple(dict(b) for b in buttons),
        str(export),
        tags_column,
    )


def _table_buttons(value: Any) -> tuple[dict[str, Any], ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or len(value) > LIMITS.table_buttons:
        raise TableRefused(
            f"table_buttons is a list of at most {LIMITS.table_buttons} buttons over "
            "several rows."
        )
    out: list[dict[str, Any]] = []
    for number, raw in enumerate(value, 1):
        where = f"Table button {number}"
        if not isinstance(raw, dict):
            raise TableRefused(
                f"{where} must be an object with the fields: {_listed(TABLE_BUTTON_FIELDS)}."
            )
        for key in raw:
            if key not in TABLE_BUTTON_FIELDS:
                raise TableRefused(
                    f"{where}: {plain(key)} is not a table button field; the fields are: "
                    f"{_listed(TABLE_BUTTON_FIELDS)}."
                )
        if raw.get("kind", "action") != "action":
            raise TableRefused(f"{where}: kind is action (one call over the rows chosen).")
        label = raw.get("label")
        if not isinstance(label, str) or not label.strip():
            raise TableRefused(f"{where} needs a label.")
        if not isinstance(raw.get("call"), dict):
            raise TableRefused(f"{where} needs a call: the tool and its arguments.")
        if not isinstance(raw.get("targets"), str) or not raw["targets"]:
            raise TableRefused(
                f"{where} needs targets: the argument whose value is "
                '{"$column": "<name>"}, filled with the values of that column in the rows '
                "chosen."
            )
        scopes = raw.get("scopes", list(SCOPES))
        if (
            not isinstance(scopes, list)
            or not scopes
            or any(scope not in SCOPES for scope in scopes)
            or len(set(scopes)) != len(scopes)
        ):
            raise TableRefused(f"{where}: scopes is a list of: {_listed(SCOPES)}.")
        out.append({**raw, "kind": "action", "scopes": list(scopes)})
    return tuple(out)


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
            if column.type == "buttons":
                if cell is not None and not (
                    isinstance(cell, list) and all(isinstance(i, str) for i in cell)
                ):
                    raise TableRefused(
                        f"Row {number}, {plain(column.name)}: a buttons cell holds no data; "
                        "write null."
                    )
            elif column.type == "tags" and isinstance(cell, list):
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
        _not_buttons(columns, key, where)
        if key not in names:
            raise TableRefused(
                f"{where}.fields names {plain(key)}, which is not a column; the columns are: "
                f"{_listed(sorted(names))}."
            )
        if not isinstance(item, str) or not item.strip():
            raise TableRefused(f"{where}.fields.{plain(key)} must be text.")
        out[key] = item
    return out


def _not_buttons(columns: tuple[Column, ...], key: Any, where: str) -> None:
    column = next((c for c in columns if c.name == key), None)
    if column is not None and column.type == "buttons":
        raise TableRefused(
            f"{plain(key)} is a buttons column; it is not filled from {where}. Leave it out "
            f"of {where}.fields."
        )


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
        _not_buttons(columns, key, "tool_result")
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
    return Definition(columns, source, _table_buttons(value.get("table_buttons")))
