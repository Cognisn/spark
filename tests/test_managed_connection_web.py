"""The managed connection on the Connections page and API (MP14), and its plan view (MP9).

The real app on a PostgreSQL clone at head with warden's chain, signed in as an
administrator. The deployment's managed connection is stored as ``spark bootstrap``
stores it (``deployment=True``). Every connections route is enumerated: the ones that
would change its service, credentials, Region, residency or processing, or delete it,
answer 409 and change nothing; the client administrator's own fields (name, enabled,
models, metering, assignments) still work. An unmanaged connection is unchanged.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from spark.connections import discovery
from spark.database import connections as repo
from spark.identity.permissions import ADMINISTRATOR
from tests.identity_screen_helpers import plain_client, server_db  # noqa: F401
from tests.identity_web_helpers import make_user, sign_in
from tests.test_connections_web import API, connection_runtime

pytestmark = pytest.mark.postgres

ROOT = "root@example.com"
SETTINGS = {
    "kind": "bedrock",
    "region": "ap-southeast-2",
    "auth": {"mode": "credential_chain"},
    "processing": {
        "regions": ["ap-southeast-2", "ap-southeast-4"],
        "allow_global": False,
    },
}
RESIDENCY = {
    "scopes": ["cross_region", "in_region", "local"],
    "regions": ["ap-southeast-2", "ap-southeast-4"],
}
MANAGED = repo.ConnectionRow(
    "aws-bedrock", "Bedrock", "bedrock", SETTINGS, RESIDENCY, True, managed=True
)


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
    discovery.RESULTS.clear()
    make_user(plain_client, ROOT, ADMINISTRATOR)
    assert sign_in(plain_client, ROOT).status_code == 303
    _call(plain_client, repo.save_connection, MANAGED, deployment=True)
    try:
        yield plain_client
    finally:
        runtime.close()
        discovery.RESULTS.clear()


def _stored(client: TestClient) -> repo.ConnectionRow:
    row = _call(client, repo.get_connection, "aws-bedrock")
    assert row is not None
    return row  # type: ignore[no-any-return]


LOCKED_ROUTES = (
    (
        "put",
        f"{API}/aws-bedrock",
        {"name": "Bedrock", "values": {"region": "us-east-1"}},
    ),
    ("put", f"{API}/aws-bedrock", {"name": "Bedrock", "residency": {"default": True}}),
    ("put", f"{API}/aws-bedrock", {"name": "Bedrock", "values": {}}),
    ("put", f"{API}/aws-bedrock/regions", {"choice": None}),
    (
        "put",
        f"{API}/aws-bedrock/regions",
        {"choice": {"regions": ["ap-southeast-2"], "allow_global": True}},
    ),
    ("delete", f"{API}/aws-bedrock", None),
)


class TestLocked:
    @pytest.mark.parametrize(("method", "path", "body"), LOCKED_ROUTES)
    def test_refused_and_unchanged(
        self, admin: TestClient, method: str, path: str, body: Any
    ) -> None:
        kwargs = {"json": body} if body is not None else {}
        resp = getattr(admin, method)(path, **kwargs)
        assert resp.status_code == 409, resp.text
        assert resp.json() == {
            "error": "This connection is managed by your provider.",
            "managed": True,
        }
        assert _stored(admin) == MANAGED

    def test_shown_as_managed(self, admin: TestClient) -> None:
        one = admin.get(f"{API}/aws-bedrock").json()
        assert one["managed"] is True
        assert one["locked_fields"] == [
            "service",
            "credentials",
            "region",
            "residency",
            "processing",
        ]
        listed = {c["id"]: c for c in admin.get(API).json()["connections"]}
        assert listed["aws-bedrock"]["managed"] is True

    def test_a_request_cannot_set_the_flag(self, admin: TestClient) -> None:
        resp = admin.post(
            API,
            json={"service": "ollama", "name": "Box", "values": {}, "managed": True},
        )
        assert resp.status_code == 201
        box = _call(admin, repo.get_connection, resp.json()["id"])
        assert box.managed is False
        assert admin.get(f"{API}/{box.id}").json()["managed"] is False


class TestClientFields:
    def test_rename(self, admin: TestClient) -> None:
        resp = admin.post(f"{API}/aws-bedrock/rename", json={"name": "Our Bedrock"})
        assert resp.status_code == 200
        stored = _stored(admin)
        assert stored.name == "Our Bedrock" and stored.managed is True
        assert stored.settings == SETTINGS

    def test_disable_and_enable(self, admin: TestClient) -> None:
        assert admin.post(f"{API}/aws-bedrock/enabled", json={"enabled": False}).status_code == 200
        assert _stored(admin).enabled is False
        assert admin.post(f"{API}/aws-bedrock/enabled", json={"enabled": True}).status_code == 200
        assert _stored(admin).managed is True

    def test_models(self, admin: TestClient) -> None:
        # The models route never refuses the managed connection for being managed (this
        # model is not in the stub's listing, so the route answers as for any connection).
        resp = admin.put(
            f"{API}/aws-bedrock/models",
            json={"model_id": "example.model-a-v1:0", "enabled": True, "tier": "higher"},
        )
        assert resp.status_code != 409
        assert "managed" not in resp.json()

    def test_metering(self, admin: TestClient) -> None:
        current = admin.get(f"{API}/aws-bedrock/metering").json()
        current.update({"metered": True, "output_weight": 4})
        resp = admin.put(f"{API}/aws-bedrock/metering", json=current)
        assert resp.status_code == 200, resp.text
        assert _call(admin, repo.get_metering, "aws-bedrock").output_weight == 4.0

    def test_assignments(self, admin: TestClient) -> None:
        resp = admin.put(
            f"{API}/aws-bedrock/assignments",
            json={"role": "user", "monthly_credits": 100},
        )
        assert resp.status_code == 200, resp.text


class TestUnmanaged:
    def test_an_unmanaged_connection_is_unchanged(self, admin: TestClient) -> None:
        box = admin.post(API, json={"service": "ollama", "name": "Box", "values": {}})
        cid = box.json()["id"]
        resp = admin.put(
            f"{API}/{cid}",
            json={"name": "Box", "values": {"base_url": "http://192.0.2.10:11434"}},
        )
        assert resp.status_code == 200, resp.text
        assert admin.delete(f"{API}/{cid}").status_code == 200


class TestPlanView:
    def test_the_managed_plan(self, admin: TestClient) -> None:
        from tests.test_plan_meter import _documents

        _call(admin, _documents)
        resp = admin.get(f"{API}/aws-bedrock/plan")
        assert resp.status_code == 200, resp.text
        view = resp.json()
        assert (view["kind"], view["unit"], view["amount"], view["limit"]) == (
            "plan",
            "AUD",
            "10",
            "10",
        )
        assert (view["used"], view["state"], view["unpriced"]) == ("0", "ok", 0)
        assert view["top_ups"] == []
        for key in ("period", "resets_at", "resets_on", "rates_locked_at", "last_read_at"):
            assert key in view

    def test_unavailable_until_the_documents_are_read(self, admin: TestClient) -> None:
        view = admin.get(f"{API}/aws-bedrock/plan").json()
        assert view["available"] is False and view["state"] == "exceeded"

    def test_another_connection_has_no_plan(self, admin: TestClient) -> None:
        box = admin.post(API, json={"service": "ollama", "name": "Box", "values": {}})
        assert admin.get(f"{API}/{box.json()['id']}/plan").status_code == 404
        assert admin.get(f"{API}/nothing/plan").status_code == 404
