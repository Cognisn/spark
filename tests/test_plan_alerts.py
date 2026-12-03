"""Plan alerts (MP10): 50, 75, 90 and 100% of the plan, each switchable, to all administrators
or one named user, once per threshold per plan month, on SQLite and PostgreSQL.

The mail interface is captured with a recording transport. Plan 47.25 AUD; a million
tokens is 10% of it (tests/plan_alert_helpers.py).
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import pytest

from spark.database import plan_alerts as repo
from spark.identity import audit
from spark.plans import alerts
from tests.plan_alert_helpers import (
    ADA,
    DEC,
    GRACE,
    MANAGED,
    MILLION,
    NO_ADDRESS,
    NOV,
    FakeDirectory,
    Recorder,
    getter,
    setup,
    use,
)

MONTH = "2026-11"


@pytest.fixture
def audited(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, dict[str, Any]]]:
    events: list[tuple[str, str, dict[str, Any]]] = []

    async def emit(action: str, outcome: str = "success", **fields: Any) -> int:
        events.append((action, outcome, fields))
        return 1

    monkeypatch.setattr(audit, "emit", emit)
    return events


async def check(
    db: Any,
    mail: Recorder | None,
    *,
    at: Any = NOV,
    directory: FakeDirectory | None = None,
    **settings: Any,
) -> int | None:
    return await alerts.check(
        db,
        MANAGED,
        get=getter(**settings),
        directory=directory or FakeDirectory(),
        transport=mail,
        now=at,
    )


class TestThresholds:
    async def test_below_fifty_is_silent(self, spark_db: Any) -> None:
        await setup(spark_db)
        await use(spark_db, int(4.9 * MILLION))
        mail = Recorder()
        assert await check(spark_db, mail) is None
        assert mail.sent == []

    async def test_each_threshold_is_sent_once(self, spark_db: Any) -> None:
        await setup(spark_db)
        mail = Recorder()
        sent = []
        for step in (5, 2.5, 1.5, 1):  # to 50, 75, 90 and 100% in turn
            await use(spark_db, int(step * MILLION))
            sent.append(await check(spark_db, mail))
            assert await check(spark_db, mail) is None  # the same standing sends nothing more
        assert sent == [50, 75, 90, 100]
        assert [m.subject for m in mail.messages("plan_alert")[::2]] == [
            "SPARK: Bedrock is at 50% of this month's plan",
            "SPARK: Bedrock is at 75% of this month's plan",
            "SPARK: Bedrock is at 90% of this month's plan",
            "SPARK: Bedrock has used all of this month's plan",
        ]

    async def test_the_default_leaves_fifty_off(self, spark_db: Any) -> None:
        from spark.instance_settings import registry

        assert registry.spec("plans.alerts.50.enabled").default is False
        for t in (75, 90, 100):
            assert registry.spec(f"plans.alerts.{t}.enabled").default is True
        assert registry.spec("plans.alerts.recipients").default == "all_admins"

    async def test_a_disabled_threshold_is_silent(self, spark_db: Any) -> None:
        await setup(spark_db)
        mail = Recorder()
        off = {"plans.alerts.50.enabled": False, "plans.alerts.75.enabled": False}
        await use(spark_db, int(7.5 * MILLION))
        assert await check(spark_db, mail, **off) is None
        assert mail.sent == []
        await use(spark_db, int(1.5 * MILLION))
        assert await check(spark_db, mail, **off) == 90
        assert mail.to() == ["ada@example.com", "grace@example.com"]

    async def test_a_lower_threshold_still_warns_when_the_one_crossed_is_off(
        self, spark_db: Any
    ) -> None:
        await setup(spark_db)
        mail = Recorder()
        await use(spark_db, int(7.5 * MILLION))
        assert await check(spark_db, mail, **{"plans.alerts.75.enabled": False}) == 50
        assert "Used: 35.44 AUD (75.0%)" in mail.messages("plan_alert")[0].text

    async def test_a_big_jump_sends_only_the_highest_enabled(self, spark_db: Any) -> None:
        await setup(spark_db)
        mail = Recorder()
        await use(spark_db, int(9.5 * MILLION))
        assert await check(spark_db, mail) == 90
        assert len(mail.messages("plan_alert")) == 2  # one copy each for two administrators
        states = {r.threshold: r.state for r in await repo.list_month(spark_db, MANAGED, MONTH)}
        assert states == {50: "covered", 75: "covered", 90: "sent"}
        await use(spark_db, int(0.5 * MILLION))
        assert await check(spark_db, mail) == 100

    async def test_a_threshold_that_was_off_is_not_sent_late(self, spark_db: Any) -> None:
        await setup(spark_db)
        mail = Recorder()
        await use(spark_db, int(6 * MILLION))
        assert await check(spark_db, mail, **{"plans.alerts.50.enabled": False}) is None
        assert await check(spark_db, mail, **{"plans.alerts.50.enabled": True}) is None
        assert mail.sent == []

    async def test_a_new_plan_month_starts_again(self, spark_db: Any) -> None:
        await setup(spark_db)
        mail = Recorder()
        await use(spark_db, int(7.5 * MILLION))
        assert await check(spark_db, mail) == 75
        await use(spark_db, int(7.5 * MILLION), at=DEC)
        assert await check(spark_db, mail, at=DEC) == 75
        assert len(mail.messages("plan_alert")) == 4

    async def test_racing_checks_send_once(self, spark_db: Any) -> None:
        await setup(spark_db)
        mail = Recorder()
        await use(spark_db, int(7.5 * MILLION))
        results = await asyncio.gather(*(check(spark_db, mail) for _ in range(4)))
        assert results.count(75) == 1
        assert len(mail.messages("plan_alert")) == 2

    async def test_no_plan_no_alert(self, spark_db: Any) -> None:
        mail = Recorder()
        assert await check(spark_db, mail) is None  # nothing managed
        await setup(spark_db)
        await spark_db.execute("DELETE FROM plan_documents")
        assert await check(spark_db, mail) is None  # documents not read: fail quiet
        assert mail.sent == []


class TestRecipients:
    async def test_all_administrators_each_get_their_own_copy(self, spark_db: Any) -> None:
        await setup(spark_db)
        mail = Recorder()
        await use(spark_db, int(7.5 * MILLION))
        await check(spark_db, mail)
        # One delivery to each address, each its own copy (the transport is given one at a time).
        assert mail.to() == [ADA.email, GRACE.email]
        assert len(mail.sent) == 2

    async def test_a_named_user_alone(self, spark_db: Any) -> None:
        await setup(spark_db)
        mail = Recorder()
        await use(spark_db, int(7.5 * MILLION))
        await check(spark_db, mail, **{"plans.alerts.recipients": "g-lin"})
        assert mail.to() == ["lin@example.com"]

    async def test_a_named_user_who_is_not_known_gets_a_recorded_failure(
        self, spark_db: Any, audited: list[Any]
    ) -> None:
        await setup(spark_db)
        mail = Recorder()
        await use(spark_db, int(7.5 * MILLION))
        assert await check(spark_db, mail, **{"plans.alerts.recipients": "g-gone"}) is None
        assert mail.sent == []
        [event] = [e for e in audited if e[0] == audit.PLANS_ALERT_FAILED]
        assert event[2]["details"]["reason"] == "no_recipient_address"

    async def test_a_recipient_with_no_address_is_skipped_and_counted(
        self, spark_db: Any, audited: list[Any]
    ) -> None:
        await setup(spark_db)
        mail = Recorder()
        await use(spark_db, int(7.5 * MILLION))
        await check(spark_db, mail, directory=FakeDirectory(admins=[ADA, NO_ADDRESS]))
        assert mail.to() == [ADA.email]
        [event] = [e for e in audited if e[0] == audit.PLANS_ALERT_SENT]
        assert event[2]["details"]["recipients"] == 1
        assert event[2]["details"]["skipped"] == 1


class TestFailure:
    async def test_no_transport_is_recorded_audited_and_retried_later(
        self, spark_db: Any, audited: list[Any]
    ) -> None:
        await setup(spark_db)
        await use(spark_db, int(7.5 * MILLION))
        assert await check(spark_db, None) is None  # no mail transport configured
        [failed] = [e for e in audited if e[0] == audit.PLANS_ALERT_FAILED]
        assert failed[1] == "failure" and failed[2]["details"]["reason"] == "not_delivered"
        [row] = [r for r in await repo.list_month(spark_db, MANAGED, MONTH) if r.threshold == 75]
        assert row.state == "failed" and row.retry_at is not None
        # Not again straight away, and no audit storm.
        assert await check(spark_db, None, at=NOV + timedelta(minutes=5)) is None
        assert len([e for e in audited if e[0] == audit.PLANS_ALERT_FAILED]) == 1
        # Once the retry is due and mail works, it goes, once.
        mail = Recorder()
        later = NOV + alerts.RETRY_AFTER + timedelta(seconds=1)
        assert await check(spark_db, mail, at=later) == 75
        assert await check(spark_db, mail, at=later + timedelta(hours=1)) is None
        assert len(mail.messages("plan_alert")) == 2

    async def test_a_refused_send_is_a_failure_too(self, spark_db: Any, audited: list[Any]) -> None:
        await setup(spark_db)
        await use(spark_db, int(7.5 * MILLION))
        assert await check(spark_db, Recorder(refuse=True)) is None
        assert [e[0] for e in audited].count(audit.PLANS_ALERT_FAILED) == 1


class TestMessage:
    async def test_the_message_names_the_plan_and_its_reset_and_nothing_else(
        self, spark_db: Any
    ) -> None:
        await setup(spark_db)
        mail = Recorder()
        await use(spark_db, int(7.5 * MILLION))
        await check(spark_db, mail)
        [message, _] = mail.messages("plan_alert")
        assert message.subject == "SPARK: Bedrock is at 75% of this month's plan"
        text = message.text
        assert "Used: 35.44 AUD (75.0%)" in text
        assert "Plan this month: 47.25 AUD" in text
        assert "Remaining: 11.81 AUD" in text
        # 15 Nov 2026 02:00 UTC is in plan month 2026-11; it resets 1 December, Sydney.
        assert "Resets: 00:00 Sydney time on 1 December 2026" in text
        assert "https://spark.example.com/admin/connections#plan=aws-bedrock" in text
        for private in ("ada", "chat", "example.model"):
            assert private not in text.replace("ada@example.com", "")

    async def test_no_link_without_a_public_address(self, spark_db: Any) -> None:
        await setup(spark_db)
        mail = Recorder()
        await use(spark_db, int(7.5 * MILLION))
        await check(spark_db, mail, **{"server.public_base_url": ""})
        assert "admin/connections" not in mail.messages("plan_alert")[0].text

    async def test_the_hundred_percent_wording(self, spark_db: Any) -> None:
        await setup(spark_db)
        mail = Recorder()
        await use(spark_db, 10 * MILLION)
        assert await check(spark_db, mail) == 100
        text = mail.messages("plan_alert")[0].text
        assert "is used up for November 2026" in text
        assert "Remaining: 0.00 AUD" in text


class TestWatch:
    async def test_a_tick_sends_the_alert_and_registers_once(
        self, spark_db: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from spark import worker

        await setup(spark_db)
        mail = Recorder()
        await use(spark_db, int(7.5 * MILLION))
        monkeypatch.setattr(
            alerts,
            "WardenDirectory",
            lambda db: FakeDirectory(),
        )
        monkeypatch.setattr("spark.mail.system.current_transport", lambda secrets: _async(mail))
        watch = alerts.PlanWatch(getter(), clock=lambda: NOV)
        await watch.tick(spark_db)
        assert mail.to() == [ADA.email, GRACE.email]
        worker.clear_registrations()
        try:
            assert alerts.register(getter()) and alerts.register(getter())
            assert [j.name for j in worker.registered_periodic()] == [alerts.JOB_NAME]
        finally:
            worker.clear_registrations()

    async def test_a_tick_with_nothing_managed_does_nothing(self, spark_db: Any) -> None:
        await alerts.PlanWatch(getter(), clock=lambda: NOV).tick(spark_db)


async def _async(value: Any) -> Any:
    return value
