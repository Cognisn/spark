"""The system mail interface (spark.mail): one way out for warden's mail and SPARK's notices.

The transport is chosen at each message from the ``mail.transport`` instance
setting: SMTP as before, or Amazon SES through the sending role (stubbed here,
see tests/test_mail_ses.py). Every message is audited by kind, transport and
outcome, never an address, a subject or content. With no transport, warden's
messages still go to LinkCapture and SPARK's own notices are not sent.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from warden.identity import MailKind, MailMessage

from spark.identity import audit
from spark.identity import mail as identity_mail
from spark.identity.mail import InstanceMail, LinkCapture, captured
from spark.instance_settings import accessor
from spark.mail import (
    KINDS,
    MAX_RECIPIENTS,
    Delivery,
    MailNotConfigured,
    MailRefused,
    SystemMessage,
    ses,
    system,
)
from spark.projects import notices
from tests.fake_smtp import FakeSmtp
from tests.test_instance_settings_web import MemorySecrets
from tests.test_mail_ses import ACCOUNT, REGION, ROLE_ARN, SENDER, StubClients

ADA = "ada@example.com"
GRACE = "grace@example.com"
LINK = "https://spark.example.com/auth/invitation?token=tok-dev-only-91"


class _Konfig:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)


@pytest.fixture
def mail_settings() -> Iterator[Callable[..., None]]:
    """Install a settings source holding ``mail.*`` values (reset afterwards)."""

    def install(**values: Any) -> None:
        accessor.configure(accessor.FileSettings(_Konfig(dict(values))))

    yield install
    accessor.reset()


SES_VALUES: dict[str, Any] = {
    "mail.transport": "ses_role",
    "mail.ses.role_arn": ROLE_ARN,
    "mail.ses.region": REGION,
    "mail.ses.sender_address": SENDER,
    "mail.ses.sender_name": "Spark",
    "mail.ses.instance_id": "acme01",
}


@pytest.fixture
def stubbed() -> Iterator[StubClients]:
    """SES through the role, with the module's client factory stubbed and its cache empty."""
    clients = StubClients()
    ses.use_clients(clients)
    yield clients
    ses.reset()


@pytest.fixture
def audited(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, dict[str, Any]]]:
    events: list[tuple[str, str, dict[str, Any]]] = []

    async def emit(action: str, outcome: str = "success", **fields: Any) -> int:
        events.append((action, outcome, fields))
        return 1

    monkeypatch.setattr(audit, "emit", emit)
    return events


def _message(*to: str, kind: str = "plan_alert") -> SystemMessage:
    return SystemMessage(kind=kind, to=to or (ADA,), subject="Plan at 75%", text="Body text")


def _warden(kind: MailKind = MailKind.INVITATION) -> MailMessage:
    return MailMessage(
        kind=kind,
        to=ADA,
        subject="You have been invited",
        text=f"Accept: {LINK}\n",
        html=f'<a href="{LINK}">Accept</a>',
        from_address=None,
        from_name="Example Org",
        reply_to="help@example.com",
    )


class Recorder:
    """A transport that records what it was given, refusing the addresses in ``refuse``."""

    name = "smtp"
    label = "SMTP"

    def __init__(self, refuse: tuple[str, ...] = ()) -> None:
        self.sent: list[tuple[SystemMessage, str]] = []
        self.refuse = refuse

    async def deliver(self, message: SystemMessage, to: str) -> None:
        if to in self.refuse:
            raise MailRefused("the mail server refused the recipient")
        self.sent.append((message, to))


# -- The message --------------------------------------------------------------------------


