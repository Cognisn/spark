"""A stored table with buttons: kept, read back, paged and exported (no database).

* The stored table keeps the button set's id, each row's button ids and the checked
  table-level buttons, and reads back with them; a damaged buttons cell reads back as
  no buttons rather than as text.
* A buttons column cannot be sorted or filtered; paging, sorting and filtering keep each
  row's own button ids with it (the row binding).
* Downloads leave a buttons column out, unless its ``export`` is ``state``: then the
  cell holds the text the caller gives for that row (the labels of its toggles that are
  on), never a button id.
"""

from __future__ import annotations

import csv
import io
import json
from typing import Any

import pytest

from spark.tables.artefact import new_table, read_artefact, table_document
from spark.tables.export import csv_bytes, headings, xlsx_bytes
from spark.tables.snapshot import coerce_rows
from spark.tables.validate import validate
from spark.tables.view import Query, ViewRefused, matching, page_payload, parse_query

TOGGLE = {"kind": "toggle", "label": "Relevant"}
OPEN = {"kind": "open", "label": "Open"}
TAG_ALL = {
    "kind": "action",
    "label": "Tag",
    "call": {"tool": "update_document_tags", "arguments": {"document_ids": {"$column": "Id"}}},
    "targets": "document_ids",
}


def ids(n: int) -> list[str]:
    return [f"open{n:04d}AbCdEfGhIjKl", f"tggl{n:04d}AbCdEfGhIjKl"]


def table(export: str = "omit") -> Any:
    columns = [
        {"name": "Title", "type": "text"},
        {"name": "Tags", "type": "tags"},
        {"name": "Id", "type": "text", "hidden": True},
        {
            "name": "Code",
            "type": "buttons",
            "buttons": [OPEN, TOGGLE],
            "export": export,
            "tags_column": "Tags",
        },
    ]
    rows = [[f"Doc {n}", ["draft"] if n % 2 else [], f"doc-{n}", ids(n)] for n in (3, 1, 2)]
    spec = validate({"columns": columns, "rows": rows, "table_buttons": [TAG_ALL]})
    coerced, _, _ = coerce_rows(spec.columns, rows)
    return new_table(
        "Coding",
        "",
        spec.columns,
        coerced,
        {"kind": "rows"},
        buttons_set="SetAbCdEfGhIjKlMnOpQrSt",
        table_buttons=spec.table_buttons,
    )


class TestStored:
    def test_round_trip(self) -> None:
        stored = table()
        raw = table_document(stored)
        body = json.loads(raw)
        assert body["buttons_set"] == "SetAbCdEfGhIjKlMnOpQrSt"
        assert body["columns"][3]["buttons"] == [OPEN, TOGGLE]
        assert body["rows"][0][3] == ids(3)
        back = read_artefact(raw)
        assert back.buttons_set == "SetAbCdEfGhIjKlMnOpQrSt"
        assert back.rows == stored.rows
        assert back.table_buttons[0]["label"] == "Tag"
        assert back.table_buttons[0]["scopes"] == ["selected", "view", "all"]
        assert back.columns[3].export == "omit" and back.columns[3].tags_column == "Tags"

    def test_a_damaged_buttons_cell_has_no_buttons(self) -> None:
        body = json.loads(table_document(table()))
        body["rows"][0][3] = ["<script>x</script>", "short"]
        back = read_artefact(json.dumps(body).encode())
        assert back.rows[0][3] == []

    def test_a_table_without_buttons_reads_as_before(self) -> None:
        spec = validate({"columns": [{"name": "A", "type": "text"}], "rows": [["x"]]})
        plain = new_table("Plain", "", spec.columns, (("x",),), {"kind": "rows"})
        body = json.loads(table_document(plain))
        assert "buttons_set" not in body and "table_buttons" not in body
        back = read_artefact(table_document(plain))
        assert back.buttons_set is None and back.table_buttons == ()


class TestView:
    def test_a_buttons_column_is_neither_sorted_nor_filtered(self) -> None:
        stored = table()
        with pytest.raises(ViewRefused, match="buttons column cannot be sorted or filtered"):
            parse_query(stored, {"sort": "c3"})
        with pytest.raises(ViewRefused, match="buttons column cannot be sorted or filtered"):
            parse_query(stored, {"filters": json.dumps({"c3": {"contains": "x"}})})

    @pytest.mark.parametrize(
        ("params", "order"),
        [
            ({}, [3, 1, 2]),
            ({"sort": "c0"}, [1, 2, 3]),
            ({"sort": "c0", "dir": "desc"}, [3, 2, 1]),
            ({"filters": json.dumps({"c1": {"includes": "draft"}})}, [3, 1]),
            ({"size": "1", "page": "2"}, [1]),
            ({"size": "1", "page": "3", "sort": "c0", "dir": "desc"}, [1]),
        ],
    )
    def test_each_row_keeps_its_own_buttons(self, params: dict[str, str], order: list[int]) -> None:
        stored = table()
        body = page_payload(stored, parse_query(stored, params))
        shown = [row["cells"][0] for row in body["rows"]]
        assert shown == [f"Doc {n}" for n in order]
        for row, n in zip(body["rows"], order, strict=True):
            assert row["cells"][2] == ids(n)
            assert stored.rows[row["row"]][3] == ids(n)


class TestExport:
    def rows(self, data: bytes) -> list[list[str]]:
        return list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))

    def test_a_buttons_column_is_left_out(self) -> None:
        stored = table()
        assert headings(stored, include_hidden=True) == ["Title", "Tags", "Id"]
        out = self.rows(csv_bytes(stored, matching(stored, Query()), include_hidden=False))
        assert out[0] == ["Title", "Tags"]
        assert "AbCdEf" not in str(out)

    def test_state_as_text_where_the_definition_says_so(self) -> None:
        stored = table("state")
        states = {0: {"c3": "Relevant"}, 2: {"c3": ""}}
        assert headings(stored, include_hidden=False) == ["Title", "Tags", "Code"]
        out = self.rows(csv_bytes(stored, [0, 1, 2], include_hidden=False, states=states))
        assert out == [
            ["Title", "Tags", "Code"],
            ["Doc 3", "draft", "Relevant"],
            ["Doc 1", "draft", ""],
            ["Doc 2", "", ""],
        ]
        assert "AbCdEf" not in str(out)

    def test_excel_too(self) -> None:
        from openpyxl import load_workbook

        stored = table("state")
        data = xlsx_bytes(stored, [0, 1], include_hidden=False, states={0: {"c3": "=Relevant"}})
        sheet = load_workbook(io.BytesIO(data)).active
        assert sheet is not None
        values = [[c.value for c in row] for row in sheet.iter_rows()]
        assert values[0] == ["Title", "Tags", "Code"]
        assert values[1] == ["Doc 3", "draft", "=Relevant"]
        assert sheet.cell(row=2, column=3).data_type == "s"
        assert values[2][2] is None
