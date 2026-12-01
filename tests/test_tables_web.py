"""The table API (spark.web.endpoints.tables), on SQLite and PostgreSQL.

* ``/tables/api/<file>/page``: one page of a stored table, sorted and filtered on the
  server over every row, for anyone the conversation's access decision lets read it (the
  owner, a contributor, a viewer); 404 for a stranger and a removed member, for a file
  that is not a table and for one that does not exist; a damaged table answers 422 and
  is not drawn; a bad query answers 400 with what is allowed. Hidden columns never
  reach the page.
* ``/tables/api/<file>/export``: CSV or Excel of the current view or all rows, hidden
  columns only when chosen, named from the title, with no formula cells.

Users are switched as the personal-mode tests switch them (``app.state.user_guid``).
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from spark import files as files_pkg
from spark.database import conversation_members
from spark.database import conversations as convdb
from spark.database import files as files_db
from spark.database.scope import Role
from spark.mode import Mode
from spark.preview.service import parse_card
from spark.tools.registry import execute_builtin_tool
from spark.web.server import attach_database, create_app
from tests.web_helpers import sign_in

ADA = "user-ada-0001"
CORA = "user-cora-0002"
VIC = "user-vic-0003"
SAM = "user-sam-0004"
HOSTILE = '<img src=x onerror="window.__pwned=1">'

READING = {
    "columns": [
        {"name": "Title", "type": "text"},
        {"name": "Pages", "type": "number", "format": {"unit": "pp"}},
        {"name": "Read", "type": "boolean"},
        {"name": "Tags", "type": "tags"},
        {"name": "Id", "type": "text", "hidden": True},
    ],
    "rows": [
        ["Beta", 300, True, ["novel"], "id-b"],
        ["alpha", 120, False, ["essay", "short"], "id-a"],
        [HOSTILE, None, None, [], "id-h"],
        ["=cmd|' /C calc'!A0", 45, True, ["@x"], "-id-f"],
    ],
}


class _Settings:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    def get(self, key: str, default: Any = None, **_: Any) -> Any:
        return self.values.get(key, default)


def _mock_settings_get(key: str, default: object = None, *, cast: type | None = None) -> object:
    return {"interface.session_timeout_minutes": 60}.get(key, default)


@pytest.fixture
def client(spark_db_settings: Any, tmp_path: Path) -> Iterator[TestClient]:
    files_pkg.configure(
        _Settings({"files.root": str(tmp_path / "volume")}),
        data_dir=tmp_path,
        runtime_mode=Mode.PERSONAL,
    )
    ctx = MagicMock()
    ctx.settings.get = _mock_settings_get
    app = create_app(ctx, first_run=False)
    attach_database(app, spark_db_settings, True)
    options = {"loop_factory": asyncio.SelectorEventLoop} if sys.platform == "win32" else {}
    try:
        with TestClient(app, backend_options=options) as client:
            app.state.user_guid = ADA
            sign_in(client)
            yield client
    finally:
        files_pkg.reset()


def _as(client: TestClient, user: str) -> None:
    client.app.state.user_guid = user  # type: ignore[attr-defined]


def _db(client: TestClient) -> Any:
    return client.app.state.sync_db  # type: ignore[attr-defined]


@pytest.fixture
def shared(client: TestClient) -> int:
    db = _db(client)
    cid: int = db.call(convdb.create_conversation, "Shared", "stub/model", ADA)
    db.call(conversation_members.share, ADA, cid, CORA, Role.CONTRIBUTOR)
    db.call(conversation_members.share, ADA, cid, VIC, Role.VIEWER)
    return cid


def _make(client: TestClient, user: str, cid: int | None, title: str = "Reading list") -> int:
    config: dict[str, Any] = {"embedded_tools": {}, "_user_guid": user, "_files_db": _db(client)}
    if cid is not None:
        config["_kg_conversation_id"] = cid
    text, error = execute_builtin_tool(
        "create_table", {"title": title, "definition": READING}, config
    )
    assert error is False, text
    card = parse_card(text)
    if card is not None:
        return card.file_id
    return int(text.split("as file ")[1].split(" ")[0])


def _page(client: TestClient, fid: int, **params: Any) -> Any:
    return client.get(f"/tables/api/{fid}/page", params=params)


def test_every_member_pages_the_table_and_nobody_else(client: TestClient, shared: int) -> None:
    fid = _make(client, CORA, shared)
    for who in (ADA, CORA, VIC):
        _as(client, who)
        got = _page(client, fid)
        assert got.status_code == 200, who
        body = got.json()
        assert body["file_id"] == fid and body["title"] == "Reading list"
        assert body["total"] == 4 and body["matched"] == 4 and body["page"] == 1
        assert [c["name"] for c in body["columns"]] == ["Title", "Pages", "Read", "Tags"]
        assert got.headers["cache-control"] == "private, no-store"
        assert "id-b" not in got.text
    _as(client, SAM)
    assert _page(client, fid).status_code == 404
    assert client.get(f"/tables/api/{fid}/export").status_code == 404
    _as(client, ADA)
    _db(client).call(conversation_members.remove_member, ADA, shared, VIC)
    _as(client, VIC)
    assert _page(client, fid).status_code == 404


def test_markup_is_data(client: TestClient, shared: int) -> None:
    fid = _make(client, ADA, shared)
    got = _page(client, fid)
    assert got.headers["content-type"].startswith("application/json")
    assert got.json()["rows"][2]["cells"][0] == HOSTILE


def test_paging_sort_and_filter_on_the_server(client: TestClient, shared: int) -> None:
    fid = _make(client, ADA, shared)
    body = _page(client, fid, size=2, page=2, sort="c1", dir="desc").json()
    assert [r["row"] for r in body["rows"]] == [3, 2]
    assert body["pages"] == 2 and body["sort"] == {"column": "c1", "direction": "desc"}
    body = _page(client, fid, filters=json.dumps({"c2": {"is": True}}), sort="c0").json()
    assert [r["row"] for r in body["rows"]] == [3, 0] and body["matched"] == 2
    body = _page(client, fid, filters=json.dumps({"c3": {"includes": "ESSAY"}})).json()
    assert [r["row"] for r in body["rows"]] == [1]
    body = _page(client, fid, filters=json.dumps({"c1": {"min": 100, "max": 200}})).json()
    assert [r["row"] for r in body["rows"]] == [1]
    body = _page(client, fid, filters=json.dumps({"c0": {"contains": "ALPHA"}})).json()
    assert [r["row"] for r in body["rows"]] == [1]


@pytest.mark.parametrize(
    ("params", "words"),
    [
        ({"size": "500"}, "size is a whole number from 1 to 200"),
        ({"sort": "c4"}, "sort names a column shown"),
        ({"filters": "nope"}, "filters is a JSON object"),
        ({"filters": json.dumps({"c4": {"contains": "id"}})}, "is not a column shown"),
    ],
)
def test_a_bad_query_is_400(client: TestClient, shared: int, params: Any, words: str) -> None:
    fid = _make(client, ADA, shared)
    got = _page(client, fid, **params)
    assert got.status_code == 400 and words in got.json()["error"]


def _csv(got: Any) -> list[list[str]]:
    return list(csv.reader(io.StringIO(got.content.decode("utf-8-sig"))))


def test_export_csv_of_all_rows_and_of_the_view(client: TestClient, shared: int) -> None:
    fid = _make(client, ADA, shared, title="Reading <list>")
    _as(client, VIC)
    got = client.get(f"/tables/api/{fid}/export", params={"format": "csv", "view": "all"})
    assert got.status_code == 200
    assert got.headers["content-type"].startswith("text/csv")
    assert "filename*=UTF-8''Reading%20_list_.csv" in got.headers["content-disposition"]
    rows = _csv(got)
    assert rows[0] == ["Title", "Pages (pp)", "Read", "Tags"]
    assert rows[4] == ["'=cmd|' /C calc'!A0", "45", "yes", "'@x"]
    view = client.get(
        f"/tables/api/{fid}/export",
        params={
            "format": "csv",
            "view": "current",
            "sort": "c1",
            "filters": json.dumps({"c2": {"is": True}}),
            "hidden": "1",
        },
    )
    rows = _csv(view)
    assert rows[0][-1] == "Id"
    assert [r[-1] for r in rows[1:]] == ["'-id-f", "id-b"]


def test_export_excel_values_only(client: TestClient, shared: int) -> None:
    from openpyxl import load_workbook

    fid = _make(client, ADA, shared)
    got = client.get(f"/tables/api/{fid}/export", params={"format": "xlsx"})
    assert got.status_code == 200
    assert got.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert 'filename="Reading list.xlsx"' in got.headers["content-disposition"]
    sheet = load_workbook(io.BytesIO(got.content)).active
    assert sheet is not None
    assert sheet.cell(row=5, column=1).value == "=cmd|' /C calc'!A0"
    assert sheet.cell(row=5, column=1).data_type == "s"
    assert sheet.max_column == 4


@pytest.mark.parametrize(
    ("params", "words"),
    [
        ({"format": "pdf"}, "format is csv or xlsx"),
        ({"view": "some"}, "view is current or all"),
        ({"hidden": "maybe"}, "hidden is 0 or 1"),
    ],
)
def test_a_bad_export_is_400(client: TestClient, shared: int, params: Any, words: str) -> None:
    fid = _make(client, ADA, shared)
    got = client.get(f"/tables/api/{fid}/export", params=params)
    assert got.status_code == 400 and words in got.json()["error"]


def test_only_tables(client: TestClient, shared: int) -> None:
    area = files_pkg.file_area(_db(client))
    fid = area.save(
        ADA,
        "uploads/x.json",
        io.BytesIO(b"{}"),
        filename="x.json",
        mime_type="application/json",
        conversation_id=shared,
    )
    assert _page(client, fid).status_code == 404
    assert _page(client, 999999).status_code == 404


def test_a_damaged_table_is_not_drawn(client: TestClient, shared: int) -> None:
    fid = _make(client, ADA, shared)
    row = _db(client).call(files_db.get_user_file, ADA, fid)
    path = files_pkg.file_store().local_path(ADA, str(row["storage_key"]))
    body = json.loads(path.read_text(encoding="utf-8"))
    body["columns"][0]["type"] = "html"
    path.write_text(json.dumps(body), encoding="utf-8")
    got = _page(client, fid)
    assert got.status_code == 422 and "This table cannot be drawn" in got.json()["error"]


def test_a_private_table_is_its_owners_only(client: TestClient) -> None:
    fid = _make(client, ADA, None, title="Mine")
    assert _page(client, fid).status_code == 200
    _as(client, CORA)
    assert _page(client, fid).status_code == 404
