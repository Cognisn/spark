"""System mail through Amazon SES after assuming the sending role (spark.mail.ses).

Every AWS call here is stubbed: botocore's Stubber for STS and SES v2, or, where
the test needs botocore to sign and log a real request, a ``before-send`` hook that
answers with a recorded response. The account id is the documentation one
(111122223333); the role, addresses and keys are made up. Nothing reaches AWS.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import threading
import time
from collections.abc import Iterator
from typing import Any

import boto3
import pytest
from botocore.awsrequest import AWSResponse
from botocore.exceptions import (
    ConnectTimeoutError,
    EndpointConnectionError,
    NoCredentialsError,
    ReadTimeoutError,
)
from botocore.stub import ANY, Stubber

from spark.mail import MailRefused, SystemMessage, ses
from spark.mail.ses import CredentialCache, Credentials, SesRoleTransport, SesSettings

ACCOUNT = "111122223333"
ROLE_ARN = f"arn:aws:iam::{ACCOUNT}:role/example-spark-mail-sender"
REGION = "ap-southeast-2"
SENDER = "noreply@example.com"
ADA = "ada@example.com"
GRACE = "grace@example.com"
SUBJECT = "You have been invited"
TEXT = "Accept the invitation: https://spark.example.com/auth/invitation?token=tok-dev-only-77"
HTML = '<p><a href="https://spark.example.com/auth/invitation?token=tok-dev-only-77">Accept</a></p>'
ACCESS_KEY = "ASIAEXAMPLEDEVONLY001"
SECRET_KEY = "secret-dev-only-assumed-0001"
SESSION_TOKEN = "token-dev-only-assumed-0001"
BASE_ACCESS_KEY = "AKIAEXAMPLEDEVONLY002"
BASE_SECRET_KEY = "secret-dev-only-task-role-0002"
EXTERNAL_ID = "external-dev-only-42"


def _settings(**changes: Any) -> SesSettings:
    values: dict[str, Any] = {
        "role_arn": ROLE_ARN,
        "region": REGION,
        "sender_address": SENDER,
        "sender_name": "Spark",
        "configuration_set": "",
        "instance_id": "acme01",
        "external_id": "",
        **changes,
    }
    return SesSettings(**values)


def _message(*to: str, html: str | None = HTML) -> SystemMessage:
    return SystemMessage(
        kind="invitation",
        to=to or (ADA,),
        subject=SUBJECT,
        text=TEXT,
        html=html,
        reply_to="help@example.com",
    )


def _assumed(expiry: dt.datetime, key: str = ACCESS_KEY) -> dict[str, Any]:
    return {
        "Credentials": {
            "AccessKeyId": key,
            "SecretAccessKey": SECRET_KEY,
            "SessionToken": SESSION_TOKEN,
            "Expiration": expiry,
        },
        "AssumedRoleUser": {
            "AssumedRoleId": "AROAEXAMPLEDEVONLY:spark-acme01",
            "Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/example-spark-mail-sender/spark-acme01",
        },
    }


class _Clock:
    def __init__(self) -> None:
        self.now = time.time()

    def __call__(self) -> float:
        return self.now


class StubClients:
    """A client factory whose STS and SES clients are real botocore clients under Stubber."""

    def __init__(self) -> None:
        session = boto3.session.Session(
            aws_access_key_id=BASE_ACCESS_KEY,
            aws_secret_access_key=BASE_SECRET_KEY,
            region_name=REGION,
        )
        self.sts_client = session.client("sts", region_name=REGION)
        self.ses_client = session.client("sesv2", region_name=REGION)
        self.sts = Stubber(self.sts_client)
        self.ses = Stubber(self.ses_client)
        self.sts.activate()
        self.ses.activate()
        self.ses_credentials: list[Credentials] = []
        self.sts_regions: list[str] = []

    def sts_for(self, region: str) -> Any:
        self.sts_regions.append(region)
        return self.sts_client

    def ses_for(self, region: str, credentials: Credentials) -> Any:
        self.ses_credentials.append(credentials)
        return self.ses_client

    def expect_assume(
        self,
        expiry: dt.datetime | None = None,
        *,
        session_name: str = "spark-acme01",
        external_id: str | None = None,
        key: str = ACCESS_KEY,
    ) -> None:
        params: dict[str, Any] = {
            "RoleArn": ROLE_ARN,
            "RoleSessionName": session_name,
            "DurationSeconds": ses.ROLE_SECONDS,
        }
        if external_id is not None:
            params["ExternalId"] = external_id
        expiry = expiry or dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
        self.sts.add_response("assume_role", _assumed(expiry, key), params)

    def expect_send(self, params: dict[str, Any] | None = None) -> None:
        # Without ``params`` any request is accepted.
        self.ses.add_response("send_email", {"MessageId": "0000-dev-only"}, params)

    def done(self) -> None:
        self.sts.assert_no_pending_responses()
        self.ses.assert_no_pending_responses()


ANY_SEND: dict[str, Any] = {
    "FromEmailAddress": ANY,
    "Destination": ANY,
    "Content": ANY,
    "ReplyToAddresses": ANY,
    "EmailTags": ANY,
}


@pytest.fixture
def clients() -> Iterator[StubClients]:
    stub = StubClients()
    yield stub


def _transport(
    clients: StubClients, cache: CredentialCache | None = None, **changes: Any
) -> SesRoleTransport:
    return SesRoleTransport(
        _settings(**changes),
        clients=clients,
        cache=cache or CredentialCache(),
        timeout=10,
    )


# -- Settings -----------------------------------------------------------------------------


def _values(**changes: Any) -> dict[str, Any]:
    values = {
        "mail.transport": "ses_role",
        "mail.ses.role_arn": ROLE_ARN,
        "mail.ses.region": REGION,
        "mail.ses.sender_address": SENDER,
        "mail.ses.sender_name": "Spark",
        "mail.ses.configuration_set": "",
        "mail.ses.instance_id": "acme01",
    }
    values.update(
        {f"mail.ses.{k}" if k != "transport" else "mail.transport": v for k, v in changes.items()}
    )
    return values


class TestSettingsProblem:
    def test_a_complete_combination_is_accepted(self) -> None:
        assert ses.settings_problem(_values()) is None
        assert ses.settings_problem(_values(configuration_set="spark-system_mail-1")) is None
        assert (
            ses.settings_problem(_values(role_arn=f"arn:aws:iam::{ACCOUNT}:role/mail/sender"))
            is None
        )
        assert ses.settings_problem(_values(region="us-gov-west-1")) is None

    def test_smtp_transport_is_not_checked_here(self) -> None:
        assert ses.settings_problem(_values(transport="smtp", role_arn="")) is None

    @pytest.mark.parametrize(
        ("key", "bad"),
        [
            ("role_arn", ""),
            ("role_arn", "example-spark-mail-sender"),
            ("role_arn", f"arn:aws:iam::{ACCOUNT}:user/mailer"),
            ("role_arn", "arn:aws:iam::1111:role/mailer"),
            ("role_arn", f"arn:aws:iam::{ACCOUNT}:role/mail er"),
            ("role_arn", f"arn:aws:iam::{ACCOUNT}:role/mailer\nx"),
            ("region", ""),
            ("region", "sydney"),
            ("region", "eu-west-1\n"),
            ("sender_address", ""),
            ("sender_address", "postmaster"),
            ("sender_address", f"{SENDER}\r\nBcc: x@example.com"),
            ("sender_name", "Spark\nBcc: x@example.com"),
            ("configuration_set", "has space"),
            ("configuration_set", "x" * 65),
            ("instance_id", ""),
            ("instance_id", "acme 01"),
            ("instance_id", "acme/01"),
            ("instance_id", "a" * 59),
        ],
    )
    def test_each_key_is_refused_without_echoing_its_value(self, key: str, bad: str) -> None:
        problem = ses.settings_problem(_values(**{key: bad}))
        assert problem is not None
        assert problem[0] == f"mail.ses.{key}"
        if bad.strip():
            assert bad.strip() not in problem[1]
        assert ACCOUNT not in problem[1]

    def test_an_empty_sender_says_one_is_needed(self) -> None:
        assert ses.settings_problem(_values(sender_address="")) == (
            "mail.ses.sender_address",
            "a sender address is needed for Amazon SES",
        )

    def test_the_longest_instance_id_fits_the_session_name(self) -> None:
        assert ses.settings_problem(_values(instance_id="a" * 58)) is None
        assert len(_settings(instance_id="a" * 58).session_name) == 64

    @pytest.mark.parametrize("good", ["", "ab", "a+b=c,d.e@f:g/h-i_j", "x" * 1224])
    def test_external_ids_follow_sts(self, good: str) -> None:
        assert ses.external_id_problem(good) is None

    @pytest.mark.parametrize("bad", ["a", "has space", "x" * 1225, "line\nbreak"])
    def test_bad_external_ids_are_refused(self, bad: str) -> None:
        assert ses.external_id_problem(bad) is not None

    def test_settings_hide_the_role_and_the_external_id(self) -> None:
        shown = repr(_settings(external_id=EXTERNAL_ID))
        assert ROLE_ARN not in shown and ACCOUNT not in shown and EXTERNAL_ID not in shown

    def test_credentials_hide_their_secrets(self) -> None:
        shown = repr(Credentials(ACCESS_KEY, SECRET_KEY, SESSION_TOKEN, time.time() + 60))
        assert SECRET_KEY not in shown and SESSION_TOKEN not in shown and ACCESS_KEY not in shown


# -- Sending ------------------------------------------------------------------------------


class TestSend:
    async def test_assumes_the_role_then_sends_from_the_sender(self, clients: StubClients) -> None:
        clients.expect_assume()
        clients.expect_send(
            {
                "FromEmailAddress": f"Spark <{SENDER}>",
                "Destination": {"ToAddresses": [ADA]},
                "Content": {
                    "Simple": {
                        "Subject": {"Data": SUBJECT, "Charset": "UTF-8"},
                        "Body": {
                            "Text": {"Data": TEXT, "Charset": "UTF-8"},
                            "Html": {"Data": HTML, "Charset": "UTF-8"},
                        },
                    }
                },
                "ReplyToAddresses": ["help@example.com"],
                "EmailTags": [{"Name": "kind", "Value": "invitation"}],
            }
        )
        await _transport(clients).deliver(_message(), ADA)
        clients.done()
        [used] = clients.ses_credentials
        assert (used.access_key, used.secret_key, used.token) == (
            ACCESS_KEY,
            SECRET_KEY,
            SESSION_TOKEN,
        )
        assert clients.sts_regions == [REGION]

    async def test_the_configuration_set_and_external_id_are_passed_when_set(
        self, clients: StubClients
    ) -> None:
        clients.expect_assume(external_id=EXTERNAL_ID)
        clients.expect_send({**ANY_SEND, "ConfigurationSetName": "spark-system"})
        transport = _transport(clients, configuration_set="spark-system", external_id=EXTERNAL_ID)
        await transport.deliver(_message(), ADA)
        clients.done()

    async def test_text_only_and_no_reply_to(self, clients: StubClients) -> None:
        clients.expect_assume()
        clients.expect_send(
            {
                "FromEmailAddress": ANY,
                "Destination": {"ToAddresses": [GRACE]},
                "Content": {
                    "Simple": {
                        "Subject": ANY,
                        "Body": {"Text": {"Data": TEXT, "Charset": "UTF-8"}},
                    }
                },
                "EmailTags": ANY,
            }
        )
        message = SystemMessage(kind="test", to=(GRACE,), subject=SUBJECT, text=TEXT)
        await _transport(clients).deliver(message, GRACE)
        clients.done()

    async def test_warden_s_from_name_is_used_without_a_sender_name(
        self, clients: StubClients
    ) -> None:
        clients.expect_assume()
        clients.expect_send({**ANY_SEND, "FromEmailAddress": f"Example Org <{SENDER}>"})
        message = SystemMessage(
            kind="invitation",
            to=(ADA,),
            subject=SUBJECT,
            text=TEXT,
            from_name="Example Org",
            reply_to="help@example.com",
        )
        await _transport(clients, sender_name="").deliver(message, ADA)
        clients.done()

    async def test_the_session_name_is_spark_and_the_instance_id(
        self, clients: StubClients
    ) -> None:
        clients.expect_assume(session_name="spark-globex-02")
        clients.expect_send()
        await _transport(clients, instance_id="globex-02").deliver(_message(), ADA)
        clients.done()

    async def test_incomplete_settings_are_refused_before_any_call(
        self, clients: StubClients
    ) -> None:
        with pytest.raises(MailRefused) as refused:
            await _transport(clients, instance_id="").deliver(_message(), ADA)
        assert refused.value.reason == ses.INCOMPLETE
        with pytest.raises(MailRefused) as refused:
            await _transport(clients, external_id="x").deliver(_message(), ADA)
        assert refused.value.reason == ses.INCOMPLETE
        clients.done()


# -- Credentials --------------------------------------------------------------------------


class TestCredentials:
    async def test_credentials_are_reused_until_near_expiry(self, clients: StubClients) -> None:
        clock = _Clock()
        cache = CredentialCache(clock=clock)
        expiry = dt.datetime.fromtimestamp(clock.now + 3600, dt.UTC)
        clients.expect_assume(expiry)
        for _ in range(3):
            clients.expect_send()
        transport = _transport(clients, cache)
        await transport.deliver(_message(), ADA)
        clock.now += 3600 - ses.REFRESH_MARGIN - 1  # just outside the margin
        await transport.deliver(_message(), ADA)
        clock.now += 2  # now inside it
        clients.expect_assume(expiry + dt.timedelta(hours=1))
        await transport.deliver(_message(), ADA)
        clients.done()
        assert len(clients.sts_regions) == 2

    async def test_changed_settings_assume_again(self, clients: StubClients) -> None:
        cache = CredentialCache()
        clients.expect_assume()
        clients.expect_send()
        clients.expect_assume(session_name="spark-other")
        clients.expect_send()
        await _transport(clients, cache).deliver(_message(), ADA)
        await _transport(clients, cache, instance_id="other").deliver(_message(), ADA)
        clients.done()

    def test_one_refresh_under_concurrent_sends(self) -> None:
        calls: list[str] = []
        started = threading.Event()

        class SlowSts:
            def assume_role(self, **params: Any) -> dict[str, Any]:
                calls.append(params["RoleSessionName"])
                started.set()
                time.sleep(0.2)
                return _assumed(dt.datetime.now(dt.UTC) + dt.timedelta(hours=1))

        class Factory:
            def sts_for(self, region: str) -> Any:
                return SlowSts()

            def ses_for(self, region: str, credentials: Credentials) -> Any:
                raise AssertionError("not used")

        cache = CredentialCache()
        settings = _settings()
        got: list[Credentials] = []

        def worker() -> None:
            got.append(cache.get(settings, Factory()))

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        assert calls == ["spark-acme01"]
        assert len(got) == 8 and len({id(c) for c in got}) == 1

    async def test_an_expired_token_from_ses_drops_the_cached_credentials(
        self, clients: StubClients
    ) -> None:
        cache = CredentialCache()
        clients.expect_assume()
        clients.ses.add_client_error("send_email", "ExpiredTokenException", http_status_code=403)
        clients.expect_assume(key="ASIAEXAMPLEDEVONLY003")
        clients.expect_send()
        transport = _transport(clients, cache)
        with pytest.raises(MailRefused):
            await transport.deliver(_message(), ADA)
        await transport.deliver(_message(), ADA)
        clients.done()
        assert clients.ses_credentials[-1].access_key == "ASIAEXAMPLEDEVONLY003"

    async def test_nothing_is_cached_when_the_role_is_refused(self, clients: StubClients) -> None:
        cache = CredentialCache()
        clients.sts.add_client_error("assume_role", "AccessDenied", http_status_code=403)
        clients.expect_assume()
        clients.expect_send()
        transport = _transport(clients, cache)
        with pytest.raises(MailRefused):
            await transport.deliver(_message(), ADA)
        await transport.deliver(_message(), ADA)
        clients.done()


# -- Refusals -----------------------------------------------------------------------------

AWS_MESSAGE = (
    f"User: arn:aws:sts::{ACCOUNT}:assumed-role/COG-SparkTask/x is not authorized "
    "RequestId 0f0f-dev-only"
)


class TestRefusals:
    @pytest.mark.parametrize(
        ("code", "reason"),
        [
            ("AccessDenied", ses.ROLE_REFUSED),
            ("RegionDisabledException", ses.ROLE_REFUSED),
            ("ExpiredTokenException", ses.ROLE_REFUSED),
            ("InvalidClientTokenId", ses.ROLE_REFUSED),
            ("Throttling", ses.ROLE_REFUSED),
        ],
    )
    async def test_sts_refusals(self, clients: StubClients, code: str, reason: str) -> None:
        clients.sts.add_client_error("assume_role", code, AWS_MESSAGE, http_status_code=403)
        with pytest.raises(MailRefused) as refused:
            await _transport(clients).deliver(_message(), ADA)
        assert refused.value.reason == reason
        assert refused.value.__cause__ is None and refused.value.__suppress_context__
        assert ACCOUNT not in str(refused.value)

    @pytest.mark.parametrize(
        ("code", "reason"),
        [
            ("AccessDeniedException", ses.NOT_ALLOWED),
            ("AccessDenied", ses.NOT_ALLOWED),
            ("MailFromDomainNotVerifiedException", ses.NOT_SET_UP),
            ("NotFoundException", ses.NOT_SET_UP),
            ("AccountSuspendedException", ses.PAUSED),
            ("SendingPausedException", ses.PAUSED),
            ("TooManyRequestsException", ses.LIMITED),
            ("LimitExceededException", ses.LIMITED),
            ("ThrottlingException", ses.LIMITED),
            ("MessageRejected", ses.REJECTED),
            ("BadRequestException", ses.REJECTED),
            ("InternalFailure", ses.NOT_SENT),
        ],
    )
    async def test_ses_refusals(self, clients: StubClients, code: str, reason: str) -> None:
        clients.expect_assume()
        clients.ses.add_client_error("send_email", code, AWS_MESSAGE, http_status_code=400)
        with pytest.raises(MailRefused) as refused:
            await _transport(clients).deliver(_message(), ADA)
        assert refused.value.reason == reason
        assert refused.value.__cause__ is None and refused.value.__suppress_context__

    @pytest.mark.parametrize(
        ("error", "reason"),
        [
            (NoCredentialsError(), ses.NO_CREDENTIALS),
            (
                EndpointConnectionError(endpoint_url="https://sts.example.com"),
                ses.UNREACHABLE,
            ),
            (
                ConnectTimeoutError(endpoint_url="https://sts.example.com"),
                ses.TIMED_OUT,
            ),
            (ReadTimeoutError(endpoint_url="https://sts.example.com"), ses.TIMED_OUT),
            (RuntimeError(AWS_MESSAGE), ses.NOT_SENT),
        ],
    )
    def test_other_failures(self, error: BaseException, reason: str) -> None:
        assert ses.reason_for(error, stage="sts") == reason

    async def test_a_send_past_the_timeout_is_refused(self) -> None:
        class Stuck:
            def sts_for(self, region: str) -> Any:
                class Sts:
                    def assume_role(self, **params: Any) -> dict[str, Any]:
                        time.sleep(1)
                        return _assumed(dt.datetime.now(dt.UTC) + dt.timedelta(hours=1))

                return Sts()

            def ses_for(self, region: str, credentials: Credentials) -> Any:
                raise AssertionError("not reached")

        transport = SesRoleTransport(
            _settings(), clients=Stuck(), cache=CredentialCache(), timeout=0.1
        )
        with pytest.raises(MailRefused) as refused:
            await transport.deliver(_message(), ADA)
        assert refused.value.reason == ses.TIMED_OUT

    async def test_a_refusal_logs_the_kind_and_reason_only(
        self, clients: StubClients, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.DEBUG)
        clients.expect_assume()
        clients.ses.add_client_error("send_email", "MessageRejected", AWS_MESSAGE, 400)
        with pytest.raises(MailRefused):
            await _transport(clients).deliver(_message(), ADA)
        warnings = [r for r in caplog.records if r.name.startswith("spark")]
        assert [r.getMessage() for r in warnings] == [
            f"Mail not delivered (invitation message through Amazon SES): {ses.REJECTED}"
        ]
        for forbidden in (ACCOUNT, "0f0f-dev-only", "COG-SparkTask", ADA, SUBJECT):
            assert forbidden not in caplog.text


# -- Nothing in any log at DEBUG ----------------------------------------------------------

STS_XML = f"""<AssumeRoleResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">
  <AssumeRoleResult>
    <AssumedRoleUser>
      <Arn>arn:aws:sts::{ACCOUNT}:assumed-role/example-spark-mail-sender/spark-acme01</Arn>
      <AssumedRoleId>AROAEXAMPLEDEVONLY:spark-acme01</AssumedRoleId>
    </AssumedRoleUser>
    <Credentials>
      <AccessKeyId>{ACCESS_KEY}</AccessKeyId>
      <SecretAccessKey>{SECRET_KEY}</SecretAccessKey>
      <SessionToken>{SESSION_TOKEN}</SessionToken>
      <Expiration>{{expiry}}</Expiration>
    </Credentials>
  </AssumeRoleResult>
  <ResponseMetadata><RequestId>0f0f-dev-only</RequestId></ResponseMetadata>
