"""The table definition (spark.tables.schema and spark.tables.validate), with no database.

* The schema is data: every cell type with its format keys, the three source forms, the
  path rule, the buttons shape and the limits (the coverage test in the tables skill
  reads it).
* A good definition of every source form is accepted and normalised: column keys by
  position, formats kept, field paths split into keys and list positions.
* Every rule refuses with a message the model can act on, naming what is allowed.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from spark.tables import schema
from spark.tables.validate import (
    Definition,
    FileSource,
    InlineRows,
    ResultSource,
    TableRefused,
    parse_path,
    validate,
)

COLUMNS: list[dict[str, Any]] = [
    {"name": "Title", "type": "text"},
    {"name": "Score", "type": "number", "format": {"decimals": 1, "unit": "%"}},
    {"name": "Published", "type": "date", "format": {"style": "long"}},
    {"name": "Seen", "type": "datetime"},
    {"name": "Reviewed", "type": "boolean"},
    {"name": "Tags", "type": "tags"},
    {"name": "Id", "type": "text", "hidden": True},
]
ROW = ["Report", 91.5, "2026-11-30", "2026-11-30T09:15:00Z", True, ["a", "b"], "doc-1"]
INLINE = {"columns": COLUMNS, "rows": [ROW]}


def good(**changes: Any) -> dict[str, Any]:
    out = copy.deepcopy(INLINE)
    out.update(changes)
    return out


def refused(definition: Any) -> str:
    with pytest.raises(TableRefused) as caught:
        validate(definition)
    return str(caught.value)


class TestSchema:
    def test_describe_is_the_whole_vocabulary(self) -> None:
        described = schema.describe()
        assert list(described["cell_types"]) == [
            "text",
            "number",
            "date",
            "datetime",
            "boolean",
            "tags",
            "buttons",
        ]
        assert described["cell_types"]["number"]["format"] == [
            "decimals",
            "unit",
            "unit_before",
            "thousands",
        ]
        assert described["fields"] == ["columns", "rows", "file", "tool_result", "table_buttons"]
        assert described["sources"]["tool_result"] == ["tool_use_id", "tool", "items", "fields"]
        assert described["buttons"]["available"] is True
        assert described["buttons"]["column_fields"] == ["buttons", "export", "tags_column"]
        assert described["buttons"]["table_buttons"]["scopes"] == ["selected", "view", "all"]
        assert described["limits"]["rows"] == 5000
        assert described["limits"]["page_size_max"] == 200

    def test_no_link_cell_type(self) -> None:
        assert not {"link", "url", "html", "markdown"} & set(schema.CELL_TYPES)


class TestGood:
    def test_inline(self) -> None:
        spec = validate(good())
        assert isinstance(spec, Definition) and isinstance(spec.source, InlineRows)
        assert [c.key for c in spec.columns] == [f"c{i}" for i in range(7)]
        assert spec.columns[1].format == {"decimals": 1, "unit": "%"}
        assert spec.columns[6].hidden is True and spec.columns[0].hidden is False
        assert spec.source.rows == (tuple(ROW),)

    def test_file(self) -> None:
        spec = validate(
            {
                "columns": COLUMNS[:2],
                "file": {"file_id": 12, "sheet": "Data", "fields": {"Score": "Mark"}},
            }
        )
        assert spec.source == FileSource(12, "Data", {"Score": "Mark"})

    def test_tool_result_by_id(self) -> None:
        spec = validate(
            {
                "columns": COLUMNS[:2],
                "tool_result": {
                    "tool_use_id": "toolu_01AbC-9",
                    "items": "results",
                    "fields": {"Title": "metadata.title", "Score": "scores.0"},
                },
            }
        )
        assert isinstance(spec.source, ResultSource)
        assert spec.source.tool_use_id == "toolu_01AbC-9" and spec.source.tool is None
        assert spec.source.items == ("results",)
        assert spec.source.fields == {"Title": ("metadata", "title"), "Score": ("scores", 0)}

    def test_tool_result_by_tool_name_and_root_list(self) -> None:
        spec = validate({"columns": COLUMNS[:1], "tool_result": {"tool": "search"}})
        assert isinstance(spec.source, ResultSource)
        assert spec.source.tool == "search" and spec.source.items == ()
        assert spec.source.fields == {}

    def test_paths(self) -> None:
        assert parse_path("a.b.0.c", "x") == ("a", "b", 0, "c")
        assert parse_path("dc:title", "x") == ("dc:title",)
        assert parse_path("@id", "x") == ("@id",)


@pytest.mark.parametrize(
    ("definition", "words"),
    [
        ("table", "definition must be an object"),
        (good(style="x"), "style is not a definition field; the fields are: columns, rows"),
        ({"rows": [ROW]}, "columns is required"),
        (good(columns=[]), "columns is required"),
        (good(columns="Title"), "columns is required"),
        (
            good(columns=[{"name": f"C{i}", "type": "text"} for i in range(31)], rows=[]),
            "at most 30 columns",
        ),
        (good(columns=["Title"]), "Column 1 must be an object"),
        (good(columns=[{"name": "A", "type": "text", "width": 3}]), "width is not a column field"),
        (good(columns=[{"type": "text"}]), "Column 1 needs a name"),
        (good(columns=[{"name": "  ", "type": "text"}]), "Column 1 needs a name"),
        (good(columns=[{"name": "x" * 81, "type": "text"}]), "longer than 80 characters"),
        (
            good(columns=[{"name": "A", "type": "text"}, {"name": "a", "type": "number"}]),
            "Two columns are named a;",
        ),
        (good(columns=[{"name": "A"}]), "type is one of: text, number, date, datetime"),
        (good(columns=[{"name": "A", "type": "link"}]), "type is one of: text, number"),
        (good(columns=[{"name": "A", "type": "html"}]), "there are no link or HTML cells"),
        (good(columns=[{"name": "A", "type": "buttons"}]), "a buttons column needs buttons"),
        (
            good(columns=[{"name": "A", "type": "text", "buttons": []}]),
            "buttons belongs to a buttons column only",
        ),
        (good(columns=[{"name": "A", "type": "text", "format": "bold"}]), "format must be an"),
        (
            good(columns=[{"name": "A", "type": "text", "format": {"decimals": 2}}]),
            "a text column takes no format keys",
        ),
        (
            good(columns=[{"name": "A", "type": "number", "format": {"colour": "red"}}]),
            "number format keys are: decimals, unit, unit_before, thousands",
        ),
        (
            good(columns=[{"name": "A", "type": "number", "format": {"decimals": 7}}]),
            "decimals is a whole number from 0 to 6",
        ),
        (
            good(columns=[{"name": "A", "type": "number", "format": {"decimals": True}}]),
            "decimals is a whole number from 0 to 6",
        ),
        (
            good(columns=[{"name": "A", "type": "number", "format": {"unit": 5}}]),
            "unit is text of at most 12 characters",
        ),
        (
            good(columns=[{"name": "A", "type": "number", "format": {"unit": "x" * 13}}]),
            "unit is text of at most 12 characters",
        ),
        (
            good(columns=[{"name": "A", "type": "number", "format": {"unit_before": "yes"}}]),
            "unit_before is true or false",
        ),
        (
            good(columns=[{"name": "A", "type": "number", "format": {"thousands": 1}}]),
            "thousands is true or false",
        ),
        (
            good(columns=[{"name": "A", "type": "date", "format": {"style": "iso"}}]),
            "style is one of: short, medium, long",
        ),
        (good(columns=[{"name": "A", "type": "text", "hidden": "yes"}]), "hidden is true or"),
        (
            good(columns=[{"name": "A", "type": "text", "hidden": True}], rows=[["x"]]),
            "at least one column must be shown",
        ),
        ({"columns": COLUMNS}, "Give the rows in one of: rows, file, tool_result"),
        (good(file={"file_id": 1}), "only one of: rows, file, tool_result"),
        (good(rows="a,b"), "rows is a list of rows"),
        (good(rows=["a"]), "Row 1 must be a list of 7 cells"),
        (good(rows=[ROW[:3]]), "Row 1 has 3 cells; it needs 7"),
        (good(rows=[ROW] * 5001), "more than 5,000 rows"),
        (good(rows=[[{"a": 1}, *ROW[1:]]]), "Row 1, Title: a cell is text, a number"),
        (good(rows=[[["a"], *ROW[1:]]]), "Row 1, Title: a cell is text, a number"),
        (good(rows=[[*ROW[:5], [{"x": 1}], ROW[6]]]), "Row 1, Tags: tags are a list of text"),
        ({"columns": COLUMNS, "file": 3}, "file is an object"),
        ({"columns": COLUMNS, "file": {"file_id": 1, "url": "x"}}, "url is not a file field"),
        ({"columns": COLUMNS, "file": {"file_id": "1"}}, "file_id is the file's number"),
        ({"columns": COLUMNS, "file": {"file_id": 0}}, "file_id is the file's number"),
        ({"columns": COLUMNS, "file": {"file_id": 1, "sheet": 2}}, "sheet is the name"),
        ({"columns": COLUMNS, "file": {"file_id": 1, "fields": []}}, "fields is an object"),
        (
            {"columns": COLUMNS, "file": {"file_id": 1, "fields": {"Nope": "x"}}},
            "fields names Nope, which is not a column",
        ),
        (
            {"columns": COLUMNS, "file": {"file_id": 1, "fields": {"Title": 3}}},
            "fields.Title must be text",
        ),
        ({"columns": COLUMNS, "tool_result": "toolu_1"}, "tool_result is an object"),
        (
            {"columns": COLUMNS, "tool_result": {"tool": "a", "code": "x"}},
            "code is not a tool_result field",
        ),
        ({"columns": COLUMNS, "tool_result": {}}, "Name the result by tool_use_id or by tool"),
        (
            {"columns": COLUMNS, "tool_result": {"tool": "a", "tool_use_id": "b"}},
            "Name the result by tool_use_id or by tool, not both",
        ),
        (
            {"columns": COLUMNS, "tool_result": {"tool_use_id": "a b<"}},
            "tool_use_id is the id of an earlier tool call",
        ),
        ({"columns": COLUMNS, "tool_result": {"tool": 7}}, "tool is the name of a tool"),
        ({"columns": COLUMNS, "tool_result": {"tool": "a", "items": 3}}, "items is a field path"),
        (
            {"columns": COLUMNS, "tool_result": {"tool": "a", "fields": ["title"]}},
            "tool_result.fields is an object",
        ),
        (
            {"columns": COLUMNS, "tool_result": {"tool": "a", "items": "results.*"}},
            "No wildcards, filters or expressions",
        ),
        (
            {"columns": COLUMNS, "tool_result": {"tool": "a", "items": "a..b"}},
            "No wildcards, filters or expressions",
        ),
        (
            {"columns": COLUMNS, "tool_result": {"tool": "a", "items": "a[0]"}},
            "No wildcards, filters or expressions",
        ),
        (
            {"columns": COLUMNS, "tool_result": {"tool": "a", "items": "y" * 101}},
            "No wildcards, filters or expressions",
        ),
        (
            {"columns": COLUMNS, "tool_result": {"tool": "a", "items": "results.title "}},
            "No wildcards, filters or expressions",
        ),
        (
            {"columns": COLUMNS, "tool_result": {"tool": "a", "items": "x.len()"}},
            "No wildcards, filters or expressions",
        ),
        (
            {"columns": COLUMNS, "tool_result": {"tool": "a", "items": ".".join("a" * 9)}},
            "at most 8 parts",
        ),
        (
            {"columns": COLUMNS, "tool_result": {"tool": "a", "fields": {"Title": "$.title"}}},
            "No wildcards, filters or expressions",
        ),
        (
            {"columns": COLUMNS, "tool_result": {"tool": "a", "fields": {"Gone": "x"}}},
            "fields names Gone, which is not a column",
        ),
    ],
)
def test_refusals(definition: Any, words: str) -> None:
    assert words in refused(definition)


def test_refusal_names_are_plain_text() -> None:
    message = refused(good(columns=[{"name": "<b>A</b>", "type": "link"}]))
    assert "<" not in message and ">" not in message
