"""The plan alert settings routes (MP10, Q138), on the real app with warden.

``GET`` and ``PUT /api/connections/{id}/plan/alerts`` read and write the existing
``plans.alerts.*`` instance settings through the instance settings layer. The real app
on a PostgreSQL clone at head, signed in as an administrator or as a plain user.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from spark.identity.permissions import ADMINISTRATOR, USER
from spark.instance_settings import accessor, locks
from spark.plans import alerts
from spark.plans.alerts import WardenDirectory
from spark.web.security import CSRF_HEADER
from tests.identity_screen_helpers import plain_client, server_db  # noqa: F401
from tests.identity_web_helpers import make_user, sign_in
from tests.plan_alert_helpers import MANAGED, MILLION, NOV, Recorder, setup, use
from tests.test_connections_web import connection_runtime

pytestmark = pytest.mark.postgres

ROOT = "root@example.com"
ADA = "ada@example.com"
LIN = "lin@example.com"
BASE = "/api/connections/aws-bedrock/plan/alerts"
RECIPIENTS = "plans.alerts.recipients"


def _call(client: TestClient, fn: Any, *args: Any, **kwargs: Any) -> Any:
    app: Any = client.app

    async def run() -> Any:
        return await fn(app.state.database, *args, **kwargs)

    return client.portal.call(run)  # type: ignore[attr-defined]


@pytest.fixture
def admin(plain_client: TestClient) -> Iterator[TestClient]:  # noqa: F811
    app: Any = plain_client.app
    runtime = connection_runtime(app.state.ctx.secrets)
    app.state.connections = runtime
    make_user(plain_client, ROOT, ADMINISTRATOR)
    assert sign_in(plain_client, ROOT).status_code == 303
    _call(plain_client, setup)
    try:
        yield plain_client
    finally:
        locks.reset()
        runtime.close()


def _guid(client: TestClient, email: str) -> str:
    users = client.get(BASE).json()["users"]
    return str(next(u["guid"] for u in users if u["email"] == email))


class TestRead:
    def test_the_defaults_and_who_can_be_chosen(self, admin: TestClient) -> None:
        make_user(admin, ADA, USER)
        body = admin.get(BASE).json()
        assert {t["threshold"]: t["enabled"] for t in body["thresholds"]} == {
            50: False,
            75: True,
            90: True,
            100: True,
        }
        assert body["recipient"] == "all_admins" and body["locked"] == []
        assert {u["email"] for u in body["users"]} == {ROOT, ADA}

    def test_a_suspended_user_is_not_offered(self, admin: TestClient) -> None:
        user = make_user(admin, LIN, USER)
        app: Any = admin.app

        async def suspend() -> None:
            await app.state.database.execute(
                "UPDATE warden.users SET status = 'suspended' WHERE id = CAST(? AS uuid)",
                (str(user),),
            )

        admin.portal.call(suspend)  # type: ignore[attr-defined]
        assert LIN not in {u["email"] for u in admin.get(BASE).json()["users"]}


class TestWrite:
    def test_values_round_trip(self, admin: TestClient) -> None:
        make_user(admin, ADA, USER)
        guid = _guid(admin, ADA)
        put = admin.put(
            BASE, json={"thresholds": {"50": True, "75": False, "100": False}, "recipient": guid}
        )
        assert put.status_code == 200, put.text
        body = admin.get(BASE).json()
        assert {t["threshold"]: t["enabled"] for t in body["thresholds"]} == {
            50: True,
            75: False,
            90: True,
            100: False,
        }
        assert body["recipient"] == guid
        assert put.json()["recipient"] == guid

    def test_the_recipient_can_return_to_every_administrator(self, admin: TestClient) -> None:
        make_user(admin, ADA, USER)
        guid = _guid(admin, ADA)
        assert admin.put(BASE, json={"recipient": guid}).status_code == 200
        assert admin.put(BASE, json={"recipient": "all_admins"}).status_code == 200
        assert admin.get(BASE).json()["recipient"] == "all_admins"

    def test_a_recipient_who_is_not_an_active_user_is_refused(self, admin: TestClient) -> None:
        resp = admin.put(BASE, json={"recipient": "g-nobody"})
        assert resp.status_code == 400 and "active user" in resp.json()["error"]
        assert admin.get(BASE).json()["recipient"] == "all_admins"

    def test_a_bad_body_is_refused_and_nothing_is_written(self, admin: TestClient) -> None:
        assert admin.put(BASE, json={}).status_code == 400
        assert admin.put(BASE, json={"thresholds": {"60": True}}).status_code == 400
        assert admin.put(BASE, json={"thresholds": {"50": "yes"}}).status_code == 400
        assert admin.put(BASE, json={"thresholds": [50]}).status_code == 400
        assert admin.put(BASE, json={"recipient": 7}).status_code == 400
        assert admin.put(BASE, json={"recipient": ""}).status_code == 400
        # One bad part refuses the whole request.
        both = {"thresholds": {"50": True}, "recipient": "g-nobody"}
        assert admin.put(BASE, json=both).status_code == 400
        assert admin.get(BASE).json()["thresholds"][0]["enabled"] is False

    def test_a_locked_key_is_shown_read_only_and_refused(self, admin: TestClient) -> None:
        locks.configure(["plans.alerts.90.enabled", RECIPIENTS])
        body = admin.get(BASE).json()
        assert set(body["locked"]) == {90, "recipient"}
        assert body["reason"] == locks.REASON
        resp = admin.put(BASE, json={"thresholds": {"90": False}})
        assert resp.status_code == 403 and locks.REASON in resp.json()["error"]
        resp = admin.put(BASE, json={"recipient": "all_admins"})
        assert resp.status_code == 403
        # An unlocked key beside a locked one is refused with it: nothing is written.
        resp = admin.put(BASE, json={"thresholds": {"90": False, "50": True}})
        assert resp.status_code == 403
        assert admin.get(BASE).json()["thresholds"][0]["enabled"] is False

    def test_an_unlocked_key_is_still_written_beside_a_locked_one(self, admin: TestClient) -> None:
        locks.configure(["plans.alerts.90.enabled"])
        assert admin.put(BASE, json={"thresholds": {"50": True}}).status_code == 200
        assert admin.get(BASE).json()["thresholds"][0]["enabled"] is True


class TestRefusals:
    def test_a_connection_that_is_not_the_managed_one_is_404(self, admin: TestClient) -> None:
        other = "/api/connections/nothing/plan/alerts"
        assert admin.get(other).status_code == 404
        assert admin.put(other, json={"thresholds": {"50": True}}).status_code == 404

    def test_an_unmanaged_existing_connection_is_404(self, admin: TestClient) -> None:
        app: Any = admin.app

        async def unmanage() -> None:
            await app.state.database.execute("UPDATE connections SET managed = ?", (False,))

        admin.portal.call(unmanage)  # type: ignore[attr-defined]
        assert admin.get(BASE).status_code == 404
        assert admin.put(BASE, json={"thresholds": {"50": True}}).status_code == 404

    def test_personal_mode_has_no_alert_routes(
        self, admin: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("spark.web.endpoints.plans._server", lambda: False)
        assert admin.get(BASE).status_code == 404
        assert admin.put(BASE, json={"thresholds": {"50": True}}).status_code == 404

    def test_a_plain_user_is_refused(self, plain_client: TestClient) -> None:
        make_user(plain_client, ADA, USER)
        assert sign_in(plain_client, ADA).status_code == 303
        _call(plain_client, setup)
        assert plain_client.get(BASE).status_code == 403
        assert plain_client.put(BASE, json={"thresholds": {"50": True}}).status_code == 403
        assert plain_client.get(BASE).status_code == 403

    def test_signed_out_is_refused(self, plain_client: TestClient) -> None:
        assert plain_client.get(BASE).status_code == 401
        assert plain_client.put(BASE, json={"thresholds": {"50": True}}).status_code == 401

    def test_a_write_without_the_csrf_token_is_refused(self, admin: TestClient) -> None:
        token = admin.headers.pop(CSRF_HEADER)
        try:
            resp = admin.put(BASE, json={"thresholds": {"50": True}})
            assert resp.status_code == 403
        finally:
            admin.headers[CSRF_HEADER] = token
        assert admin.get(BASE).json()["thresholds"][0]["enabled"] is False


class TestTheAlertsFollowTheSettings:
    def test_the_named_recipient_alone_gets_the_next_alert(self, admin: TestClient) -> None:
        make_user(admin, ADA, USER)
        guid = _guid(admin, ADA)
        assert admin.put(BASE, json={"recipient": guid}).status_code == 200
        mail = Recorder()
        app: Any = admin.app

        async def run() -> int | None:
            await use(app.state.database, int(7.5 * MILLION), at=NOV)
            return await alerts.check(
                app.state.database,
                MANAGED,
                get=accessor.get,
                directory=WardenDirectory(app.state.database),
                transport=mail,
                now=NOV,
            )

        assert admin.portal.call(run) == 75  # type: ignore[attr-defined]
        assert mail.to() == [ADA]

    def test_a_threshold_switched_off_here_stays_silent(self, admin: TestClient) -> None:
        body = {"thresholds": {"50": False, "75": False, "90": False, "100": False}}
        assert admin.put(BASE, json=body).status_code == 200
        mail = Recorder()
        app: Any = admin.app

        async def run() -> int | None:
            await use(app.state.database, 11 * MILLION, at=NOV)
            return await alerts.check(
                app.state.database,
                MANAGED,
                get=accessor.get,
                directory=WardenDirectory(app.state.database),
                transport=mail,
                now=NOV,
            )

        assert admin.portal.call(run) is None  # type: ignore[attr-defined]
        assert mail.sent == []
