"""The plan request routes and the warden directory (MP11), on the real app with warden.

The real app on a PostgreSQL clone at head, signed in as an administrator or as a plain
user. The mail transport is a recording one installed on the app, and the settings are
the test's own.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from spark.database import plan_requests as repo
from spark.identity.permissions import ADMINISTRATOR, USER
from spark.plans.alerts import WardenDirectory
from tests.identity_screen_helpers import plain_client, server_db  # noqa: F401
from tests.identity_web_helpers import make_user, sign_in
from tests.plan_alert_helpers import (
    MANAGED,
    Recorder,
    getter,
    setup,
)
from tests.test_connections_web import connection_runtime

pytestmark = pytest.mark.postgres

ROOT = "root@example.com"
ADA = "ada@example.com"
BASE = "/api/connections/aws-bedrock/plan/requests"
TOP_UP = "topup-100-aud"


def _call(client: TestClient, fn: Any, *args: Any, **kwargs: Any) -> Any:
    app: Any = client.app

    async def run() -> Any:
        return await fn(app.state.database, *args, **kwargs)

    return client.portal.call(run)  # type: ignore[attr-defined]


@pytest.fixture
def mail(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    recorder = Recorder()
    values = getter()
    monkeypatch.setattr("spark.web.endpoints.plans._get", values)
    return recorder


@pytest.fixture
def admin(plain_client: TestClient, mail: Recorder) -> Iterator[TestClient]:  # noqa: F811
    app: Any = plain_client.app
    runtime = connection_runtime(app.state.ctx.secrets)
    app.state.connections = runtime
    app.state.plan_mail_transport = mail
    make_user(plain_client, ROOT, ADMINISTRATOR)
    assert sign_in(plain_client, ROOT).status_code == 303
    _call(plain_client, setup)
    try:
        yield plain_client
    finally:
        runtime.close()


class TestRoutes:
    def test_the_options_and_no_requests_yet(self, admin: TestClient) -> None:
        body = admin.get(BASE).json()
        assert body["configured"] is True and body["requests"] == []
        assert {o["id"] for o in body["options"]} == {TOP_UP, "starter-aud", "team-aud"}
        assert body["limit_per_day"] == 3

    def test_a_request_is_sent_listed_and_cancelled(
        self, admin: TestClient, mail: Recorder
    ) -> None:
        made = admin.post(BASE, json={"option_id": TOP_UP})
        assert made.status_code == 201, made.text
        body = made.json()
        assert body["state"] == "pending" and body["kind"] == "top_up"
        assert "requested_by" not in body
        [(message, to)] = mail.sent
        assert to == "plans@example.net" and message.reply_to == ROOT
        assert f"Requested by: {ROOT} <{ROOT}>" in message.text
        assert [r["id"] for r in admin.get(BASE).json()["requests"]] == [body["id"]]
        assert admin.post(BASE, json={"option_id": TOP_UP}).status_code == 409
        cancelled = admin.delete(f"{BASE}/{body['id']}")
        assert cancelled.status_code == 200 and cancelled.json()["state"] == "cancelled"
        assert admin.delete(f"{BASE}/{body['id']}").status_code == 409
        assert admin.delete(f"{BASE}/nothing").status_code == 404

    def test_a_bad_request(self, admin: TestClient) -> None:
        assert admin.post(BASE, json={}).status_code == 400
        assert admin.post(BASE, json={"option_id": "nothing"}).status_code == 404
        assert admin.get("/api/connections/nothing/plan/requests").status_code == 404
        assert (
            admin.post(
                "/api/connections/nothing/plan/requests", json={"option_id": TOP_UP}
            ).status_code
            == 404
        )
        assert admin.delete("/api/connections/nothing/plan/requests/x").status_code == 404

    def test_a_failed_send_is_shown_and_nothing_is_recorded(
        self, admin: TestClient, mail: Recorder
    ) -> None:
        mail.refuse = True
        resp = admin.post(BASE, json={"option_id": TOP_UP})
        assert resp.status_code == 502 and "could not be sent" in resp.json()["error"]
        assert _call(admin, repo.list_for, MANAGED) == []


class TestPersonalMode:
    def test_a_personal_instance_has_no_plan_routes(
        self, admin: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("spark.web.endpoints.plans._server", lambda: False)
        assert admin.get(BASE).status_code == 404
        assert admin.post(BASE, json={"option_id": TOP_UP}).status_code == 404
        assert admin.delete(f"{BASE}/x").status_code == 404
        assert _call(admin, repo.list_for, MANAGED) == []


class TestWho:
    def test_a_plain_user_is_refused_everything(
        self, plain_client: TestClient, mail: Recorder
    ) -> None:
        app: Any = plain_client.app
        app.state.plan_mail_transport = mail
        make_user(plain_client, ADA, USER)
        assert sign_in(plain_client, ADA).status_code == 303
        _call(plain_client, setup)
        assert plain_client.get(BASE).status_code == 403
        assert plain_client.post(BASE, json={"option_id": TOP_UP}).status_code == 403
        assert plain_client.delete(f"{BASE}/x").status_code == 403
        assert mail.sent == [] and _call(plain_client, repo.list_for, MANAGED) == []

    def test_signed_out_is_refused(self, plain_client: TestClient) -> None:
        assert plain_client.get(BASE).status_code == 401
        assert plain_client.post(BASE, json={"option_id": TOP_UP}).status_code == 401


class TestDirectory:
    def test_administrators_and_a_person_from_warden(self, plain_client: TestClient) -> None:
        make_user(plain_client, ROOT, ADMINISTRATOR)
        make_user(plain_client, ADA, USER)
        app: Any = plain_client.app

        async def ask() -> tuple[Any, Any, Any]:
            directory = WardenDirectory(app.state.database)
            admins = await directory.administrators()
            who = await directory.person(admins[0].guid)
            plain = [p for p in [await directory.person(g) for g in ("nobody",)] if p]
            return admins, who, plain

        admins, who, plain = plain_client.portal.call(ask)  # type: ignore[attr-defined]
        assert [a.email for a in admins] == [ROOT]
        assert who is not None and who.email == ROOT and plain == []

    def test_a_suspended_administrator_is_not_listed(self, plain_client: TestClient) -> None:
        user = make_user(plain_client, ROOT, ADMINISTRATOR)
        app: Any = plain_client.app

        async def ask() -> list[Any]:
            await app.state.database.execute(
                "UPDATE warden.users SET status = 'suspended' WHERE id = CAST(? AS uuid)",
                (str(user),),
            )
            return await WardenDirectory(app.state.database).administrators()

        assert plain_client.portal.call(ask) == []  # type: ignore[attr-defined]
