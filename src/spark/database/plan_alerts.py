"""Which plan alert thresholds have been dealt with in a plan month (MP10).

Instance-wide like the other plan tables (:mod:`spark.database.plans`): the plan
belongs to the client, not to a user, and nothing here is reachable from a request
with user input. A threshold is *claimed* before its alert is sent, so it is sent
once per plan month however many workers or ticks race for it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from spark.db.engine import Executor

__all__ = ["AlertRow", "claim", "finish", "forget", "list_month", "mark_failed"]

State = Literal["sent", "covered", "failed"]


@dataclass(frozen=True, slots=True)
class AlertRow:
    connection_id: str
    plan_month: str
    threshold: int
    state: str
    sent_at: str
    recipients: int
    retry_at: str | None


async def claim(
    db: Executor,
    connection_id: str,
    month: str,
    threshold: int,
    *,
    state: Literal["sent", "covered"],
    now: str,
) -> bool:
    """True when this caller now holds the threshold: nothing was recorded for it, or its
    last attempt failed and is due again. False when it is recorded already."""
    row = await db.fetch_one(
        """INSERT INTO plan_alert_sent (connection_id, plan_month, threshold, state, sent_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (connection_id, plan_month, threshold) DO UPDATE SET
                state = excluded.state, sent_at = excluded.sent_at, retry_at = NULL
                WHERE plan_alert_sent.state = 'failed' AND plan_alert_sent.retry_at <= ?
            RETURNING threshold""",
        (connection_id, month, threshold, state, now, now),
    )
    return row is not None


async def finish(
    db: Executor, connection_id: str, month: str, threshold: int, *, recipients: int
) -> None:
    """Record how many copies of a claimed alert went."""
    await db.execute(
        "UPDATE plan_alert_sent SET recipients = ? "
        "WHERE connection_id = ? AND plan_month = ? AND threshold = ?",
        (recipients, connection_id, month, threshold),
    )


async def mark_failed(
    db: Executor, connection_id: str, month: str, threshold: int, *, retry_at: str
) -> None:
    """The claimed alert could not be sent: try again at ``retry_at``."""
    await db.execute(
        "UPDATE plan_alert_sent SET state = 'failed', retry_at = ? "
        "WHERE connection_id = ? AND plan_month = ? AND threshold = ?",
        (retry_at, connection_id, month, threshold),
    )


async def forget(db: Executor, connection_id: str, month: str, threshold: int) -> None:
    """Drop a record (tests, and a claim that must be undone)."""
    await db.execute(
        "DELETE FROM plan_alert_sent WHERE connection_id = ? AND plan_month = ? AND threshold = ?",
        (connection_id, month, threshold),
    )


async def list_month(db: Executor, connection_id: str, month: str) -> list[AlertRow]:
    """Every threshold recorded for the connection in ``month``, lowest first."""
    rows = await db.fetch_all(
        "SELECT connection_id, plan_month, threshold, state, sent_at, recipients, retry_at "
        "FROM plan_alert_sent WHERE connection_id = ? AND plan_month = ? ORDER BY threshold",
        (connection_id, month),
    )
    return [
        AlertRow(
            str(r["connection_id"]),
            str(r["plan_month"]),
            int(r["threshold"]),
            str(r["state"]),
            str(r["sent_at"]),
            int(r["recipients"]),
            None if r["retry_at"] is None else str(r["retry_at"]),
        )
        for r in rows
    ]
