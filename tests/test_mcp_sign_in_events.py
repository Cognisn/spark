"""An MCP server's state reaches the page with the tool's event, and nothing else does.

Three hops carry a tool result's ``signInRequired`` and ``mcpStatus`` (question 127):

1. ``ConversationManager``: the turn's ``tool_result`` event takes them from the MCP
   manager's result, each reduced to its server and status; the model's text, the
   stored transaction and a call with neither are unchanged.
2. ``streaming._sse_event``: the page's ``tool_complete`` event carries them, reduced
   again, so nothing else a result holds reaches the page.
3. ``sse-client.js`` hands them to the chat page (``updateStreamingToolComplete``); the
   browser test of the card through a real turn is in ``test_mcp_sign_in_browser``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from spark.core.conversation_manager import ConversationManager
from spark.mcp_integration.manager import unavailable_result
from spark.web.endpoints.streaming import _sse_event

USER = "user-ada"
SECRET = "access-token-0001-dev-only"


class StubMCP:
    """An MCP manager whose every call answers ``result``."""

    def __init__(self, result: dict[str, Any]) -> None:
        self.result = result
        self.calls: list[str] = []

    async def call_tool(self, name: str, arguments: dict[str, Any], **_: Any) -> dict[str, Any]:
        self.calls.append(name)
        return self.result

    def get_tools(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return []

    def cached_tools(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return []


def _sign_in_required(**extra: Any) -> dict[str, Any]:
    result = unavailable_result("docs", "not_signed_in", per_user=True)
    result["signInRequired"].update(extra)
    result["mcpStatus"].update(extra)
    return result


def _run(sync_db: Any, result: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from spark.database import conversations, tool_permissions

    manager = ConversationManager(sync_db, MagicMock(), mcp_manager=StubMCP(result))
    cid = sync_db.call(conversations.create_conversation, "Tools", "m", USER)
    sync_db.call(tool_permissions.set_global_tool_permission, USER, "find", "allowed")
    events: list[dict[str, Any]] = []

    def status(kind: str, data: dict[str, Any]) -> None:
        if kind == "tool_result":
            events.append(data)

    block = manager._execute_single_tool(
        {"id": "t1", "name": "find", "input": {}}, cid, USER, status_callback=status
    )
    return block, events


class TestTheTurnsEvent:
    def test_sign_in_required_and_status_reach_the_event(self, sync_db: Any) -> None:
        block, events = _run(sync_db, _sign_in_required())
        (event,) = events
        assert event["signInRequired"] == {"server": "docs", "status": "not_signed_in"}
        assert event["mcpStatus"] == {"server": "docs", "status": "not_signed_in"}
        assert event["status"] == "error"
        # The model is told in words, as before.
        assert block["is_error"] is True and "sign in" in str(block["content"])

    def test_only_server_and_status_are_carried(self, sync_db: Any) -> None:
        _, events = _run(sync_db, _sign_in_required(token=SECRET, reason="x"))
        (event,) = events
        assert event["signInRequired"] == {"server": "docs", "status": "not_signed_in"}
        assert event["mcpStatus"] == {"server": "docs", "status": "not_signed_in"}
        assert SECRET not in json.dumps(event)

    def test_a_shared_server_reconnecting_carries_its_status_only(self, sync_db: Any) -> None:
        _, events = _run(sync_db, unavailable_result("search", "reconnecting", per_user=False))
        (event,) = events
        assert event["mcpStatus"] == {"server": "search", "status": "reconnecting"}
        assert "signInRequired" not in event

    def test_an_ordinary_result_carries_neither(self, sync_db: Any) -> None:
        _, events = _run(sync_db, {"content": [{"type": "text", "text": "ok"}], "isError": False})
        (event,) = events
        assert "mcpStatus" not in event and "signInRequired" not in event
        assert event["status"] == "success"

    def test_a_value_that_is_not_an_object_is_dropped(self, sync_db: Any) -> None:
        result = {
            "content": [{"type": "text", "text": "x"}],
            "isError": True,
            "signInRequired": SECRET,
            "mcpStatus": ["docs"],
        }
        _, events = _run(sync_db, result)
        (event,) = events
        assert "mcpStatus" not in event and "signInRequired" not in event


def _complete(data: dict[str, Any]) -> dict[str, Any]:
    sent = _sse_event({"event": "tool_result", "data": data})
    assert sent is not None and sent["event"] == "tool_complete"
    payload: dict[str, Any] = json.loads(sent["data"])
    return payload


class TestThePagesEvent:
    def test_tool_complete_carries_both(self) -> None:
        state = {"server": "docs", "status": "sign_in_expired"}
        payload = _complete(
            {"tool_use_id": "t1", "tool_name": "find", "status": "error", "result": "x"}
            | {"signInRequired": state, "mcpStatus": state}
        )
        assert payload["signInRequired"] == state and payload["mcpStatus"] == state
        assert payload["tool_use_id"] == "t1" and payload["status"] == "error"

    def test_tool_complete_carries_only_server_and_status(self) -> None:
        state = {"server": "docs", "status": "not_signed_in", "token": SECRET}
        payload = _complete({"tool_use_id": "t1", "signInRequired": state, "mcpStatus": state})
        assert payload["signInRequired"] == {"server": "docs", "status": "not_signed_in"}
        assert payload["mcpStatus"] == {"server": "docs", "status": "not_signed_in"}
        assert SECRET not in json.dumps(payload)

    def test_tool_complete_without_them_is_unchanged(self) -> None:
        payload = _complete({"tool_use_id": "t1", "tool_name": "find", "result": "ok"})
        assert set(payload) == {"tool_use_id", "tool_name", "result", "status"}

    @pytest.mark.parametrize("value", ["docs", ["docs"], None])
    def test_tool_complete_drops_a_value_that_is_not_an_object(self, value: Any) -> None:
        payload = _complete({"tool_use_id": "t1", "signInRequired": value, "mcpStatus": value})
        assert "signInRequired" not in payload and "mcpStatus" not in payload


def test_the_page_hands_both_to_the_chat() -> None:
    source = (
        Path(__file__).parents[1] / "src" / "spark" / "web" / "static" / "js" / "sse-client.js"
    ).read_text(encoding="utf-8")
    assert "{ signInRequired: data.signInRequired, mcpStatus: data.mcpStatus }" in source