class TestSystemMessage:
    def test_the_kinds_cover_warden_spark_and_the_plan_notices(self) -> None:
        assert {kind.value for kind in MailKind} <= KINDS
        assert {
            "test",
            "conversation_shared",
            "conversation_transferred",
            "project_shared",
            "project_transferred",
            "project_deleted",
            "plan_alert",
            "plan_request",
        } <= KINDS

    def test_an_unknown_kind_is_refused(self) -> None:
        with pytest.raises(ValueError, match="kind"):
            SystemMessage(kind="newsletter", to=(ADA,), subject="s", text="t")

    @pytest.mark.parametrize(
        "to",
        [
            (),
            ("postmaster",),
            (f"{ADA}\r\nBcc: x@example.com",),
            ("a b@example.com",),
            (f"{ADA}, {GRACE}",),
            tuple(f"user{i}@example.com" for i in range(MAX_RECIPIENTS + 1)),
        ],
    )
    def test_recipients_are_one_to_fifty_single_addresses(self, to: tuple[str, ...]) -> None:
        with pytest.raises(ValueError) as refused:
            SystemMessage(kind="plan_alert", to=to, subject="s", text="t")
        for address in to[:2]:
            assert address not in str(refused.value)

    def test_fifty_recipients_are_accepted(self) -> None:
        to = tuple(f"user{i}@example.com" for i in range(MAX_RECIPIENTS))
        assert len(SystemMessage(kind="plan_alert", to=to, subject="s", text="t").to) == 50

    def test_a_subject_or_reply_to_holds_no_line_break(self) -> None:
        with pytest.raises(ValueError):
            SystemMessage(kind="plan_alert", to=(ADA,), subject="a\nBcc: x", text="t")
        with pytest.raises(ValueError):
            SystemMessage(kind="plan_alert", to=(ADA,), subject="s", text="t", reply_to="x\ny")
        with pytest.raises(ValueError):
            SystemMessage(kind="plan_alert", to=(ADA,), subject="s", text="t", from_name="a\nb")

    def test_its_repr_shows_the_kind_only(self) -> None:
        shown = repr(
            SystemMessage(kind="plan_alert", to=(ADA,), subject="Secret plan", text="Body text")
        )
        assert "plan_alert" in shown
        for hidden in (ADA, "Secret plan", "Body text"):
            assert hidden not in shown


# -- Delivery -----------------------------------------------------------------------------


class TestDeliver:
    async def test_one_message_per_recipient(self, audited: list[Any]) -> None:
        transport = Recorder()
        result = await system.deliver(_message(ADA, GRACE), None, transport=transport)
        assert [to for _, to in transport.sent] == [ADA, GRACE]
        assert result == [Delivery(ADA, "sent"), Delivery(GRACE, "sent")]

    async def test_one_failure_does_not_stop_the_rest(self, audited: list[Any]) -> None:
        transport = Recorder(refuse=(ADA,))
        result = await system.deliver(_message(ADA, GRACE), None, transport=transport)
        assert [d.status for d in result] == ["failed", "sent"]
        assert result[0].reason == "the mail server refused the recipient"

    async def test_without_a_transport_nothing_is_sent(
        self, mail_settings: Callable[..., None], audited: list[Any]
    ) -> None:
        mail_settings(**{"mail.smtp.host": ""})
        result = await system.deliver(_message(ADA, GRACE), MemorySecrets())
        assert [d.status for d in result] == ["not_configured", "not_configured"]
        assert await system.send_quietly(_message(), MemorySecrets()) == 0
        with pytest.raises(MailNotConfigured):
            await system.send(_message(), MemorySecrets())

    async def test_without_a_settings_source_nothing_is_sent(self, audited: list[Any]) -> None:
        accessor.reset()
        assert await system.current_transport(MemorySecrets()) is None

    async def test_send_raises_the_first_refusal(self, audited: list[Any]) -> None:
        with pytest.raises(MailRefused) as refused:
            await system.send(_message(ADA, GRACE), None, transport=Recorder(refuse=(GRACE,)))
        assert refused.value.reason == "the mail server refused the recipient"

    async def test_send_quietly_counts_and_never_raises(self, audited: list[Any]) -> None:
        class Broken(Recorder):
            async def deliver(self, message: SystemMessage, to: str) -> None:
                raise RuntimeError("anything at all")

        assert await system.send_quietly(_message(ADA, GRACE), None, transport=Recorder()) == 2
        assert await system.send_quietly(_message(ADA), None, transport=Broken()) == 0

    async def test_an_unexpected_error_becomes_a_fixed_reason(self, audited: list[Any]) -> None:
        class Broken(Recorder):
            async def deliver(self, message: SystemMessage, to: str) -> None:
                raise RuntimeError(f"leaked {to}")

        [result] = await system.deliver(_message(ADA), None, transport=Broken())
        assert result.status == "failed" and result.reason == "the message could not be sent"

    async def test_each_message_is_audited_by_kind_transport_and_outcome(
        self, audited: list[tuple[str, str, dict[str, Any]]]
    ) -> None:
        await system.deliver(_message(ADA, GRACE), None, transport=Recorder(refuse=(GRACE,)))
        assert audited == [
            (
                audit.MAIL_SENT,
                "success",
                {
                    "resource_type": "mail",
                    "resource_id": "plan_alert",
                    "details": {
                        "kind": "plan_alert",
                        "transport": "smtp",
                        "delivery": "sent",
                    },
                },
            ),
            (
                audit.MAIL_SENT,
                "failure",
                {
                    "resource_type": "mail",
                    "resource_id": "plan_alert",
                    "details": {
                        "kind": "plan_alert",
                        "transport": "smtp",
                        "delivery": "failed",
                        "reason": "the mail server refused the recipient",
                    },
                },
            ),
        ]

    async def test_not_configured_is_audited_too(
        self, mail_settings: Callable[..., None], audited: list[Any]
    ) -> None:
        mail_settings()
        await system.deliver(_message(ADA), MemorySecrets())
        [(action, outcome, fields)] = audited
        assert (action, outcome) == (audit.MAIL_SENT, "failure")
        assert fields["details"] == {
            "kind": "plan_alert",
            "transport": "none",
            "delivery": "not_configured",
        }

    def test_the_action_is_registered(self) -> None:
        assert audit.MAIL_SENT == "spark.mail.sent"
        assert audit.MAIL_SENT in audit.ACTIONS


