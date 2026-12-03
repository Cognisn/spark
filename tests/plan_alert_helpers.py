"""Shared fixtures for the plan alert and plan request tests (synthetic data only).

The client's plan is 47.25 AUD and one million uncached input tokens on MODEL_A in
Sydney cost 4.725 AUD (tests/test_plan_meter.py), so 5, 7.5, 9 and 10 million tokens
are exactly 50, 75, 90 and 100% of the plan.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from spark.connections.usage import Attribution, UsageRecord
from spark.database import connections as conn_repo
from spark.database import plans as plans_repo
from spark.mail import MailRefused, SystemMessage
from spark.plans.alerts import Person
from spark.usage import plan as meter
from tests import plans_helpers as ph

MANAGED = "aws-bedrock"
NOV = datetime(2026, 11, 15, 2, 0, tzinfo=UTC)
DEC = datetime(2026, 12, 10, 2, 0, tzinfo=UTC)
PLAN_AMOUNT = "47.25"
MILLION = 1_000_000
TO_ADDRESS = "plans@example.net"

ADA = Person("g-ada", "Ada Admin", "ada@example.com")
GRACE = Person("g-grace", "Grace Admin", "grace@example.com")
NO_ADDRESS = Person("g-nobody", "No Address", "")
LIN = Person("g-lin", "Lin User", "lin@example.com")

SETTINGS = {"kind": "bedrock", "region": ph.REGION, "auth": {"mode": "credential_chain"}}

ALL_ON = {
    "plans.alerts.50.enabled": True,
    "plans.alerts.75.enabled": True,
    "plans.alerts.90.enabled": True,
    "plans.alerts.100.enabled": True,
    "plans.alerts.recipients": "all_admins",
    "plans.requests.to_address": TO_ADDRESS,
    "plans.client_id": ph.CLIENT_ID,
    "server.public_base_url": "https://spark.example.com",
}


def getter(**changes: Any) -> Any:
    values = {**ALL_ON, **changes}
    return lambda key: values.get(key, "")


class Recorder:
    """A mail transport that records what it was given."""

    name = "smtp"
    label = "SMTP"

    def __init__(self, refuse: bool = False) -> None:
        self.sent: list[tuple[SystemMessage, str]] = []
        self.refuse = refuse

    async def deliver(self, message: SystemMessage, to: str) -> None:
        if self.refuse:
            raise MailRefused("the mail server refused the message")
        self.sent.append((message, to))

    def to(self, kind: str | None = None) -> list[str]:
        return [to for m, to in self.sent if kind is None or m.kind == kind]

    def messages(self, kind: str) -> list[SystemMessage]:
        return [m for m, _ in self.sent if m.kind == kind]


@dataclass
class FakeDirectory:
    admins: list[Person] = field(default_factory=lambda: [ADA, GRACE])
    others: list[Person] = field(default_factory=lambda: [LIN])

    async def administrators(self) -> list[Person]:
        return list(self.admins)

    async def person(self, guid: str) -> Person | None:
        return next((p for p in [*self.admins, *self.others] if p.guid == guid), None)


async def setup(db: Any, *, amount: str = PLAN_AMOUNT, **client: Any) -> None:
    """A managed connection with the plan documents read (plan ``amount`` AUD)."""
    await conn_repo.save_connection(
        db,
        conn_repo.ConnectionRow(MANAGED, "Bedrock", "bedrock", SETTINGS, {}, True, managed=True),
        deployment=True,
    )
    await store_documents(db, amount=amount, **client)


async def store_documents(
    db: Any, *, amount: str = PLAN_AMOUNT, rates: dict[str, Any] | None = None, **client: Any
) -> None:
    for kind, doc in (
        ("rates", rates or ph.rates_doc()),
        ("client", ph.client_doc(plan={"currency": "AUD", "amount": amount}, **client)),
    ):
        await plans_repo.put_document(
            db,
            kind,
            "current",
            client_id=ph.CLIENT_ID if kind == "client" else "",
            document=json.dumps(doc),
            version_id=f"{kind}-v1",
            sha256="0" * 64,
            effective_from=doc["effective_from"],
            read_at="t",
        )


_calls = iter(range(1, 10_000_000))


async def use(db: Any, tokens: int, at: datetime = NOV) -> None:
    """A call of ``tokens`` uncached input tokens on the managed connection."""
    await meter.record_call(
        db,
        UsageRecord(
            attribution=Attribution("ada", "chat"),
            connection_id=MANAGED,
            model_id=ph.MODEL_A,
            input_tokens=tokens,
            output_tokens=0,
            cache_read_tokens=0,
            cache_write_tokens=0,
            call_id=f"call-{next(_calls)}",
        ),
        at=at,
    )
