"""Plan alerts (MP10): a warning at 50, 75, 90 and 100% of the managed plan.

Each threshold is switchable (``plans.alerts.<n>.enabled``) and goes to every
administrator, or to one named user (``plans.alerts.recipients``), once per threshold
per plan month. The record is :mod:`spark.database.plan_alerts`: a threshold is
claimed before it is sent, so a second tick, a second worker or a restart never sends
it again. When one tick finds several thresholds crossed (a large call, or the first
run after a long gap), only the highest enabled one is sent and the rest are recorded
as covered, so a threshold that was off is never sent late once it is switched on.
A send that fails is recorded and tried again after :data:`RETRY_AFTER`, and each
failure is audited, so a missing mail transport is visible and not silent.

The message names the connection, the threshold and the actual percentage, the amount
used and left, the plan month and the reset in Sydney time, with a link to the plan
view. It carries no conversation content, no user names and no model ids.

:class:`PlanWatch` is the worker duty that calls :func:`check` and
:func:`spark.plans.requests.recognise` every minute on the active worker.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final, Protocol

from spark import worker
from spark.database import connections as connections_repo
from spark.database import plan_alerts as repo
from spark.database import plans as plans_repo
from spark.db.engine import Executor
from spark.identity import audit
from spark.mail import MAX_RECIPIENTS, SystemMessage, system
from spark.mail.ses import SecretReader
from spark.plans import months
from spark.usage import plan as meter

__all__ = [
    "ALERT_KEYS",
    "JOB_NAME",
    "RECIPIENTS_KEY",
    "RETRY_AFTER",
    "THRESHOLDS",
    "TICK_SECONDS",
    "UNSET",
    "AlertConfig",
    "Directory",
    "PlanWatch",
    "Person",
    "WardenDirectory",
    "alert_message",
    "check",
    "managed",
    "register",
]

logger = logging.getLogger(__name__)

THRESHOLDS: Final = (50, 75, 90, 100)
ALERT_KEYS: Final = {t: f"plans.alerts.{t}.enabled" for t in THRESHOLDS}
RECIPIENTS_KEY: Final = "plans.alerts.recipients"
ALL_ADMINS: Final = "all_admins"
RETRY_AFTER: Final = timedelta(minutes=15)
JOB_NAME: Final = "managed-plan-watch"
TICK_SECONDS: Final = 60.0

_MONTHS: Final = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

#: The default of a ``transport`` argument: the transport the instance settings choose.
UNSET: Final = object()

#: Reads one setting (an instance setting or start-up configuration) by key.
Get = Callable[[str], Any]


@dataclass(frozen=True, slots=True)
class Person:
    """A user an alert or a notice may go to."""

    guid: str
    name: str
    email: str = ""


class Directory(Protocol):
    """Who the administrators are, and one user by guid (active users only)."""

    async def administrators(self) -> list[Person]: ...

    async def person(self, guid: str) -> Person | None: ...


class WardenDirectory:
    """The directory from warden's tables (server mode, PostgreSQL)."""

    _SELECT = (
        "SELECT COALESCE(i.user_guid, CAST(u.id AS TEXT)) AS guid, u.display_name AS name, "
        "u.email AS email FROM warden.users u "
        "LEFT JOIN user_identities i ON i.warden_user_id = CAST(u.id AS TEXT) "
        "WHERE u.status = 'active'"
    )

    def __init__(self, db: Executor) -> None:
        self._db = db

    @staticmethod
    def _person(row: dict[str, Any]) -> Person:
        email = str(row["email"] or "")
        return Person(str(row["guid"]), str(row["name"] or email), email)

    async def administrators(self) -> list[Person]:
        from spark.identity.permissions import ADMINISTRATOR

        rows = await self._db.fetch_all(
            self._SELECT + " AND EXISTS (SELECT 1 FROM warden.role_assignments a "
            "WHERE a.user_id = u.id AND a.role = ? "
            "AND (a.expires_at IS NULL OR a.expires_at > now())) ORDER BY u.email",
            (ADMINISTRATOR,),
        )
        return [self._person(r) for r in rows]

    async def person(self, guid: str) -> Person | None:
        rows = await self._db.fetch_all(
            self._SELECT + " AND COALESCE(i.user_guid, CAST(u.id AS TEXT)) = ?", (guid,)
        )
        return self._person(rows[0]) if rows else None


@dataclass(frozen=True, slots=True)
class AlertConfig:
    """Which thresholds are on, and who is told."""

    enabled: frozenset[int]
    recipients: str

    @classmethod
    def read(cls, get: Get) -> AlertConfig:
        on = frozenset(t for t in THRESHOLDS if bool(get(ALERT_KEYS[t])))
        who = str(get(RECIPIENTS_KEY) or ALL_ADMINS).strip() or ALL_ADMINS
        return cls(on, who)


def _money(value: Decimal) -> str:
    return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}"


def _plan_link(base_url: str, connection_id: str) -> str:
    if not base_url:
        return ""
    return f"{base_url.rstrip('/')}/admin/connections#plan={connection_id}"


