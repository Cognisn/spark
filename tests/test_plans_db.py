"""The plan repositories (spark.database.plans) on SQLite and PostgreSQL."""

from __future__ import annotations

import asyncio
from typing import Any

from spark.database import plans as repo


async def _put(db: Any, kind: str, slot: str, effective: str, *, version: str = "v1") -> None:
    await repo.put_document(
        db,
        kind,
        slot,
        client_id="c01" if kind == "client" else "",
        document='{"x": 1}',
        version_id=version,
        sha256="ab" * 32,
        effective_from=effective,
        read_at="2026-01-01T00:00:00+00:00",
    )


class TestDocuments:
    async def test_put_and_get(self, spark_db: Any) -> None:
        assert await repo.get_document(spark_db, "rates", "current") is None
        await _put(spark_db, "rates", "current", "2026-01-01")
        stored = await repo.get_document(spark_db, "rates", "current")
        assert stored is not None
        assert stored.document == '{"x": 1}'
        assert stored.version_id == "v1"
        assert stored.effective_from == "2026-01-01"
        assert "x" not in repr(stored)  # the document is never in a repr

    async def test_put_replaces(self, spark_db: Any) -> None:
        await _put(spark_db, "rates", "current", "2026-01-01")
        await _put(spark_db, "rates", "current", "2026-02-01", version="v2")
        stored = await repo.get_document(spark_db, "rates", "current")
        assert stored is not None and stored.version_id == "v2"

    async def test_kinds_and_slots_are_apart(self, spark_db: Any) -> None:
        await _put(spark_db, "rates", "current", "2026-01-01", version="r")
        await _put(spark_db, "client", "current", "2026-01-01", version="c")
        await _put(spark_db, "rates", "pending", "2026-05-01", version="p")
        got = await repo.get_document(spark_db, "client", "current")
        assert got is not None and got.version_id == "c"
        pending = await repo.get_document(spark_db, "rates", "pending")
        assert pending is not None and pending.version_id == "p"

    async def test_promote_a_pending_copy_once_its_date_comes(self, spark_db: Any) -> None:
        await _put(spark_db, "rates", "current", "2026-01-01", version="old")
        await _put(spark_db, "rates", "pending", "2026-05-01", version="new")
        assert not await repo.promote_pending(spark_db, "rates", "2026-04-30")
        assert await repo.promote_pending(spark_db, "rates", "2026-05-01")
        current = await repo.get_document(spark_db, "rates", "current")
        assert current is not None and current.version_id == "new"
        assert await repo.get_document(spark_db, "rates", "pending") is None
        assert not await repo.promote_pending(spark_db, "rates", "2026-06-01")

    async def test_delete(self, spark_db: Any) -> None:
        await _put(spark_db, "rates", "pending", "2026-05-01")
        await repo.delete_document(spark_db, "rates", "pending")
        assert await repo.get_document(spark_db, "rates", "pending") is None


def _lock(month: str, amount: str = "500") -> dict[str, Any]:
    return {
        "client_id": "c01",
        "plan_month": month,
        "currency": "AUD",
        "plan_amount": amount,
        "rates": '{"margin": "0.2"}',
        "rates_version": "r1",
        "client_version": "c1",
        "locked_at": "2026-03-01T00:00:00+00:00",
    }


class TestLocks:
    async def test_written_once_first_writer_wins(self, spark_db: Any) -> None:
        assert await repo.insert_lock(spark_db, **_lock("2026-03"))
        assert not await repo.insert_lock(spark_db, **_lock("2026-03", amount="900"))
        row = await repo.get_lock(spark_db, "c01", "2026-03")
        assert row is not None
        assert row.plan_amount == "500"
        assert row.currency == "AUD"
        assert row.rates == '{"margin": "0.2"}'

    async def test_racing_writers_leave_one_lock(self, spark_db: Any) -> None:
        results = await asyncio.gather(
            *(repo.insert_lock(spark_db, **_lock("2026-04", amount=str(n))) for n in range(1, 6))
        )
        assert sum(results) == 1
        row = await repo.get_lock(spark_db, "c01", "2026-04")
        assert row is not None
        assert row.plan_amount == str(results.index(True) + 1)

    async def test_months_and_clients_are_apart(self, spark_db: Any) -> None:
        await repo.insert_lock(spark_db, **_lock("2026-03"))
        assert await repo.get_lock(spark_db, "c01", "2026-04") is None
        assert await repo.get_lock(spark_db, "c02", "2026-03") is None


class TestStateAndReports:
    async def test_state(self, spark_db: Any) -> None:
        assert await repo.get_state(spark_db, "refresh_soon_until") is None
        await repo.set_state(spark_db, "refresh_soon_until", "2026-03-01T00:00:00+00:00")
        await repo.set_state(spark_db, "refresh_soon_until", "2026-03-02T00:00:00+00:00")
        assert await repo.get_state(spark_db, "refresh_soon_until") == "2026-03-02T00:00:00+00:00"
        await repo.set_state(spark_db, "refresh_soon_until", None)
        assert await repo.get_state(spark_db, "refresh_soon_until") is None

    async def test_a_report_is_claimed_once_a_day(self, spark_db: Any) -> None:
        assert await repo.claim_report(spark_db, "price_missing:x", "2026-03-01")
        assert not await repo.claim_report(spark_db, "price_missing:x", "2026-03-01")
        assert await repo.claim_report(spark_db, "price_missing:x", "2026-03-02")
        assert await repo.claim_report(spark_db, "price_missing:y", "2026-03-01")
