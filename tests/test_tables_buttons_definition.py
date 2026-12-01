"""The shape of buttons in a table definition (spark.tables.validate), with no database
and no tools (TB4, TB6, TB8).

* A buttons column holds a list of button definitions, its download choice (``export``)
  and the tags column its toggles refresh (``tags_column``); it is always shown, takes
  no format, and its cells hold no data (null in inline rows).
* ``table_buttons`` are action buttons over several rows, each with a label, one call,
  the argument it ``targets`` and the scopes it allows.
* What is stored keeps only each button's kind and label, so the saved calls stay in the
  buttons store; a stored table reads back with its buttons cells as button ids.
* Every rule refuses with a message the model can act on.

The tools a button may run are checked later, through the buttons validator
(tests/test_tables_buttons.py).
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from spark.tables.cells import coerce
from spark.tables.validate import InlineRows, TableRefused, validate

TOGGLE = {
    "kind": "toggle",
    "label": "Relevant",
    "list": {
        "read": {"tool": "get_document_tags", "arguments": {"document_id": {"$column": "Id"}}},
        "path": ["tags"],
        "value": "relevant",
        "write": {
            "tool": "update_document_tags",
            "arguments": {"document_id": {"$column": "Id"}},
            "list_argument": "tags",
        },
    },
}
OPEN = {
    "kind": "open",
    "label": "Open PDF",
    "call": {"tool": "get_document_binary", "arguments": {"document_id": {"$column": "Id"}}},
    "link_path": ["url"],
}
TAG_ALL = {
    "kind": "action",
    "label": "Tag as reviewed",
    "call": {
        "tool": "update_document_tags",
        "arguments": {"document_ids": {"$column": "Id"}, "tags": ["reviewed"]},
    },
    "targets": "document_ids",
}
COLUMNS: list[dict[str, Any]] = [
    {"name": "Title", "type": "text"},
    {"name": "Tags", "type": "tags"},
    {"name": "Id", "type": "text", "hidden": True},
    {
        "name": "Code",
        "type": "buttons",
        "buttons": [OPEN, TOGGLE],
        "export": "state",
        "tags_column": "Tags",
    },
]
DEFINITION: dict[str, Any] = {
    "columns": COLUMNS,
    "rows": [["Report", ["draft"], "doc-1", None], ["Memo", [], "doc-2", None]],
    "table_buttons": [TAG_ALL],
}


def good(**changes: Any) -> dict[str, Any]:
    out = copy.deepcopy(DEFINITION)
    out.update(changes)
    return out


def with_column(**changes: Any) -> dict[str, Any]:
    out = good()
    column = dict(out["columns"][3])
    column.update(changes)
    for key in [k for k, v in changes.items() if v is None]:
        column.pop(key)
    out["columns"][3] = column
    return out


def refused(definition: Any) -> str:
    with pytest.raises(TableRefused) as caught:
        validate(definition)
    return str(caught.value)


class TestGood:
    def test_a_buttons_column_and_table_buttons(self) -> None:
        spec = validate(good())
        code = spec.columns[3]
        assert code.type == "buttons" and code.key == "c3" and not code.hidden
        assert code.export == "state" and code.tags_column == "Tags"
        assert [b["label"] for b in code.buttons] == ["Open PDF", "Relevant"]
        assert spec.table_buttons[0]["label"] == "Tag as reviewed"
        assert isinstance(spec.source, InlineRows)
        assert spec.source.rows[0][3] is None

    def test_defaults(self) -> None:
        spec = validate(with_column(export=None, tags_column=None))
        assert spec.columns[3].export == "omit" and spec.columns[3].tags_column is None
        assert validate(good(table_buttons=[])).table_buttons == ()

    def test_stored_keeps_only_kind_and_label(self) -> None:
        stored = validate(good()).columns[3].stored()
        assert stored == {
            "name": "Code",
            "type": "buttons",
            "buttons": [
                {"kind": "open", "label": "Open PDF"},
                {"kind": "toggle", "label": "Relevant"},
            ],
            "export": "state",
            "tags_column": "Tags",
        }
        assert "arguments" not in str(stored)
        # The stored form reads back as a column definition.
        again = validate({"columns": [COLUMNS[1], stored], "rows": [[[], ["A" * 32]]]})
        assert again.columns[1].buttons == ({"kind": "open", "label": "Open PDF"},) + (
            {"kind": "toggle", "label": "Relevant"},
        )

    def test_a_buttons_cell_reads_back_as_button_ids(self) -> None:
        ids = ["AbCdEfGhIjKlMnOpQrStUvWx", "Zy_-0123456789abcdefghij"]
        assert coerce("buttons", ids).value == ids
        assert coerce("buttons", None).value == []
        assert coerce("buttons", ["short", "<b>x</b>" * 4, 5]).value == []
        assert coerce("buttons", "AbCdEfGhIjKlMnOpQrStUvWx").value == []


@pytest.mark.parametrize(
    ("definition", "words"),
    [
        (with_column(buttons=None), "a buttons column needs buttons"),
        (with_column(buttons=[]), "a buttons column needs buttons"),
        (with_column(buttons="Open"), "a buttons column needs buttons"),
        (with_column(buttons=[OPEN] * 13), "at most 12 buttons a cell"),
        (with_column(buttons=["Open"]), "Code, button 1 must be an object with a kind"),
        (with_column(buttons=[{"label": "x"}]), "Code, button 1 must be an object with a kind"),
        (with_column(buttons=[{"kind": "reply", "label": "x"}]), "kind is one of: action"),
        (with_column(hidden=True), "a buttons column is always shown"),
        (with_column(format={"style": "long"}), "a buttons column takes no format keys"),
        (with_column(export="csv"), "export is one of: omit, state"),
        (with_column(tags_column="Title"), "tags_column names a tags column"),
        (with_column(tags_column="Nothing"), "tags_column names a tags column"),
        (
            good(columns=[{**COLUMNS[0], "export": "state"}, *COLUMNS[1:]]),
            "export belongs to a buttons column only",
        ),
        (
            good(columns=[{**COLUMNS[0], "tags_column": "Tags"}, *COLUMNS[1:]]),
            "tags_column belongs to a buttons column only",
        ),
        (
            good(rows=[["Report", [], "doc-1", "Open"]]),
            "Row 1, Code: a buttons cell holds no data; write null",
        ),
        (good(table_buttons="Tag"), "table_buttons is a list of at most 6 buttons"),
        (good(table_buttons=[TAG_ALL] * 7), "table_buttons is a list of at most 6 buttons"),
        (good(table_buttons=["Tag"]), "Table button 1 must be an object"),
        (good(table_buttons=[{**TAG_ALL, "on": {}}]), "on is not a table button field"),
        (good(table_buttons=[{**TAG_ALL, "kind": "toggle"}]), "Table button 1: kind is action"),
        (good(table_buttons=[{**TAG_ALL, "label": ""}]), "Table button 1 needs a label"),
        (good(table_buttons=[{**TAG_ALL, "targets": None}]), "Table button 1 needs targets"),
        (
            good(table_buttons=[{**TAG_ALL, "scopes": ["page"]}]),
            "scopes is a list of: selected, view, all",
        ),
        (good(table_buttons=[{**TAG_ALL, "scopes": []}]), "scopes is a list of: selected"),
    ],
)
def test_refusals(definition: Any, words: str) -> None:
    assert words in refused(definition)


def test_a_source_field_cannot_fill_a_buttons_column() -> None:
    assert "Code is a buttons column; it is not filled from" in refused(
        {"columns": COLUMNS, "tool_result": {"tool": "search", "fields": {"Code": "x"}}}
    )
    assert "Code is a buttons column; it is not filled from" in refused(
        {"columns": COLUMNS, "file": {"file_id": 3, "fields": {"Code": "x"}}}
    )
