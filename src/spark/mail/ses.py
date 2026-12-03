"""System mail through Amazon SES after assuming the sending role (MP12).

With ``mail.transport`` set to ``ses_role``, no mail credential is stored. The
instance's own AWS credentials (on a hosted instance, its task role) call STS
AssumeRole on ``mail.ses.role_arn`` in ``mail.ses.region``, with the role
session name ``spark-<mail.ses.instance_id>`` and, when one is set, the
``mail.ses.external_id`` secret. The temporary credentials send each message
with SES v2 SendEmail from ``mail.ses.sender_address``, through
``mail.ses.configuration_set`` when one is named.

* **Credentials** are held in this process's memory only (:class:`CredentialCache`),
  for :data:`ROLE_SECONDS`, and assumed again once fewer than
  :data:`REFRESH_MARGIN` seconds remain, or when the settings change. One
  refresh runs at a time; concurrent sends wait for it. Nothing is written
  anywhere or shared between processes.
* **Failures** become :class:`~spark.mail.message.MailRefused` with one of
  this module's fixed reasons. AWS's own message, request id, account ids, ARNs
  and the Region never reach a log line, a reason or a page.
* **Logs.** botocore logs request parameters, the string it signs and response
  bodies at DEBUG. While a mail call runs, every record of the botocore, boto3
  and urllib3 loggers is dropped (:func:`quiet_aws_logs`); outside one they are
  untouched.

The settings themselves are checked together by :func:`settings_problem`; on a
hosted instance the deployment owns them (MP13).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from email.utils import formataddr
from typing import Any, Final, Literal, Protocol

from spark.mail.message import MailRefused, SystemMessage, is_address

__all__ = [
    "CONFIGURATION_SET",
    "EXTERNAL_ID",
    "INSTANCE_ID",
    "MAIL_SES_KEYS",
    "REGION",
    "ROLE_ARN",
    "SENDER_ADDRESS",
    "SENDER_NAME",
    "SES_ROLE",
    "SecretReader",
    "TRANSPORT",
    "BotoClients",
    "ClientFactory",
    "CredentialCache",
    "Credentials",
    "SesRoleTransport",
    "SesSettings",
    "external_id_problem",
    "quiet_aws_logs",
    "reason_for",
    "reset",
    "ses_settings",
    "settings_from",
    "settings_problem",
    "use_clients",
]

logger = logging.getLogger(__name__)

# -- The settings ---------------------------------------------------------------------------

TRANSPORT: Final = "mail.transport"
SES_ROLE: Final = "ses_role"
ROLE_ARN: Final = "mail.ses.role_arn"
REGION: Final = "mail.ses.region"
SENDER_ADDRESS: Final = "mail.ses.sender_address"
SENDER_NAME: Final = "mail.ses.sender_name"
CONFIGURATION_SET: Final = "mail.ses.configuration_set"
INSTANCE_ID: Final = "mail.ses.instance_id"
EXTERNAL_ID: Final = "mail.ses.external_id"
#: Every ``mail.ses`` setting; the external id is a secret.
MAIL_SES_KEYS: Final = (
    ROLE_ARN,
    REGION,
    SENDER_ADDRESS,
    SENDER_NAME,
    CONFIGURATION_SET,
    INSTANCE_ID,
    EXTERNAL_ID,
)

#: The role session name is this prefix and ``mail.ses.instance_id``.
SESSION_PREFIX: Final = "spark-"
#: STS's limit on a role session name.
_SESSION_MAX: Final = 64

_ROLE_ARN = re.compile(r"arn:aws[a-z-]*:iam::\d{12}:role/[\w+=,.@/-]{1,576}", re.ASCII)
_REGION = re.compile(r"[a-z]{2}(-[a-z]+)+-\d{1,2}", re.ASCII)
_CONFIGURATION_SET = re.compile(r"[A-Za-z0-9_-]{1,64}", re.ASCII)
_INSTANCE_ID = re.compile(r"[\w+=,.@-]{1,%d}" % (_SESSION_MAX - len(SESSION_PREFIX)), re.ASCII)
_EXTERNAL_ID = re.compile(r"[\w+=,.@:/-]{2,1224}", re.ASCII)


def _text(values: Mapping[str, Any], key: str) -> str:
    return str(values.get(key) or "")


def settings_problem(values: Mapping[str, Any]) -> tuple[str, str] | None:
    """The first ``(key, reason)`` this ``mail.ses`` combination is refused for, or None.

    Checked only when ``mail.transport`` is ``ses_role``. ``values`` holds the
    settings as they would be once saved (the external id, a secret, is checked
    by :func:`external_id_problem`). No reason contains a value.
    """
    if values.get(TRANSPORT) != SES_ROLE:
        return None
    if not _ROLE_ARN.fullmatch(_text(values, ROLE_ARN)):
        return ROLE_ARN, "expected the sending role's ARN (arn:aws:iam::<account>:role/<name>)"
    if not _REGION.fullmatch(_text(values, REGION)):
        return REGION, "expected an AWS Region, such as ap-southeast-2"
    address = _text(values, SENDER_ADDRESS).strip()
    if not address:
        return SENDER_ADDRESS, "a sender address is needed for Amazon SES"
    if not is_address(address):
        return SENDER_ADDRESS, "expected one email address, such as noreply@example.com"
    if any(ch in _text(values, SENDER_NAME) for ch in "\r\n\x00"):
        return SENDER_NAME, "this setting holds no line breaks"
    configuration_set = _text(values, CONFIGURATION_SET)
    if configuration_set and not _CONFIGURATION_SET.fullmatch(configuration_set):
        return CONFIGURATION_SET, "letters, digits, hyphens and underscores, at most 64"
    if not _INSTANCE_ID.fullmatch(_text(values, INSTANCE_ID)):
        return INSTANCE_ID, (
            "this instance's short name (letters, digits and _+=,.@-, at most "
            f"{_SESSION_MAX - len(SESSION_PREFIX)}), which names its sessions with the role"
        )
    return None


def external_id_problem(value: str) -> str | None:
    """Why ``value`` cannot be the role's external id, or None (empty means none)."""
    if value and not _EXTERNAL_ID.fullmatch(value):
        return "the external id must be 2 to 1224 letters, digits or _+=,.@:/-"
    return None


