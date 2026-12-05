"""Where a turn's own context goes in every call of the tool loop (no live model).

The turn context (``<spark-turn-context>``, which says it is not the user's message) is
carried by the user message that opened the turn, after the user's words, on every
call of the turn. A tool-results message, which also has the user role, never carries
it: a model that saw the block on a message holding only tool results read it as an
empty message from the user and asked again, turn after turn.

A turn opened by a button reply is a message the person sends (the page fills it with
the chosen option), so it reaches the same loop. A button's saved call
(``ConversationManager.run_button_call``) and a scheduled action never call the model
through this loop, so they carry no turn context.
"""

from __future__ import annotations

from typing import Any

import pytest
from conduit import CacheBreakpoint, Message, ModelRequest, TextBlock, ToolResultBlock
from conduit.providers.stub import StubToolCall, StubTurn

from spark.core.conversation_manager import TURN_CONTEXT_TAG, ConversationManager
from tests.model_helpers import stub_connection, stub_runtime

MODEL = "stub/stub-echo"
USER = "u-placement"
TOOL = {
    "name": "search_corpus",
    "description": "Search the synthetic corpus.",
    "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}},
}
QUESTION = "Who registered example.org?"
REPLY = "Check example.net as well"
CLICK_NOTE = "Button clicks since the last turn: the person chose 'Check example.net as well'."


class Recorder:
    """For each turn: one tool call, then an answer. Keeps every request."""

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    def __call__(self, request: ModelRequest, index: int) -> StubTurn:
        self.requests.append(request)
        if index % 2 == 0:
            return StubTurn(
                tool_calls=(
                    StubToolCall(name="search_corpus", input={"q": f"q{index}"}, id=f"c{index}"),
                )
            )
        return StubTurn(text=f"Answer {index}.")


def _run(sync_db: Any, messages: list[str], *, clicks: dict[str, str] | None = None) -> Recorder:
    recorder = Recorder()
    runtime = stub_runtime(
        sync_db, connections=[stub_connection(script="rec")], scripts={"rec": recorder}
    )
    try:
        mgr = ConversationManager(sync_db, runtime, max_tool_iterations=5, user_guid=USER)
        mgr._get_vector_index = lambda conversation_id, user_guid: None  # type: ignore[method-assign]
        mgr._retrieve_relevant_context = lambda *a, **k: None  # type: ignore[method-assign]
        mgr._execute_tools = lambda conversation_id, calls, user_guid, **k: [  # type: ignore[method-assign]
            {
                "type": "tool_result",
                "tool_use_id": c["id"],
                "content": "A synthetic result.",
            }
            for c in calls
        ]
        sent: dict[str, str] = {}

        def click_note(conversation_id: int, message_id: int, user_guid: str) -> str:
            return (clicks or {}).get(sent["text"], "")

        mgr._click_note = click_note  # type: ignore[method-assign]
        cid = mgr.create_conversation("Synthetic placement", MODEL, USER)
        for text in messages:
            sent["text"] = text
            mgr.send_message(cid, text, USER, tools=[TOOL])
    finally:
        runtime.close()
    return recorder


def _is_context(block: Any) -> bool:
    return isinstance(block, TextBlock) and block.text.startswith(f"<{TURN_CONTEXT_TAG}")


def _carriers(request: ModelRequest) -> list[int]:
    """Indexes of the messages that carry turn-context text anywhere."""
    return [
        i
        for i, m in enumerate(request.messages)
        if any(isinstance(b, TextBlock) and TURN_CONTEXT_TAG in b.text for b in m.content)
    ]


def _opening(request: ModelRequest, text: str) -> int:
    """The index of the user message whose own words are ``text``."""
    found = [
        i
        for i, m in enumerate(request.messages)
        if m.role == "user" and m.content and getattr(m.content[0], "text", None) == text
    ]
    assert len(found) == 1, found
    return found[0]


def _context(message: Message) -> str:
    texts = [str(getattr(b, "text", "")) for b in message.content if _is_context(b)]
    assert len(texts) == 1
    return texts[0]


def _assert_on_opening(request: ModelRequest, text: str) -> str:
    opening = _opening(request, text)
    assert _carriers(request) == [opening]
    message = request.messages[opening]
    words = [i for i, b in enumerate(message.content) if getattr(b, "text", None) == text]
    where = [i for i, b in enumerate(message.content) if _is_context(b)]
    assert words and where and where[0] > words[0]  # after the user's words
    for m in request.messages:
        if any(isinstance(b, ToolResultBlock) for b in m.content):
            assert not any(
                isinstance(b, TextBlock) and TURN_CONTEXT_TAG in b.text for b in m.content
            )
    return _context(message)


