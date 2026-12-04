"""A user's own standing on a managed instance, as a page reads it on load (Q147).

The real app on a PostgreSQL clone at head with warden's chain; synthetic users and plan
documents (tests/plans_helpers.py: a 10 AUD plan, 4.725 AUD a call). ``GET
/api/usage/me`` answers the deployment's plan on the managed connection when it is worse
than the user's own credits, so the chat page shows a used-up plan's banner and top-up
hint when it opens or its model changes, before anything is sent. Any other connection
answers the credits as before, a user who may not use the managed connection never sees
the plan, and signed out is refused as before.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from spark.connections.usage import Attribution, UsageRecord
from spark.database import connections as conn_repo
from spark.identity.permissions import ADMINISTRATOR, USER
from spark.usage import plan as meter
from tests import plans_helpers as ph
from tests.credit_helpers import allow, metered, spent
from tests.identity_screen_helpers import plain_client, server_db  # noqa: F401
from tests.identity_web_helpers import another_client, make_user, sign_in
from tests.test_plan_meter import MANAGED, OTHER, SETTINGS, _documents

pytestmark = pytest.mark.postgres

ROOT = "root@example.com"
ADA = "ada@example.com"
GRACE = "grace@example.com"
FETCH = {"Accept": "application/json"}
MODEL = f"{MANAGED}/{ph.MODEL_A}"
PLAN_KEYS = {
    "kind",
    "period",
    "connection_id",
    "connection",
    "unit",
    "available",
    "used",
    "limit",
    "remaining",
    "percent",
    "state",
    "resets_at",
    "connections",
}

_calls = iter(range(1, 1_000_000))


def _call(client: TestClient, fn: Any, *args: Any, **kwargs: Any) -> Any:
    return client.app.state.sync_db.call(fn, *args, **kwargs)  # type: ignore[attr-defined]


def _guid(client: TestClient) -> str:
    return str(client.get("/auth/session", headers=FETCH).json()["user_guid"])


def _signed_in(client: TestClient, email: str, *roles: str) -> TestClient:
    browser = another_client(client)
    make_user(client, email, *roles)
    assert sign_in(browser, email).status_code == 303
    return browser


async def _instance(db: Any) -> None:
    """The deployment's managed connection, another connection, and the plan read."""
    await conn_repo.save_connection(
        db,
        conn_repo.ConnectionRow(MANAGED, "Bedrock", "bedrock", SETTINGS, {}, True, managed=True),
        deployment=True,
    )
    await conn_repo.save_connection(
        db, conn_repo.ConnectionRow(OTHER, "Lab", "bedrock", SETTINGS, {}, True)
    )
    await _documents(db)


def _used(client: TestClient, calls: int, user: str = "someone-else") -> None:
    """Plan calls this month, by anyone: the plan is the deployment's."""
    for _ in range(calls):
        record = UsageRecord(
            attribution=Attribution(user, "chat"),
            connection_id=MANAGED,
            model_id=ph.MODEL_A,
            input_tokens=1_000_000,
            output_tokens=0,
            cache_read_tokens=0,
            cache_write_tokens=0,
            call_id=f"call-{next(_calls)}",
        )
        _call(client, meter.record_call, record, at=datetime.now(UTC))


@pytest.fixture
def admin(plain_client: TestClient) -> TestClient:  # noqa: F811
    make_user(plain_client, ROOT, ADMINISTRATOR)
    assert sign_in(plain_client, ROOT).status_code == 303
    _call(plain_client, _instance)
    return plain_client


def _mine(client: TestClient, query: str = f"?connection={MANAGED}") -> dict[str, Any]:
    resp = client.get(f"/api/usage/me{query}", headers=FETCH)
    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    return resp.json()  # type: ignore[no-any-return]