@dataclass(frozen=True, slots=True)
class SesSettings:
    """One ``mail.ses`` configuration; the role and the external id never appear in its repr."""

    role_arn: str = field(repr=False)
    region: str
    sender_address: str
    sender_name: str = ""
    configuration_set: str = ""
    instance_id: str = ""
    external_id: str = field(default="", repr=False)

    @property
    def session_name(self) -> str:
        return SESSION_PREFIX + self.instance_id

    def problem(self) -> str | None:
        """Why these settings cannot be used, or None (never a value)."""
        values = {
            TRANSPORT: SES_ROLE,
            ROLE_ARN: self.role_arn,
            REGION: self.region,
            SENDER_ADDRESS: self.sender_address,
            SENDER_NAME: self.sender_name,
            CONFIGURATION_SET: self.configuration_set,
            INSTANCE_ID: self.instance_id,
        }
        found = settings_problem(values)
        if found is not None:
            return found[1]
        return external_id_problem(self.external_id)


class SecretReader(Protocol):
    def get(self, key: str) -> str | None: ...


def settings_from(get: Callable[[str], Any], secrets: SecretReader | None) -> SesSettings:
    """The ``mail.ses`` settings read through ``get``, the external id from ``secrets``."""
    from spark.instance_settings import registry

    external = secrets.get(registry.secret_name(EXTERNAL_ID)) if secrets is not None else None

    def text(key: str) -> str:
        return str(get(key) or "").strip()

    return SesSettings(
        role_arn=text(ROLE_ARN),
        region=text(REGION),
        sender_address=text(SENDER_ADDRESS),
        sender_name=text(SENDER_NAME),
        configuration_set=text(CONFIGURATION_SET),
        instance_id=text(INSTANCE_ID),
        external_id=(external or "").strip(),
    )


def ses_settings(secrets: SecretReader | None) -> SesSettings | None:
    """The current ``mail.ses`` settings, or None unless ``mail.transport`` is ``ses_role``.

    Reads the settings source the process installed (None when it has none).
    """
    from spark.instance_settings import accessor

    try:
        source = accessor.current()
    except RuntimeError:
        return None
    if source.get(TRANSPORT) != SES_ROLE:
        return None
    return settings_from(source.get, secrets)


# -- Fixed reasons --------------------------------------------------------------------------

INCOMPLETE: Final = "the Amazon SES mail settings are incomplete or not valid"
NO_CREDENTIALS: Final = "this instance has no AWS credentials to assume the mail sending role"
ROLE_REFUSED: Final = "the mail sending role could not be assumed"
NOT_ALLOWED: Final = "the mail sending role may not send from this address"
NOT_SET_UP: Final = "the sender address or configuration set is not set up in Amazon SES"
PAUSED: Final = "sending is paused for the mail account"
LIMITED: Final = "Amazon SES is limiting sending; try again later"
REJECTED: Final = "Amazon SES refused the message"
UNREACHABLE: Final = "AWS could not be reached"
TIMED_OUT: Final = "AWS did not answer in time"
NOT_SENT: Final = "the message could not be sent"

