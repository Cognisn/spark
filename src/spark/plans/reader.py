"""Reading the plan documents from Secrets Manager, through the task role (MP6, MP7).

:class:`AwsSecrets` reads one secret with ``GetSecretValue`` by its full ARN, in
the ARN's own Region, with the default credential chain (the task role on
Fargate). Cross-account reading needs nothing more from SPARK: the secret's
resource policy, its customer managed key's policy and the task role's identity
policy allow it (the AWS side's MP6 and MP17 work).

:class:`PlanReader` reads both documents, validates them together
(:mod:`spark.plans.schema`, :mod:`spark.plans.validation`) and only then stores
them as the last good copies: each ``current``, or ``pending`` when its effective
date is still to come in Sydney. A failure of any kind (Secrets Manager refusing
or unreachable, a malformed document, a schema or validation refusal) changes
nothing stored, and is audited (``spark.plans.read_failed``) and logged once
until a read succeeds. Neither the documents nor any value in them is ever
logged or audited: only the document kind, a reason code and field names.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Protocol

from spark.database import plans as repo
from spark.db.engine import Executor
from spark.identity import audit
from spark.plans import months, schema, validation
from spark.plans.schema import DocumentInvalid
from spark.plans.settings import PlanSettings, SecretArn

__all__ = [
    "LAST_ATTEMPT",
    "LAST_FAILURE",
    "LAST_SUCCESS",
    "AwsSecrets",
    "PlanReader",
    "ReadOutcome",
    "SecretSource",
    "SecretValue",
]

logger = logging.getLogger(__name__)

LAST_ATTEMPT: Final = "last_attempt_at"
LAST_SUCCESS: Final = "last_success_at"
LAST_FAILURE: Final = "last_failure"

EnabledModels = Callable[[], Awaitable[Iterable[tuple[str, str]]]]


@dataclass(frozen=True, slots=True)
class SecretValue:
    text: str
    version_id: str

    def __repr__(self) -> str:
        return f"SecretValue(version_id={self.version_id!r})"


class SecretSource(Protocol):
    """Reads one secret's current value (synchronous; called on a worker thread)."""

    def get(self, secret: SecretArn) -> SecretValue: ...


def _default_client(region: str) -> Any:
    import boto3

    return boto3.client("secretsmanager", region_name=region)


class AwsSecrets:
    """Secrets Manager through boto3 (one client per Region)."""

    def __init__(self, client_for: Callable[[str], Any] = _default_client) -> None:
        self._client_for = client_for
        self._clients: dict[str, Any] = {}

    def _client(self, region: str) -> Any:
        if region not in self._clients:
            self._clients[region] = self._client_for(region)
        return self._clients[region]

    def get(self, secret: SecretArn) -> SecretValue:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            answer = self._client(secret.region).get_secret_value(SecretId=secret.arn)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", "unknown"))
            raise DocumentInvalid("secrets_manager_refused", code) from None
        except BotoCoreError as exc:
            raise DocumentInvalid("secrets_manager_unavailable", type(exc).__name__) from None
        text = answer.get("SecretString")
        if not isinstance(text, str):
            raise DocumentInvalid("malformed", "SecretString")
        return SecretValue(text=text, version_id=str(answer.get("VersionId", "")))


@dataclass(frozen=True, slots=True)
class ReadOutcome:
    ok: bool
    #: Which document failed (``rates`` or ``client``) and why, on failure.
    kind: str | None = None
    reason: str | None = None


async def _no_models() -> Iterable[tuple[str, str]]:
    return ()


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class PlanReader:
    """Reads, validates and stores both plan documents (one per process: the worker's)."""

    def __init__(
        self,
        settings: PlanSettings,
        *,
        source: SecretSource | None = None,
        enabled_models: EnabledModels = _no_models,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._settings = settings
        self._source: SecretSource = source if source is not None else AwsSecrets()
        self._enabled_models = enabled_models
        self._clock = clock

    async def _read(self, kind: str, secret: SecretArn) -> SecretValue:
        try:
            return await asyncio.to_thread(self._source.get, secret)
        except DocumentInvalid as exc:
            raise _Failed(kind, exc) from None

    async def refresh(self, db: Executor) -> ReadOutcome:
        """Read both documents; store them only if both are valid. Never raises for a bad read."""
        now = self._clock()
        await repo.set_state(db, LAST_ATTEMPT, repo.stamp(now))
        try:
            rates_value = await self._read("rates", self._settings.rates)
            client_value = await self._read("client", self._settings.client)
            rates = _parse("rates", schema.parse_rates, rates_value.text)
            client = _parse("client", schema.parse_client, client_value.text)
            last_rates = await _last(db, "rates", schema.parse_rates)
            last_client = await _last(db, "client", schema.parse_client)
            try:
                validation.validate(
                    rates,
                    client,
                    client_id=self._settings.client_id,
                    last_rates=last_rates,
                    last_client=last_client,
                    enabled=list(await self._enabled_models()),
                )
            except DocumentInvalid as exc:
                client_side = exc.reason in ("client_mismatch", "option_conflict")
                kind = "client" if client_side or exc.detail.startswith("overrides") else "rates"
                raise _Failed(kind, exc) from None
        except _Failed as failed:
            await self._failed(db, failed.kind, failed.error)
            return ReadOutcome(False, failed.kind, failed.error.reason)

        today = months.sydney_date(now).isoformat()
        async with db.transaction() as conn:
            for kind, document, value in (
                ("rates", rates, rates_value),
                ("client", client, client_value),
            ):
                await repo.promote_pending(conn, kind, today)  # type: ignore[arg-type]
                effective = document.effective_from.isoformat()
                await repo.put_document(
                    conn,
                    kind,  # type: ignore[arg-type]
                    "current" if effective <= today else "pending",
                    client_id=self._settings.client_id if kind == "client" else "",
                    document=value.text,
                    version_id=value.version_id,
                    sha256=_sha256(value.text),
                    effective_from=effective,
                    read_at=repo.stamp(now),
                )
            await repo.set_state(conn, LAST_SUCCESS, repo.stamp(now))
            await repo.set_state(conn, LAST_FAILURE, None)
        logger.info("Managed plan documents read (rates and client)")
        return ReadOutcome(True)

    async def _failed(self, db: Executor, kind: str, error: DocumentInvalid) -> None:
        marker = f"{kind}:{error.reason}:{error.detail}"
        if await repo.get_state(db, LAST_FAILURE) == marker:
            logger.debug("Managed plan %s document still refused (%s)", kind, error.reason)
            return
        await repo.set_state(db, LAST_FAILURE, marker)
        logger.warning(
            "Managed plan %s document refused (%s%s); keeping the last good copy",
            kind,
            error.reason,
            f": {error.detail}" if error.detail else "",
        )
        await audit.emit(
            audit.PLANS_READ_FAILED,
            "failure",
            resource_type="plan_document",
            resource_id=kind,
            details={"reason": error.reason, "fields": error.detail},
        )


class _Failed(Exception):
    def __init__(self, kind: str, error: DocumentInvalid) -> None:
        super().__init__(kind)
        self.kind = kind
        self.error = error


def _parse(kind: str, parser: Callable[[str], Any], text: str) -> Any:
    try:
        return parser(text)
    except DocumentInvalid as exc:
        raise _Failed(kind, exc) from None


async def _last(db: Executor, kind: str, parser: Callable[[str], Any]) -> Any:
    """The current last good copy of ``kind``, parsed, or None."""
    stored = await repo.get_document(db, kind, "current")  # type: ignore[arg-type]
    if stored is None:
        return None
    try:
        return parser(stored.document)
    except DocumentInvalid:
        return None
