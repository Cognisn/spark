"""Server mode, through the real app: warden's mail and the test message through the SES role.

The app runs on a PostgreSQL clone at head with warden attached; users are
synthetic. ``mail.transport`` ``ses_role`` is saved on the instance settings, and
the sending role's STS and SES clients are stubbed (tests/test_mail_ses.py), so
nothing reaches AWS. Each message is audited as ``spark.mail.sent`` by kind,
transport and outcome, never an address or content.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from warden.audit import AuditQuery, list_events
from warden.audit.store import AuditRow

from spark.identity import audit as spark_audit
from spark.identity.db import warden_database
from spark.identity.permissions import ADMINISTRATOR
from spark.mail import ses
from spark.mode import DatabaseSettings
from tests.identity_screen_helpers import message_of, post_form, server_db  # noqa: F401
from tests.identity_web_helpers import (
    another_client,
    make_user,
    server_client,
    sign_in,
    write_config,
)
from tests.test_instance_settings_web import MemorySecrets
from tests.test_mail_ses import ACCOUNT, REGION, ROLE_ARN, SENDER, StubClients

pytestmark = pytest.mark.postgres

ROOT = "root@example.com"
GRACE = "grace@example.com"


@pytest.fixture
def client(tmp_path: Path, server_db: DatabaseSettings) -> Iterator[TestClient]:
    with server_client(write_config(tmp_path / "config.yaml"), server_db, MemorySecrets()) as c:
        yield c


@pytest.fixture
def admin(client: TestClient) -> TestClient:
    make_user(client, ROOT, ADMINISTRATOR)
    browser = another_client(client)
    assert sign_in(browser, ROOT).status_code == 303
    return browser


@pytest.fixture
def stubbed() -> Iterator[StubClients]:
    clients = StubClients()
    ses.use_clients(clients)
    yield clients
    ses.reset()


def _configure(admin: TestClient, **extra: Any) -> None:
    resp = admin.post(
        "/settings/api/instance",
        json={
            "mail.transport": "ses_role",
            "mail.ses.role_arn": ROLE_ARN,
            "mail.ses.region": REGION,
            "mail.ses.sender_address": SENDER,
            "mail.ses.sender_name": "Spark",
            "mail.ses.instance_id": "acme01",
            **extra,
        },
    )
    assert resp.status_code == 200, resp.text


def _rows(client: TestClient, action: str) -> list[AuditRow]:
    app: Any = client.app

    async def read() -> list[AuditRow]:
        audit = spark_audit.current()
        if audit is not None:
            await audit.drain()
        page = await list_events(warden_database(app.state.database), AuditQuery(actions=(action,)))
        return page.rows

    rows: list[AuditRow] = client.portal.call(read)  # type: ignore[attr-defined]
    return rows


class TestInvitations:
    def test_an_invitation_goes_through_the_role_and_is_audited_without_the_address(
        self, admin: TestClient, client: TestClient, stubbed: StubClients
    ) -> None:
        _configure(admin)
        stubbed.expect_assume()
        stubbed.expect_send()
        page = admin.get("/admin/invitations")
        resp = post_form(admin, "/admin/invitations", page, email=GRACE, display_name="Grace")
        assert resp.status_code == 200, resp.text
        assert "The link is sent." in resp.text
        assert "/auth/invitation?token=" not in resp.text
        stubbed.done()
        [row] = _rows(client, spark_audit.MAIL_SENT)
        assert (row.outcome, row.resource_type, row.resource_id) == (
            "success",
            "mail",
            "invitation",
        )
        assert row.details["transport"] == "ses_role" and row.details["delivery"] == "sent"
        for hidden in (GRACE, SENDER, ACCOUNT, "token"):
            assert hidden not in repr(row.details)

    def test_a_refused_role_shows_no_link_and_is_audited_with_the_fixed_reason(
        self, admin: TestClient, client: TestClient, stubbed: StubClients
    ) -> None:
        _configure(admin)
        stubbed.sts.add_client_error("assume_role", "AccessDenied", ACCOUNT, 403)
        page = admin.get("/admin/invitations")
        resp = post_form(admin, "/admin/invitations", page, email=GRACE)
        assert resp.status_code == 502
        assert message_of(resp) == "The invitation could not be sent."
        assert "/auth/invitation?token=" not in resp.text and ACCOUNT not in resp.text
        [row] = _rows(client, spark_audit.MAIL_SENT)
        assert row.outcome == "failure"
        assert row.details["reason"] == ses.ROLE_REFUSED
        assert ACCOUNT not in repr(row.details)


class TestTestMessage:
    def test_the_test_message_goes_through_the_role(
        self, admin: TestClient, client: TestClient, stubbed: StubClients
    ) -> None:
        _configure(admin)
        stubbed.expect_assume()
        stubbed.expect_send()
        resp = admin.post("/settings/api/mail/test", json={})
        assert resp.status_code == 200, resp.text
        stubbed.done()
        [row] = _rows(client, spark_audit.MAIL_SENT)
        assert (row.outcome, row.resource_id) == ("success", "test")
        assert resp.json() == {"status": "ok", "to": ROOT, "via": "Amazon SES"}
        [tested] = _rows(client, "spark.mail.test_sent")
        assert (tested.outcome, tested.resource_id) == ("success", "mail.ses")
        for hidden in (ROLE_ARN, ACCOUNT, REGION, SENDER):
            assert hidden not in resp.text and hidden not in repr(tested.details)

    def test_a_refusal_answers_502_with_the_fixed_reason(
        self, admin: TestClient, client: TestClient, stubbed: StubClients
    ) -> None:
        _configure(admin)
        stubbed.expect_assume()
        stubbed.ses.add_client_error("send_email", "SendingPausedException", ACCOUNT, 400)
        resp = admin.post("/settings/api/mail/test", json={})
        assert resp.status_code == 502
        assert resp.json() == {"status": "error", "reason": ses.PAUSED}
        [row] = _rows(client, "spark.mail.test_sent")
        assert row.outcome == "failure" and ACCOUNT not in repr(row.details)
        assert row.resource_id == "mail.ses"


# -- The settings page and its save check ---------------------------------------------------


def _stored(client: TestClient) -> dict[str, Any]:
    sync_db = client.app.state.sync_db  # type: ignore[attr-defined]
    rows = sync_db.fetch_all("SELECT key, value FROM instance_settings")
    return {str(r["key"]): r["value"] for r in rows}


class TestSettingsPage:
    def test_the_mail_page_offers_the_transport_and_the_role(self, admin: TestClient) -> None:
        text = admin.get("/admin/mail").text
        for key in ("mail.transport", "mail.smtp.host", *ses.MAIL_SES_KEYS):
            assert f'data-key="{key}"' in text, key
        assert 'id="btn-mail-test"' in text

    def test_the_saved_role_is_shown_but_the_external_id_never(
        self, admin: TestClient, client: TestClient
    ) -> None:
        _configure(admin, **{"mail.ses.external_id": "external-id-dev-only"})
        text = admin.get("/admin/mail").text
        assert 'value="acme01"' in text
        assert "external-id-dev-only" not in text

    @pytest.mark.parametrize(
        ("change", "key"),
        [
            ({"mail.ses.region": "Sydney"}, ses.REGION),
            ({"mail.ses.role_arn": "arn:aws:iam::1:role/x"}, ses.ROLE_ARN),
            ({"mail.ses.instance_id": ""}, ses.INSTANCE_ID),
            ({"mail.ses.sender_address": "not an address"}, ses.SENDER_ADDRESS),
            ({"mail.ses.configuration_set": "has space"}, ses.CONFIGURATION_SET),
            ({"mail.ses.external_id": "x"}, ses.EXTERNAL_ID),
        ],
    )
    def test_a_role_combination_ses_may_not_use_is_refused_before_anything_is_written(
        self, admin: TestClient, client: TestClient, change: dict[str, str], key: str
    ) -> None:
        resp = admin.post(
            "/settings/api/instance",
            json={
                "mail.transport": "ses_role",
                "mail.ses.role_arn": ROLE_ARN,
                "mail.ses.region": REGION,
                "mail.ses.sender_address": SENDER,
                "mail.ses.instance_id": "acme01",
                **change,
            },
        )
        assert resp.status_code == 400, resp.text
        assert resp.json()["keys"] == [key]
        assert ROLE_ARN not in resp.text and ACCOUNT not in resp.text
        assert _stored(client) == {}

    def test_choosing_the_role_alone_needs_its_settings(
        self, admin: TestClient, client: TestClient
    ) -> None:
        resp = admin.post("/settings/api/instance", json={"mail.transport": "ses_role"})
        assert resp.status_code == 400
        assert resp.json()["keys"] == [ses.ROLE_ARN]
        assert _stored(client) == {}

    def test_one_change_is_checked_with_the_saved_settings(
        self, admin: TestClient, client: TestClient
    ) -> None:
        _configure(admin)
        before = _stored(client)
        resp = admin.post("/settings/api/instance", json={"mail.ses.region": "eu-west-1 "})
        assert resp.status_code == 400
        assert resp.json()["keys"] == [ses.REGION]
        assert _stored(client) == before
        ok = admin.post("/settings/api/instance", json={"mail.ses.region": "eu-west-1"})
        assert ok.status_code == 200, ok.text

    def test_smtp_settings_are_not_checked_while_the_role_is_the_transport(
        self, admin: TestClient
    ) -> None:
        _configure(admin)
        resp = admin.post("/settings/api/instance", json={"mail.smtp.host": "smtp.example.com"})
        assert resp.status_code == 200, resp.text

    def test_without_a_transport_the_test_says_mail_is_not_set_up(self, admin: TestClient) -> None:
        from spark.web.endpoints.settings import MAIL_NOT_SET_UP

        resp = admin.post("/settings/api/mail/test", json={})
        assert resp.status_code == 409
        assert resp.json() == {"status": "error", "reason": MAIL_NOT_SET_UP}
        assert "mail.smtp.host" not in MAIL_NOT_SET_UP
