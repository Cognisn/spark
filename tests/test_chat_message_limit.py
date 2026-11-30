"""The size of a chat message is an instance setting, ``chat.max_message_kb``.

``POST /stream/chat`` and ``POST /chat/{id}/api/send`` read the request body under that
cap, read afresh on every request. A body over it (by ``Content-Length`` when the client
gives one, and by counting while reading when it does not) is a 413 with a JSON error
that names the limit in KB, answered before the body is parsed, anything is stored or
locked, or a model is called. The error never echoes the message.

Personal mode (SQLite and PostgreSQL) reads the setting from ``config.yaml``; server mode
(warden, PostgreSQL) reads the administrator's instance setting, which only an
administrator can change.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from spark.identity.permissions import ADMINISTRATOR
from spark.instance_settings import registry
from tests.identity_web_helpers import another_client, make_user, sign_in
from tests.test_chat_attachments import ALICE, _as, _conversation
from tests.test_chat_attachments import client as client  # noqa: F401  (a fixture)
from tests.test_chat_attachments import file_settings as file_settings  # noqa: F401
from tests.test_chat_attachments_server import STREAM, Signed
from tests.test_chat_attachments_server import _conversation as _server_conversation
from tests.test_chat_attachments_server import ada as ada  # noqa: F401  (a fixture)
from tests.test_chat_attachments_server import app_client as app_client  # noqa: F401
from tests.test_chat_attachments_server import server_db as server_db  # noqa: F401
from tests.test_chat_message_body import MARKER, KeepsMessages, _no_turn, _real_manager, _stored

KEY = "chat.max_message_kb"
CAP_KB = 2
CAP = CAP_KB * 1024


def _body(cid: int, size: int) -> bytes:
    """A chat send's JSON body of exactly ``size`` bytes, the message holding the marker."""
    empty = json.dumps({"conversation_id": cid, "message": ""}, separators=(",", ":"))
    padding = size - len(empty.encode("utf-8")) - len(MARKER)
    assert padding >= 0
    text = MARKER + "a" * padding
    body = json.dumps({"conversation_id": cid, "message": text}, separators=(",", ":")).encode()
    assert len(body) == size
    return body


def _chunks(body: bytes, size: int = 700) -> Iterator[bytes]:
    for start in range(0, len(body), size):
        yield body[start : start + size]


def _post(client: TestClient, route: str, content: Any) -> Any:
    return client.post(
        route, content=content, headers={**STREAM, "Content-Type": "application/json"}
    )


def _routes(cid: int) -> list[str]:
    return ["/stream/chat", f"/chat/{cid}/api/send"]


def _personal_cap(client: TestClient, kb: int | None) -> None:
    """The personal settings answer ``kb`` for the cap (config.yaml), or nothing."""
    values: dict[str, Any] = {"interface.session_timeout_minutes": 60}
    if kb is not None:
        values[KEY] = kb

    def get(key: str, default: Any = None, **_: Any) -> Any:
        return values.get(key, default)

    client.app.state.ctx.settings.get = get  # type: ignore[attr-defined]


def _refused_cleanly(resp: Any, kb: int) -> None:
    assert resp.status_code == 413, resp.text
    assert resp.headers["content-type"].startswith("application/json")
    error = resp.json()["error"]
    assert f"{kb} KB" in error
    assert MARKER not in resp.text


# -- The setting -------------------------------------------------------------------------------


class TestSetting:
    def test_it_is_an_instance_setting_beside_the_file_limits(self) -> None:
        spec = registry.spec(KEY)
        assert spec.scope is registry.Scope.INSTANCE
        assert spec.kind is registry.Kind.INT
        assert (spec.default, spec.minimum, spec.maximum) == (1024, 1, 10240)
        assert registry.is_offered(KEY)

    @pytest.mark.parametrize("bad", [0, -5, 10241, "lots", 1.5, True])
    def test_out_of_range_or_not_whole_values_are_refused(self, bad: Any) -> None:
        with pytest.raises(registry.InvalidSettingError):
            registry.coerce(KEY, bad)

    @pytest.mark.parametrize("good", [1, 1024, 10240, "2048"])
    def test_in_range_whole_numbers_are_accepted(self, good: Any) -> None:
        assert registry.coerce(KEY, good) == int(good)


# -- Personal mode -------------------------------------------------------------------------------


