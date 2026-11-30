"""The chat message travels in the request body, never in a URL.

A prompt in a query string is refused by proxies and firewalls with URL limits (2 to 8 KB
is common) and is written in full to every URL log on the way, so ``POST /stream/chat``
takes the message in a JSON body and answers with the event stream, and
``GET /stream/chat`` (an old page still open after an upgrade) only tells the page to
reload. In personal mode (SQLite and PostgreSQL) and in server mode (warden, PostgreSQL):

* a long message with quotes, apostrophes, newlines, non-ASCII text and an ampersand
  reaches the model unchanged;
* the POST needs the session's CSRF token, like every other POST;
* a malformed body is a 400 that never echoes the message;
* the GET, with a message in its query string, answers one reload event, starts no
  turn, stores nothing, takes no lock and logs nothing of the message.

Every check the turn had on the GET (access, model refusal, skill trigger, attachments,
the turn lock, budget, background turns, cancel) is tested through the POST in the
modules that cover it.
"""

from __future__ import annotations

import inspect
import logging
from typing import Any

import pytest
from fastapi.testclient import TestClient

from spark.database import messages
from spark.web import interactions
from spark.web.endpoints.streaming import RELOAD_MESSAGE
from spark.web.live import bus_for
from spark.web.security import CSRF_HEADER, CSRF_REFUSED
from tests.model_helpers import FakeModels
from tests.test_chat_attachments import ALICE, _as, _conversation, _events
from tests.test_chat_attachments import client as client  # noqa: F401  (a fixture)
from tests.test_chat_attachments import file_settings as file_settings  # noqa: F401
from tests.test_chat_attachments_server import STREAM, Signed
from tests.test_chat_attachments_server import _conversation as _server_conversation
from tests.test_chat_attachments_server import ada as ada  # noqa: F401  (a fixture)
from tests.test_chat_attachments_server import app_client as app_client  # noqa: F401
from tests.test_chat_attachments_server import server_db as server_db  # noqa: F401
from tests.test_conversation_manager import StubLLMService

# A marker no other text in a run contains: found anywhere, the message leaked.
MARKER = "QX7-chat-body-marker-91f3"