def alert_message(
    standing: meter.PlanStanding, threshold: int, to: tuple[str, ...], base_url: str = ""
) -> SystemMessage:
    """The alert for ``threshold``: the plan's standing and its reset, never any content."""
    name = standing.connection or standing.connection_id
    unit = standing.currency
    reset = months.sydney_date(standing.resets_at)
    when = f"00:00 Sydney time on {reset.day} {_MONTHS[reset.month - 1]} {reset.year}"
    year, number = (int(p) for p in standing.month.split("-"))
    if threshold >= 100:
        subject = f"SPARK: {name} has used all of this month's plan"
        lead = (
            f"Your organisation's plan for {name} is used up for {_MONTHS[number - 1]} {year}. "
            "New requests on it are refused until it resets or a top-up is applied."
        )
    else:
        subject = f"SPARK: {name} is at {threshold}% of this month's plan"
        lead = (
            f"Your organisation's plan for {name} has passed {threshold}% for "
            f"{_MONTHS[number - 1]} {year}."
        )
    lines = [
        lead,
        "",
        f"Used: {_money(standing.used)} {unit} ({standing.percent}%)",
        f"Plan this month: {_money(standing.total)} {unit}",
        f"Remaining: {_money(standing.remaining)} {unit}",
        f"Resets: {when}",
    ]
    link = _plan_link(base_url, standing.connection_id)
    if link:
        lines += ["", f"Plan details and top-up requests: {link}"]
    return SystemMessage(kind="plan_alert", to=to, subject=subject, text="\n".join(lines) + "\n")


def _crossed(standing: meter.PlanStanding) -> list[int]:
    if standing.total <= 0:
        return []
    return [t for t in THRESHOLDS if standing.used * 100 >= standing.total * t]


async def _recipients(config: AlertConfig, directory: Directory) -> list[Person]:
    if config.recipients == ALL_ADMINS:
        return await directory.administrators()
    one = await directory.person(config.recipients)
    return [] if one is None else [one]


async def _failed(
    db: Executor,
    standing: meter.PlanStanding,
    threshold: int,
    reason: str,
    now: datetime,
) -> None:
    await repo.mark_failed(
        db,
        standing.connection_id,
        standing.month,
        threshold,
        retry_at=plans_repo.stamp(now + RETRY_AFTER),
    )
    await audit.emit(
        audit.PLANS_ALERT_FAILED,
        "failure",
        resource_type="plan_alert",
        resource_id=standing.connection_id,
        details={"threshold": threshold, "plan_month": standing.month, "reason": reason},
    )


async def check(
    db: Executor,
    connection_id: str,
    *,
    get: Get,
    directory: Directory,
    secrets: SecretReader | None = None,
    transport: Any = UNSET,
    now: datetime | None = None,
) -> int | None:
    """Send the alert the connection's standing calls for, if any; its threshold or None.

    Does nothing for a connection with no plan, or while the plan documents are
    unavailable. Never raises for a mail failure (it is recorded and audited).
    """
    when = now or datetime.now(UTC)
    standing = await meter.standing(db, connection_id, now=when)
    if standing is None or not standing.available:
        return None
    crossed = _crossed(standing)
    if not crossed:
        return None
    config = AlertConfig.read(get)
    stamp = plans_repo.stamp(when)
    have = {r.threshold: r for r in await repo.list_month(db, connection_id, standing.month)}
    candidates = [
        t
        for t in crossed
        if t not in have or (have[t].state == "failed" and (have[t].retry_at or "") <= stamp)
    ]
    if not candidates:
        return None
    enabled = [t for t in candidates if t in config.enabled]
    target = max(enabled) if enabled else None
    for t in candidates:
        if t != target:
            await repo.claim(db, connection_id, standing.month, t, state="covered", now=stamp)
    if target is None:
        return None
    if not await repo.claim(db, connection_id, standing.month, target, state="sent", now=stamp):
        return None
    named = await _recipients(config, directory)
    people = [p for p in named if p.email]
    if not people:
        await _failed(db, standing, target, "no_recipient_address", when)
        return None
    base = str(get("server.public_base_url") or "")
    extra: dict[str, Any] = {} if transport is UNSET else {"transport": transport}
    sent = 0
    for start in range(0, len(people), MAX_RECIPIENTS):
        batch = tuple(p.email for p in people[start : start + MAX_RECIPIENTS])
        message = alert_message(standing, target, batch, base)
        sent += await system.send_quietly(message, secrets, **extra)
    if sent == 0:
        await _failed(db, standing, target, "not_delivered", when)
        return None
    await repo.finish(db, connection_id, standing.month, target, recipients=sent)
    await audit.emit(
        audit.PLANS_ALERT_SENT,
        resource_type="plan_alert",
        resource_id=connection_id,
        details={
            "threshold": target,
            "plan_month": standing.month,
            "recipients": sent,
            "skipped": len(named) - len(people),
        },
    )
    return target


async def managed(db: Executor) -> connections_repo.ConnectionRow | None:
    """The deployment's managed connection, or None when nothing is managed."""
    for row in await connections_repo.list_connections(db):
        if row.managed:
            return row
    return None


class PlanWatch:
    """The worker duty: alerts, applied requests and expiry, once a minute."""

    def __init__(
        self,
        get: Get,
        *,
        secrets: SecretReader | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._get = get
        self._secrets = secrets
        self._clock = clock

    async def __call__(self, ctx: worker.WorkerContext) -> None:
        await self.tick(ctx.database)

    async def tick(self, db: Executor) -> None:
        from spark.plans import requests

        now = self._clock()
        row = await managed(db)
        if row is None:
            return
        directory = WardenDirectory(db)
        try:
            await check(
                db,
                row.id,
                get=self._get,
                directory=directory,
                secrets=self._secrets,
                now=now,
            )
            await requests.recognise(
                db, directory=directory, get=self._get, secrets=self._secrets, now=now
            )
        except Exception:  # noqa: BLE001 - one bad tick must not stop the duty
            logger.exception("The plan watch failed; it will try again")


def register(get: Get | None = None, *, secrets: SecretReader | None = None) -> bool:
    """Register :class:`PlanWatch` on the worker (idempotent)."""
    if JOB_NAME in {job.name for job in worker.registered_periodic()}:
        return True
    if get is None:
        from spark.instance_settings import accessor

        get = accessor.get
    worker.register_periodic(JOB_NAME, TICK_SECONDS, PlanWatch(get, secrets=secrets))
    return True
