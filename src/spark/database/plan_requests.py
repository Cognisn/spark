"""Plan requests: a client administrator's ask for a top-up or a plan change (MP11).

Instance-wide like the other plan tables: the plan belongs to the client, and any
administrator with the connections permission may see and cancel a pending request
(the endpoint holds that guard). One request per connection may be pending at a time,
enforced by a partial unique index, so two administrators cannot both open one.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from spark.db.engine import Executor, Row

__all__ = [
    "PlanRequest",
    "count_since",
    "delete",
    "get",
    "insert",
    "list_for",
    "pending",
    "pending_all",
    "resolve",
]

State = Literal["pending", "applied", "cancelled", "expired"]

_COLUMNS = (
    "id, connection_id, reference, option_id, option_kind, option_name, currency, "
    "option_amount, plan_month, effective_month, total_at_request, requested_by, state, "
    "created_at, resolved_at"
)


@dataclass(frozen=True, slots=True)
class PlanRequest:
    id: str
    connection_id: str
    reference: str
    option_id: str
    option_kind: Literal["plan", "top_up"]
    option_name: str
    currency: Literal["AUD", "USD"]
    option_amount: Decimal
    plan_month: str
    effective_month: str
    total_at_request: Decimal
    requested_by: str
    state: State
    created_at: str
    resolved_at: str | None

    def as_dict(self) -> dict[str, object]:
        """What the page shows (amounts as decimal text); never the requester's details."""
        return {
            "id": self.id,
            "reference": self.reference,
            "option_id": self.option_id,
            "kind": self.option_kind,
            "name": self.option_name,
            "currency": self.currency,
            "amount": str(self.option_amount),
            "plan_month": self.plan_month,
            "effective_month": self.effective_month,
            "state": self.state,
            "created_at": self.created_at,
            "resolved_at": self.resolved_at,
        }


def _row(r: Row) -> PlanRequest:
    return PlanRequest(
        id=str(r["id"]),
        connection_id=str(r["connection_id"]),
        reference=str(r["reference"]),
        option_id=str(r["option_id"]),
        option_kind=r["option_kind"],
        option_name=str(r["option_name"]),
        currency=r["currency"],
        option_amount=Decimal(str(r["option_amount"])),
        plan_month=str(r["plan_month"]),
        effective_month=str(r["effective_month"]),
        total_at_request=Decimal(str(r["total_at_request"])),
        requested_by=str(r["requested_by"]),
        state=r["state"],
        created_at=str(r["created_at"]),
        resolved_at=None if r["resolved_at"] is None else str(r["resolved_at"]),
    )


async def insert(db: Executor, request: PlanRequest) -> bool:
    """Record a pending request; False when the connection already has one pending."""
    row = await db.fetch_one(
        f"""INSERT INTO plan_requests ({_COLUMNS})
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT DO NOTHING RETURNING id""",
        (
            request.id,
            request.connection_id,
            request.reference,
            request.option_id,
            request.option_kind,
            request.option_name,
            request.currency,
            str(request.option_amount),
            request.plan_month,
            request.effective_month,
            str(request.total_at_request),
            request.requested_by,
            request.state,
            request.created_at,
            request.resolved_at,
        ),
    )
    return row is not None


async def delete(db: Executor, request_id: str) -> None:
    """Remove a request that was never sent (its email was refused)."""
    await db.execute("DELETE FROM plan_requests WHERE id = ?", (request_id,))


async def get(db: Executor, connection_id: str, request_id: str) -> PlanRequest | None:
    row = await db.fetch_one(
        f"SELECT {_COLUMNS} FROM plan_requests WHERE connection_id = ? AND id = ?",
        (connection_id, request_id),
    )
    return None if row is None else _row(row)


async def pending(db: Executor, connection_id: str) -> PlanRequest | None:
    row = await db.fetch_one(
        f"SELECT {_COLUMNS} FROM plan_requests WHERE connection_id = ? AND state = 'pending'",
        (connection_id,),
    )
    return None if row is None else _row(row)


async def pending_all(db: Executor) -> list[PlanRequest]:
    rows = await db.fetch_all(
        f"SELECT {_COLUMNS} FROM plan_requests WHERE state = 'pending' ORDER BY created_at"
    )
    return [_row(r) for r in rows]


async def list_for(db: Executor, connection_id: str, *, limit: int = 20) -> list[PlanRequest]:
    """The connection's requests, newest first."""
    rows = await db.fetch_all(
        f"SELECT {_COLUMNS} FROM plan_requests WHERE connection_id = ? "
        "ORDER BY created_at DESC, id LIMIT ?",
        (connection_id, limit),
    )
    return [_row(r) for r in rows]


async def count_since(db: Executor, connection_id: str, since: str) -> int:
    """Requests made on the connection at or after ``since``, whatever became of them."""
    value = await db.fetch_value(
        "SELECT COUNT(*) FROM plan_requests WHERE connection_id = ? AND created_at >= ?",
        (connection_id, since),
    )
    return int(value or 0)


async def resolve(db: Executor, request_id: str, state: State, *, at: str) -> bool:
    """Move a pending request to ``state``; False when it was no longer pending."""
    row = await db.fetch_one(
        "UPDATE plan_requests SET state = ?, resolved_at = ? "
        "WHERE id = ? AND state = 'pending' RETURNING id",
        (state, at, request_id),
    )
    return row is not None
