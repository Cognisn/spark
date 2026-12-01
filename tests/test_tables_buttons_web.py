"""Buttons in tables through the web, on SQLite and PostgreSQL, with a KVASIR-like MCP
server and two members beside the owner (a Contributor and a Read-only member).

* A page draws each row's own buttons as the viewer may use them, per role and kind:
  the owner and a Contributor use read and write buttons, a Read-only member read
  buttons only (write buttons disabled, with the reason); a stranger gets 404. The saved
  calls never reach the page.
* Paging and sorting keep each row's buttons bound to that row.
* State checks read only the rows the page asks for: one read per row on screen,
  counted at the tool; drawing a page reads nothing.
* After a click the row is read again in place: the toggle's new state and the tags
  column it refreshes. A row id outside the snapshot, or a row of another table, is
  refused; a click with a row is refused by the buttons API.
* A table-level button over the rows ticked, the current view or all rows asks once
  with the count, then runs through the buttons API with the token; a Read-only member
  is refused.
* A member removed from the conversation is refused everywhere at once.
* Downloads leave the buttons out, or write the state as text where the table says so.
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
from spark.buttons import classes, clicks
from spark.database import conversation_members
from spark.database import conversations as convdb
from spark.database.scope import Role
from spark.identity.permissions import PERMISSIONS
from spark.mode import Mode
from spark.preview.service import parse_card
from spark.tables import buttons as tb
from spark.tools.registry import execute_builtin_tool
from spark.web.server import attach_database, create_app
from tests.button_helpers import KVASIR_CLASSES, Kvasir, Script, kvasir_manager
from tests.preview_helpers import Fixture, LinkServer, pdf_bytes
from tests.test_tables_buttons import PRIVILEGED
from tests.test_tables_buttons_definition import OPEN, TAG_ALL, TOGGLE
from tests.web_helpers import sign_in

ADA = "user-ada-0001"
CORA = "user-cora-0002"
VIC = "user-vic-0003"
SAM = "user-sam-0004"


class _Settings:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    def get(self, key: str, default: Any = None, **_: Any) -> Any:
        return self.values.get(key, default)


def _mock_settings_get(key: str, default: object = None, *, cast: type | None = None) -> object:
    return {"interface.session_timeout_minutes": 60}.get(key, default)


def documents(count: int) -> dict[str, Any]:
    return {
        "columns": [
            {"name": "Title", "type": "text"},
            {"name": "Tags", "type": "tags"},
            {"name": "Id", "type": "text", "hidden": True},
            {
                "name": "Code",
                "type": "buttons",
                "buttons": [OPEN, TOGGLE, PRIVILEGED],
                "export": "state",
                "tags_column": "Tags",
            },
        ],
        "rows": [[f"Doc {n:03d}", [], f"doc-{n}", None] for n in range(1, count + 1)],
        "table_buttons": [TAG_ALL],
    }


@pytest.fixture
def links() -> Iterator[LinkServer]:
    with LinkServer() as server:
        yield server


@pytest.fixture
def stack(
    spark_db_settings: Any, tmp_path: Path, links: LinkServer, monkeypatch: pytest.MonkeyPatch
) -> Iterator[dict[str, Any]]:
    from tests.test_conversation_sharing_web import install_runtime

    values = {classes.CLASSES_SETTING: dict(KVASIR_CLASSES), classes.DISABLED_SETTING: []}
    monkeypatch.setattr(classes, "_setting", values.get)
    clicks.forget_state()
    tb.forget()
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
    tags = {f"doc-{n}": [] for n in range(1, 61)}
    kvasir = Kvasir(tags=tags, links={"doc-1": f"http://127.0.0.1:{links.port}/docs/d1.pdf"})
    links.fixtures["/docs/d1.pdf"] = Fixture(pdf_bytes(), "application/pdf")
    try:
        with TestClient(app, backend_options=options) as client:
            app.state.user_guid = ADA
            sign_in(client)
            install_runtime(app, Script(), ("user",))
            manager = kvasir_manager(kvasir, url=f"http://127.0.0.1:{links.port}/mcp")

            async def connect() -> None:
                await manager.connect_all()
                await manager.list_all_tools()

            client.portal.call(connect)  # type: ignore[attr-defined]
            app.state.mcp_manager = manager
            app.state.conversation_manager._mcp_manager = manager
            db = app.state.sync_db
            cid = int(db.call(convdb.create_conversation, "Coding", "stub/model-a", ADA))
            db.call(conversation_members.share, ADA, cid, CORA, Role.CONTRIBUTOR)
            db.call(conversation_members.share, ADA, cid, VIC, Role.VIEWER)
            yield {"client": client, "kvasir": kvasir, "cid": cid, "db": db, "app": app}
    finally:
        files_pkg.reset()


def as_user(stack: dict[str, Any], user: str) -> TestClient:
    stack["app"].state.user_guid = user
    client: TestClient = stack["client"]
    return client


def make(stack: dict[str, Any], definition: dict[str, Any], user: str = ADA) -> int:
    manager = stack["app"].state.conversation_manager
    cid = stack["cid"]
    config: dict[str, Any] = {
        "embedded_tools": {},
        "_user_guid": user,
        "_files_db": stack["db"],
        "_kg_conversation_id": cid,
        tb.TOOLS_KEY: lambda: manager.button_tools(frozenset(PERMISSIONS), cid, user),
    }
    text, error = execute_builtin_tool(
        "create_table", {"title": "Coding", "definition": definition}, config
    )
    assert error is False, text
    card = parse_card(text)
    assert card is not None
    return card.file_id


def page(stack: dict[str, Any], fid: int, user: str = ADA, **params: Any) -> Any:
    got = as_user(stack, user).get(f"/tables/api/{fid}/page", params=params)
    assert got.status_code == 200, got.text
    return got.json()


def rows(stack: dict[str, Any], fid: int, ids: list[int], user: str = ADA, fresh: int = 0) -> Any:
    return as_user(stack, user).get(
        f"/tables/api/{fid}/rows", params={"rows": ",".join(map(str, ids)), "fresh": fresh}
    )


def tag_reads(stack: dict[str, Any]) -> list[str]:
    return [a["document_id"] for t, a in stack["kvasir"].calls if t == "get_document_tags"]


class TestDrawing:
    def test_each_role_sees_its_buttons(self, stack: dict[str, Any]) -> None:
        fid = make(stack, documents(3))
        for user, enabled in (
            (ADA, [True, True, True]),
            (CORA, [True, True, True]),
            (VIC, [True, False, False]),
        ):
            body = page(stack, fid, user)
            assert [c["key"] for c in body["columns"]] == ["c0", "c1", "c3"]
            cell = body["rows"][0]["cells"][2]
            assert [b["label"] for b in cell] == ["Open PDF", "Relevant", "Privileged"]
            assert [b["enabled"] for b in cell] == enabled, user
            if user == VIC:
                assert cell[1]["reason"] == "Read-only members can use read buttons only."
                assert not body["table_buttons"][0]["enabled"]
            else:
                assert body["table_buttons"][0]["enabled"]
            assert body["table_buttons"][0]["counts"] == {"view": 3, "all": 3}
            text = json.dumps(body)
            assert "arguments" not in text and "list_argument" not in text
        assert as_user(stack, SAM).get(f"/tables/api/{fid}/page").status_code == 404
        assert stack["kvasir"].calls == []

    @pytest.mark.parametrize(
        "params",
        [
            {"size": 5, "page": 2},
            {"size": 7, "sort": "c0", "dir": "desc"},
            {"size": 4, "page": 3, "sort": "c0", "dir": "desc"},
            {"filters": json.dumps({"c0": {"contains": "Doc 01"}}), "sort": "c0", "dir": "desc"},
        ],
    )
    def test_paging_and_sorting_keep_each_rows_buttons(
        self, stack: dict[str, Any], params: dict[str, Any]
    ) -> None:
        fid = make(stack, documents(24))
        body = page(stack, fid, **params)
        assert body["rows"]
        for row in body["rows"]:
            number = int(row["cells"][0].split()[-1])
            assert row["row"] == number - 1
            for button in row["cells"][2]:
                assert button["detail"]["target"] == f"doc-{number}", (params, row)


class TestStates:
    def test_only_the_rows_on_screen_are_read(self, stack: dict[str, Any]) -> None:
        fid = make(stack, documents(60))
        body = page(stack, fid, size=10)
        assert tag_reads(stack) == []
        on_screen = [r["row"] for r in body["rows"]]
        got = rows(stack, fid, on_screen)
        assert got.status_code == 200, got.text
        assert sorted(tag_reads(stack)) == sorted(f"doc-{r + 1}" for r in on_screen)
        second = page(stack, fid, size=10, page=2)
        rows(stack, fid, [r["row"] for r in second["rows"]])
        assert len(tag_reads(stack)) == 20
        rows(stack, fid, on_screen)
        assert len(tag_reads(stack)) == 20

    def test_a_click_refreshes_the_row_in_place(self, stack: dict[str, Any]) -> None:
        fid = make(stack, documents(3))
        stack["kvasir"].tags["doc-2"] = ["draft"]
        body = page(stack, fid, CORA)
        relevant = body["rows"][1]["cells"][2][1]
        before = rows(stack, fid, [1], CORA).json()["rows"][0]
        assert before["states"][relevant["id"]] == "off"
        assert before["tags"] == {"c1": ["draft"]}
        done = as_user(stack, CORA).post(f"/buttons/api/{relevant['id']}/click", json={})
        assert done.json()["state"] == "on", done.text
        after = rows(stack, fid, [1], CORA, fresh=1).json()["rows"][0]
        assert after["states"][relevant["id"]] == "on"
        assert after["tags"] == {"c1": ["draft", "relevant"]}
        assert stack["kvasir"].tags["doc-2"] == ["draft", "relevant"]

    def test_a_viewer_sees_states_but_cannot_change_them(self, stack: dict[str, Any]) -> None:
        fid = make(stack, documents(2))
        stack["kvasir"].tags["doc-1"] = ["relevant"]
        cell = page(stack, fid, VIC)["rows"][0]["cells"][2]
        got = rows(stack, fid, [0], VIC).json()["rows"][0]
        assert got["states"] == {cell[1]["id"]: "on", cell[2]["id"]: "off"}
        refused = as_user(stack, VIC).post(f"/buttons/api/{cell[1]['id']}/click", json={})
        assert refused.status_code == 403
        assert stack["kvasir"].tags["doc-1"] == ["relevant"]
        opened = as_user(stack, VIC).post(f"/buttons/api/{cell[0]['id']}/click", json={})
        assert opened.json()["status"] == "done", opened.text
        assert opened.json()["card"]["kind"] == "pdf"

    def test_forged_rows_are_refused(self, stack: dict[str, Any]) -> None:
        small = make(stack, documents(2))
        large = make(stack, documents(12))
        assert rows(stack, small, [2]).status_code == 400
        assert rows(stack, large, [8]).status_code == 200
        assert "is not a row of this table" in rows(stack, small, [8]).json()["error"]
        bad = as_user(stack, ADA).get(f"/tables/api/{small}/rows", params={"rows": "-1"})
        assert bad.status_code == 400
        many = rows(stack, large, list(range(11)), fresh=1)
        assert many.status_code == 400 and "at most 10 rows" in many.json()["error"]
        cell = page(stack, small)["rows"][0]["cells"][2]
        row = as_user(stack, ADA).post(f"/buttons/api/{cell[1]['id']}/click", json={"row": 1})
        assert row.status_code == 400

    def test_a_cell_draws_only_its_own_tables_buttons(self, stack: dict[str, Any]) -> None:
        small = make(stack, documents(2))
        large = make(stack, documents(3))
        theirs = [b["id"] for b in page(stack, large)["rows"][0]["cells"][2]]
        body = stored_body(stack, small)
        body["rows"][0][3] = theirs
        write_body(stack, small, body)
        drawn = page(stack, small)
        assert drawn["rows"][0]["cells"][2] == []
        assert len(drawn["rows"][1]["cells"][2]) == 3
        # A set of another conversation is never drawn, whatever the file says.
        db = stack["db"]
        elsewhere = int(db.call(convdb.create_conversation, "Other", "stub/model-a", ADA))
        stack["cid"], cid = elsewhere, stack["cid"]
        other = make(stack, documents(2))
        stack["cid"] = cid
        body = stored_body(stack, small)
        body["buttons_set"] = stored_body(stack, other)["buttons_set"]
        body["rows"][0][3] = stored_body(stack, other)["rows"][0][3]
        write_body(stack, small, body)
        tb.forget()
        assert page(stack, small)["rows"][0]["cells"][2] == []


def _path(stack: dict[str, Any], fid: int) -> Path:
    from spark.database import files as files_db

    row = stack["db"].call(files_db.get_user_file, ADA, fid)
    found: Path = files_pkg.file_store().local_path(ADA, str(row["storage_key"]))
    return found


def stored_body(stack: dict[str, Any], fid: int) -> dict[str, Any]:
    body: dict[str, Any] = json.loads(_path(stack, fid).read_bytes())
    return body


def write_body(stack: dict[str, Any], fid: int, body: dict[str, Any]) -> None:
    _path(stack, fid).write_bytes(json.dumps(body).encode())


class TestBulk:
    def bulk(self, stack: dict[str, Any], fid: int, user: str = ADA, **body: Any) -> Any:
        return as_user(stack, user).post(f"/tables/api/{fid}/bulk", json=body)

    def test_selected_rows_confirm_once_with_the_count(self, stack: dict[str, Any]) -> None:
        fid = make(stack, documents(5))
        asked = self.bulk(stack, fid, button=0, scope="selected", rows=[3, 0, 3])
        assert asked.status_code == 200, asked.text
        data = asked.json()
        assert data["status"] == "confirm" and data["count"] == 2
        assert data["confirmation"]["count"] == 2
        assert [t for t, _ in stack["kvasir"].calls] == []
        done = as_user(stack, ADA).post(
            f"/buttons/api/{data['button']}/click",
            json={"confirmation": data["confirmation"]["token"]},
        )
        assert done.json()["status"] == "done", done.text
        assert stack["kvasir"].calls == [
            ("update_document_tags", {"document_ids": ["doc-4", "doc-1"], "tags": ["reviewed"]})
        ]

    def test_the_view_and_all_rows(self, stack: dict[str, Any]) -> None:
        fid = make(stack, documents(12))
        view = self.bulk(
            stack,
            fid,
            button=0,
            scope="view",
            query={"filters": {"c0": {"contains": "Doc 01"}}, "sort": "c0", "dir": "desc"},
        )
        assert view.json()["count"] == 3 and view.json()["status"] == "confirm"
        every = self.bulk(stack, fid, button=0, scope="all")
        assert every.json()["count"] == 12
        one = self.bulk(stack, fid, button=0, scope="selected", rows=[4])
        assert one.json()["status"] == "done", one.text
        assert stack["kvasir"].calls == [
            ("update_document_tags", {"document_ids": ["doc-5"], "tags": ["reviewed"]})
        ]

    def test_refusals(self, stack: dict[str, Any]) -> None:
        fid = make(stack, documents(4))
        assert self.bulk(stack, fid, button=0, scope="selected", rows=[4]).status_code == 400
        assert self.bulk(stack, fid, button=0, scope="selected", rows=[]).status_code == 400
        assert self.bulk(stack, fid, button=1, scope="all").status_code == 404
        assert self.bulk(stack, fid, button=0, scope="page").status_code == 400
        assert self.bulk(stack, fid, button=0, scope="all", tool="x").status_code == 400
        viewer = self.bulk(stack, fid, VIC, button=0, scope="all")
        assert viewer.status_code == 403 and "Read-only" in viewer.json()["message"]
        assert self.bulk(stack, fid, SAM, button=0, scope="all").status_code == 404
        assert stack["kvasir"].calls == []

    def test_a_button_acts_only_on_its_scopes(self, stack: dict[str, Any]) -> None:
        ticked_only = documents(4)
        ticked_only["table_buttons"] = [{**TAG_ALL, "scopes": ["selected"]}]
        fid = make(stack, ticked_only)
        assert page(stack, fid)["table_buttons"][0]["scopes"] == ["selected"]
        every = self.bulk(stack, fid, button=0, scope="all")
        assert (
            every.status_code == 400 and every.json()["error"] == "This button acts on: selected."
        )
        assert self.bulk(stack, fid, button=0, scope="view").status_code == 400
        assert stack["kvasir"].calls == []
        assert (
            self.bulk(stack, fid, button=0, scope="selected", rows=[1]).json()["status"] == "done"
        )


def test_a_removed_member_is_refused_at_once(stack: dict[str, Any]) -> None:
    fid = make(stack, documents(3))
    cell = page(stack, fid, CORA)["rows"][0]["cells"][2]
    stack["db"].call(conversation_members.remove_member, ADA, stack["cid"], CORA)
    client = as_user(stack, CORA)
    assert client.get(f"/tables/api/{fid}/page").status_code == 404
    assert rows(stack, fid, [0], CORA).status_code == 404
    assert (
        client.post(f"/tables/api/{fid}/bulk", json={"button": 0, "scope": "all"}).status_code
        == 404
    )
    assert client.post(f"/buttons/api/{cell[1]['id']}/click", json={}).status_code == 404
    assert stack["kvasir"].calls == []


def test_downloads(stack: dict[str, Any]) -> None:
    fid = make(stack, documents(3))
    stack["kvasir"].tags["doc-2"] = ["privileged", "relevant"]
    got = as_user(stack, CORA).get(f"/tables/api/{fid}/export", params={"format": "csv"})
    assert got.status_code == 200, got.text
    out = list(csv.reader(io.StringIO(got.content.decode("utf-8-sig"))))
    assert out == [
        ["Title", "Tags", "Code"],
        ["Doc 001", "", ""],
        ["Doc 002", "", "Relevant; Privileged"],
        ["Doc 003", "", ""],
    ]
    plain = documents(2)
    plain["columns"][3] = {**plain["columns"][3], "export": "omit"}
    other = make(stack, plain)
    got = as_user(stack, CORA).get(f"/tables/api/{other}/export", params={"format": "csv"})
    first = got.content.decode("utf-8-sig").splitlines()[0]
    assert first == "Title,Tags"
