"""A stored table, its server-side view and its exports, with no database.

* The stored document holds the title, caption, columns, rows and source; reading it
  back checks it again, and a damaged file is refused rather than drawn.
* Sort and filter run over every row on the server, per cell type; empty cells sort
  last in both directions; paging clamps to the last page; hidden columns never reach
  the page.
* A bad query is refused with what is allowed.
* CSV and Excel exports of the current view or all rows, hidden columns only when
  chosen; no cell a spreadsheet would run as a formula, in CSV or Excel.
"""

from __future__ import annotations

import csv
import io
import json
from typing import Any

import pytest

from spark.tables.artefact import (
    TABLE_FORMAT,
    StoredTable,
    new_table,
    read_artefact,
    table_document,
)
from spark.tables.export import csv_bytes, export_name, xlsx_bytes
from spark.tables.snapshot import coerce_rows
from spark.tables.validate import TableRefused, validate
from spark.tables.view import ViewRefused, matching, page_payload, parse_query

HOSTILE = '<img src=x onerror="window.__pwned=1">'
COLUMNS: list[dict[str, Any]] = [
    {"name": "Title", "type": "text"},
    {"name": "Score", "type": "number", "format": {"decimals": 1, "unit": "%"}},
    {"name": "Published", "type": "date"},
    {"name": "Seen", "type": "datetime"},
    {"name": "Reviewed", "type": "boolean"},
    {"name": "Tags", "type": "tags"},
    {"name": "Id", "type": "text", "hidden": True},
]
ROWS: list[list[Any]] = [
    ["beta", 20, "2026-02-01", "2026-02-01T10:00:00Z", True, ["red"], "id-0"],
    ["Alpha", 5.5, "2026-01-15", "2026-01-15T23:30:00Z", False, ["blue", "red"], "id-1"],
    [HOSTILE, None, None, None, None, [], "id-2"],
    [
        '=HYPERLINK("http://example.com")',
        -3,
        "2025-12-31",
        "2025-12-31T00:00:00Z",
        True,
        ["+x"],
        "id-3",
    ],
    ["gamma", 100, "2026-03-01", "2026-03-01T08:00:00Z", False, ["green"], "-id-4"],
]


def table(rows: list[list[Any]] | None = None) -> StoredTable:
    spec = validate({"columns": COLUMNS, "rows": rows if rows is not None else ROWS})
    coerced, _, _ = coerce_rows(spec.columns, [list(r) for r in (rows or ROWS)])
    return new_table("Reading <list>", "Five documents.", spec.columns, coerced, {"kind": "rows"})


def query(**params: str) -> Any:
    return parse_query(table(), params)


def order(params: dict[str, str]) -> list[int]:
    t = table()
    return matching(t, parse_query(t, params))


class TestArtefact:
    def test_round_trip(self) -> None:
        raw = table_document(table())
        body = json.loads(raw)
        assert body["format"] == TABLE_FORMAT
        assert body["title"] == "Reading ＜list＞" and body["caption"] == "Five documents."
        assert body["columns"][6] == {"name": "Id", "type": "text", "hidden": True}
        assert body["source"] == {"kind": "rows"}
        again = read_artefact(raw)
        assert again.rows == table().rows and again.title == "Reading ＜list＞"

    @pytest.mark.parametrize(
        "damage",
        [
            b"not json",
            json.dumps({"format": "spark-chart/1"}).encode(),
            json.dumps(
                {"format": TABLE_FORMAT, "columns": [{"name": "A", "type": "link"}], "rows": []}
            ).encode(),
            json.dumps(
                {
                    "format": TABLE_FORMAT,
                    "columns": [{"name": "A", "type": "text"}],
                    "rows": [[1, 2]],
                }
            ).encode(),
        ],
    )
    def test_a_damaged_file_is_refused(self, damage: bytes) -> None:
        with pytest.raises(TableRefused):
            read_artefact(damage)

    def test_the_stored_document_is_limited(self) -> None:
        big = [["x" * 1000] * 7 for _ in range(4500)]
        with pytest.raises(TableRefused, match="too large to keep"):
            table_document(table(big))