# -- Choosing the transport ---------------------------------------------------------------


class TestCurrentTransport:
    async def test_smtp_is_the_default(self, mail_settings: Callable[..., None]) -> None:
        mail_settings(**{"mail.smtp.host": "smtp.example.com", "mail.smtp.sender_address": SENDER})
        transport = await system.current_transport(MemorySecrets())
        assert transport is not None and transport.name == "smtp"

    async def test_ses_role_is_chosen_by_the_setting(
        self, mail_settings: Callable[..., None]
    ) -> None:
        mail_settings(**SES_VALUES, **{"mail.smtp.host": "smtp.example.com"})
        transport = await system.current_transport(MemorySecrets())
        assert transport is not None and (transport.name, transport.label) == (
            "ses_role",
            "Amazon SES",
        )

    async def test_the_external_id_comes_from_the_secrets_store(
        self, mail_settings: Callable[..., None]
    ) -> None:
        mail_settings(**SES_VALUES)
        secrets = MemorySecrets()
        secrets.set("mail_ses_external_id", "external-dev-only-42")
        found = ses.ses_settings(secrets)
        assert found is not None and found.external_id == "external-dev-only-42"

    async def test_ses_role_with_incomplete_settings_is_refused_not_dropped(
        self,
        mail_settings: Callable[..., None],
        stubbed: StubClients,
        audited: list[Any],
    ) -> None:
        mail_settings(**{**SES_VALUES, "mail.ses.instance_id": ""})
        with pytest.raises(MailRefused) as refused:
            await system.send(_message(), MemorySecrets())
        assert refused.value.reason == ses.INCOMPLETE
        stubbed.done()


# -- warden's sender ----------------------------------------------------------------------