class TestTheManagedConnection:
    def test_a_used_up_plan_is_reported_on_load(self, admin: TestClient) -> None:
        ada = _signed_in(admin, ADA, USER)
        _call(admin, allow, MANAGED, role=USER)
        _used(admin, 3)
        mine = _mine(ada)
        view = admin.get(f"/api/connections/{MANAGED}/plan", headers=FETCH).json()
        assert (mine["kind"], mine["state"], mine["connection_id"]) == (
            "plan",
            "exceeded",
            MANAGED,
        )
        for key in ("unit", "used", "limit", "resets_at", "period", "state"):
            assert mine[key] == view[key], key

    def test_a_plan_near_its_limit_is_a_warning(self, admin: TestClient) -> None:
        ada = _signed_in(admin, ADA, USER)
        _call(admin, allow, MANAGED, role=USER)
        _used(admin, 2)
        mine = _mine(ada)
        assert (mine["kind"], mine["state"], mine["percent"]) == ("plan", "warning", 94.5)

    def test_a_plan_with_room_left_is_ok(self, admin: TestClient) -> None:
        ada = _signed_in(admin, ADA, USER)
        _call(admin, allow, MANAGED, role=USER)
        mine = _mine(ada)
        assert (mine["kind"], mine["state"]) == ("plan", "ok")

    def test_a_model_change_asks_by_model(self, admin: TestClient) -> None:
        ada = _signed_in(admin, ADA, USER)
        _call(admin, allow, MANAGED, role=USER)
        _used(admin, 3)
        mine = _mine(ada, f"?model={MODEL}")
        assert (mine["kind"], mine["state"]) == ("plan", "exceeded")

    def test_the_users_own_credits_win_when_they_are_worse(self, admin: TestClient) -> None:
        ada = _signed_in(admin, ADA, USER)
        _call(admin, metered, MANAGED)
        _call(admin, allow, MANAGED, role=USER, credits=100)
        _call(admin, spent, _guid(ada), 100, connection_id=MANAGED)
        mine = _mine(ada)
        assert "kind" not in mine
        assert (mine["unit"], mine["state"], mine["limit"]) == ("credits", "exceeded", 100)

    def test_the_answer_carries_only_the_plan_and_the_users_own_connections(
        self, admin: TestClient
    ) -> None:
        ada = _signed_in(admin, ADA, USER)
        grace = _signed_in(admin, GRACE, USER)
        _call(admin, metered, OTHER)
        _call(admin, allow, MANAGED, role=USER)
        _call(admin, allow, OTHER, user=_guid(grace), credits=100)
        _call(admin, spent, _guid(grace), 90, connection_id=OTHER)
        _used(admin, 3, user=_guid(grace))
        mine = _mine(ada)
        assert set(mine) == PLAN_KEYS
        assert mine["connections"] == {}
        text = repr(mine)
        for withheld in (ph.CLIENT_ID, "client", "arn:", "version", "top_ups", _guid(grace)):
            assert withheld not in text, withheld


class TestOtherConnectionsAndPeople:
    def test_an_unmanaged_connection_answers_the_credits_as_before(self, admin: TestClient) -> None:
        ada = _signed_in(admin, ADA, USER)
        _call(admin, metered, OTHER)
        _call(admin, allow, MANAGED, role=USER)
        _call(admin, allow, OTHER, role=USER, credits=100)
        _call(admin, spent, _guid(ada), 85, connection_id=OTHER)
        _used(admin, 3)
        mine = _mine(ada, f"?connection={OTHER}")
        assert "kind" not in mine
        assert (mine["unit"], mine["state"], mine["limit"], mine["connection_id"]) == (
            "credits",
            "warning",
            100,
            OTHER,
        )

    def test_a_user_without_the_connection_is_answered_as_today(self, admin: TestClient) -> None:
        grace = _signed_in(admin, GRACE, USER)
        _call(admin, metered, MANAGED)
        _call(admin, allow, MANAGED, role=ADMINISTRATOR)
        _used(admin, 3)
        mine = _mine(grace)
        assert "kind" not in mine
        assert (mine["unit"], mine["state"], mine["limit"]) == ("credits", "exceeded", 0)

    def test_signed_out_is_refused_as_before(self, admin: TestClient) -> None:
        _used(admin, 3)
        anonymous = another_client(admin)
        assert anonymous.get(f"/api/usage/me?connection={MANAGED}").status_code == 401

    def test_an_administrator_reaches_the_unassigned_managed_connection(
        self, admin: TestClient
    ) -> None:
        _used(admin, 3)
        mine = _mine(admin)
        assert (mine["kind"], mine["state"]) == ("plan", "exceeded")


class TestWithoutAConnection:
    """The debate and panel pages ask without a connection."""

    def test_a_used_up_plan_the_user_may_use_is_reported(self, admin: TestClient) -> None:
        ada = _signed_in(admin, ADA, USER)
        _call(admin, allow, MANAGED, role=USER)
        _used(admin, 3)
        mine = _mine(ada, "")
        assert (mine["kind"], mine["state"], mine["connection_id"]) == (
            "plan",
            "exceeded",
            MANAGED,
        )

    def test_a_plan_the_user_may_not_use_is_never_reported(self, admin: TestClient) -> None:
        grace = _signed_in(admin, GRACE, USER)
        _call(admin, allow, MANAGED, role=ADMINISTRATOR)
        _used(admin, 3)
        mine = _mine(grace, "")
        assert "kind" not in mine
        assert mine["state"] == "unlimited"