_SES_REASONS: Final[Mapping[str, str]] = {
    "AccessDenied": NOT_ALLOWED,
    "AccessDeniedException": NOT_ALLOWED,
    "MailFromDomainNotVerifiedException": NOT_SET_UP,
    "NotFoundException": NOT_SET_UP,
    "AccountSuspendedException": PAUSED,
    "SendingPausedException": PAUSED,
    "TooManyRequestsException": LIMITED,
    "LimitExceededException": LIMITED,
    "ThrottlingException": LIMITED,
    "Throttling": LIMITED,
    "MessageRejected": REJECTED,
    "BadRequestException": REJECTED,
}

#: SES answers that mean the assumed credentials are no longer good: assume again next time.
_STALE_CREDENTIALS: Final = frozenset(
    {
        "ExpiredToken",
        "ExpiredTokenException",
        "InvalidClientTokenId",
        "UnrecognizedClientException",
        "InvalidSignatureException",
    }
)


def _code(exc: BaseException) -> str:
    response = getattr(exc, "response", None)
    if not isinstance(response, Mapping):
        return ""
    error = response.get("Error")
    return str(error.get("Code") or "") if isinstance(error, Mapping) else ""


def reason_for(exc: BaseException, *, stage: Literal["sts", "ses"]) -> str:
    """The fixed reason for a failure while assuming the role (``sts``) or sending (``ses``)."""
    from botocore.exceptions import (
        ClientError,
        ConnectionClosedError,
        ConnectTimeoutError,
        CredentialRetrievalError,
        EndpointConnectionError,
        NoCredentialsError,
        PartialCredentialsError,
        ReadTimeoutError,
    )

    if isinstance(exc, MailRefused):
        return exc.reason
    if isinstance(exc, NoCredentialsError | PartialCredentialsError | CredentialRetrievalError):
        return NO_CREDENTIALS
    if isinstance(exc, ClientError):
        return ROLE_REFUSED if stage == "sts" else _SES_REASONS.get(_code(exc), NOT_SENT)
    if isinstance(exc, ConnectTimeoutError | ReadTimeoutError | TimeoutError):
        return TIMED_OUT
    if isinstance(exc, EndpointConnectionError | ConnectionClosedError):
        return UNREACHABLE
    return NOT_SENT


# -- Clients and credentials ----------------------------------------------------------------

#: How long the assumed role's credentials last (STS's default, the least it allows is 900).
ROLE_SECONDS: Final = 3600
#: Assume the role again once fewer than this many seconds of the credentials remain.
REFRESH_MARGIN: Final = 300
CONNECT_TIMEOUT: Final = 5
READ_TIMEOUT: Final = 10
#: Seconds one message (role and sending, retries included) may take.
SEND_TIMEOUT: Final = 30.0


@dataclass(frozen=True, slots=True)
class Credentials:
    """The assumed role's temporary credentials; none of them appears in the repr."""

    access_key: str = field(repr=False)
    secret_key: str = field(repr=False)
    token: str = field(repr=False)
    #: When they expire, as seconds since the epoch.
    expiry: float


class ClientFactory(Protocol):
    """Where the STS and SES clients come from (botocore's in service, stubs in tests)."""

    def sts_for(self, region: str) -> Any: ...

    def ses_for(self, region: str, credentials: Credentials) -> Any: ...


class BotoClients:
    """Clients from boto3, built once and reused: STS per Region, SES per credentials.

    STS uses the default credential chain (a hosted instance's task role) at its
    regional endpoint. Each client has bounded timeouts and at most two retries.
    """

    def __init__(self) -> None:
        from botocore.config import Config

        self._lock = threading.Lock()
        self._session: Any = None
        self._sts: dict[str, Any] = {}
        self._ses: dict[tuple[str, str], Any] = {}
        self._config = Config(
            connect_timeout=CONNECT_TIMEOUT,
            read_timeout=READ_TIMEOUT,
            retries={"total_max_attempts": 3, "mode": "standard"},
        )

    def _boto(self) -> Any:
        if self._session is None:
            import boto3

            self._session = boto3.session.Session()
        return self._session

    def sts_for(self, region: str) -> Any:
        with self._lock:  # a boto3 session is not safe to build clients from on two threads
            client = self._sts.get(region)
            if client is None:
                client = self._boto().client(
                    "sts",
                    region_name=region,  # botocore calls STS at the Region's own endpoint
                    config=self._config,
                )
                self._sts[region] = client
            return client

    def ses_for(self, region: str, credentials: Credentials) -> Any:
        key = (region, credentials.access_key)
        with self._lock:
            client = self._ses.get(key)
            if client is None:
                self._ses.clear()  # the credentials were replaced: drop the old client
                client = self._boto().client(
                    "sesv2",
                    region_name=region,
                    aws_access_key_id=credentials.access_key,
                    aws_secret_access_key=credentials.secret_key,
                    aws_session_token=credentials.token,
                    config=self._config,
                )
                self._ses[key] = client
            return client