class TestInstanceMail:
    async def test_with_ses_role_warden_s_message_goes_through_the_role(
        self,
        mail_settings: Callable[..., None],
        stubbed: StubClients,
        audited: list[Any],
    ) -> None:
        mail_settings(**SES_VALUES)
        stubbed.expect_assume()
        stubbed.expect_send(
            {
                "FromEmailAddress": f"Spark <{SENDER}>",
                "Destination": {"ToAddresses": [ADA]},
                "Content": {
                    "Simple": {
                        "Subject": {
                            "Data": "You have been invited",
                            "Charset": "UTF-8",
                        },
                        "Body": {
                            "Text": {"Data": f"Accept: {LINK}\n", "Charset": "UTF-8"},
                            "Html": {
                                "Data": f'<a href="{LINK}">Accept</a>',
                                "Charset": "UTF-8",
                            },
                        },
                    }
                },
                "ReplyToAddresses": ["help@example.com"],
                "EmailTags": [{"Name": "kind", "Value": "invitation"}],
            }
        )
        with captured() as held:
            await InstanceMail(MemorySecrets(), LinkCapture()).send(_warden())
        assert held == []
        stubbed.done()
        [(action, outcome, fields)] = audited
        assert (action, outcome, fields["details"]["transport"]) == (
            audit.MAIL_SENT,
            "success",
            "ses_role",
        )

    async def test_a_refusal_raises_for_warden_to_report(
        self,
        mail_settings: Callable[..., None],
        stubbed: StubClients,
        audited: list[Any],
    ) -> None:
        mail_settings(**SES_VALUES)
        stubbed.sts.add_client_error("assume_role", "AccessDenied", http_status_code=403)
        with pytest.raises(MailRefused) as refused:
            await InstanceMail(MemorySecrets(), LinkCapture()).send(_warden())
        assert refused.value.reason == ses.ROLE_REFUSED

    async def test_without_a_transport_link_capture_stays_the_sender(
        self, mail_settings: Callable[..., None], audited: list[Any]
    ) -> None:
        mail_settings(**{"mail.transport": "smtp", "mail.smtp.host": ""})
        with captured() as held:
            await InstanceMail(MemorySecrets(), LinkCapture()).send(_warden())
        assert held == [_warden()]

    async def test_smtp_is_unchanged(
        self, mail_settings: Callable[..., None], audited: list[Any]
    ) -> None:
        with FakeSmtp("none") as server:
            mail_settings(
                **{
                    "mail.smtp.host": "127.0.0.1",
                    "mail.smtp.port": server.port,
                    "mail.smtp.tls": "none",
                    "mail.smtp.sender_address": SENDER,
                }
            )
            await InstanceMail(MemorySecrets(), LinkCapture()).send(_warden())
        [received] = server.received
        assert LINK in received.data.decode()
        assert audited[0][2]["details"]["transport"] == "smtp"


# -- The test message ---------------------------------------------------------------------


class TestTestMessage:
    async def test_the_test_message_goes_through_the_role(
        self,
        mail_settings: Callable[..., None],
        stubbed: StubClients,
        audited: list[Any],
    ) -> None:
        mail_settings(**SES_VALUES)
        stubbed.expect_assume()
        stubbed.expect_send(
            {
                "FromEmailAddress": f"Spark <{SENDER}>",
                "Destination": {"ToAddresses": [ADA]},
                "Content": {
                    "Simple": {
                        "Subject": {
                            "Data": identity_mail.TEST_SUBJECT,
                            "Charset": "UTF-8",
                        },
                        "Body": {
                            "Text": {
                                "Data": identity_mail.TEST_TEXT,
                                "Charset": "UTF-8",
                            }
                        },
                    }
                },
                "EmailTags": [{"Name": "kind", "Value": "test"}],
            }
        )
        used = await identity_mail.send_test_mail(MemorySecrets(), ADA)
        assert used == "Amazon SES"
        stubbed.done()

    async def test_a_refusal_has_the_fixed_reason(
        self,
        mail_settings: Callable[..., None],
        stubbed: StubClients,
        audited: list[Any],
    ) -> None:
        mail_settings(**SES_VALUES)
        stubbed.expect_assume()
        stubbed.ses.add_client_error(
            "send_email",
            "MailFromDomainNotVerifiedException",
            f"{ACCOUNT} {SENDER}",
            400,
        )
        with pytest.raises(identity_mail.SmtpRefused) as refused:
            await identity_mail.send_test_mail(MemorySecrets(), ADA)
        assert refused.value.reason == ses.NOT_SET_UP

    async def test_incomplete_ses_settings_are_refused_before_any_call(
        self,
        mail_settings: Callable[..., None],
        stubbed: StubClients,
        audited: list[Any],
    ) -> None:
        mail_settings(**{**SES_VALUES, "mail.ses.region": "nowhere"})
        with pytest.raises(MailRefused) as refused:
            await identity_mail.send_test_mail(MemorySecrets(), ADA)
        assert refused.value.reason == ses.INCOMPLETE
        stubbed.done()

    async def test_without_a_transport_there_is_nothing_to_test(
        self, mail_settings: Callable[..., None]
    ) -> None:
        mail_settings()
        with pytest.raises(MailNotConfigured):
            await identity_mail.send_test_mail(MemorySecrets(), ADA)


