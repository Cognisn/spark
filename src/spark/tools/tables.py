"""create_table: a table the model defines and SPARK fills and draws (TB2, TB3).

The model passes a short title, a SPARK table definition (:mod:`spark.tables.schema`)
and an optional caption. SPARK checks the definition, fills the rows itself (inline, from
a CSV or Excel file of the conversation, or from an earlier tool result of the same
conversation through closed field paths), snapshots them, and stores the table as a
file in the sender's area (kind ``table``, under the quota). The result names the table
and its file id, says which columns lost values, then carries its card on a line of its
own (the document preview's card line, kind ``table``), which the chat page draws as
the table itself with server-side paging, sort, filter and export.

A definition SPARK cannot draw is refused with a message that says what to change.
The tool belongs to the documents category.
"""

from __future__ import annotations

from typing import Any, Final

from spark.database import files as files_db
from spark.files.store import UploadTooLarge
from spark.files.titles import TitleRefused, require_title
from spark.preview.service import Card, card_line
from spark.tables.artefact import TABLE_MIME, new_table, table_document
from spark.tables.schema import CELL_TYPES, DATE_STYLES, LIMITS, PATH_RULE
from spark.tables.snapshot import fill
from spark.tables.validate import TableRefused, validate
from spark.tools.charts import TITLE_DESCRIPTION, store_artefact, turn_context

__all__ = ["TOOL_NAME", "execute", "get_tools", "result_text"]

TOOL_NAME: Final = "create_table"
# The cell types the model may use now; "buttons" is reserved (spark.tables.schema).
_OFFERED_TYPES: Final = [t for t in CELL_TYPES if t != "buttons"]

_TOOL: Final[dict[str, Any]] = {
    "name": TOOL_NAME,
    "description": (
        "Show tabular results as a SPARK table in the conversation: every column can be "
        "sorted and filtered, and the table can be opened full size and downloaded as CSV "
        "or Excel. SPARK checks the definition and draws it, so never write HTML, Markdown "
        "tables or code for it. Give the columns (name and cell type: "
        f"{', '.join(_OFFERED_TYPES)}; hidden columns keep ids out of sight) and the rows "
        "in one of: rows (inline), file (a CSV or Excel file in this conversation by "
        "file_id), or tool_result (an earlier tool result of this conversation, named by "
        "tool_use_id or tool, with field paths per column; SPARK reads the values itself, "
        "so never retype a result's rows). Every member of the conversation sees it. Use "
        "get_tool_documentation('create_table') for every field, format and limit."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": TITLE_DESCRIPTION},
            "definition": {
                "type": "object",
                "description": (
                    "The table definition: columns, and exactly one of rows, file or "
                    "tool_result."
                ),
                "properties": {
                    "columns": {
                        "type": "array",
                        "description": f"At most {LIMITS.columns} columns, in order.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string", "description": "Column heading."},
                                "type": {"type": "string", "enum": _OFFERED_TYPES},
                                "format": {
                                    "type": "object",
                                    "description": (
                                        "number: decimals (0 to 6), unit, unit_before, "
                                        "thousands; date and datetime: style ("
                                        f"{', '.join(DATE_STYLES)}). Other types take none."
                                    ),
                                },
                                "hidden": {
                                    "type": "boolean",
                                    "description": (
                                        "Never shown and left out of downloads unless chosen "
                                        "(for ids)."
                                    ),
                                },
                            },
                            "required": ["name", "type"],
                        },
                    },
                    "rows": {
                        "type": "array",
                        "description": (
                            "Inline rows, each a list of cells in column order (a list of "
                            f"text for a tags cell). At most {LIMITS.rows:,} rows."
                        ),
                    },
                    "file": {
                        "type": "object",
                        "description": (
                            "{file_id, sheet (Excel only), fields: {column name: heading}}; "
                            "a column without a field takes the heading of its own name."
                        ),
                    },
                    "tool_result": {
                        "type": "object",
                        "description": (
                            "{tool_use_id or tool, items: path to the list of items "
                            "(empty when the result is the list), fields: {column name: "
                            "path}}; a column without a field takes the key of its own name. "
                            + PATH_RULE
                        ),
                    },
                },
                "required": ["columns"],
            },
            "caption": {
                "type": "string",
                "description": "Optional. One or two sentences shown under the table.",
            },
        },
        "required": ["title", "definition"],
    },
}


def get_tools() -> list[dict[str, Any]]:
    """The tool definition."""
    return [dict(_TOOL)]


def result_text(card: Card, rows: int, columns: int, notes: list[str], cut: bool) -> str:
    """The sentences for the model, then the card line for the page (in a conversation)."""
    sentence = (
        f'Table "{card.title}" is drawn in the conversation as file {card.file_id} with '
        f"{rows:,} rows and {columns} columns; every member of the conversation can sort, "
        "filter, open it full size and download it."
    )
    lines = [sentence]
    lines.extend(f"Note: {n}." for n in notes)
    if cut:
        lines.append(
            f"Note: text longer than {LIMITS.cell_text:,} characters was cut short, and "
            f"tags past {LIMITS.tags_per_cell} a cell were left out."
        )
    if card.conversation_id:
        lines.append(card_line(card))
    return "\n".join(lines)


def _lost_note(kind: str) -> str:
    return {
        "number": "not a number",
        "date": "not a date (YYYY-MM-DD)",
        "datetime": "not a date and time (ISO 8601)",
        "boolean": "not yes or no",
        "tags": "not a tag",
    }.get(kind, "not readable")


def execute(tool_input: dict[str, Any], config: dict[str, Any]) -> tuple[str, bool]:
    """Make the table for the turn's sender; returns (text, is_error).

    Raises :class:`~spark.files.scope.ToolScopeUnavailable` without a user or a bridge
    and :class:`~spark.files.area.FileAreaNotConfigured` without storage.
    """
    user, db, conversation_id = turn_context(config, TOOL_NAME)
    try:
        title = require_title(tool_input.get("title"))
        spec = validate(tool_input.get("definition"))
        snapshot = fill(db, user, conversation_id, spec)
        table = new_table(
            title, tool_input.get("caption"), spec.columns, snapshot.rows, snapshot.source
        )
        raw = table_document(table)
        card = store_artefact(
            db,
            user,
            conversation_id,
            raw,
            title=table.title,
            kind="table",
            mime=TABLE_MIME,
            suffix=".table.json",
        )
    except (TableRefused, TitleRefused) as refused:
        return f"The table was not made: {refused}", True
    except (UploadTooLarge, files_db.QuotaExceeded) as exc:
        return f"The table was not saved: {exc}", True
    kinds = {c.name: c.type for c in spec.columns}
    notes = []
    for name, count in snapshot.lost.items():
        verb = "value was" if count == 1 else "values were"
        left = "is" if count == 1 else "are"
        notes.append(f"{name}: {count} {verb} {_lost_note(kinds[name])} and {left} left empty")
    return result_text(card, len(snapshot.rows), len(spec.columns), notes, snapshot.cut), False
