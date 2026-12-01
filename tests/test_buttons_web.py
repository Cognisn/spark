"""Buttons through the web in personal mode (SQLite), with real turns on the stub model
and a KVASIR-like MCP server (TB6 to TB13).

* add_buttons in a turn keeps a set; its result line names only the set; the set API
  gives ids, labels and hover detail, never the calls.
* A click names a button and nothing else: a body with arguments is refused, an
  unknown id is 404, a row outside a table is 400.
* Toggles read before they write (a list toggle writes the whole list it read); the
  state route reads toggles on screen.
* An open button shows its document in the preview pane and reuses it.
* A destructive or unclassed tool is refused at creation with a message the model can
  act on.
* A reply choice locks the set and returns the label to send; the next turn carries
  SPARK's note of the clicks with the option id.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from spark import files as files_pkg
from spark.buttons import classes, clicks, note
from spark.buttons.tool import parse_line
from spark.database import conversations
from spark.mode import Mode
from tests.button_helpers import (
    KVASIR_CLASSES,
    Kvasir,
    Script,
    kvasir_manager,
    system_text,
    turn_context_text,
)
from tests.preview_helpers import Fixture, LinkServer, pdf_bytes

MODEL = "stub/model-a"
ME = "u1"


class _Settings:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    def get(self, key: str, default: Any = None, **_: Any) -> Any:
        return self.values.get(key, default)


@pytest.fixture
def links() -> Iterator[LinkServer]:
    with LinkServer() as server:
        yield server


@pytest.fixture
def overrides(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The instance settings the button policy reads (personal mode's config.yaml)."""
    values: dict[str, Any] = {
        classes.CLASSES_SETTING: dict(KVASIR_CLASSES),
        classes.DISABLED_SETTING: [],
    }
    monkeypatch.setattr(classes, "_setting", values.get)
    clicks.forget_state()
    return values


@pytest.fixture
def stack(
    sqlite_settings: Any, tmp_path: Path, links: LinkServer, overrides: dict[str, Any]
) -> Iterator[dict[str, Any]]:
    from spark.web.server import create_app
    from tests.db_helpers import app_client
    from tests.test_conversation_sharing_web import install_runtime
    from tests.test_voice_endpoints import _mock_settings_get
    from tests.web_helpers import sign_in as personal_sign_in

    files_pkg.configure(_Settings({}), data_dir=tmp_path, runtime_mode=Mode.PERSONAL)
    ctx = MagicMock()
    ctx.settings.get = _mock_settings_get
    app = create_app(ctx, first_run=False)
    kvasir = Kvasir(links={"doc-1": f"http://127.0.0.1:{links.port}/docs/doc-1.pdf"})
    links.fixtures["/docs/doc-1.pdf"] = Fixture(pdf_bytes(), "application/pdf")
    try:
        with app_client(app, sqlite_settings) as client:
            app.state.user_guid = ME
            personal_sign_in(client)
            script = Script()
            install_runtime(app, script, ("user",))
            manager = kvasir_manager(kvasir, url=f"http://127.0.0.1:{links.port}/mcp")

            async def connect() -> None:
                await manager.connect_all()
                await manager.list_all_tools()

            client.portal.call(connect)  # type: ignore[attr-defined]
            app.state.mcp_manager = manager
            app.state.conversation_manager._mcp_manager = manager
            cid = int(
                app.state.sync_db.call(conversations.create_conversation, "Review", MODEL, ME)
            )
            saved = client.post(
                f"/chat/{cid}/api/settings", json={"memory_enabled": False, "rag_enabled": False}
            )
            assert saved.status_code == 200, saved.text
            yield {
                "client": client,
                "script": script,
                "kvasir": kvasir,
                "cid": cid,
                "overrides": overrides,
            }
    finally:
        files_pkg.reset()


def results(client: TestClient, cid: int) -> list[str]:
    from tests.test_charts_sharing_web import _results

    class _Who:
        browser = client

    return _results(_Who(), cid)  # type: ignore[arg-type]


def send(stack: dict[str, Any], message: str, *planned: tuple[str, dict[str, Any]]) -> list[str]:
    stack["script"].planned.extend(planned)
    sent = stack["client"].post(f"/chat/{stack['cid']}/api/send", json={"message": message})
    assert sent.status_code == 200, sent.text
    return results(stack["client"], stack["cid"])


TAG_TOGGLE = {
    "kind": "toggle",
    "label": "Relevant",
    "list": {
        "read": {"tool": "get_document_tags", "arguments": {"document_id": "doc-1"}},
        "path": ["tags"],
        "value": "relevant",
        "write": {
            "tool": "update_document_tags",
            "arguments": {"document_id": "doc-1"},
            "list_argument": "tags",
        },
    },
}
TAG_ALL = {
    "kind": "action",
    "label": "Tag both reviewed",
    "call": {
        "tool": "update_document_tags",
        "arguments": {"document_ids": ["doc-1", "doc-2"], "tags": ["reviewed"]},
    },
    "targets": "document_ids",
}
OPEN = {
    "kind": "open",
    "label": "Open PDF",
    "call": {"tool": "get_document_binary", "arguments": {"document_id": "doc-1"}},
    "link_path": ["url"],
}
REPLY = {"options": [{"id": "keep", "label": "Keep going"}, {"id": "stop", "label": "Stop here"}]}