class TestPersonal:
    @pytest.mark.parametrize("route_index", [0, 1])
    def test_a_message_just_under_the_cap_is_sent(
        self, client: TestClient, route_index: int
    ) -> None:
        _as(client, ALICE)
        stub = _real_manager(client, ALICE)
        cid = _conversation(client, ALICE)
        _personal_cap(client, CAP_KB)

        resp = _post(client, _routes(cid)[route_index], _body(cid, CAP))

        assert resp.status_code == 200, resp.text
        assert stub.user_texts and stub.user_texts[0].startswith(MARKER)

    @pytest.mark.parametrize("route_index", [0, 1])
    def test_a_message_just_over_the_cap_is_a_413_and_nothing_happens(
        self, client: TestClient, route_index: int
    ) -> None:
        _as(client, ALICE)
        stub = _real_manager(client, ALICE)
        cid = _conversation(client, ALICE)
        _personal_cap(client, CAP_KB)

        resp = _post(client, _routes(cid)[route_index], _body(cid, CAP + 1))

        _refused_cleanly(resp, CAP_KB)
        assert stub.user_texts == []
        assert _stored(client, ALICE, cid) == []
        assert _no_turn(client, cid)

    @pytest.mark.parametrize("route_index", [0, 1])
    def test_a_chunked_body_without_a_length_is_counted_while_it_is_read(
        self, client: TestClient, route_index: int
    ) -> None:
        _as(client, ALICE)
        stub = _real_manager(client, ALICE)
        cid = _conversation(client, ALICE)
        _personal_cap(client, CAP_KB)
        route = _routes(cid)[route_index]

        over = client.post(
            route,
            content=_chunks(_body(cid, CAP * 3)),
            headers={**STREAM, "Content-Type": "application/json"},
        )
        _refused_cleanly(over, CAP_KB)
        assert stub.user_texts == []
        assert _stored(client, ALICE, cid) == []
        assert _no_turn(client, cid)

        under = client.post(
            route,
            content=_chunks(_body(cid, CAP)),
            headers={**STREAM, "Content-Type": "application/json"},
        )
        assert under.status_code == 200, under.text

    def test_a_declared_length_over_the_cap_is_refused_before_the_body_is_read(
        self, client: TestClient
    ) -> None:
        from spark.web.endpoints import streaming

        _as(client, ALICE)
        cid = _conversation(client, ALICE)
        _personal_cap(client, CAP_KB)
        read: list[int] = []

        class Declared:
            headers = {"content-length": str(CAP * 50)}

            def __init__(self) -> None:
                self.app = client.app

            async def stream(self) -> Any:
                read.append(1)
                yield b"{}"

        import asyncio

        refused = asyncio.run(streaming.read_capped_body(Declared()))  # type: ignore[arg-type]
        assert getattr(refused, "status_code", None) == 413
        assert read == []
        assert cid

    def test_the_setting_applies_to_the_next_request(self, client: TestClient) -> None:
        _as(client, ALICE)
        stub = _real_manager(client, ALICE)
        cid = _conversation(client, ALICE)
        body = _body(cid, CAP + 512)

        _personal_cap(client, CAP_KB)
        _refused_cleanly(_post(client, "/stream/chat", body), CAP_KB)
        _personal_cap(client, CAP_KB + 1)
        assert _post(client, "/stream/chat", body).status_code == 200
        _personal_cap(client, 1)
        _refused_cleanly(_post(client, f"/chat/{cid}/api/send", body), 1)
        assert len(stub.user_texts) == 1

    def test_without_the_setting_the_cap_is_one_megabyte(self, client: TestClient) -> None:
        _as(client, ALICE)
        stub = _real_manager(client, ALICE)
        cid = _conversation(client, ALICE)
        _personal_cap(client, None)

        assert _post(client, "/stream/chat", _body(cid, 1024 * 1024)).status_code == 200
        refused = _post(client, "/stream/chat", _body(cid, 1024 * 1024 + 1))
        _refused_cleanly(refused, 1024)
        assert len(stub.user_texts) == 1

    def test_the_settings_page_shows_it_and_saving_refuses_out_of_range(
        self, client: TestClient
    ) -> None:
        # The page that holds the other conversation settings.
        assert KEY in _page_keys(client.get("/settings").text)
        for bad in (0, 10241, "lots"):
            resp = client.post("/settings/api/save", json={KEY: bad})
            assert resp.status_code == 400, (bad, resp.text)


def _page_keys(html: str) -> set[str]:
    import re

    return set(re.findall(r'<(?:input|select|textarea|div)\s[^>]*?data-key="([^"$]+)"', html))


# -- Server mode -------------------------------------------------------------------------------

ROOT = "root@example.com"


def _admin(app_client: TestClient) -> TestClient:
    make_user(app_client, ROOT, ADMINISTRATOR)
    browser = another_client(app_client)
    assert sign_in(browser, ROOT).status_code == 303
    return browser


def _set(browser: TestClient, value: Any) -> Any:
    return browser.post("/settings/api/instance", json={KEY: value})


