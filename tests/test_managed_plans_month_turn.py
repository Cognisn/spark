"""The managed plan month turning at midnight Sydney time, end to end (wave 49, scope 1).

The live suite (``tests/live/test_managed_plans_live.py``) cannot move the stack's clock,
so the month turn is proved here, through the same pieces the worker and the web
replicas use, on SQLite and real PostgreSQL (testcontainers), with a clock the test
sets: the plan reader with a Secrets Manager stand-in (no AWS), the plan meter's
ledger, ``budgets.check``'s stop and the alert check, mail captured.

One client's plan of one Australian dollar a month, across the January to February
2027 boundary (Sydney on daylight time, UTC+11, so midnight is 13:00 UTC):

* a rate document with a higher margin, read in January, waits as the pending copy;
* January is used up and refused at 23:59:59 Sydney time; at 00:00:00 the new month
  is open, its rates locked from the new document while January keeps its own;
* a January call recorded late is still priced at January's locked rates;
* every alert goes once in January; in February a switched-off alert stays silent while
  its threshold is crossed, and the next is sent with it covered.

Costs are worked by hand here from docs/managed-plans-rates.md's formula, not with
SPARK's pricing code. Every value is synthetic (tests/plans_helpers.py).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest

from spark import mode
from spark.connections.usage import Attribution, UsageRecord
from spark.database import connections as conn_repo
from spark.database import plan_alerts as alerts_repo
from spark.database import plans as plans_repo
from spark.identity import audit
from spark.mode import DatabaseSettings, Dialect, Mode, RuntimeSettings
from spark.plans import alerts
from spark.plans.polling import PlansRefresh
from spark.plans.reader import PlanReader, SecretValue
from spark.plans.settings import PlanSettings, SecretArn
from spark.usage import budgets
from spark.usage import plan as meter
from spark.usage.budgets import PlanExhausted
from tests import plans_helpers as ph
from tests.plan_alert_helpers import FakeDirectory, Recorder, getter

MANAGED = "aws-bedrock"
MODEL = ph.MODEL_B  # in-Region: 0.8 USD input and 4 USD output per million tokens
CONNECTION_SETTINGS = {
    "kind": "bedrock",
    "region": ph.REGION,
    "auth": {"mode": "credential_chain"},
}

#: 1 a.m. on 15 January 2027 in Sydney; 23:00, 23:59:59 and 00:00:00 around the turn.
JAN_MID = datetime(2027, 1, 14, 14, 0, tzinfo=UTC)
JAN_LATE = datetime(2027, 1, 31, 12, 0, tzinfo=UTC)
JAN_LAST_SECOND = datetime(2027, 1, 31, 12, 59, 59, tzinfo=UTC)
FEB_FIRST = datetime(2027, 1, 31, 13, 0, 0, tzinfo=UTC)

RATES_V1 = ph.rates_doc()  # margin 0.2, in force since 1 January 2026
RATES_V2 = ph.rates_doc(effective_from="2027-02-01", margin="0.3")
CLIENT = ph.client_doc(plan={"currency": "AUD", "amount": "1"})


def aud(output_tokens: int, margin: str, input_tokens: int = 10) -> Decimal:
    """One in-Region call of MODEL in an AUD plan, by docs/managed-plans-rates.md."""
    usd = (Decimal(input_tokens) * Decimal("0.8") + Decimal(output_tokens) * Decimal(4)) / (
        Decimal(1_000_000)
    )
    cost = usd * (1 + Decimal(margin)) * Decimal("1.5") * Decimal("1.05")
    return cost.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def tokens_for(amount: Decimal, margin: str) -> int:
    """Output tokens whose call costs at least ``amount`` AUD at ``margin``."""
    per = Decimal(4) * (1 + Decimal(margin)) * Decimal("1.5") * Decimal("1.05") / 1_000_000
    return int(amount / per) + 1


class Secrets:
    """Secrets Manager as the reader sees it: each ARN's current value (no AWS)."""

    def __init__(self) -> None:
        self.values: dict[str, tuple[str, str]] = {}
        self.reads = 0

    def put(self, arn: str, doc: dict[str, Any], version: str) -> None:
        self.values[arn] = (json.dumps(doc), version)

    def get(self, secret: SecretArn) -> SecretValue:
        self.reads += 1
        text, version = self.values[secret.arn]
        return SecretValue(text=text, version_id=version)


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