def add(stack: dict[str, Any], **data: Any) -> dict[str, Any]:
    found = send(stack, "Show me the documents", ("add_buttons", data))
    ref = parse_line(found[-1])
    assert ref is not None, found
    got = stack["client"].get(f"/buttons/api/sets/{ref['set']}")
    assert got.status_code == 200, got.text
    view: dict[str, Any] = got.json()["set"]
    return view


def click(stack: dict[str, Any], button_id: str, body: Any = None) -> Any:
    return stack["client"].post(f"/buttons/api/{button_id}/click", json=body or {})


class TestCreation:
    def test_a_set_is_kept_and_drawn_from_ids(self, stack: dict[str, Any]) -> None:
        view = add(stack, buttons=[TAG_TOGGLE, TAG_ALL, OPEN], reply=REPLY)
        assert [b["label"] for b in view["buttons"]] == [
            "Relevant",
            "Tag both reviewed",
            "Open PDF",
        ]
        assert [b["class"] for b in view["buttons"]] == ["write", "write", "read"]
        assert all(b["enabled"] for b in view["buttons"])
        assert view["buttons"][1]["detail"] == {
            "tool": "update_document_tags",
            "target": "2 items: doc-1, doc-2",
            "change": 'tags: ["reviewed"]',
        }
        # The calls never leave the server.
        text = str(view)
        assert "arguments" not in text and "list_argument" not in text
        assert view["reply"]["can_choose"] and not view["reply"]["locked"]
        line = results(stack["client"], stack["cid"])[-1]
        assert "doc-1" not in line.splitlines()[0]

    def test_destructive_and_unclassed_tools_are_refused(self, stack: dict[str, Any]) -> None:
        delete = {
            "kind": "action",
            "label": "Delete",
            "call": {"tool": "delete_document", "arguments": {"document_id": "doc-1"}},
        }
        found = send(stack, "Clean up", ("add_buttons", {"buttons": [delete]}))
        assert "No buttons were added" in found[-1] and "destructive" in found[-1]
        assert "doc-1" in stack["kvasir"].tags
        stack["overrides"][classes.CLASSES_SETTING] = {}
        found = send(stack, "Tag it", ("add_buttons", {"buttons": [TAG_TOGGLE]}))
        assert "destructive" in found[-1] and "get_document_tags" in found[-1]

    def test_hints_class_a_tool_when_the_server_gives_them(self, stack: dict[str, Any]) -> None:
        stack["overrides"][classes.CLASSES_SETTING] = {}
        stack["kvasir"].hinted.update(
            {
                "get_document_tags": {"readOnlyHint": True},
                "update_document_tags": {"readOnlyHint": False, "destructiveHint": False},
            }
        )
        stack["client"].app.state.mcp_manager.invalidate_cache()
        view = add(stack, buttons=[TAG_TOGGLE])
        assert view["buttons"][0]["class"] == "write" and view["buttons"][0]["enabled"]


class TestClicks:
    def test_a_click_names_only_the_button(self, stack: dict[str, Any]) -> None:
        view = add(stack, buttons=[TAG_ALL])
        bid = view["buttons"][0]["id"]
        forged = click(stack, bid, {"arguments": {"document_ids": ["doc-9"], "tags": []}})
        assert forged.status_code == 400
        assert click(stack, bid, {"tool": "delete_document"}).status_code == 400
        assert click(stack, bid, {"row": "r1"}).status_code == 400
        assert click(stack, "nothing").status_code == 404
        assert stack["kvasir"].calls == []

    def test_a_bulk_write_confirms_first(self, stack: dict[str, Any]) -> None:
        bid = add(stack, buttons=[TAG_ALL])["buttons"][0]["id"]
        asked = click(stack, bid)
        assert asked.status_code == 200 and asked.json()["status"] == "confirm"
        assert asked.json()["confirmation"]["count"] == 2 and stack["kvasir"].calls == []
        token = asked.json()["confirmation"]["token"]
        done = click(stack, bid, {"confirmation": token})
        assert done.json()["status"] == "done", done.text
        assert stack["kvasir"].tags == {"doc-1": ["reviewed"], "doc-2": ["reviewed"]}
        again = click(stack, bid, {"confirmation": token})
        assert again.status_code == 403

    def test_a_list_toggle_and_its_state(self, stack: dict[str, Any]) -> None:
        bid = add(stack, buttons=[TAG_TOGGLE])["buttons"][0]["id"]
        state = stack["client"].get(f"/buttons/api/state?ids={bid},nothing").json()["states"]
        assert state == {bid: "off"}
        stack["kvasir"].tags["doc-1"] = ["draft", "privileged"]
        done = click(stack, bid)
        assert done.json() == {"status": "done", "message": "", "state": "on"}
        assert stack["kvasir"].tags["doc-1"] == ["draft", "privileged", "relevant"]
        writes = [c for c in stack["kvasir"].calls if c[0] == "update_document_tags"]
        assert writes == [
            (
                "update_document_tags",
                {"document_id": "doc-1", "tags": ["draft", "privileged", "relevant"]},
            )
        ]
        assert click(stack, bid).json()["state"] == "off"
        assert stack["kvasir"].tags["doc-1"] == ["draft", "privileged"]

    def test_switched_off_and_reclassified_after_creation(self, stack: dict[str, Any]) -> None:
        bid = add(stack, buttons=[TAG_TOGGLE])["buttons"][0]["id"]
        stack["overrides"][classes.DISABLED_SETTING] = ["update_document_tags"]
        refused = click(stack, bid)
        assert refused.status_code == 403 and "switched off" in refused.json()["message"]
        stack["overrides"][classes.DISABLED_SETTING] = []
        stack["overrides"][classes.CLASSES_SETTING] = {
            **KVASIR_CLASSES,
            "update_document_tags": "destructive",
        }
        refused = click(stack, bid)
        assert refused.status_code == 403 and "destructive" in refused.json()["message"]
        assert not [c for c in stack["kvasir"].calls if c[0] == "update_document_tags"]

    def test_an_open_button_keeps_its_document(self, stack: dict[str, Any]) -> None:
        bid = add(stack, buttons=[OPEN])["buttons"][0]["id"]
        first = click(stack, bid).json()
        assert first["status"] == "done", first
        card = first["card"]
        assert (
            card["kind"] == "pdf"
            and card["conversation_id"] == stack["cid"]
            and not first["reused"]
        )
        opened = stack["client"].get(f"/preview/api/{stack['cid']}/files/{card['file_id']}")
        assert opened.status_code == 200 and opened.content.startswith(b"%PDF")
        again = click(stack, bid).json()
        assert again["reused"] and again["card"] == card