class CredentialCache:
    """The assumed role's credentials for one configuration, in this process only.

    :meth:`get` returns them while more than ``margin`` seconds remain and
    otherwise assumes the role again. A lock means one refresh at a time:
    concurrent callers wait for it and share its result. Different settings
    (role, Region, external id or session name) replace what was held.
    """

    def __init__(
        self, *, clock: Callable[[], float] = time.time, margin: float = REFRESH_MARGIN
    ) -> None:
        self._clock = clock
        self._margin = margin
        self._lock = threading.Lock()
        self._key: tuple[str, ...] | None = None
        self._held: Credentials | None = None

    @staticmethod
    def _key_of(settings: SesSettings) -> tuple[str, ...]:
        return (
            settings.role_arn,
            settings.region,
            settings.external_id,
            settings.session_name,
        )

    def get(self, settings: SesSettings, clients: ClientFactory) -> Credentials:
        key = self._key_of(settings)
        with self._lock:
            held = self._held
            if self._key == key and held is not None:
                if held.expiry - self._clock() > self._margin:
                    return held
            self._key, self._held = None, None
            fresh = _assume(settings, clients)
            self._key, self._held = key, fresh
            return fresh

    def invalidate(self, settings: SesSettings) -> None:
        """Forget the credentials held for ``settings`` (SES no longer accepts them)."""
        with self._lock:
            if self._key == self._key_of(settings):
                self._key, self._held = None, None

    def clear(self) -> None:
        with self._lock:
            self._key, self._held = None, None


def _assume(settings: SesSettings, clients: ClientFactory) -> Credentials:
    params: dict[str, Any] = {
        "RoleArn": settings.role_arn,
        "RoleSessionName": settings.session_name,
        "DurationSeconds": ROLE_SECONDS,
    }
    if settings.external_id:
        params["ExternalId"] = settings.external_id
    answer = clients.sts_for(settings.region).assume_role(**params)
    found = answer["Credentials"]
    expiration = found["Expiration"]
    expiry = expiration.timestamp() if hasattr(expiration, "timestamp") else float(expiration)
    return Credentials(
        access_key=str(found["AccessKeyId"]),
        secret_key=str(found["SecretAccessKey"]),
        token=str(found["SessionToken"]),
        expiry=expiry,
    )


_CACHE = CredentialCache()
_clients: ClientFactory | None = None
_clients_lock = threading.Lock()


def _default_clients() -> ClientFactory:
    global _clients
    with _clients_lock:
        if _clients is None:
            _clients = BotoClients()
        return _clients


def use_clients(clients: ClientFactory) -> None:
    """Use ``clients`` for every later message (tests: stubbed clients); forget what is held."""
    global _clients
    with _clients_lock:
        _clients = clients
    _CACHE.clear()


def reset() -> None:
    """Forget the clients and the credentials held (tests, and a process that is stopping)."""
    global _clients
    with _clients_lock:
        _clients = None
    _CACHE.clear()


# -- Keeping AWS's own logging out of a mail call --------------------------------------------

_IN_MAIL_CALL: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "spark_mail_aws_call", default=False
)
_FAMILIES: Final = ("botocore", "boto3", "urllib3", "s3transfer")
_KNOWN: Final = (
    "botocore",
    "botocore.auth",
    "botocore.awsrequest",
    "botocore.client",
    "botocore.credentials",
    "botocore.endpoint",
    "botocore.endpoint_provider",
    "botocore.hooks",
    "botocore.httpchecksum",
    "botocore.httpsession",
    "botocore.loaders",
    "botocore.parsers",
    "botocore.regions",
    "botocore.retries.standard",
    "botocore.retryhandler",
    "botocore.utils",
    "boto3",
    "boto3.session",
    "urllib3",
    "urllib3.connection",
    "urllib3.connectionpool",
    "urllib3.response",
    "urllib3.util.retry",
)


