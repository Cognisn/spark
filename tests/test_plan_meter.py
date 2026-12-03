"""The plan meter and its stop (MP4, MP8, MP9), on SQLite and PostgreSQL.

Calls on the deployment's managed connection are priced in plan currency from the
month's locked rates and written to the plan ledger with their usage row, once per
call. ``budgets.check`` refuses a new request on the managed connection at 100% of
the plan month (Sydney) or while the plan cannot be read, before the credit check;
a turn that started under 100% has already passed the check and finishes. Other
connections, self-hosted instances and personal mode are never stopped by the plan.

Synthetic documents (tests/plans_helpers.py): the client's plan is 10 AUD; a call of
one million uncached input tokens on MODEL_A in Sydney costs 2.5 USD, which is
2.5 x 1.2 (margin) x 1.5 (USD to AUD) x 1.05 (buffer) = 4.725 AUD.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from spark import mode
from spark.connections.usage import Attribution, UsageRecord
from spark.database import connections as conn_repo
from spark.database import plan_usage
from spark.database import plans as plans_repo
from spark.identity import audit
from spark.mode import DatabaseSettings, Dialect, Mode, RuntimeSettings
from spark.plans.service import REFRESH_SOON_REASON, REFRESH_SOON_UNTIL
from spark.usage import budgets
from spark.usage import plan as meter
from spark.usage.budgets import BudgetExceeded, PlanExhausted
from tests import plans_helpers as ph

MANAGED = "aws-bedrock"
OTHER = "lab"
NOV = datetime(2026, 11, 15, 2, 0, tzinfo=UTC)
#: 23:30 on 30 November in Sydney (AEDT, UTC+11), and 00:30 on 1 December.
NOV_LAST_SYDNEY = datetime(2026, 11, 30, 12, 30, tzinfo=UTC)
DEC_FIRST_SYDNEY = datetime(2026, 11, 30, 13, 30, tzinfo=UTC)
CALL_AUD = Decimal("4.725")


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
def personal_mode(tmp_path: Any) -> Iterator[None]:
    mode.configure(
        RuntimeSettings(
            Mode.PERSONAL,
            DatabaseSettings(Dialect.SQLITE, sqlite_path=tmp_path / "x.db"),
        )
    )
    try:
        yield
    finally:
        mode.reset()


@pytest.fixture()
def audited(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []

    def submit(action: str, outcome: str = "success", **fields: Any) -> None:
        events.append({"action": action, "outcome": outcome, **fields})

    monkeypatch.setattr(audit, "submit", submit)
    return events


SETTINGS = {
    "kind": "bedrock",
    "region": ph.REGION,
    "auth": {"mode": "credential_chain"},
}


async def _connections(db: Any, *, managed: bool = True) -> None:
    await conn_repo.save_connection(
        db,
        conn_repo.ConnectionRow(MANAGED, "Bedrock", "bedrock", SETTINGS, {}, True, managed=managed),
        deployment=True,
    )
    await conn_repo.save_connection(
        db, conn_repo.ConnectionRow(OTHER, "Lab", "bedrock", SETTINGS, {}, True)
    )


async def _documents(db: Any, *, amount: str = "10", **client: Any) -> None:
    for kind, doc in (
        ("rates", ph.rates_doc()),
        ("client", ph.client_doc(plan={"currency": "AUD", "amount": amount}, **client)),
    ):
        await plans_repo.put_document(
            db,
            kind,  # type: ignore[arg-type]
            "current",
            client_id=ph.CLIENT_ID if kind == "client" else "",
            document=json.dumps(doc),
            version_id=f"{kind}-v1",
            sha256="0" * 64,
            effective_from=doc["effective_from"],
            read_at="t",
        )


def _setup(bridge: Any, *, documents: bool = True, managed: bool = True, **client: Any) -> None:
    bridge.call(_connections, managed=managed)
    if documents:
        bridge.call(_documents, **client)


_calls = iter(range(1, 1_000_000))


def _record(
    user: str = "ada",
    connection: str = MANAGED,
    call_id: str | None = None,
    tokens: int = 1_000_000,
) -> UsageRecord:
    return UsageRecord(
        attribution=Attribution(user, "chat"),
        connection_id=connection,
        model_id=ph.MODEL_A,
        input_tokens=tokens,
        output_tokens=0,
        cache_read_tokens=0,
        cache_write_tokens=0,
        call_id=call_id or f"call-{next(_calls)}",
    )


def _call(bridge: Any, at: datetime = NOV, **kwargs: Any) -> UsageRecord:
    record = _record(**kwargs)
    bridge.call(meter.record_call, record, at=at)
    return record


def _check(bridge: Any, user: str = "ada", at: datetime = NOV, cid: str = MANAGED) -> Any:
    return budgets.check(bridge, user, {"user"}, now=at, connection_id=cid)


def _ledger(bridge: Any) -> list[dict[str, Any]]:
    rows = bridge.fetch_all("SELECT * FROM plan_usage ORDER BY created_at, call_id")
    return [dict(r) for r in rows]


def _usage_rows(bridge: Any, cid: str = MANAGED) -> int:
    return int(
        bridge.fetch_value("SELECT COUNT(*) FROM usage_tracking WHERE connection_id = ?", (cid,))
    )


class TestLedger:
    def test_a_managed_call_is_priced_with_its_usage_row(self, bridge: Any) -> None:
        _setup(bridge)
        record = _call(bridge)
        [row] = _ledger(bridge)
        assert row["call_id"] == record.call_id
        assert (row["status"], row["currency"]) == ("priced", "AUD")
        assert row["amount_micro"] == 4_725_000 and row["usd_micro"] == 2_500_000
        assert row["plan_month"] == "2026-11" and row["client_id"] == ph.CLIENT_ID
        assert row["priced_as"] == f"{ph.MODEL_A}:in_region:{ph.REGION}"
        assert (row["rates_version"], row["client_version"]) == (
            "rates-v1",
            "client-v1",
        )
        assert _usage_rows(bridge) == 1

    def test_a_call_is_counted_once(self, bridge: Any) -> None:
        _setup(bridge)
        _call(bridge, call_id="call-same")
        _call(bridge, call_id="call-same")
        assert len(_ledger(bridge)) == 1
        assert _usage_rows(bridge) == 1

    def test_another_connection_has_no_ledger_row(self, bridge: Any) -> None:
        _setup(bridge)
        _call(bridge, connection=OTHER)
        assert _ledger(bridge) == []
        assert _usage_rows(bridge, OTHER) == 1

    def test_a_self_hosted_instance_writes_no_ledger(self, bridge: Any) -> None:
        _setup(bridge, documents=False, managed=False)
        _call(bridge)
        assert _ledger(bridge) == []
        assert _usage_rows(bridge) == 1

    def test_unpriced_until_the_plan_is_read_then_priced(
        self, bridge: Any, server_mode: None
    ) -> None:
        _setup(bridge, documents=False)
        _call(bridge)
        [row] = _ledger(bridge)
        assert (row["status"], row["amount_micro"], row["client_id"]) == (
            "unpriced",
            None,
            "",
        )
        assert _usage_rows(bridge) == 1
        bridge.call(_documents)
        standing = bridge.call(meter.standing, MANAGED, now=NOV)
        assert standing.used == CALL_AUD and standing.unpriced == 0
        [row] = _ledger(bridge)
        assert (row["status"], row["amount_micro"]) == ("priced", 4_725_000)

    def test_the_month_is_the_sydney_month(self, bridge: Any) -> None:
        _setup(bridge)
        _call(bridge, at=NOV_LAST_SYDNEY)
        _call(bridge, at=DEC_FIRST_SYDNEY)
        assert [r["plan_month"] for r in _ledger(bridge)] == ["2026-11", "2026-12"]

    def test_the_enabled_models_for_the_reader(self, bridge: Any) -> None:
        _setup(bridge)
        bridge.call(conn_repo.save_model, conn_repo.ModelRow(MANAGED, ph.MODEL_A, True))
        bridge.call(conn_repo.save_model, conn_repo.ModelRow(MANAGED, ph.MODEL_B, False))
        bridge.call(conn_repo.save_model, conn_repo.ModelRow(OTHER, "x.y", True))
        assert bridge.call(meter.enabled_models) == [(ph.MODEL_A, ph.REGION)]

    def test_no_managed_connection_has_no_enabled_models(self, bridge: Any) -> None:
        _setup(bridge, managed=False)
        bridge.call(conn_repo.save_model, conn_repo.ModelRow(MANAGED, ph.MODEL_A, True))
        assert bridge.call(meter.enabled_models) == []


class TestStop:
    def test_a_turn_started_under_100_finishes_and_the_next_is_refused(
        self, bridge: Any, server_mode: None, audited: list[dict[str, Any]]
    ) -> None:
        _setup(bridge)
        _call(bridge)
        _call(bridge)  # 9.45 of 10 AUD: 94.5%
        _check(bridge)  # passes: the turn starts...
        _call(bridge)  # ...and its call is recorded although it takes the plan past 100%
        with pytest.raises(PlanExhausted) as refused:
            _check(bridge)
        assert isinstance(refused.value, BudgetExceeded)
        standing = refused.value.standing
        assert standing.used == CALL_AUD * 3 and standing.total == Decimal(10)
        assert str(refused.value) == (
            "Your organisation's plan for Bedrock is used up for November 2026 "
            "(14.18 of 10.00 AUD). New requests on Bedrock are refused until it resets at "
            "00:00 Sydney time on 1 December 2026, or until your administrator arranges a top-up."
        )
        body = refused.value.status.as_dict()
        assert body["state"] == "exceeded" and body["kind"] == "plan"
        assert body["resets_at"] == "2026-11-30T13:00:00+00:00"
        [event] = audited
        assert event["action"] == audit.USAGE_REFUSED and event["outcome"] == "failure"
        assert (event["resource_type"], event["resource_id"]) == ("plan", "2026-11")
        assert event["details"] == {
            "connection_id": MANAGED,
            "plan_month": "2026-11",
            "available": True,
            "used": "14.175",
            "total": "10",
            "currency": "AUD",
        }

    def test_two_users_racing_past_100(
        self, bridge: Any, server_mode: None, audited: list[dict[str, Any]]
    ) -> None:
        _setup(bridge)
        _call(bridge, user="ada")
        # Both start at 47%: both pass the check, both calls finish.
        _check(bridge, user="ada")
        _check(bridge, user="bo")
        _call(bridge, user="ada")
        _call(bridge, user="bo")
        for user in ("ada", "bo", "cy"):
            with pytest.raises(PlanExhausted):
                _check(bridge, user=user)
        assert len(_ledger(bridge)) == 3

    def test_exactly_100_is_refused(self, bridge: Any, server_mode: None, audited: Any) -> None:
        _setup(bridge, amount="9.45")
        _call(bridge)
        _check(bridge)
        _call(bridge)
        with pytest.raises(PlanExhausted):
            _check(bridge)

    def test_a_top_up_this_month_lifts_the_stop(
        self, bridge: Any, server_mode: None, audited: Any
    ) -> None:
        _setup(bridge)
        for _ in range(3):
            _call(bridge)
        with pytest.raises(PlanExhausted):
            _check(bridge)
        bridge.call(_documents, top_ups={"2026-11": [{"amount": "100", "reference": "TU-0001"}]})
        _check(bridge)  # 14.175 of 110 AUD

    def test_the_next_sydney_month_starts_afresh(
        self, bridge: Any, server_mode: None, audited: Any
    ) -> None:
        _setup(bridge)
        for _ in range(3):
            _call(bridge, at=NOV_LAST_SYDNEY)
        with pytest.raises(PlanExhausted):
            _check(bridge, at=NOV_LAST_SYDNEY)
        _check(bridge, at=DEC_FIRST_SYDNEY)

    def test_another_connection_is_never_stopped_by_the_plan(
        self, bridge: Any, server_mode: None, audited: Any
    ) -> None:
        _setup(bridge)
        for _ in range(3):
            _call(bridge)
        _check(bridge, cid=OTHER)
        assert audited == []

    def test_refused_while_the_plan_cannot_be_read(
        self, bridge: Any, server_mode: None, audited: list[dict[str, Any]]
    ) -> None:
        _setup(bridge, documents=False)
        with pytest.raises(PlanExhausted) as refused:
            _check(bridge)
        assert str(refused.value) == (
            "Your provider's plan for Bedrock is not available yet; try again shortly."
        )
        assert audited[0]["details"]["available"] is False
        assert bridge.call(plans_repo.get_state, REFRESH_SOON_REASON) == "plan unavailable"

    def test_a_refusal_asks_for_the_plan_to_be_read_soon(
        self, bridge: Any, server_mode: None, audited: Any
    ) -> None:
        _setup(bridge)
        for _ in range(3):
            _call(bridge)
        with pytest.raises(PlanExhausted):
            _check(bridge)
        assert bridge.call(plans_repo.get_state, REFRESH_SOON_REASON) == "plan at 100%"
        assert bridge.call(plans_repo.get_state, REFRESH_SOON_UNTIL) is not None

    def test_a_self_hosted_instance_is_never_stopped(
        self, bridge: Any, server_mode: None, audited: Any
    ) -> None:
        _setup(bridge, documents=False, managed=False)
        for _ in range(3):
            _call(bridge)
        _check(bridge)
        assert audited == []

    def test_personal_mode_is_never_stopped(
        self, bridge: Any, personal_mode: None, audited: Any
    ) -> None:
        _setup(bridge, documents=False)
        _check(bridge)
        assert audited == []


class TestWithCredits:
    async def _allowance(self, db: Any, credits: int) -> None:
        await conn_repo.save_metering(db, conn_repo.Metering(MANAGED, metered=True))
        await conn_repo.save_assignment(
            db, conn_repo.Assignment(MANAGED, role="user", monthly_credits=credits)
        )

    def test_credit_allowances_still_stop_a_user_under_the_plan(
        self, bridge: Any, server_mode: None, audited: Any
    ) -> None:
        _setup(bridge, amount="1000")
        bridge.call(self._allowance, 100)
        _call(bridge)  # 1,000 credits at the default rates
        with pytest.raises(BudgetExceeded) as refused:
            _check(bridge)
        assert not isinstance(refused.value, PlanExhausted)
        assert "monthly credits" in str(refused.value)

    def test_the_plan_is_checked_before_the_credits(
        self, bridge: Any, server_mode: None, audited: Any
    ) -> None:
        _setup(bridge)
        bridge.call(self._allowance, 100)
        for _ in range(3):
            _call(bridge)
        with pytest.raises(PlanExhausted):
            _check(bridge)


class TestRepository:
    async def test_insert_is_idempotent_and_sums_priced_rows(self, spark_db: Any) -> None:
        entry = plan_usage.LedgerEntry(
            "c1",
            ph.CLIENT_ID,
            "2026-11",
            MANAGED,
            ph.MODEL_A,
            ph.REGION,
            1,
            0,
            0,
            0,
            "t",
            status="priced",
            currency="AUD",
            amount_micro=5,
            usd_micro=4,
        )
        assert await plan_usage.insert(spark_db, entry)
        assert not await plan_usage.insert(spark_db, entry)
        unpriced = plan_usage.LedgerEntry(
            "c2", "", "2026-11", MANAGED, ph.MODEL_A, ph.REGION, 1, 0, 0, 0, "t"
        )
        await plan_usage.insert(spark_db, unpriced)
        assert await plan_usage.month_used(spark_db, ph.CLIENT_ID, "2026-11") == 5
        assert await plan_usage.unpriced_count(spark_db, "2026-11") == 1
        [found] = await plan_usage.unpriced(spark_db, "2026-11")
        assert found == unpriced
        priced = plan_usage.LedgerEntry(
            "c2",
            ph.CLIENT_ID,
            "2026-11",
            MANAGED,
            ph.MODEL_A,
            ph.REGION,
            1,
            0,
            0,
            0,
            "t",
            status="priced",
            currency="AUD",
            amount_micro=7,
            usd_micro=6,
            priced_at="u",
        )
        assert await plan_usage.price(spark_db, priced)
        assert not await plan_usage.price(spark_db, priced)
        assert await plan_usage.month_used(spark_db, ph.CLIENT_ID, "2026-11") == 12
        assert await plan_usage.month_used(spark_db, "other", "2026-11") == 0
        assert await plan_usage.month_used(spark_db, ph.CLIENT_ID, "2026-12") == 0


class TestPlanView:
    def test_the_view(self, bridge: Any, server_mode: None) -> None:
        _setup(bridge, top_ups={"2026-11": [{"amount": "5", "reference": "TU-0001"}]})
        _call(bridge)
        bridge.call(plans_repo.set_state, "last_failure", "client:refused:detail")
        view = bridge.call(meter.plan_view, MANAGED, now=NOV)
        assert (view["amount"], view["limit"], view["used"]) == ("10", "15", "4.725")
        assert view["top_ups"] == [{"amount": "5", "reference": "TU-0001"}]
        assert view["remaining"] == "10.275" and view["percent"] == 31.5
        assert view["resets_on"] == "2026-12-01"
        assert view["last_failure"] == "client: refused"
        assert view["rates_locked_at"] is not None
        assert bridge.call(meter.plan_view, OTHER, now=NOV) is None


class TestReaderModels:
    """The worker's reader checks the managed connection's enabled models, on its tick's db."""

    async def test_the_tick_binds_its_database(self, spark_db: Any) -> None:
        from spark.plans import polling

        seen: list[Any] = []

        async def models_on(db: Any) -> list[tuple[str, str]]:
            seen.append(db)
            return [(ph.MODEL_A, ph.REGION)]

        bound = polling._BoundModels(models_on)
        asked: list[Any] = []

        class Reader:
            async def refresh(self, db: Any) -> None:
                asked.append(list(await bound()))

        refresh = polling.PlansRefresh(Reader(), models=bound)  # type: ignore[arg-type]
        assert list(await bound()) == []
        assert await refresh.tick(spark_db)
        assert asked == [[(ph.MODEL_A, ph.REGION)]]
        assert seen == [spark_db]
