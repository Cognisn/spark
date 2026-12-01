"""The SPARK table definition: a closed vocabulary the model fills in (TB2 to TB5).

The model never writes HTML or JavaScript. It lists the table's columns, each with a
name, a cell type from :data:`CELL_TYPES` and the format keys its type takes
(:data:`FORMATS`), and gives the rows in exactly one of the source forms in
:data:`SOURCES`:

* ``rows``: the rows inline, one list of cells per row, in column order;
* ``file``: a CSV or Excel file of the conversation, ``{"file_id", "sheet", "fields"}``;
* ``tool_result``: an earlier tool result of the same conversation,
  ``{"tool_use_id" or "tool", "items", "fields"}``, read by SPARK from the stored
  result through closed field paths (:data:`PATH_RULE`).

SPARK checks every field (:mod:`spark.tables.validate`), fills and snapshots the rows
itself (:mod:`spark.tables.snapshot`) and draws the table. This module is the single
reference for what a definition may hold: the tables skill documents each field, cell
type, format key and limit here, and a coverage test reads :func:`describe`.

The ``buttons`` cell type is reserved (:data:`BUTTONS_RESERVED`): its place in the
schema is fixed now and a later version draws it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Final

__all__ = [
    "BUTTONS_RESERVED",
    "CELL_TYPES",
    "COLUMN_FIELDS",
    "DATE_STYLES",
    "DEFINITION_FIELDS",
    "FILE_FIELDS",
    "FORMATS",
    "LIMITS",
    "PATH_RULE",
    "RESULT_FIELDS",
    "SOURCES",
    "TYPE_SUMMARIES",
    "Limits",
    "describe",
]

CELL_TYPES: Final = ("text", "number", "date", "datetime", "boolean", "tags", "buttons")
TYPE_SUMMARIES: Final[dict[str, str]] = {
    "text": "Plain text. No HTML or Markdown: anything that looks like markup shows as typed.",
    "number": "A number, with optional decimals, unit and thousands separators.",
    "date": "A calendar date (YYYY-MM-DD), shown as a date in the viewer's locale.",
    "datetime": (
        "A moment in time (ISO 8601; without an offset it is taken as UTC), shown in the "
        "viewer's time zone."
    ),
    "boolean": "Yes or no (true, false, yes, no, 1, 0).",
    "tags": "A list of short labels shown as chips; filtered by tag.",
    "buttons": "Reserved: buttons in cells arrive in a later version.",
}
# Keys a column's format may hold, per cell type.
FORMATS: Final[dict[str, tuple[str, ...]]] = {
    "text": (),
    "number": ("decimals", "unit", "unit_before", "thousands"),
    "date": ("style",),
    "datetime": ("style",),
    "boolean": (),
    "tags": (),
    "buttons": (),
}
DATE_STYLES: Final = ("short", "medium", "long")
COLUMN_FIELDS: Final = ("name", "type", "format", "hidden", "buttons")
SOURCES: Final = ("rows", "file", "tool_result")
DEFINITION_FIELDS: Final = ("columns", *SOURCES)
FILE_FIELDS: Final = ("file_id", "sheet", "fields")
RESULT_FIELDS: Final = ("tool_use_id", "tool", "items", "fields")
PATH_RULE: Final = (
    "A field path names keys separated by dots, and list positions as numbers counted "
    "from 0 (for example 'title', 'metadata.author' or 'authors.0.name'). No wildcards, "
    "filters or expressions."
)
# The reserved shape of a buttons column, for the later version that draws it: the
# column carries "buttons", a list of button definitions; its cells hold no data, and
# each button takes its values from other columns of the row (hidden ones included).
BUTTONS_RESERVED: Final[dict[str, Any]] = {
    "type": "buttons",
    "column_field": "buttons",
    "cells": "none: a buttons column's cells hold no data (null in inline rows)",
    "row_values": "each button takes its arguments from other columns of its row by name",
    "available": False,
}


@dataclass(frozen=True)
class Limits:
    """How much one table may hold. Past a limit a definition is refused with a message
    saying what to change; text cells are cut to :attr:`cell_text` characters."""

    rows: int = 5000
    columns: int = 30
    column_name: int = 80
    cell_text: int = 1000
    tags_per_cell: int = 20
    tag_text: int = 60
    caption: int = 500
    unit: int = 12
    decimals_max: int = 6
    path_depth: int = 8
    path_segment: int = 100
    page_size: int = 50
    page_size_max: int = 200
    stored_bytes: int = 8 * 1024 * 1024


LIMITS: Final = Limits()


def describe() -> dict[str, Any]:
    """The whole vocabulary as data: fields, cell types with their format keys, the
    source forms, the reserved buttons shape and the limits."""
    return {
        "fields": list(DEFINITION_FIELDS),
        "column_fields": list(COLUMN_FIELDS),
        "cell_types": {
            name: {"summary": TYPE_SUMMARIES[name], "format": list(FORMATS[name])}
            for name in CELL_TYPES
        },
        "date_styles": list(DATE_STYLES),
        "sources": {
            "rows": "inline: a list of rows, each a list of cells in column order",
            "file": list(FILE_FIELDS),
            "tool_result": list(RESULT_FIELDS),
        },
        "path_rule": PATH_RULE,
        "buttons": dict(BUTTONS_RESERVED),
        "limits": asdict(LIMITS),
    }