class TestPlacement:
    def test_every_call_puts_it_on_the_opening_message(self, sync_db: Any) -> None:
        requests = _run(sync_db, [QUESTION]).requests
        assert len(requests) == 2
        # The second call's last message holds only the tool results.
        last = requests[1].messages[-1]
        assert last.role == "user"
        assert any(isinstance(b, ToolResultBlock) for b in last.content)
        contexts = [_assert_on_opening(r, QUESTION) for r in requests]
        assert contexts[0] == contexts[1]  # the same on every call of the turn

    def test_a_button_reply_turn_carries_it_on_the_reply(self, sync_db: Any) -> None:
        requests = _run(sync_db, [QUESTION, REPLY], clicks={REPLY: CLICK_NOTE}).requests
        assert len(requests) == 4
        for request in requests[2:]:
            context = _assert_on_opening(request, REPLY)
            assert CLICK_NOTE in context
            # The earlier turn's opening message is sent as it was stored.
            earlier = request.messages[_opening(request, QUESTION)]
            assert [b for b in earlier.content if not isinstance(b, CacheBreakpoint)] == [
                TextBlock(text=QUESTION)
            ]

    def test_without_caching_too(self, sync_db: Any) -> None:
        from spark.database import conversations

        recorder = Recorder()
        runtime = stub_runtime(
            sync_db,
            connections=[stub_connection(script="rec")],
            scripts={"rec": recorder},
        )
        try:
            mgr = ConversationManager(
                sync_db,
                runtime,
                max_tool_iterations=5,
                user_guid=USER,
                prompt_caching=False,
            )
            mgr._get_vector_index = lambda conversation_id, user_guid: None  # type: ignore[method-assign]
            mgr._execute_tools = lambda conversation_id, calls, user_guid, **k: [  # type: ignore[method-assign]
                {"type": "tool_result", "tool_use_id": c["id"], "content": "A result."}
                for c in calls
            ]
            cid = mgr.create_conversation("Synthetic placement", MODEL, USER)
            sync_db.call(conversations.update_conversation, cid, USER, prompt_caching=0)
            mgr.send_message(cid, QUESTION, USER, tools=[TOOL])
        finally:
            runtime.close()
        assert len(recorder.requests) == 2
        for request in recorder.requests:
            _assert_on_opening(request, QUESTION)
            assert not any(
                isinstance(b, CacheBreakpoint) for m in request.messages for b in m.content
            )


class TestHistoryWindow:
    @pytest.mark.parametrize("window", [1, 2])
    def test_a_short_window_still_sends_the_opening_message(
        self, sync_db: Any, window: int
    ) -> None:
        """A conversation that keeps only its last messages still sends the whole current
        turn, from the message that opened it, so the context has its message."""
        from spark.database import conversations

        recorder = Recorder()
        runtime = stub_runtime(
            sync_db,
            connections=[stub_connection(script="rec")],
            scripts={"rec": recorder},
        )
        try:
            mgr = ConversationManager(sync_db, runtime, max_tool_iterations=5, user_guid=USER)
            mgr._get_vector_index = lambda conversation_id, user_guid: None  # type: ignore[method-assign]
            mgr._execute_tools = lambda conversation_id, calls, user_guid, **k: [  # type: ignore[method-assign]
                {"type": "tool_result", "tool_use_id": c["id"], "content": "A result."}
                for c in calls
            ]
            cid = mgr.create_conversation("Synthetic placement", MODEL, USER)
            sync_db.call(
                conversations.update_conversation,
                cid,
                USER,
                max_history_messages=window,
            )
            mgr.send_message(cid, QUESTION, USER, tools=[TOOL])
        finally:
            runtime.close()
        second = recorder.requests[1]
        assert second.messages[0].role == "user"
        _assert_on_opening(second, QUESTION)
        assert len(second.messages) == 3  # the opening message, the call, its results


class TestTurnHistory:
    def test_the_previous_opening_is_the_persons_last_message(self, sync_db: Any) -> None:
        """Tool results and a cancellation marker are user messages too, but neither
        opened a turn."""
        import json

        from spark.database import messages as msg_db

        runtime = stub_runtime(sync_db, connections=[stub_connection(script="echo")])
        try:
            mgr = ConversationManager(sync_db, runtime, user_guid=USER)
            cid = mgr.create_conversation("Synthetic history", MODEL, USER)
            rows = [
                ("user", QUESTION),
                ("assistant", json.dumps([{"type": "tool_use", "id": "t1", "name": "x"}])),
                (
                    "user",
                    "[TOOL_RESULTS]"
                    + json.dumps([{"type": "tool_result", "tool_use_id": "t1", "content": "r"}]),
                ),
                ("assistant", "An answer."),
                ("user", "[TURN CANCELLED at a synthetic time]\n\nThe user cancelled this turn."),
                ("user", REPLY),
            ]
            ids = [
                sync_db.call(msg_db.add_message, cid, role, content, 1, USER)
                for role, content in rows
            ]
            history, opening, previous = mgr._turn_history(cid, USER, opening_id=ids[-1])
            assert (opening, previous) == (5, 0)
            assert history[opening]["content"] == REPLY
            # Without an opening message nothing is placed.
            assert mgr._turn_history(cid, USER)[1:] == (None, None)
        finally:
            runtime.close()
