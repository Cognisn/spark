"""The typing signal of a shared conversation (``POST /stream/typing``), end to end.

Server mode on PostgreSQL with warden's chain: Ada owns a conversation shared with Cora
(contributor) and Vic (read-only); Sam is a stranger. Each member watching the
conversation is subscribed to the app's live bus, as ``GET /stream/conversation`` is.

* A contributor's signal reaches every other watcher as a ``typing`` event naming them
  (guid and display name) and whether they type, and never any text the request carried.
* A viewer's signal is refused (403) and nothing is broadcast; a stranger's, and a
  conversation that does not exist, answer 404; a request without the CSRF token is
  refused before it is looked at.
* Nothing is audited and nothing is stored.
* Personal mode has no typing signal (404).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from spark.web.live import Subscription, bus_for
from spark.web.security import CSRF_HEADER
from tests.test_conversation_sharing_web import (  # noqa: F401  (fixtures)
    Person,
    events,
    people,
    script,
    shared,
)
from tests.test_user_scoping_web import client, host, server_db  # noqa: F401

pytestmark = pytest.mark.postgres

TYPING = "/stream/typing"
SECRET = "the words typed so far"


class Watcher:
    """A member's subscription to the conversation's live events, as their page has it."""

    def __init__(self, client: TestClient, cid: int, guid: str) -> None:
        self.portal: Any = client.portal  # type: ignore[attr-defined]
        bus = bus_for(client.app)
        self.bus = bus

        async def subscribe() -> Subscription:
            sub = bus.subscribe(cid, guid)
            # Wait until the replica listens, so nothing sent from now on is missed.
            for _ in range(300):
                if bus.connection() is not None:
                    break
                await asyncio.sleep(0.05)
            assert bus.connection() is not None
            return sub

        self.sub: Subscription = self.portal.call(subscribe)

    def events(self, wait: float = 1.5) -> list[tuple[str, dict[str, Any]]]:
        """Every event that arrives within ``wait`` seconds of the last one."""

        async def drain() -> list[tuple[str, dict[str, Any]]]:
            found: list[tuple[str, dict[str, Any]]] = []
            while True:
                try:
                    item = await asyncio.wait_for(self.sub.queue.get(), wait)
                except TimeoutError:
                    return found
                if Subscription.is_listening(item) is None:
                    found.append((str(item["event"]), dict(item["data"])))

        result: list[tuple[str, dict[str, Any]]] = self.portal.call(drain)
        return result

    def close(self) -> None:
        async def leave() -> None:
            self.bus.unsubscribe(self.sub)

        self.portal.call(leave)


def typing_events(found: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    return [data for kind, data in found if kind == "typing"]


def test_a_contributors_signal_reaches_the_others_with_their_name_and_no_text(
    client: TestClient, people: dict[str, Person], shared: int
) -> None:
    ada, cora = people["ada"], people["cora"]
    watcher = Watcher(client, shared, ada.guid)
    try:
        sent = cora.browser.post(
            TYPING, json={"conversation_id": shared, "typing": True, "text": SECRET}
        )
        assert sent.status_code == 204, sent.text
        stopped = cora.browser.post(TYPING, json={"conversation_id": shared, "typing": False})
        assert stopped.status_code == 204, stopped.text
        found = watcher.events()
    finally:
        watcher.close()
    typing = typing_events(found)
    assert typing == [
        {"user_guid": cora.guid, "name": "cora@example.com", "typing": True},
        {"user_guid": cora.guid, "name": "cora@example.com", "typing": False},
    ], found
    assert SECRET not in json.dumps(found)


def test_the_owner_may_signal_too(
    client: TestClient, people: dict[str, Person], shared: int
) -> None:
    ada, cora = people["ada"], people["cora"]
    watcher = Watcher(client, shared, cora.guid)
    try:
        assert ada.browser.post(TYPING, json={"conversation_id": shared}).status_code == 204
        found = watcher.events()
    finally:
        watcher.close()
    assert typing_events(found) == [
        {"user_guid": ada.guid, "name": "ada@example.com", "typing": True}
    ], found


def test_a_viewers_signal_is_refused_and_not_broadcast(
    client: TestClient, people: dict[str, Person], shared: int
) -> None:
    ada, vic = people["ada"], people["vic"]
    watcher = Watcher(client, shared, ada.guid)
    try:
        refused = vic.browser.post(TYPING, json={"conversation_id": shared, "typing": True})
        assert refused.status_code == 403, refused.text
        found = watcher.events()
    finally:
        watcher.close()
    assert typing_events(found) == [], found


def test_another_users_conversation_answers_404(
    client: TestClient, people: dict[str, Person], shared: int
) -> None:
    ada, sam = people["ada"], people["sam"]
    watcher = Watcher(client, shared, ada.guid)
    try:
        for body in (
            {"conversation_id": shared, "typing": True},
            {"conversation_id": shared + 999, "typing": True},
            {"conversation_id": "not a number"},
            {},
        ):
            assert sam.browser.post(TYPING, json=body).status_code == 404, body
        found = watcher.events()
    finally:
        watcher.close()
    assert typing_events(found) == [], found


def test_the_csrf_token_is_required(
    client: TestClient, people: dict[str, Person], shared: int
) -> None:
    ada, cora = people["ada"], people["cora"]
    watcher = Watcher(client, shared, ada.guid)
    try:
        token = cora.browser.headers.pop(CSRF_HEADER)
        try:
            refused = cora.browser.post(TYPING, json={"conversation_id": shared, "typing": True})
        finally:
            cora.browser.headers[CSRF_HEADER] = token
        assert refused.status_code == 403, refused.text
        found = watcher.events()
    finally:
        watcher.close()
    assert typing_events(found) == [], found


def test_typing_is_neither_audited_nor_stored(
    client: TestClient, people: dict[str, Person], shared: int
) -> None:
    cora = people["cora"]
    tables = "SELECT COUNT(*) AS n FROM conversation_members"
    before = client.app.state.sync_db.fetch_one(tables)  # type: ignore[attr-defined]
    for _ in range(3):
        assert cora.browser.post(TYPING, json={"conversation_id": shared}).status_code == 204
    after = client.app.state.sync_db.fetch_one(tables)  # type: ignore[attr-defined]
    assert dict(before) == dict(after)
    for action in ("spark.conversation.typing", "spark.typing"):
        assert events(client, action) == []


def test_personal_mode_has_no_typing_signal(sqlite_settings: Any) -> None:
    from unittest.mock import MagicMock

    from spark.database import conversations
    from spark.web.server import create_app
    from tests.db_helpers import app_client
    from tests.test_voice_endpoints import _mock_settings_get
    from tests.web_helpers import sign_in as personal_sign_in

    ctx = MagicMock()
    ctx.settings.get = _mock_settings_get
    app = create_app(ctx, first_run=False)
    with app_client(app, sqlite_settings) as c:
        app.state.user_guid = "u1"
        cid = c.app.state.sync_db.call(  # type: ignore[attr-defined]
            conversations.create_conversation, "Mine", "stub/model-a", "u1"
        )
        app.state.conversation_manager = MagicMock()
        personal_sign_in(c)
        assert c.post(TYPING, json={"conversation_id": cid, "typing": True}).status_code == 404