# -- SPARK's own notices ------------------------------------------------------------------


class TestNotices:
    async def test_a_project_notice_goes_through_the_role(
        self,
        mail_settings: Callable[..., None],
        stubbed: StubClients,
        audited: list[Any],
    ) -> None:
        mail_settings(**SES_VALUES)
        stubbed.expect_assume()
        stubbed.expect_send(
            {
                "FromEmailAddress": f"Spark <{SENDER}>",
                "Destination": {"ToAddresses": [ADA]},
                "Content": {
                    "Simple": {
                        "Subject": {
                            "Data": "Grace shared a project with you",
                            "Charset": "UTF-8",
                        },
                        "Body": {"Text": {"Data": stubbed_any(), "Charset": "UTF-8"}},
                    }
                },
                "EmailTags": [{"Name": "kind", "Value": "project_shared"}],
            }
        )
        sent = await notices.send_project_notice(
            MemorySecrets(),
            ADA,
            kind="shared",
            actor="Grace",
            project="Apollo",
            detail="as an editor",
            link="https://spark.example.com/projects/1",
        )
        assert sent is True
        stubbed.done()

    async def test_a_share_notice_goes_through_the_role(
        self,
        mail_settings: Callable[..., None],
        stubbed: StubClients,
        audited: list[Any],
    ) -> None:
        mail_settings(**SES_VALUES)
        stubbed.expect_assume()
        stubbed.expect_send()
        sent = await identity_mail.send_share_notice(
            MemorySecrets(),
            ADA,
            kind="transferred",
            sharer="Grace",
            conversation="Budget",
            role="owner",
            link="https://spark.example.com/chat/1",
        )
        assert sent is True
        stubbed.done()
        assert audited[0][2]["resource_id"] == "conversation_transferred"

    async def test_notices_are_quiet_without_a_transport_or_when_refused(
        self,
        mail_settings: Callable[..., None],
        stubbed: StubClients,
        audited: list[Any],
    ) -> None:
        mail_settings()
        assert not await notices.send_project_notice(
            MemorySecrets(),
            ADA,
            kind="deleted",
            actor="Grace",
            project="Apollo",
            count=2,
        )
        mail_settings(**SES_VALUES)
        stubbed.sts.add_client_error("assume_role", "AccessDenied", http_status_code=403)
        assert not await identity_mail.send_share_notice(
            MemorySecrets(),
            ADA,
            kind="shared",
            sharer="Grace",
            conversation="Budget",
            role="viewer",
            link="https://spark.example.com/chat/1",
        )

    def test_the_notice_texts_are_unchanged(self) -> None:
        subject, text = notices.build_project_notice(
            kind="deleted", actor="Grace", project="Apollo", count=1
        )
        assert subject == "Grace deleted a project with your conversations"
        assert 'deleted the project "Apollo" in Spark, and with it 1 conversation' in text
        subject, text = identity_mail.build_share_notice(
            kind="shared",
            sharer="Grace",
            conversation="Budget",
            role="viewer",
            link="https://spark.example.com/chat/1",
        )
        assert subject == "Grace shared a conversation with you"
        assert "Open it: https://spark.example.com/chat/1" in text


def stubbed_any() -> Any:
    from botocore.stub import ANY

    return ANY
