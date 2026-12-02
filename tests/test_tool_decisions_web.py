"""Stored tool decisions in the chat page's tools panel (personal mode, SQLite and PostgreSQL).

``GET /chat/<id>/api/tools/decisions`` lists the signed-in owner's own stored decisions
in the conversation (allowed or denied) and their decisions for all conversations;
``POST /chat/<id>/api/tools/decisions/clear`` clears one of the conversation's, so the
tool's next call asks again. Both need the conversation's MANAGE capability (the
owner, as the tool toggles) and the clear is behind CSRF. A user only ever sees and
clears their own decisions.

Users are switched as the personal-mode tests switch them (``app.state.user_guid``);
server mode is in ``test_tool_decisions_server.py``.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from spark.database import tool_permissions
from spark.web.security import CSRF_HEADER
from tests.test_charts_web import ADA, CORA, SAM, VIC, _as, _db, client, shared  # noqa: F401


def _deny(client: TestClient, cid: int, tool: str, user: str = ADA) -> None:  # noqa: F811
    _db(client).call(tool_permissions.set_tool_permission, cid, tool, "denied", user)


def _url(cid: int) -> str:
    return f"/chat/{cid}/api/tools/decisions"


def test_the_owner_lists_their_decisions(client: TestClient, shared: int) -> None:  # noqa: F811
    _deny(client, shared, "create_diagram")
    _db(client).call(tool_permissions.set_tool_permission, shared, "web_search", "allowed", ADA)
    _db(client).call(tool_permissions.set_global_tool_permission, ADA, "read_file", "allowed")
    _deny(client, shared, "send_email", user=CORA)  # Cora's own, never Ada's
    _as(client, ADA)
    got = client.get(_url(shared))
    assert got.status_code == 200
    assert got.json() == {
        "conversation": [
            {"tool_name": "create_diagram", "state": "denied"},
            {"tool_name": "web_search", "state": "allowed"},
        ],
        "global": [{"tool_name": "read_file", "state": "allowed"}],
    }


def test_clearing_a_deny_makes_the_next_call_prompt(
    client: TestClient, shared: int
) -> None:  # noqa: F811
    from tests.test_tool_permission_unanswered import Harness

    harness = Harness(_db(client), user=ADA, cid=shared)
    _deny(client, shared, "create_diagram")
    harness.answer = "once"
    harness.use("create_diagram")
    assert harness.asked == []  # refused by the stored deny, no dialogue
    _as(client, ADA)
    got = client.post(f"{_url(shared)}/clear", json={"tool_name": "create_diagram"})
    assert got.status_code == 200
    assert client.get(_url(shared)).json()["conversation"] == []
    harness.use("create_diagram")
    assert harness.asked == ["create_diagram"] and harness.ran == ["create_diagram"]


@pytest.mark.parametrize(("who", "status"), [(CORA, 403), (VIC, 403), (SAM, 404)])
def test_nobody_else_lists_or_clears(
    client: TestClient, shared: int, who: str, status: int  # noqa: F811
) -> None:
    _deny(client, shared, "create_diagram")
    _as(client, who)
    assert client.get(_url(shared)).status_code == status
    cleared = client.post(f"{_url(shared)}/clear", json={"tool_name": "create_diagram"})
    assert cleared.status_code == status
    state = _db(client).call(tool_permissions.check_tool_permission, ADA, shared, "create_diagram")
    assert state == "denied"


def test_clearing_never_touches_another_users_decision(
    client: TestClient, shared: int  # noqa: F811
) -> None:
    _deny(client, shared, "create_diagram", user=CORA)
    _as(client, ADA)
    assert (
        client.post(f"{_url(shared)}/clear", json={"tool_name": "create_diagram"}).status_code
        == 200
    )
    state = _db(client).call(tool_permissions.check_tool_permission, CORA, shared, "create_diagram")
    assert state == "denied"


def test_the_clear_needs_the_csrf_token(client: TestClient, shared: int) -> None:  # noqa: F811
    _deny(client, shared, "create_diagram")
    _as(client, ADA)
    token = client.headers.pop(CSRF_HEADER)
    try:
        got = client.post(f"{_url(shared)}/clear", json={"tool_name": "create_diagram"})
        assert got.status_code == 403
    finally:
        client.headers[CSRF_HEADER] = token
    state = _db(client).call(tool_permissions.check_tool_permission, ADA, shared, "create_diagram")
    assert state == "denied"


@pytest.mark.parametrize("body", [{}, {"tool_name": ""}, {"tool_name": 3}, ["x"]])
def test_a_malformed_clear_is_refused(
    client: TestClient, shared: int, body: Any  # noqa: F811
) -> None:
    _as(client, ADA)
    assert client.post(f"{_url(shared)}/clear", json=body).status_code == 400


def test_the_tools_panel_shows_and_clears_decisions() -> None:
    from pathlib import Path

    html = (
        Path(__file__).resolve().parents[1] / "src" / "spark" / "web" / "templates" / "chat.html"
    ).read_text(encoding="utf-8")
    assert "/api/tools/decisions" in html
    assert "/api/tools/decisions/clear" in html
    assert "Stored tool decisions" in html
