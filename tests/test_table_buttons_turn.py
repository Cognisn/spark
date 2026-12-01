"""Buttons in tables in a real conversation turn, on SQLite and PostgreSQL.

The conversation manager gives create_table the sender's tools for the conversation
(``spark.tables.buttons.TOOLS_KEY``), so a buttons column works in the running app:

* a scripted turn on the stub model in which the model calls create_table with a buttons
  column makes the table and keeps one saved button per row and button;
* the same call outside a conversation is refused with the existing reason, and keeps
  nothing;
* the tools passed are the sender's own for that conversation: what the manager is asked
  for is the turn's permissions, conversation and user, and a tool the sender lacks is
  refused.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from spark import files as files_pkg
from spark.buttons import classes, clicks, store
from spark.database import conversation_members
from spark.database import conversations as convdb
from spark.database.scope import Role
from spark.mode import Mode
from spark.preview.service import parse_card
from spark.tables import buttons as tb
from spark.web.server import attach_database, create_app
from tests.button_helpers import KVASIR_CLASSES, Kvasir, Script, kvasir_manager
from tests.test_tables_buttons_web import ADA, CORA, _mock_settings_get, _Settings, documents
from tests.web_helpers import sign_in

MODEL = "stub/model-a"
ROWS = 3
PER_ROW = 3


@pytest.fixture
def stack(
    spark_db_settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
    kvasir = Kvasir(tags={f"doc-{n}": [] for n in range(1, ROWS + 1)})
    try:
        with TestClient(app, backend_options=options) as client:
            app.state.user_guid = ADA
            sign_in(client)
            script = Script()
            install_runtime(app, script, ("user",))
            manager = kvasir_manager(kvasir)

            async def connect() -> None:
                await manager.connect_all()
                await manager.list_all_tools()

            client.portal.call(connect)  # type: ignore[attr-defined]
            app.state.mcp_manager = manager
            app.state.conversation_manager._mcp_manager = manager
            db = app.state.sync_db
            cid = int(db.call(convdb.create_conversation, "Coding", MODEL, ADA))
            db.call(conversation_members.share, ADA, cid, CORA, Role.CONTRIBUTOR)
            saved = client.post(
                f"/chat/{cid}/api/settings", json={"memory_enabled": False, "rag_enabled": False}
            )
            assert saved.status_code == 200, saved.text
            yield {
                "client": client,
                "script": script,
                "cid": cid,
                "db": db,
                "manager": app.state.conversation_manager,
            }
    finally:
        files_pkg.reset()


def results(stack: dict[str, Any]) -> list[str]:
    from tests.test_charts_sharing_web import _results

    class _Who:
        browser = stack["client"]

    return _results(_Who(), stack["cid"])  # type: ignore[arg-type]


async def _set_ids(db: Any, cid: int) -> list[str]:
    rows = await db.fetch_all("SELECT id FROM button_sets WHERE conversation_id = ?", (cid,))
    return [str(r["id"]) for r in rows]


def sets(stack: dict[str, Any]) -> list[str]:
    return list(stack["db"].call(_set_ids, stack["cid"]))


def call(stack: dict[str, Any], **kwargs: Any) -> tuple[str, bool]:
    manager = stack["manager"]
    return manager._call_tool(  # type: ignore[no-any-return]
        "create_table", {"title": "Coding", "definition": documents(ROWS)}, **kwargs
    )


class TestInATurn:
    def test_a_buttons_column_is_made_and_saved(self, stack: dict[str, Any]) -> None:
        stack["script"].planned.append(
            ("create_table", {"title": "Coding", "definition": documents(ROWS)})
        )
        sent = stack["client"].post(
            f"/chat/{stack['cid']}/api/send", json={"message": "Make me a table"}
        )
        assert sent.status_code == 200, sent.text
        found = results(stack)
        card = parse_card(found[-1])
        assert card is not None, found
        assert "not available" not in found[-1]
        [set_id] = sets(stack)
        made = stack["db"].call(store.get_set, set_id)
        assert made is not None and made.conversation_id == stack["cid"]
        assert made.user_guid == ADA and len(made.buttons) == ROWS * PER_ROW

    def test_the_manager_call_makes_it_too(self, stack: dict[str, Any]) -> None:
        text, error = call(stack, conversation_id=stack["cid"], user_guid=ADA)
        assert error is False, text
        assert len(sets(stack)) == 1


class TestRefusals:
    def test_outside_a_conversation(self, stack: dict[str, Any]) -> None:
        text, error = call(stack, conversation_id=None, user_guid=ADA)
        assert error is True
        assert "Buttons in a table work only in a conversation; leave them out." in text
        assert sets(stack) == []

    def test_the_tools_are_given_only_with_a_conversation_and_a_sender(
        self, stack: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import spark.tools.registry as registry

        given: list[dict[str, Any]] = []

        def capture(name: str, arguments: dict[str, Any], config: dict[str, Any]) -> Any:
            given.append(config)
            return "ok", False

        monkeypatch.setattr(registry, "execute_builtin_tool", capture)
        manager = stack["manager"]
        call(stack, conversation_id=stack["cid"], user_guid=ADA)
        call(stack, conversation_id=None, user_guid=ADA)
        monkeypatch.setattr(manager, "_turn_user", lambda guid: None)
        call(stack, conversation_id=stack["cid"], user_guid=None)
        assert [callable(c.get(tb.TOOLS_KEY)) for c in given] == [True, False, False]

    def test_a_tool_the_sender_lacks(
        self, stack: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        asked: list[tuple[Any, int, str]] = []
        manager = stack["manager"]
        real = manager.button_tools

        def tools(permissions: Any, cid: int, user: str) -> dict[str, dict[str, Any]]:
            asked.append((permissions, cid, user))
            found = real(permissions, cid, user)
            if user == CORA:
                found.pop("get_document_binary", None)
            return found

        monkeypatch.setattr(manager, "button_tools", tools)
        text, error = call(stack, conversation_id=stack["cid"], user_guid=CORA)
        assert error is True
        assert "the tool get_document_binary" in text
        assert [(c, u) for _, c, u in asked] == [(stack["cid"], CORA)]
        assert sets(stack) == []
        text, error = call(stack, conversation_id=stack["cid"], user_guid=ADA)
        assert error is False, text
        assert [u for _, _, u in asked] == [CORA, ADA]
        assert len(sets(stack)) == 1

    def test_the_tools_are_those_of_the_turns_permissions(
        self, stack: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[Any] = []
        manager = stack["manager"]
        real = manager.button_tools

        def tools(permissions: Any, cid: int, user: str) -> dict[str, dict[str, Any]]:
            seen.append(permissions)
            return real(permissions, cid, user)

        monkeypatch.setattr(manager, "button_tools", tools)
        held = frozenset({"spark.chat"})
        call(stack, conversation_id=stack["cid"], user_guid=ADA, permissions=held)
        assert seen == [held]


def test_the_saved_buttons_hold_the_rows(stack: dict[str, Any]) -> None:
    text, error = call(stack, conversation_id=stack["cid"], user_guid=ADA)
    assert error is False, text
    card = parse_card(text)
    assert card is not None
    [set_id] = sets(stack)
    made = stack["db"].call(store.get_set, set_id)
    arguments = {json.dumps(b.spec.state.arguments if b.spec.state else {}) for b in made.buttons}
    assert any("doc-1" in a for a in arguments) and any("doc-3" in a for a in arguments)
