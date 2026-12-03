"""When the worker reads the plan documents: start-up, daily, and every few minutes on request."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from spark import worker
from spark.database import plans as repo
from spark.plans import polling
from spark.plans.polling import PlansRefresh
from spark.plans.reader import LAST_ATTEMPT, ReadOutcome
from spark.plans.service import Plans
from tests.plans_helpers import CLIENT_ARN, CLIENT_ID, RATES_ARN

START = datetime(2026, 3, 10, 0, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.at = START

    def __call__(self) -> datetime:
        return self.at


class FakeReader:
    """Counts reads and records the attempt as the real reader does."""

    def __init__(self, clock: Clock) -> None:
        self.reads = 0
        self.clock = clock

    async def refresh(self, db: Any) -> ReadOutcome:
        self.reads += 1
        await repo.set_state(db, LAST_ATTEMPT, repo.stamp(self.clock()))
        return ReadOutcome(True)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def reader(clock: Clock) -> FakeReader:
    return FakeReader(clock)


@pytest.fixture
def duty(reader: FakeReader, clock: Clock) -> PlansRefresh:
    return PlansRefresh(reader, clock=clock)  # type: ignore[arg-type]


async def ticks(duty: PlansRefresh, db: Any, clock: Clock, minutes: int) -> None:
    for _ in range(minutes):
        clock.at += timedelta(minutes=1)
        await duty.tick(db)


class TestSchedule:
    async def test_reads_on_the_first_tick_even_after_a_recent_read(
        self, spark_db: Any, duty: PlansRefresh, reader: FakeReader, clock: Clock
    ) -> None:
        await repo.set_state(spark_db, LAST_ATTEMPT, repo.stamp(clock.at - timedelta(minutes=1)))
        assert await duty.tick(spark_db)
        assert reader.reads == 1

    async def test_then_daily(
        self, spark_db: Any, duty: PlansRefresh, reader: FakeReader, clock: Clock
    ) -> None:
        await duty.tick(spark_db)
        await ticks(duty, spark_db, clock, 24 * 60 - 1)
        assert reader.reads == 1
        await ticks(duty, spark_db, clock, 1)
        assert reader.reads == 2

    async def test_every_five_minutes_while_refresh_soon_is_set(
        self, spark_db: Any, duty: PlansRefresh, reader: FakeReader, clock: Clock
    ) -> None:
        await duty.tick(spark_db)
        service = Plans(spark_db, CLIENT_ID, clock=clock)
        await service.refresh_soon("request pending", until=clock.at + timedelta(minutes=30))
        await ticks(duty, spark_db, clock, 4)
        assert reader.reads == 1
        await ticks(duty, spark_db, clock, 1)
        assert reader.reads == 2
        await ticks(duty, spark_db, clock, 25)  # minutes 10 to 25 read; at 30 the flag ends
        assert reader.reads == 6
        assert await repo.get_state(spark_db, "refresh_soon_until") is None
        await ticks(duty, spark_db, clock, 60)
        assert reader.reads == 6

    async def test_cleared_by_the_caller(
        self, spark_db: Any, duty: PlansRefresh, reader: FakeReader, clock: Clock
    ) -> None:
        await duty.tick(spark_db)
        service = Plans(spark_db, CLIENT_ID, clock=clock)
        await service.refresh_soon("plan at 100%")
        await ticks(duty, spark_db, clock, 5)
        assert reader.reads == 2
        await service.clear_refresh_soon()
        await ticks(duty, spark_db, clock, 30)
        assert reader.reads == 2

    async def test_a_web_replica_can_ask_through_the_database(
        self, spark_db: Any, duty: PlansRefresh, reader: FakeReader, clock: Clock
    ) -> None:
        await duty.tick(spark_db)
        await Plans(spark_db, CLIENT_ID, clock=clock).refresh_soon("request pending")
        await ticks(duty, spark_db, clock, 5)
        assert reader.reads == 2

    async def test_the_worker_context_is_used(
        self, spark_db: Any, duty: PlansRefresh, reader: FakeReader
    ) -> None:
        class Ctx:
            database = spark_db

        await duty(Ctx())  # type: ignore[arg-type]
        assert reader.reads == 1


@pytest.fixture
def clean_registrations() -> Iterator[None]:
    worker.clear_registrations()
    yield
    worker.clear_registrations()


class TestRegister:
    SETTINGS = {
        "plans.rates_secret_arn": RATES_ARN,
        "plans.client_secret_arn": CLIENT_ARN,
        "plans.client_id": CLIENT_ID,
    }

    def test_registered_once_on_the_worker(self, clean_registrations: None) -> None:
        assert polling.register(self.SETTINGS)
        assert polling.register(self.SETTINGS)
        jobs = [j for j in worker.registered_periodic() if j.name == polling.JOB_NAME]
        assert len(jobs) == 1
        assert jobs[0].every_seconds == polling.TICK_SECONDS

    def test_nothing_without_plan_settings(self, clean_registrations: None) -> None:
        assert not polling.register({})
        assert polling.JOB_NAME not in {j.name for j in worker.registered_periodic()}

    def test_incomplete_settings_are_logged_not_registered(
        self, clean_registrations: None, caplog: pytest.LogCaptureFixture
    ) -> None:
        assert not polling.register({"plans.client_id": CLIENT_ID})
        assert polling.JOB_NAME not in {j.name for j in worker.registered_periodic()}
        assert "plans.rates_secret_arn" in caplog.text
