"""The conversation's tools list names every MCP server granted to the caller (decision 357).

``GET /chat/{id}/api/tools`` used to skip a server whose shared client was not
connected, so a per-user server (whose shared client never connects) was never
listed, and a shared server that was reconnecting or failed vanished from the panel.

Guards under test (server mode, PostgreSQL, warden): every granted server is listed,
connected or not, with the caller's status; a per-user server's tools come from the
shared list (decision 355), so they can be switched on and off per conversation, even
before the caller signs in; a server not granted to the caller is never listed; a
person sees their own sign-in state, never another's.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from spark.database import mcp_ops
from spark.identity.permissions import USER
from spark.mcp_integration.servers import to_config
from tests.mcp_oauth_helpers import SyntheticAuthServer
from tests.test_mcp_per_user_web import (  # noqa: F401 - fixtures
    SERVERS,
    _person,
    _signed_in,
    auth,
    config,
    site,
)
from tests.test_mcp_sign_in_browser import _conversation
from tests.test_user_scoping_web import FETCH, server_db  # noqa: F401 - fixture

pytestmark = pytest.mark.postgres

FINANCE = {
    "name": "finance",
    "transport": "http",
    "url": "https://f.example.com/mcp",
    "roles": ["power_user"],
}


@pytest.fixture
def chat_site(site: TestClient) -> TestClient:
    from spark.identity.permissions import ADMINISTRATOR
    from tests.test_conversation_sharing_web import Script, install_runtime

    install_runtime(site.app, Script(), (USER, ADMINISTRATOR))
    app: Any = site.app
    app.state.conversation_manager._mcp_manager = app.state.mcp_manager
    return site


def _tools(browser: TestClient, cid: int) -> dict[str, dict[str, Any]]:
    resp = browser.get(f"/chat/{cid}/api/tools", headers=FETCH)
    assert resp.status_code == 200, resp.text
    return {s["name"]: s for s in resp.json()["mcp_servers"]}


def _with_finance(site: TestClient) -> None:
    """A third server, granted only to power users, whose shared client is connected."""
    app: Any = site.app
    source = app.state.instance_settings

    async def store() -> None:
        await source.set("mcp.servers", [*SERVERS, FINANCE], actor="test")

    site.portal.call(store)  # type: ignore[attr-defined]
    site.portal.call(app.state.mcp_manager.connect_server, to_config(FINANCE, None))  # type: ignore[attr-defined]


class TestEveryGrantedServer:
    def test_a_per_user_server_is_listed_before_the_person_signs_in(
        self, chat_site: TestClient, auth: SyntheticAuthServer
    ) -> None:
        _signed_in(chat_site, auth, "bob@example.com")  # the shared list is read through Bob's
        ada, _ = _person(chat_site, "ada@example.com", USER)
        cid = _conversation(ada)
        listed = _tools(ada, cid)
        assert set(listed) == {"docs", "search"}
        docs = listed["docs"]
        assert docs["sign_in_mode"] == "per_user"
        assert docs["status"]["state"] == "not_signed_in"
        assert [t["name"] for t in docs["tools"]] == ["find"]
        assert listed["search"]["sign_in_mode"] == "shared"
        assert listed["search"]["status"]["state"] == "connected"

    def test_a_signed_in_person_sees_their_own_state(
        self, chat_site: TestClient, auth: SyntheticAuthServer
    ) -> None:
        ada, _ = _signed_in(chat_site, auth, "ada@example.com")
        bob, _ = _person(chat_site, "bob@example.com", USER)
        assert _tools(ada, _conversation(ada))["docs"]["status"]["state"] in (
            "connected",
            "signed_in",
        )
        assert _tools(bob, _conversation(bob))["docs"]["status"]["state"] == "not_signed_in"

    def test_a_per_user_servers_tools_switch_on_and_off_per_conversation(
        self, chat_site: TestClient, auth: SyntheticAuthServer
    ) -> None:
        _signed_in(chat_site, auth, "bob@example.com")
        ada, guid = _person(chat_site, "ada@example.com", USER)
        cid = _conversation(ada)
        assert _tools(ada, cid)["docs"]["enabled"] is True
        resp = ada.post(
            f"/chat/{cid}/api/tools",
            json={"type": "mcp_server", "name": "docs", "enabled": False},
        )
        assert resp.status_code == 200, resp.text
        resp = ada.post(
            f"/chat/{cid}/api/tools",
            json={"type": "embedded", "name": "find", "enabled": False},
        )
        assert resp.status_code == 200, resp.text
        docs = _tools(ada, cid)["docs"]
        assert docs["enabled"] is False
        assert [(t["name"], t["enabled"]) for t in docs["tools"]] == [("find", False)]
        db: Any = chat_site.app.state.sync_db  # type: ignore[attr-defined]
        assert db.call(mcp_ops.is_mcp_server_enabled, guid, cid, "docs") is False
        other = _conversation(ada)
        assert _tools(ada, other)["docs"]["enabled"] is True

    def test_a_shared_server_that_is_not_connected_stays_listed_with_its_state(
        self, chat_site: TestClient
    ) -> None:
        app: Any = chat_site.app
        manager = app.state.mcp_manager
        ada, _ = _person(chat_site, "ada@example.com", USER)
        cid = _conversation(ada)
        manager.servers["search"].connected = False  # its session went; not yet noticed
        listed = _tools(ada, cid)
        assert "search" in listed
        assert listed["search"]["status"]["state"] in ("connected", "reconnecting")
        assert listed["search"]["enabled"] is True

    def test_a_server_not_granted_is_never_listed(
        self, chat_site: TestClient, auth: SyntheticAuthServer
    ) -> None:
        _with_finance(chat_site)
        ada, _ = _person(chat_site, "ada@example.com", USER)
        listed = _tools(ada, _conversation(ada))
        assert "finance" not in listed
        assert set(listed) == {"docs", "search"}
        grace, _ = _person(chat_site, "grace@example.com", USER, "power_user")
        assert set(_tools(grace, _conversation(grace))) == {"docs", "finance", "search"}