class _QuietDuringMail(logging.Filter):
    """Drops every record while a mail call runs on this thread or task."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not _IN_MAIL_CALL.get()


_QUIET: Final = _QuietDuringMail()


def quiet_aws_logs() -> None:
    """Put the mail-call filter on every botocore, boto3 and urllib3 logger (idempotent).

    A logger's filters apply only to records it creates itself, so each logger
    of those families gets the filter, including any created since the last call.
    """
    manager = logging.Logger.manager
    names = set(_KNOWN) | {
        name for name in list(manager.loggerDict) if name.split(".", 1)[0] in _FAMILIES
    }
    for name in names:
        found = logging.getLogger(name)
        if _QUIET not in found.filters:
            found.addFilter(_QUIET)


@contextlib.contextmanager
def _mail_call() -> Iterator[None]:
    quiet_aws_logs()
    token = _IN_MAIL_CALL.set(True)
    try:
        yield
    finally:
        _IN_MAIL_CALL.reset(token)


# -- Sending --------------------------------------------------------------------------------


def _request(settings: SesSettings, message: SystemMessage, to: str) -> dict[str, Any]:
    body: dict[str, Any] = {"Text": {"Data": message.text, "Charset": "UTF-8"}}
    if message.html is not None:
        body["Html"] = {"Data": message.html, "Charset": "UTF-8"}
    request: dict[str, Any] = {
        "FromEmailAddress": formataddr(
            (settings.sender_name or message.from_name or "", settings.sender_address)
        ),
        "Destination": {"ToAddresses": [to]},
        "Content": {
            "Simple": {
                "Subject": {"Data": message.subject, "Charset": "UTF-8"},
                "Body": body,
            }
        },
        "EmailTags": [{"Name": "kind", "Value": message.kind}],
    }
    if message.reply_to:
        request["ReplyToAddresses"] = [message.reply_to]
    if settings.configuration_set:
        request["ConfigurationSetName"] = settings.configuration_set
    return request


class SesRoleTransport:
    """The ``ses_role`` transport: assume the sending role, then SES v2 SendEmail.

    ``clients`` and ``cache`` default to the process's own (:func:`use_clients`
    replaces the clients in tests). Each message is sent on a worker thread
    within ``timeout``.
    """

    name: Final = SES_ROLE
    label: Final = "Amazon SES"

    def __init__(
        self,
        settings: SesSettings,
        *,
        clients: ClientFactory | None = None,
        cache: CredentialCache | None = None,
        timeout: float = SEND_TIMEOUT,
    ) -> None:
        self._settings = settings
        self._clients = clients
        self._cache = cache if cache is not None else _CACHE
        self._timeout = timeout

    def problem(self) -> str | None:
        """:data:`INCOMPLETE` when the settings cannot be used, else None."""
        return INCOMPLETE if self._settings.problem() is not None else None

    async def deliver(self, message: SystemMessage, to: str) -> None:
        """Send ``message`` to ``to``; :class:`MailRefused` with a fixed reason if not sent."""
        try:
            if self._settings.problem() is not None:
                raise MailRefused(INCOMPLETE)
            await asyncio.wait_for(
                asyncio.to_thread(self._send, message, to), timeout=self._timeout
            )
        except MailRefused as exc:
            reason = exc.reason
        except Exception as exc:  # noqa: BLE001 - every failure becomes a fixed reason
            reason = reason_for(exc, stage="ses")
        else:
            return
        logger.warning(
            "Mail not delivered (%s message through %s): %s",
            message.kind,
            self.label,
            reason,
        )
        raise MailRefused(reason) from None

    def _send(self, message: SystemMessage, to: str) -> None:
        """Assume the role (or reuse its credentials) and send; blocking, on a worker thread."""
        from botocore.exceptions import ClientError

        clients = self._clients if self._clients is not None else _default_clients()
        with _mail_call():
            try:
                credentials = self._cache.get(self._settings, clients)
            except Exception as exc:  # noqa: BLE001 - a fixed reason, never AWS's message
                raise MailRefused(reason_for(exc, stage="sts")) from None
            try:
                client = clients.ses_for(self._settings.region, credentials)
                quiet_aws_logs()  # any logger the new client brought
                client.send_email(**_request(self._settings, message, to))
            except ClientError as exc:
                if _code(exc) in _STALE_CREDENTIALS:
                    self._cache.invalidate(self._settings)
                raise MailRefused(reason_for(exc, stage="ses")) from None
            except Exception as exc:  # noqa: BLE001
                raise MailRefused(reason_for(exc, stage="ses")) from None
