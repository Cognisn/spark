"""The monthly lock, the month's plan, the cost of a call and the options (spark.plans.service)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from spark.database import plans as repo
from spark.identity import audit
from spark.plans.service import Plans, PlansUnavailable
from tests.plans_helpers import (
    CLIENT_ID,
    MODEL_A,
    MODEL_B,
    REGION,
    client_doc,
    rates_doc,
)


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


async def store(db: Any, kind: str, slot: str, doc: dict[str, Any], version: str = "v") -> None:
    await repo.put_document(
        db,
        kind,  # type: ignore[arg-type]
        slot,  # type: ignore[arg-type]
        client_id=CLIENT_ID if kind == "client" else "",
        document=json.dumps(doc),
        version_id=version,
        sha256="0" * 64,
        effective_from=doc["effective_from"],
        read_at="t",
    )


def plans(db: Any, clock: Clock) -> Plans:
    return Plans(db, CLIENT_ID, clock=clock, cache_seconds=0)


@dataclass(frozen=True)
class Call:
    model_id: str
    input_tokens: int = 1000
    output_tokens: int = 500
    cache_read_tokens: int = 2000
    cache_write_tokens: int = 400


@pytest.fixture
def audited(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []

    async def emit(action: str, outcome: str = "success", **fields: Any) -> int:
        events.append({"action": action, "outcome": outcome, **fields})
        return len(events)

    monkeypatch.setattr(audit, "emit", emit)
    return events


async def seeded(db: Any) -> None:
    await store(db, "rates", "current", rates_doc(), "r-jan")
    await store(
        db,
        "rates",
        "pending",
        rates_doc(effective_from="2026-03-01", usd_aud="1.6"),
        "r-mar",
    )
    await store(
        db,
        "client",
        "current",
        client_doc(top_ups={"2026-03": [{"amount": "100", "reference": "PR-1"}]}),
        "c-jan",
    )


class TestTheMonthlyLock:
    async def test_nothing_read_yet(self, spark_db: Any) -> None:
        with pytest.raises(PlansUnavailable):
            await plans(spark_db, Clock(utc(2026, 3, 10))).locked_rates()

    async def test_the_sydney_month_turns_before_the_utc_month(self, spark_db: Any) -> None:
        await seeded(spark_db)
        # 28 February 23:00 in Sydney: still February, the January rates
        feb = await plans(spark_db, Clock(utc(2026, 2, 28, 12))).locked_rates()
        assert feb.usd_aud == Decimal("1.5")
        # 1 March 00:30 in Sydney, still 28 February in UTC: March, on the rates in force on 1 March
        clock = Clock(utc(2026, 2, 28, 13, 30))
        service = plans(spark_db, clock)
        assert service.plan_month() == "2026-03"
        march = await service.locked_rates()
        assert march.usd_aud == Decimal("1.6")
        assert march.rates_version == "r-mar"
        assert (await repo.get_lock(spark_db, CLIENT_ID, "2026-03")) is not None
        assert (await repo.get_lock(spark_db, CLIENT_ID, "2026-02")) is not None

    async def test_a_lock_holds_all_month_whatever_is_read_later(self, spark_db: Any) -> None:
        await seeded(spark_db)
        clock = Clock(utc(2026, 3, 2))
        first = await plans(spark_db, clock).locked_rates()
        await store(
            spark_db,
            "rates",
            "current",
            rates_doc(effective_from="2026-03-15", usd_aud="1.9"),
        )
        await store(
            spark_db,
            "client",
            "current",
            client_doc(plan={"currency": "USD", "amount": "9"}),
        )
        clock.at = utc(2026, 3, 30)
        again = await plans(spark_db, clock).locked_rates()
        assert again == first
        assert again.currency == "AUD" and again.plan_amount == Decimal(500)
        # April locks on what is in force on 1 April
        clock.at = utc(2026, 3, 31, 13)  # 1 April 00:00 in Sydney (+11)
        april = await plans(spark_db, clock).locked_rates()
        assert april.usd_aud == Decimal("1.9")
        assert april.currency == "USD"

    async def test_across_the_end_of_daylight_time(self, spark_db: Any) -> None:
        await seeded(spark_db)
        service = plans(spark_db, Clock(utc(2026, 4, 30, 13, 59)))  # 30 April 23:59 (+10)
        assert service.plan_month() == "2026-04"
        await service.locked_rates()
        await store(
            spark_db,
            "rates",
            "current",
            rates_doc(effective_from="2026-04-20", usd_aud="1.8"),
        )
        late = plans(spark_db, Clock(utc(2026, 4, 30, 14)))  # 1 May 00:00 (+10)
        assert late.plan_month() == "2026-05"
        assert (await late.locked_rates()).usd_aud == Decimal("1.8")
        assert (await late.locked_rates("2026-04")).usd_aud == Decimal("1.6")

    async def test_across_the_start_of_daylight_time(self, spark_db: Any) -> None:
        await seeded(spark_db)
        before = plans(spark_db, Clock(utc(2026, 9, 30, 13, 59)))  # 30 Sept 23:59 (+10)
        assert before.plan_month() == "2026-09"
        after = plans(spark_db, Clock(utc(2026, 9, 30, 14)))  # 1 Oct 00:00 (+10)
        assert after.plan_month() == "2026-10"
        await after.locked_rates()
        assert await repo.get_lock(spark_db, CLIENT_ID, "2026-10") is not None
        assert await repo.get_lock(spark_db, CLIENT_ID, "2026-09") is None

    async def test_a_month_not_yet_begun_is_not_locked(self, spark_db: Any) -> None:
        await seeded(spark_db)
        with pytest.raises(ValueError):
            await plans(spark_db, Clock(utc(2026, 3, 10))).locked_rates("2026-04")
        assert await repo.get_lock(spark_db, CLIENT_ID, "2026-04") is None

    async def test_two_processes_racing_get_the_same_lock(self, spark_db: Any) -> None:
        await seeded(spark_db)
        clock = Clock(utc(2026, 3, 5))
        results = await asyncio.gather(*(plans(spark_db, clock).locked_rates() for _ in range(5)))
        assert all(r == results[0] for r in results)

    async def test_a_writer_that_loses_the_race_uses_the_winners_lock(
        self, spark_db: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await seeded(spark_db)
        real_insert = repo.insert_lock

        async def another_process_wins_first(db: Any, **row: Any) -> bool:
            winner = dict(row, plan_amount="777", currency="USD")
            record = json.loads(row["rates"])
            record.update(plan_amount="777", currency="USD", usd_aud="1.7")
            winner["rates"] = json.dumps(record)
            assert await real_insert(db, **winner)
            return await real_insert(db, **row)

        monkeypatch.setattr(repo, "insert_lock", another_process_wins_first)
        rates = await plans(spark_db, Clock(utc(2026, 3, 5))).locked_rates()
        assert (rates.currency, rates.plan_amount, rates.usd_aud) == (
            "USD",
            Decimal(777),
            Decimal("1.7"),
        )

    async def test_overrides_are_locked_in(self, spark_db: Any) -> None:
        await seeded(spark_db)
        await store(spark_db, "client", "current", client_doc(overrides={"margin": "0.1"}))
        rates = await plans(spark_db, Clock(utc(2026, 3, 5))).locked_rates()
        assert rates.margin == Decimal("0.1")

    async def test_the_cache_keeps_a_read_for_its_time(self, spark_db: Any) -> None:
        await seeded(spark_db)
        ticks = [0.0]
        service = Plans(
            spark_db,
            CLIENT_ID,
            clock=Clock(utc(2026, 3, 5)),
            monotonic=lambda: ticks[0],
        )
        assert [o.id for o in await service.current_options()][0] == "starter-aud"
        await store(spark_db, "client", "current", client_doc(hidden=["starter-aud"]))
        ticks[0] = 59.0
        assert [o.id for o in await service.current_options()][0] == "starter-aud"
        ticks[0] = 60.0
        assert [o.id for o in await service.current_options()][0] != "starter-aud"


class TestThePlan:
    async def test_the_locked_amount_and_live_top_ups(self, spark_db: Any) -> None:
        await seeded(spark_db)
        clock = Clock(utc(2026, 3, 5))
        month = await plans(spark_db, clock).plan_for()
        assert month.month == "2026-03"
        assert (month.currency, month.amount, month.total) == (
            "AUD",
            Decimal(500),
            Decimal(600),
        )
        # a top-up approved mid-month counts at once; a plan change waits for the next lock
        await store(
            spark_db,
            "client",
            "current",
            client_doc(
                plan={"currency": "AUD", "amount": "2000"},
                top_ups={
                    "2026-03": [
                        {"amount": "100", "reference": "PR-1"},
                        {"amount": "250.50", "reference": "PR-2"},
                    ]
                },
            ),
        )
        month = await plans(spark_db, clock).plan_for()
        assert month.amount == Decimal(500)
        assert month.total == Decimal("850.50")
        assert len(month.top_ups) == 2

    async def test_another_months_top_ups_do_not_count(self, spark_db: Any) -> None:
        await seeded(spark_db)
        month = await plans(spark_db, Clock(utc(2026, 4, 5))).plan_for()
        assert month.total == month.amount == Decimal(500)


class TestCostOf:
    async def test_a_call_is_priced_on_the_months_lock(
        self, spark_db: Any, audited: list[dict[str, Any]]
    ) -> None:
        await seeded(spark_db)
        cost = await plans(spark_db, Clock(utc(2026, 2, 10))).cost_of(Call(MODEL_A), region=REGION)
        assert cost.amount == Decimal("0.019845")  # January rates, AUD
        march = await plans(spark_db, Clock(utc(2026, 3, 10))).cost_of(Call(MODEL_A), region=REGION)
        assert march.amount == Decimal("0.021168")  # 0.0105 x 1.2 x 1.6 x 1.05
        assert audited == []

    async def test_an_earlier_month_can_be_named(self, spark_db: Any) -> None:
        await seeded(spark_db)
        service = plans(spark_db, Clock(utc(2026, 3, 10)))
        await plans(spark_db, Clock(utc(2026, 2, 10))).locked_rates()
        cost = await service.cost_of(Call(MODEL_A), region=REGION, month="2026-02")
        assert cost.amount == Decimal("0.019845")

    async def test_a_missing_price_is_reported_once_a_day(
        self,
        spark_db: Any,
        audited: list[dict[str, Any]],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        await seeded(spark_db)
        clock = Clock(utc(2026, 3, 10, 1))
        service = plans(spark_db, clock)
        for _ in range(3):
            cost = await service.cost_of(Call("global." + MODEL_B), region=REGION)
            assert cost.estimated and cost.micro > 0
        assert len(audited) == 1
        assert audited[0]["action"] == audit.PLANS_PRICE_MISSING
        assert audited[0]["resource_id"] == f"{MODEL_B}:global:{REGION}"
        assert sum("no price" in r.getMessage() for r in caplog.records) == 1
        # another key is its own report
        await service.cost_of(Call(MODEL_A), region="ap-southeast-4")
        assert len(audited) == 2
        # the next day in Sydney (14:00 UTC is midnight at +10... +11 in March: 13:00)
        clock.at = utc(2026, 3, 10, 13)
        await service.cost_of(Call("global." + MODEL_B), region=REGION)
        assert len(audited) == 3


class TestOptions:
    async def test_catalogue_with_negotiated_less_hidden(self, spark_db: Any) -> None:
        await seeded(spark_db)
        await store(
            spark_db,
            "client",
            "current",
            client_doc(
                hidden=["team-aud", "topup-100-usd"],
                negotiated=[
                    {
                        "id": "c01-big",
                        "name": "Big",
                        "kind": "plan",
                        "currency": "AUD",
                        "amount": "9000",
                    }
                ],
            ),
        )
        options = await plans(spark_db, Clock(utc(2026, 3, 5))).current_options()
        assert [(o.id, o.kind, o.negotiated) for o in options] == [
            ("starter-aud", "plan", False),
            ("starter-usd", "plan", False),
            ("topup-100-aud", "top_up", False),
            ("c01-big", "plan", True),
        ]
        assert options[-1].amount == Decimal(9000)

    async def test_another_clients_document_is_never_used(self, spark_db: Any) -> None:
        await seeded(spark_db)
        await store(spark_db, "client", "current", client_doc(client_id="c02"))
        with pytest.raises(PlansUnavailable):
            await plans(spark_db, Clock(utc(2026, 3, 5))).current_options()


class TestRefreshSoon:
    async def test_sets_and_clears_the_flag(self, spark_db: Any) -> None:
        clock = Clock(utc(2026, 3, 5))
        service = plans(spark_db, clock)
        await service.refresh_soon("request pending")
        until = await repo.get_state(spark_db, "refresh_soon_until")
        assert until is not None
        assert datetime.fromisoformat(until) == clock.at + timedelta(hours=1)
        assert await repo.get_state(spark_db, "refresh_soon_reason") == "request pending"
        await service.refresh_soon("plan at 100%", until=clock.at + timedelta(hours=6))
        until = await repo.get_state(spark_db, "refresh_soon_until")
        assert until is not None and datetime.fromisoformat(until) == clock.at + timedelta(hours=6)
        await service.clear_refresh_soon()
        assert await repo.get_state(spark_db, "refresh_soon_until") is None