class TestReply:
    def test_choose_lock_and_note(self, stack: dict[str, Any]) -> None:
        view = add(stack, buttons=[TAG_TOGGLE], reply=REPLY)
        set_id = view["id"]
        toggle = view["buttons"][0]["id"]
        assert click(stack, toggle).json()["state"] == "on"
        bad = stack["client"].post(
            f"/buttons/api/{set_id}/choose", json={"options": ["keep", "stop"]}
        )
        assert bad.status_code == 409
        chosen = stack["client"].post(f"/buttons/api/{set_id}/choose", json={"options": ["stop"]})
        assert chosen.status_code == 200, chosen.text
        assert chosen.json()["message"] == "Stop here"
        reply = chosen.json()["set"]["reply"]
        assert reply["locked"] and reply["chosen"] == ["stop"] and reply["chosen_by_me"]
        assert not reply["can_choose"]
        again = stack["client"].post(f"/buttons/api/{set_id}/choose", json={"options": ["keep"]})
        assert again.status_code == 409 and again.json()["set"]["reply"]["chosen"] == ["stop"]
        # The page sends the label through the normal send path; the turn carries the note.
        send(stack, "Stop here")
        system = turn_context_text(stack["script"].requests[-1])
        assert note.HEADING not in system_text(stack["script"].requests[-1])
        assert note.HEADING in system
        assert '"Relevant" on (update_document_tags) on doc-1: done.' in system
        assert 'chose the reply option "Stop here" (id stop)' in system
        # Noted once: the next turn has no note.
        send(stack, "Thanks")
        assert note.HEADING not in turn_context_text(stack["script"].requests[-1])
        # Action buttons never lock.
        assert click(stack, toggle).json()["state"] == "off"

    def test_choose_takes_only_option_ids(self, stack: dict[str, Any]) -> None:
        set_id = add(stack, reply=REPLY)["id"]
        for body in ({"options": "keep"}, {"options": [1]}, {"options": ["keep"], "text": "x"}, []):
            got = stack["client"].post(f"/buttons/api/{set_id}/choose", json=body)
            assert got.status_code == 400, body
        assert (
            stack["client"]
            .post("/buttons/api/nothing/choose", json={"options": ["keep"]})
            .status_code
            == 404
        )

    def test_a_reply_set_locks_when_the_conversation_moves_on(self, stack: dict[str, Any]) -> None:
        set_id = add(stack, reply=REPLY)["id"]
        send(stack, "Actually, something else")
        view = stack["client"].get(f"/buttons/api/sets/{set_id}").json()["set"]
        assert view["reply"]["locked"] and view["reply"]["chosen"] == []
        got = stack["client"].post(f"/buttons/api/{set_id}/choose", json={"options": ["keep"]})
        assert got.status_code == 409


def test_the_tools_page(stack: dict[str, Any]) -> None:
    listing = stack["client"].get("/buttons/api/tools").json()
    rows = {t["name"]: t for t in listing["tools"]}
    assert rows["update_document_tags"]["default"] == "destructive"
    assert (
        rows["update_document_tags"]["class"] == "write"
        and rows["update_document_tags"]["overridden"]
    )
    assert rows["web_search"]["source"] == "built-in" and rows["web_search"]["class"] == "read"
    assert "add_buttons" not in rows
    assert listing["save_url"] == "/settings/api/save"
    assert stack["client"].get("/admin/button-tools").status_code == 200