# 20,000 characters of what a pasted prompt holds: quotes, apostrophes, newlines,
# non-ASCII text, an ampersand and the characters a query string would have mangled.
_PIECE = (
    f"{MARKER} \"quoted\" and 'single' it's & more + 100% = ? # ; "
    "\nnaïve café, Grüße, 東京, Привет, emoji \U0001f600 \t tab\r\nline\n"
)
LONG = (_PIECE * (20_000 // len(_PIECE) + 1))[:20_000]


class KeepsMessages(StubLLMService):
    """A model that keeps the text of every user message it is sent."""

    def __init__(self) -> None:
        super().__init__()
        self._seen["user_texts"] = []

    def invoke_model(self, messages: list[dict], **kwargs: Any) -> dict:
        last = messages[-1]["content"]
        if isinstance(last, list):
            last = "".join(str(b.get("text", "")) for b in last if isinstance(b, dict))
        self._seen["user_texts"].append(last)
        return dict(self._default_response)

    @property
    def user_texts(self) -> list[str]:
        texts: list[str] = self._seen["user_texts"]
        return texts


def _real_manager(client: TestClient, user_guid: str) -> KeepsMessages:
    from spark.core.conversation_manager import ConversationManager

    stub = KeepsMessages()
    mgr = ConversationManager(
        client.app.state.sync_db,  # type: ignore[attr-defined]
        FakeModels(stub),
        max_tool_iterations=2,
        user_guid=user_guid,
        embedded_tools_config={"embedded_tools": {}},
    )
    mgr._get_llm_service_for_model = lambda model_id: stub  # type: ignore[method-assign]
    mgr._get_vector_index = lambda conversation_id, user_guid: None  # type: ignore[method-assign]
    client.app.state.conversation_manager = mgr  # type: ignore[attr-defined]
    return stub


def _send(client: TestClient, body: Any, **kwargs: Any) -> Any:
    return client.post("/stream/chat", json=body, headers=STREAM, **kwargs)


def _stored(client: TestClient, user_guid: str, cid: int) -> list[Any]:
    rows: list[Any] = client.app.state.sync_db.call(  # type: ignore[attr-defined]
        messages.get_messages, user_guid, cid
    )
    return rows


def _no_turn(client: TestClient, cid: int) -> bool:
    app = client.app
    if interactions.record_for_conversation(app, cid) is not None:
        return False
    if bus_for(app).turn(cid) is not None:
        return False
    running = client.get("/stream/running", headers={"Accept": "application/json"})
    return running.status_code == 200 and cid not in running.json()["conversations"]


def _logged(caplog: pytest.LogCaptureFixture, text: str) -> list[str]:
    """Log lines that contain ``text``, from anything but the test's own HTTP client (which
    logs the URL it was asked to fetch, as a browser's history would)."""
    return [
        r.getMessage()
        for r in caplog.records
        if text in r.getMessage() and not r.name.startswith("httpx")
    ]


def _malformed(cid: int) -> list[tuple[str, Any]]:
    """Bodies that are not a chat send, each with the message where it could be echoed."""
    return [
        ("not json", f"{MARKER} not json"),
        ("a list", [cid, MARKER]),
        ("a string", MARKER),
        ("no conversation", {"message": MARKER}),
        ("conversation as text", {"conversation_id": "seven", "message": MARKER}),
        ("conversation a fraction", {"conversation_id": 1.5, "message": MARKER}),
        ("conversation a boolean", {"conversation_id": True, "message": MARKER}),
        ("conversation null", {"conversation_id": None, "message": MARKER}),
        ("message a number", {"conversation_id": cid, "message": 12345}),
        ("message a list", {"conversation_id": cid, "message": [MARKER]}),
        ("attachments an object", {"conversation_id": cid, "message": MARKER, "attachments": {}}),
        ("attachments of names", {"conversation_id": cid, "message": MARKER, "attachments": [MARKER]}),
    ]  # fmt: skip


def _post_raw(client: TestClient, body: Any) -> Any:
    if isinstance(body, str):
        return client.post(
            "/stream/chat",
            content=body.encode("utf-8"),
            headers={**STREAM, "Content-Type": "application/json"},
        )
    return _send(client, body)


# -- Personal mode -------------------------------------------------------------------------------


class TestPersonal:
    def test_a_long_message_reaches_the_model_unchanged(self, client: TestClient) -> None:
        _as(client, ALICE)
        stub = _real_manager(client, ALICE)
        cid = _conversation(client, ALICE)

        resp = _send(client, {"conversation_id": cid, "message": LONG})

        assert resp.status_code == 200, resp.text
        assert resp.headers["content-type"].startswith("text/event-stream")
        kinds = [e for e, _ in _events(resp.text)]
        assert kinds[0] == "status" and kinds[-1] == "complete"
        assert stub.user_texts and stub.user_texts[0] == LONG
        assert _stored(client, ALICE, cid)[0]["content"] == LONG
        assert _no_turn(client, cid)

    def test_a_conversation_id_sent_as_digits_is_accepted(self, client: TestClient) -> None:
        _as(client, ALICE)
        stub = _real_manager(client, ALICE)
        cid = _conversation(client, ALICE)

        resp = _send(client, {"conversation_id": str(cid), "message": "hello"})

        assert resp.status_code == 200, resp.text
        assert stub.user_texts == ["hello"]

    def test_the_post_needs_the_csrf_token(self, client: TestClient) -> None:
        _as(client, ALICE)
        stub = _real_manager(client, ALICE)
        cid = _conversation(client, ALICE)
        token = client.headers.pop(CSRF_HEADER)
        try:
            resp = _send(client, {"conversation_id": cid, "message": MARKER})
        finally:
            client.headers[CSRF_HEADER] = token

        assert resp.status_code == 403
        assert resp.json()["detail"] == CSRF_REFUSED
        assert MARKER not in resp.text
        assert stub.user_texts == []
        assert _stored(client, ALICE, cid) == []
        assert _no_turn(client, cid)

    def test_a_malformed_body_is_a_400_that_never_echoes_the_message(
        self, client: TestClient
    ) -> None:
        _as(client, ALICE)
        stub = _real_manager(client, ALICE)
        cid = _conversation(client, ALICE)
        for name, body in _malformed(cid):
            resp = _post_raw(client, body)
            assert resp.status_code == 400, (name, resp.status_code, resp.text)
            assert resp.headers["content-type"].startswith("application/json"), name
            assert isinstance(resp.json()["error"], str) and resp.json()["error"], name
            assert MARKER not in resp.text, name
        assert stub.user_texts == []
        assert _stored(client, ALICE, cid) == []
        assert _no_turn(client, cid)

    def test_the_get_answers_only_the_reload_event_and_reads_nothing(
        self, client: TestClient, caplog: pytest.LogCaptureFixture
    ) -> None:
        _as(client, ALICE)
        stub = _real_manager(client, ALICE)
        cid = _conversation(client, ALICE)
        caplog.set_level(logging.DEBUG)

        resp = client.get(
            "/stream/chat",
            params={"conversation_id": cid, "message": LONG, "attachments": "1,2"},
            headers=STREAM,
        )

        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        assert _events(resp.text) == [("error", {"message": RELOAD_MESSAGE, "reload": True})]
        assert MARKER not in resp.text
        assert stub.user_texts == []
        assert _stored(client, ALICE, cid) == []
        assert _no_turn(client, cid)
        assert not _logged(caplog, MARKER)

    def test_the_get_handler_is_never_given_the_request(self) -> None:
        """The handler takes nothing, so it cannot read, log or echo the query string."""
        from spark.web.endpoints.streaming import stream_chat_reload

        assert inspect.signature(stream_chat_reload).parameters == {}


# -- Server mode -------------------------------------------------------------------------------


@pytest.mark.postgres
class TestServer:
    def test_a_long_message_reaches_the_model_unchanged(self, ada: Signed) -> None:
        stub = _real_manager(ada.client, ada.guid)
        cid = _server_conversation(ada)

        resp = _send(ada.client, {"conversation_id": cid, "message": LONG, "attachments": []})

        assert resp.status_code == 200, resp.text
        kinds = [e for e, _ in _events(resp.text)]
        assert kinds[0] == "status" and kinds[-1] == "complete"
        assert stub.user_texts and stub.user_texts[0] == LONG
        assert _stored(ada.client, ada.guid, cid)[0]["content"] == LONG

    def test_the_post_without_the_csrf_token_is_refused(self, ada: Signed) -> None:
        stub = _real_manager(ada.client, ada.guid)
        cid = _server_conversation(ada)
        token = ada.client.headers.pop(CSRF_HEADER)
        try:
            resp = _send(ada.client, {"conversation_id": cid, "message": MARKER})
        finally:
            ada.client.headers[CSRF_HEADER] = token

        assert resp.status_code == 403
        assert resp.json()["detail"] == CSRF_REFUSED
        assert MARKER not in resp.text
        assert stub.user_texts == []
        assert _stored(ada.client, ada.guid, cid) == []

    def test_the_post_with_a_wrong_csrf_token_is_refused(self, ada: Signed) -> None:
        stub = _real_manager(ada.client, ada.guid)
        cid = _server_conversation(ada)
        resp = ada.client.post(
            "/stream/chat",
            json={"conversation_id": cid, "message": MARKER},
            headers={**STREAM, CSRF_HEADER: "not-the-session-token"},
        )
        assert resp.status_code == 403
        assert stub.user_texts == []

    def test_a_malformed_body_is_a_400_that_never_echoes_the_message(self, ada: Signed) -> None:
        stub = _real_manager(ada.client, ada.guid)
        cid = _server_conversation(ada)
        for name, body in _malformed(cid):
            resp = _post_raw(ada.client, body)
            assert resp.status_code == 400, (name, resp.status_code, resp.text)
            assert MARKER not in resp.text, name
        assert stub.user_texts == []
        assert _stored(ada.client, ada.guid, cid) == []

    def test_the_get_answers_only_the_reload_event_and_takes_no_lock(
        self, ada: Signed, caplog: pytest.LogCaptureFixture
    ) -> None:
        stub = _real_manager(ada.client, ada.guid)
        cid = _server_conversation(ada)
        caplog.set_level(logging.DEBUG)

        resp = ada.client.get(
            "/stream/chat", params={"conversation_id": cid, "message": LONG}, headers=STREAM
        )

        assert resp.status_code == 200
        assert _events(resp.text) == [("error", {"message": RELOAD_MESSAGE, "reload": True})]
        assert MARKER not in resp.text
        assert stub.user_texts == []
        assert _stored(ada.client, ada.guid, cid) == []
        row = ada.client.app.state.sync_db.fetch_one(  # type: ignore[attr-defined]
            "SELECT 1 FROM conversation_turns WHERE conversation_id = ?", (cid,)
        )
        assert row is None
        running = ada.client.get("/stream/running", headers={"Accept": "application/json"})
        assert running.json()["conversations"] == []
        assert not _logged(caplog, MARKER)