@pytest.mark.postgres
class TestServer:
    @pytest.mark.parametrize("route_index", [0, 1])
    def test_under_is_sent_and_over_is_a_413_that_stores_nothing(
        self, app_client: TestClient, ada: Signed, route_index: int
    ) -> None:
        admin = _admin(app_client)
        stub: KeepsMessages = _real_manager(ada.client, ada.guid)
        cid = _server_conversation(ada)
        route = _routes(cid)[route_index]
        assert _set(admin, CAP_KB).status_code == 200

        refused = _post(ada.client, route, _body(cid, CAP + 1))
        _refused_cleanly(refused, CAP_KB)
        assert stub.user_texts == []
        assert _stored(ada.client, ada.guid, cid) == []
        row = ada.client.app.state.sync_db.fetch_one(  # type: ignore[attr-defined]
            "SELECT 1 FROM conversation_turns WHERE conversation_id = ?", (cid,)
        )
        assert row is None

        sent = _post(ada.client, route, _body(cid, CAP))
        assert sent.status_code == 200, sent.text
        assert stub.user_texts and stub.user_texts[0].startswith(MARKER)

    def test_a_chunked_body_over_the_cap_is_refused(
        self, app_client: TestClient, ada: Signed
    ) -> None:
        admin = _admin(app_client)
        stub = _real_manager(ada.client, ada.guid)
        cid = _server_conversation(ada)
        assert _set(admin, CAP_KB).status_code == 200

        for route in _routes(cid):
            over = ada.client.post(
                route,
                content=_chunks(_body(cid, CAP * 3)),
                headers={**STREAM, "Content-Type": "application/json"},
            )
            _refused_cleanly(over, CAP_KB)
        assert stub.user_texts == []
        assert _stored(ada.client, ada.guid, cid) == []

    def test_the_administrators_change_applies_to_the_next_request(
        self, app_client: TestClient, ada: Signed
    ) -> None:
        admin = _admin(app_client)
        stub = _real_manager(ada.client, ada.guid)
        cid = _server_conversation(ada)
        body = _body(cid, CAP + 512)

        assert _set(admin, CAP_KB).status_code == 200
        _refused_cleanly(_post(ada.client, "/stream/chat", body), CAP_KB)
        assert _set(admin, CAP_KB + 1).status_code == 200
        assert _post(ada.client, "/stream/chat", body).status_code == 200
        assert len(stub.user_texts) == 1

    def test_out_of_range_values_are_refused_and_nothing_changes(
        self, app_client: TestClient, ada: Signed
    ) -> None:
        admin = _admin(app_client)
        assert _set(admin, CAP_KB).status_code == 200
        for bad in (0, -1, 10241, "lots", 1.5):
            resp = _set(admin, bad)
            assert resp.status_code == 400, (bad, resp.text)
        stub = _real_manager(ada.client, ada.guid)
        cid = _server_conversation(ada)
        _refused_cleanly(_post(ada.client, "/stream/chat", _body(cid, CAP + 1)), CAP_KB)
        assert stub.user_texts == []

    def test_a_user_who_is_not_an_administrator_cannot_change_it(
        self, app_client: TestClient, ada: Signed
    ) -> None:
        admin = _admin(app_client)
        assert _set(admin, CAP_KB).status_code == 200

        refused = _set(ada.client, 10240)

        assert refused.status_code == 403
        stub = _real_manager(ada.client, ada.guid)
        cid = _server_conversation(ada)
        _refused_cleanly(_post(ada.client, "/stream/chat", _body(cid, CAP + 1)), CAP_KB)
        assert stub.user_texts == []

    def test_the_default_is_one_megabyte_and_the_setting_is_on_the_admin_page(
        self, app_client: TestClient, ada: Signed
    ) -> None:
        admin = _admin(app_client)
        assert KEY in _page_keys(admin.get("/admin/settings").text)
        stub = _real_manager(ada.client, ada.guid)
        cid = _server_conversation(ada)
        refused = _post(ada.client, "/stream/chat", _body(cid, 1024 * 1024 + 1))
        _refused_cleanly(refused, 1024)
        assert stub.user_texts == []

    def test_the_change_is_audited_without_its_value(
        self, app_client: TestClient, ada: Signed
    ) -> None:
        from warden.audit import AuditQuery, list_events

        from spark.identity import audit as spark_audit
        from spark.identity.db import warden_database

        admin = _admin(app_client)
        assert _set(admin, CAP_KB + 7).status_code == 200
        app: Any = app_client.app

        async def read() -> list[Any]:
            recorder = spark_audit.current()
            if recorder is not None:
                await recorder.drain()
            page = await list_events(
                warden_database(app.state.database),
                AuditQuery(actions=("spark.settings.instance.changed",)),
            )
            return list(page.rows)

        rows = app_client.portal.call(read)  # type: ignore[attr-defined]
        assert KEY in {r.resource_id for r in rows}
        assert str(CAP_KB + 7) not in repr([r.details for r in rows if r.resource_id == KEY])
