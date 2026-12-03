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