@pytest.fixture()
def bridge(spark_db_settings: Any) -> Iterator[Any]:
    from spark.db.standalone import open_standalone

    handle = open_standalone(spark_db_settings, auto_migrate=False)
    try:
        yield handle.sync_db
    finally:
        handle.close()


@pytest.fixture()
def server_mode() -> Iterator[None]:
    mode.configure(RuntimeSettings(Mode.SERVER, DatabaseSettings(Dialect.POSTGRESQL, url="x")))
    try:
        yield
    finally:
        mode.reset()


@pytest.fixture()
def audited(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []

    def submit(action: str, outcome: str = "success", **fields: Any) -> None:
        events.append((action, fields))

    async def emit(action: str, outcome: str = "success", **fields: Any) -> int:
        events.append((action, fields))
        return len(events)

    monkeypatch.setattr(audit, "submit", submit)
    monkeypatch.setattr(audit, "emit", emit)
    return events


@pytest.fixture()
def secrets() -> Secrets:
    found = Secrets()
    found.put(ph.RATES_ARN, RATES_V1, "rates-v1")
    found.put(ph.CLIENT_ARN, CLIENT, "client-v1")
    return found


@pytest.fixture()
def clock() -> Clock:
    return Clock(JAN_MID)


@pytest.fixture()
def refresh(secrets: Secrets, clock: Clock) -> PlansRefresh:
    """The worker's refresh duty, on the test's clock, reading the stand-in."""
    settings = PlanSettings.from_settings(
        {
            "plans.rates_secret_arn": ph.RATES_ARN,
            "plans.client_secret_arn": ph.CLIENT_ARN,
            "plans.client_id": ph.CLIENT_ID,
        }
    )
    assert settings is not None

    async def enabled() -> list[tuple[str, str]]:
        return [(MODEL, ph.REGION)]

    reader = PlanReader(settings, source=secrets, enabled_models=enabled, clock=clock)
    return PlansRefresh(reader, clock=clock)


async def _managed_connection(db: Any) -> None:
    await conn_repo.save_connection(
        db,
        conn_repo.ConnectionRow(
            MANAGED, "Bedrock", "bedrock", CONNECTION_SETTINGS, {}, True, managed=True
        ),
        deployment=True,
    )


_calls = iter(range(1, 1_000_000))


def _call(bridge: Any, output_tokens: int, at: datetime) -> None:
    bridge.call(
        meter.record_call,
        UsageRecord(
            attribution=Attribution("g-ada", "chat"),
            connection_id=MANAGED,
            model_id=MODEL,
            input_tokens=10,
            output_tokens=output_tokens,
            cache_read_tokens=0,
            cache_write_tokens=0,
            call_id=f"turn-{next(_calls)}",
        ),
        at=at,
    )


def _check(bridge: Any, at: datetime) -> None:
    budgets.check(bridge, "g-ada", {"user"}, now=at, connection_id=MANAGED)


def _standing(bridge: Any, at: datetime) -> meter.PlanStanding:
    found = bridge.call(meter.standing, MANAGED, now=at)
    assert found is not None
    standing: meter.PlanStanding = found
    return standing


def _ledger(bridge: Any) -> list[tuple[str, int, str]]:
    rows = bridge.fetch_all(
        "SELECT plan_month, amount_micro, rates_version FROM plan_usage ORDER BY created_at"
    )
    return [(str(r["plan_month"]), int(r["amount_micro"]), str(r["rates_version"])) for r in rows]


def _alert(bridge: Any, at: datetime, mail: Recorder, **settings: Any) -> int | None:
    sent: int | None = bridge.call(
        alerts.check,
        MANAGED,
        get=getter(**settings),
        directory=FakeDirectory(),
        transport=mail,
        now=at,
    )
    return sent


class TestTheMonthTurn:
    def test_the_month_turns_at_midnight_sydney_with_the_new_rates_locked(
        self,
        bridge: Any,
        server_mode: None,
        audited: Any,
        secrets: Secrets,
        clock: Clock,
        refresh: PlansRefresh,
    ) -> None:
        bridge.call(_managed_connection)
        assert bridge.call(refresh.tick) is True  # the worker's first tick reads
        assert _standing(bridge, JAN_MID).total == Decimal(1)

        # Late in January the provider publishes February's rates; the daily read finds
        # them and keeps them as the pending copy.
        secrets.put(ph.RATES_ARN, RATES_V2, "rates-v2")
        clock.at = JAN_LATE
        assert bridge.call(refresh.tick) is True
        pending = bridge.call(plans_repo.get_document, "rates", "pending")
        current = bridge.call(plans_repo.get_document, "rates", "current")
        assert (pending.version_id, current.version_id) == ("rates-v2", "rates-v1")

        # January is used up: priced at January's margin, refused at 23:59:59 in Sydney.
        january = tokens_for(Decimal(1), "0.2")
        _check(bridge, JAN_LATE)
        _call(bridge, january, JAN_LATE)
        with pytest.raises(PlanExhausted) as refused:
            _check(bridge, JAN_LAST_SECOND)
        assert "used up for January 2027" in str(refused.value)
        assert "00:00 Sydney time on 1 February 2027" in str(refused.value)
        assert refused.value.standing.resets_at == FEB_FIRST

        # 00:00:00 on 1 February in Sydney: a new plan month, open, before any read.
        _check(bridge, FEB_FIRST)
        february = _standing(bridge, FEB_FIRST)
        assert (february.month, february.used, february.total) == ("2027-02", 0, 1)
        _call(bridge, 50_000, FEB_FIRST + timedelta(seconds=30))

        # A January call the meter records late is still January's, at January's rates.
        _call(bridge, 50_000, JAN_LAST_SECOND)
        # In the order the calls were made (created_at): January's at January's rates.
        assert _ledger(bridge) == [
            ("2027-01", int(aud(january, "0.2") * 1_000_000), "rates-v1"),
            ("2027-01", int(aud(50_000, "0.2") * 1_000_000), "rates-v1"),
            ("2027-02", int(aud(50_000, "0.3") * 1_000_000), "rates-v2"),
        ]
        # 10 input and 50,000 output tokens: 0.200008 USD, times 1.5 x 1.05 and the margin.
        assert aud(50_000, "0.2") == Decimal("0.378015")  # x 1.2: 0.37801512
        assert aud(50_000, "0.3") == Decimal("0.409516")  # x 1.3: 0.40951638

        jan_lock = bridge.call(plans_repo.get_lock, ph.CLIENT_ID, "2027-01")
        feb_lock = bridge.call(plans_repo.get_lock, ph.CLIENT_ID, "2027-02")
        assert (jan_lock.rates_version, feb_lock.rates_version) == (
            "rates-v1",
            "rates-v2",
        )
        assert json.loads(feb_lock.rates)["margin"] == "0.3"
        assert json.loads(jan_lock.rates)["margin"] == "0.2"

        # The next read promotes February's document; neither month's lock moves.
        clock.at = FEB_FIRST + timedelta(days=1)
        assert bridge.call(refresh.tick) is True
        current = bridge.call(plans_repo.get_document, "rates", "current")
        assert current.version_id == "rates-v2"
        assert bridge.call(plans_repo.get_lock, ph.CLIENT_ID, "2027-01") == jan_lock
        assert bridge.call(plans_repo.get_lock, ph.CLIENT_ID, "2027-02") == feb_lock
        assert _standing(bridge, FEB_FIRST + timedelta(days=1)).used == aud(50_000, "0.3")

    def test_the_winter_month_turns_at_midnight_sydney_standard_time(
        self,
        bridge: Any,
        server_mode: None,
        audited: Any,
        refresh: PlansRefresh,
        clock: Clock,
    ) -> None:
        """In June Sydney is on standard time (UTC+10): midnight is 14:00 UTC."""
        bridge.call(_managed_connection)
        clock.at = datetime(2027, 6, 10, 0, 0, tzinfo=UTC)
        bridge.call(refresh.tick)
        _call(
            bridge,
            tokens_for(Decimal(1), "0.2"),
            datetime(2027, 6, 30, 13, 0, tzinfo=UTC),
        )
        with pytest.raises(PlanExhausted):
            _check(bridge, datetime(2027, 6, 30, 13, 59, 59, tzinfo=UTC))
        _check(bridge, datetime(2027, 6, 30, 14, 0, 0, tzinfo=UTC))
        assert _standing(bridge, datetime(2027, 6, 30, 14, 0, tzinfo=UTC)).month == "2027-07"


class TestAlertsAcrossTheTurn:
    def test_each_alert_once_a_month_and_a_disabled_one_silent(
        self,
        bridge: Any,
        server_mode: None,
        audited: Any,
        refresh: PlansRefresh,
        clock: Clock,
    ) -> None:
        bridge.call(_managed_connection)
        bridge.call(refresh.tick)
        mail = Recorder()

        # January, every alert on: each threshold once, as the month's use passes it.
        used = Decimal(0)
        at = JAN_MID
        for fraction, threshold in (("0.5", 50), ("0.75", 75), ("0.9", 90), ("1", 100)):
            tokens = tokens_for(Decimal(fraction) - used, "0.2")
            _call(bridge, tokens, at)
            used += aud(tokens, "0.2")
            assert _alert(bridge, at, mail) == threshold
            assert _alert(bridge, at + timedelta(minutes=1), mail) is None  # never twice
            at += timedelta(hours=1)
        subjects = [m.subject for m in mail.messages("plan_alert")]
        assert len(subjects) == 4 * len(FakeDirectory().admins)
        assert sorted({s for s in subjects}) == sorted(
            {
                "SPARK: Bedrock is at 50% of this month's plan",
                "SPARK: Bedrock is at 75% of this month's plan",
                "SPARK: Bedrock is at 90% of this month's plan",
                "SPARK: Bedrock has used all of this month's plan",
            }
        )

        # February, the 75% alert switched off: crossing 75% sends nothing; at 90% the
        # 90% alert goes and 75% is recorded as covered, never sent late.
        mail = Recorder()
        off = {"plans.alerts.75.enabled": False}
        feb = FEB_FIRST + timedelta(hours=2)
        _call(bridge, tokens_for(Decimal("0.5"), "0.2"), feb)
        assert _alert(bridge, feb, mail, **off) == 50
        _call(bridge, tokens_for(Decimal("0.3"), "0.2"), feb)
        assert _standing(bridge, feb).percent >= 75
        assert _alert(bridge, feb + timedelta(minutes=1), mail, **off) is None
        assert _alert(bridge, feb + timedelta(minutes=2), mail, **off) is None
        assert len(mail.messages("plan_alert")) == len(FakeDirectory().admins)
        _call(bridge, tokens_for(Decimal("0.15"), "0.2"), feb)
        assert _alert(bridge, feb + timedelta(minutes=3), mail, **off) == 90
        states = {
            r.threshold: r.state for r in bridge.call(alerts_repo.list_month, MANAGED, "2027-02")
        }
        assert states == {50: "sent", 75: "covered", 90: "sent"}
        assert _alert(bridge, feb + timedelta(minutes=4), mail) is None  # 75 on again: silent
        assert all("75%" not in m.subject for m in mail.messages("plan_alert"))