class TestSortAndFilter:
    def test_default_order_is_the_snapshot(self) -> None:
        assert order({}) == [0, 1, 2, 3, 4]

    @pytest.mark.parametrize(
        ("key", "ascending", "descending"),
        [
            # Casefolded text: "<img" and "=hyp" sort before letters.
            ("c0", [2, 3, 1, 0, 4], [4, 0, 1, 3, 2]),
            ("c1", [3, 1, 0, 4, 2], [4, 0, 1, 3, 2]),
            ("c2", [3, 1, 0, 4, 2], [4, 0, 1, 3, 2]),
            ("c3", [3, 1, 0, 4, 2], [4, 0, 1, 3, 2]),
            # Ties keep the snapshot's order in both directions.
            ("c4", [1, 4, 0, 3, 2], [0, 3, 1, 4, 2]),
            ("c5", [3, 1, 4, 0, 2], [0, 4, 1, 3, 2]),
        ],
    )
    def test_sort_per_type_with_empties_last(
        self, key: str, ascending: list[int], descending: list[int]
    ) -> None:
        assert order({"sort": key, "dir": "asc"}) == ascending
        assert order({"sort": key}) == ascending
        assert order({"sort": key, "dir": "desc"}) == descending

    @pytest.mark.parametrize(
        ("filters", "expected"),
        [
            ({"c0": {"contains": "ALPHA"}}, [1]),
            ({"c0": {"contains": "onerror"}}, [2]),
            ({"c1": {"min": 0}}, [0, 1, 4]),
            ({"c1": {"min": 5.5, "max": 20}}, [0, 1]),
            ({"c2": {"from": "2026-01-01", "to": "2026-02-01"}}, [0, 1]),
            ({"c3": {"from": "2026-01-15T23:00:00Z"}}, [0, 1, 4]),
            ({"c3": {"to": "2026-01-15T13:30:00-10:00"}}, [1, 3]),
            ({"c4": {"is": True}}, [0, 3]),
            ({"c4": {"is": False}}, [1, 4]),
            ({"c5": {"includes": "RED"}}, [0, 1]),
            ({"c5": {"includes": "red"}, "c4": {"is": False}}, [1]),
        ],
    )
    def test_filters_per_type(self, filters: dict[str, Any], expected: list[int]) -> None:
        assert order({"filters": json.dumps(filters)}) == expected

    def test_filter_and_sort_together(self) -> None:
        params = {"filters": json.dumps({"c1": {"min": 0}}), "sort": "c1", "dir": "desc"}
        assert order(params) == [4, 0, 1]

    @pytest.mark.parametrize(
        ("params", "words"),
        [
            ({"page": "0"}, "page is a whole number from 1"),
            ({"page": "x"}, "page is a whole number from 1"),
            ({"size": "201"}, "size is a whole number from 1 to 200"),
            ({"sort": "c9"}, "sort names a column shown"),
            ({"sort": "c6"}, "sort names a column shown"),
            ({"sort": "c0", "dir": "up"}, "dir is asc or desc"),
            ({"filters": "{"}, "filters is a JSON object"),
            ({"filters": "[]"}, "filters is a JSON object"),
            ({"filters": json.dumps({"c6": {"contains": "id"}})}, "c6 is not a column shown"),
            ({"filters": json.dumps({"c0": {"min": 1}})}, "a text column filters by: contains"),
            ({"filters": json.dumps({"c1": {"min": "a"}})}, "min is a number"),
            ({"filters": json.dumps({"c2": {"from": "soon"}})}, "from is a date"),
            ({"filters": json.dumps({"c3": {"to": "x"}})}, "to is a date and time"),
            ({"filters": json.dumps({"c4": {"is": "yes"}})}, "is is true or false"),
            ({"filters": json.dumps({"c5": {"includes": 3}})}, "includes is text"),
            ({"filters": json.dumps({"c0": {"contains": "x" * 201}})}, "at most 200 characters"),
        ],
    )
    def test_bad_queries_are_refused(self, params: dict[str, str], words: str) -> None:
        with pytest.raises(ViewRefused) as caught:
            parse_query(table(), params)
        assert words in str(caught.value)


