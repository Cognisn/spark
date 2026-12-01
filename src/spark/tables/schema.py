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

A ``buttons`` column (TB4, TB6) holds no data: its ``buttons`` are SPARK button
definitions (the ``add_buttons`` vocabulary, :mod:`spark.buttons.definition`) whose
arguments take values from other columns of the row with ``{"$column": "<name>"}``,
hidden columns included. SPARK saves one set of buttons per row when the table is made
(:mod:`spark.tables.buttons`). ``table_buttons`` are action buttons over several rows
(TB8): the argument named by ``targets`` is ``{"$column": "<name>"}`` and is filled
with that column's values from the rows chosen when clicked (:data:`SCOPES`).

SPARK checks every field (:mod:`spark.tables.validate`), fills and snapshots the rows
itself (:mod:`spark.tables.snapshot`) and draws the table. This module is the single
reference for what a definition may hold: the tables skill documents each field, cell
type, format key and limit here, and a coverage test reads :func:`describe`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Final

__all__ = [
    "BUTTON_EXPORTS",
    "BUTTONS",
    "CELL_TYPES",
    "COLUMN_FIELDS",
    "DATE_STYLES",
    "DEFINITION_FIELDS",
    "FILE_FIELDS",
    "FORMATS",
    "LIMITS",
    "PATH_RULE",
    "RESULT_FIELDS",
    "SCOPES",
    "SOURCES",
    "TABLE_BUTTON_FIELDS",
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
    "buttons": (
        "Buttons that act on the row: action, toggle and open buttons (one or more a "
        "cell), taking values from other columns of the row, hidden ones included."
    ),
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
COLUMN_FIELDS: Final = ("name", "type", "format", "hidden", "buttons", "export", "tags_column")
SOURCES: Final = ("rows", "file", "tool_result")
DEFINITION_FIELDS: Final = ("columns", *SOURCES, "table_buttons")
# What a download writes for a buttons column: nothing, or the labels of its toggles
# that are on for the person downloading.
BUTTON_EXPORTS: Final = ("omit", "state")
# The rows a table-level button acts on: the rows the person ticked, the current view
# (the filters and sort, every page) or every row.
SCOPES: Final = ("selected", "view", "all")
TABLE_BUTTON_FIELDS: Final = ("kind", "label", "call", "targets", "scopes")
FILE_FIELDS: Final = ("file_id", "sheet", "fields")
RESULT_FIELDS: Final = ("tool_use_id", "tool", "items", "fields")
PATH_RULE: Final = (
    "A field path names keys separated by dots, and list positions as numbers counted "
    "from 0 (for example 'title', 'metadata.author' or 'authors.0.name'). No wildcards, "
    "filters or expressions."
)
# The shape of a buttons column and of table-level buttons, for the skill and the tool.
BUTTONS: Final[dict[str, Any]] = {
    "type": "buttons",
    "column_fields": ["buttons", "export", "tags_column"],
    "cells": "none: a buttons column's cells hold no data (null in inline rows)",
    "row_values": (
        'an argument {"$column": "<name>"} takes the value of that column in the '
        "button's row, hidden columns included; a row without a value has no button"
    ),
    "kinds": ["action", "toggle", "open"],
    "export": list(BUTTON_EXPORTS),
    "tags_column": (
        "a shown tags column that shows the list the column's toggles read, refreshed " "with them"
    ),
    "table_buttons": {
        "fields": list(TABLE_BUTTON_FIELDS),
        "kind": "action",
        "targets": (
            'the argument whose value is {"$column": "<name>"}: the list of that '
            "column's values from the rows chosen"
        ),
        "scopes": list(SCOPES),
    },
    "available": True,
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
    button_rows: int = 500
    buttons_per_cell: int = 12
    buttons_total: int = 3000
    table_buttons: int = 6
    bulk_rows: int = 500


LIMITS: Final = Limits()


def describe() -> dict[str, Any]:
    """The whole vocabulary as data: fields, cell types with their format keys, the
    source forms, the buttons shape and the limits."""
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
        "buttons": dict(BUTTONS),
        "limits": asdict(LIMITS),
    }