</AssumeRoleResponse>"""


class RecordedClients:
    """Real clients that sign and log real requests; a ``before-send`` hook answers them."""

    def __init__(self) -> None:
        self.session = boto3.session.Session(
            aws_access_key_id=BASE_ACCESS_KEY,
            aws_secret_access_key=BASE_SECRET_KEY,
            region_name=REGION,
        )
        self.signatures: list[str] = []
        self.bodies: list[bytes] = []

    def _answer(self, request: Any, **_: Any) -> AWSResponse:
        header = request.headers.get("Authorization", b"")
        header = header.decode() if isinstance(header, bytes) else str(header)
        self.signatures.append(header.rpartition("Signature=")[2])
        body = request.body or b""
        self.bodies.append(body if isinstance(body, bytes) else str(body).encode())
        if "sts." in request.url:
            expiry = (dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            raw = STS_XML.replace("{expiry}", expiry).encode()
            return AWSResponse(request.url, 200, {"Content-Type": "text/xml"}, _Raw(raw))
        raw = b'{"MessageId": "0000-dev-only"}'
        return AWSResponse(request.url, 200, {"Content-Type": "application/json"}, _Raw(raw))

    def sts_for(self, region: str) -> Any:
        client = self.session.client("sts", region_name=region)
        client.meta.events.register("before-send", self._answer)
        return client

    def ses_for(self, region: str, credentials: Credentials) -> Any:
        client = self.session.client(
            "sesv2",
            region_name=region,
            aws_access_key_id=credentials.access_key,
            aws_secret_access_key=credentials.secret_key,
            aws_session_token=credentials.token,
        )
        client.meta.events.register("before-send", self._answer)
        return client


class _Raw:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def stream(self, **_: Any) -> Iterator[bytes]:
        yield self._data

    def read(self, *_: Any, **__: Any) -> bytes:
        return self._data


@pytest.fixture
def every_logger_at_debug() -> Iterator[None]:
    # The root logger is left to caplog.set_level, which restores it.
    names = ["spark", "botocore", "boto3", "urllib3"]
    names += [
        n for n in logging.root.manager.loggerDict if n.startswith(("botocore", "boto3", "urllib3"))
    ]
    before = {name: logging.getLogger(name).level for name in names}
    for name in names:
        logging.getLogger(name).setLevel(logging.DEBUG)
    yield
    for name, level in before.items():
        logging.getLogger(name).setLevel(level)


class TestNothingInTheLogs:
    async def test_no_credential_signature_address_or_content_at_debug(
        self, caplog: pytest.LogCaptureFixture, every_logger_at_debug: None
    ) -> None:
        caplog.set_level(logging.DEBUG)
        recorded = RecordedClients()
        transport = SesRoleTransport(
            _settings(external_id=EXTERNAL_ID, configuration_set="spark-system"),
            clients=recorded,
            cache=CredentialCache(),
            timeout=10,
        )
        await transport.deliver(_message(), ADA)
        # The requests were real: signed, with the content in their bodies.
        assert len(recorded.signatures) == 2 and all(recorded.signatures)
        assert any(b"tok-dev-only-77" in body for body in recorded.bodies)
        forbidden = [
            ACCESS_KEY,
            SECRET_KEY,
            SESSION_TOKEN,
            BASE_ACCESS_KEY,
            BASE_SECRET_KEY,
            EXTERNAL_ID,
            ACCOUNT,
            ADA,
            SENDER,
            "help@example.com",
            SUBJECT,
            "tok-dev-only-77",
            "Accept the invitation",
            *recorded.signatures,
        ]
        text = "\n".join(f"{r.name} {r.getMessage()} {r.args!r}" for r in caplog.records)
        for item in forbidden:
            assert item not in text, item

    async def test_a_logger_the_client_brings_is_quiet_too(
        self, caplog: pytest.LogCaptureFixture, every_logger_at_debug: None
    ) -> None:
        caplog.set_level(logging.DEBUG)
        name = "botocore.spark_test_late_logger"

        class Client:
            def send_email(self, **params: Any) -> dict[str, Any]:
                logging.getLogger(name).debug("params %s", params)
                return {"MessageId": "0000-dev-only"}

        class Factory:
            def sts_for(self, region: str) -> Any:
                class Sts:
                    def assume_role(self, **params: Any) -> dict[str, Any]:
                        return _assumed(dt.datetime.now(dt.UTC) + dt.timedelta(hours=1))

                return Sts()

            def ses_for(self, region: str, credentials: Credentials) -> Any:
                logging.getLogger(name).setLevel(logging.DEBUG)  # created by the client
                return Client()

        assert name not in logging.root.manager.loggerDict
        transport = SesRoleTransport(_settings(), clients=Factory(), cache=CredentialCache())
        await transport.deliver(_message(), ADA)
        assert ADA not in caplog.text and SUBJECT not in caplog.text
        logging.getLogger(name).debug("outside %s", ADA)
        assert ADA in caplog.text  # the logger itself logs at DEBUG

    async def test_aws_logs_outside_a_mail_call_are_untouched(
        self, caplog: pytest.LogCaptureFixture, every_logger_at_debug: None
    ) -> None:
        caplog.set_level(logging.DEBUG)
        ses.quiet_aws_logs()
        logging.getLogger("botocore.endpoint").debug("outside a mail call")
        assert "outside a mail call" in caplog.text


def test_the_default_clients_use_the_region_and_bounded_retries() -> None:
    factory = ses.BotoClients()
    sts = factory.sts_for(REGION)
    assert sts.meta.region_name == REGION
    assert sts.meta.config.connect_timeout == ses.CONNECT_TIMEOUT
    assert sts.meta.config.read_timeout == ses.READ_TIMEOUT
    assert sts.meta.config.retries["total_max_attempts"] == 3
    assert "sts.ap-southeast-2.amazonaws.com" in sts.meta.endpoint_url
    client = factory.ses_for(REGION, Credentials(ACCESS_KEY, SECRET_KEY, SESSION_TOKEN, 0.0))
    assert client.meta.region_name == REGION
    assert (
        factory.ses_for(REGION, Credentials(ACCESS_KEY, SECRET_KEY, SESSION_TOKEN, 0.0)) is client
    )
    assert asyncio.iscoroutinefunction(SesRoleTransport.deliver)