class TestPage:
    def test_page_payload_hides_hidden_columns(self) -> None:
        t = table()
        body = page_payload(t, parse_query(t, {"size": "2", "page": "2", "sort": "c1"}))
        assert [c["key"] for c in body["columns"]] == ["c0", "c1", "c2", "c3", "c4", "c5"]
        assert body["columns"][1] == {
            "key": "c1",
            "name": "Score",
            "type": "number",
            "format": {"decimals": 1, "unit": "%"},
        }
        assert body["total"] == 5 and body["matched"] == 5 and body["pages"] == 3
        assert body["page"] == 2 and body["size"] == 2
        assert body["sort"] == {"column": "c1", "direction": "asc"}
        assert body["hidden_columns"] == 1
        assert [r["row"] for r in body["rows"]] == [0, 4]
        assert body["rows"][0]["cells"] == [
            "beta",
            20,
            "2026-02-01",
            "2026-02-01T10:00:00Z",
            True,
            ["red"],
        ]
        assert "id-0" not in json.dumps(body)

    def test_past_the_last_page_clamps(self) -> None:
        t = table()
        body = page_payload(t, parse_query(t, {"size": "2", "page": "99"}))
        assert body["page"] == 3 and [r["row"] for r in body["rows"]] == [4]

    def test_no_match_is_one_empty_page(self) -> None:
        t = table()
        q = parse_query(t, {"filters": json.dumps({"c0": {"contains": "zzz"}})})
        body = page_payload(t, q)
        assert body["matched"] == 0 and body["pages"] == 1 and body["rows"] == []


def csv_rows(data: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))


class TestExport:
    def test_csv_all_rows_without_hidden_columns(self) -> None:
        t = table()
        rows = csv_rows(csv_bytes(t, list(range(5)), include_hidden=False))
        assert rows[0] == ["Title", "Score (%)", "Published", "Seen (UTC)", "Reviewed", "Tags"]
        assert rows[1] == ["beta", "20", "2026-02-01", "2026-02-01T10:00:00Z", "yes", "red"]
        assert rows[3] == [HOSTILE, "", "", "", "", ""]
        assert len(rows) == 6

    def test_csv_view_with_hidden_columns(self) -> None:
        t = table()
        view = matching(t, parse_query(t, {"filters": json.dumps({"c4": {"is": True}})}))
        rows = csv_rows(csv_bytes(t, view, include_hidden=True))
        assert rows[0][-1] == "Id"
        assert [r[-1] for r in rows[1:]] == ["id-0", "id-3"]

    def test_csv_formula_guard(self) -> None:
        rows = csv_rows(csv_bytes(table(), list(range(5)), include_hidden=True))
        assert rows[4][0] == '\'=HYPERLINK("http://example.com")'
        assert rows[4][1] == "-3"  # a number is a number, never prefixed
        assert rows[4][5] == "'+x"
        assert rows[5][6] == "'-id-4"
        for row in rows:
            for cell in row:
                assert not cell.startswith(("=", "+", "@", "\t", "\r")) and not (
                    cell.startswith("-") and not cell.lstrip("-").replace(".", "").isdigit()
                )

    def test_xlsx_values_never_formulas(self) -> None:
        from openpyxl import load_workbook

        data = xlsx_bytes(table(), list(range(5)), include_hidden=True)
        sheet = load_workbook(io.BytesIO(data)).active
        assert sheet is not None
        header = [c.value for c in sheet[1]]
        assert header == ["Title", "Score (%)", "Published", "Seen (UTC)", "Reviewed", "Tags", "Id"]
        formula = sheet.cell(row=5, column=1)
        assert formula.value == '=HYPERLINK("http://example.com")' and formula.data_type == "s"
        assert sheet.cell(row=5, column=6).data_type == "s"
        assert sheet.cell(row=2, column=2).value == 20
        assert sheet.cell(row=2, column=2).number_format == "#,##0.0"
        assert str(sheet.cell(row=2, column=3).value)[:10] == "2026-02-01"
        assert sheet.cell(row=2, column=5).value == "yes"
        assert sheet.cell(row=4, column=1).value == HOSTILE
        for row in sheet.iter_rows():
            for cell in row:
                assert cell.data_type != "f"

    def test_export_names_come_from_the_title(self) -> None:
        assert export_name("Reading ＜list＞", "csv") == "Reading _list_.csv"
        assert export_name("", "xlsx") == "table.xlsx"
