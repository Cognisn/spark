"""Plan requests (MP11): ask the provider for a top-up or a plan change, on SQLite and PostgreSQL.

A request is emailed to the deployment's address and recorded pending only if the email
was accepted; one may be pending per connection; three may be made per 24 hours; a
pending request is cleared, and the requester told, once the client document shows it
applied. The mail interface is captured with a recording transport.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from spark.database import plan_requests as repo
from spark.database import plans as plans_repo
from spark.identity import audit
from spark.plans import requests
from spark.plans.requests import RequestRefused
from spark.plans.service import REFRESH_SOON_REASON, REFRESH_SOON_UNTIL
from tests import plans_helpers as ph
from tests.plan_alert_helpers import (
    ADA,
    GRACE,
    LIN,
    MANAGED,
    NOV,
    TO_ADDRESS,
    FakeDirectory,
    Recorder,
    getter,
    setup,
    store_documents,
)

TOP_UP = "topup-100-aud"
PLAN = "team-aud"


@pytest.fixture
def audited(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, dict[str, Any]]]:
    events: list[tuple[str, str, dict[str, Any]]] = []

    async def emit(action: str, outcome: str = "success", **fields: Any) -> int:
        events.append((action, outcome, fields))
        return 1

    monkeypatch.setattr(audit, "emit", emit)
    return events


async def ask(
    db: Any,
    option: str = TOP_UP,
    *,
    mail: Any = None,
    at: Any = NOV,
    who: Any = ADA,
    **settings: Any,
) -> repo.PlanRequest:
    return await requests.submit(
        db,
        connection_id=MANAGED,
        option_id=option,
        requester=who,
        get=getter(**settings),
        transport=mail if mail is not None else Recorder(),
        now=at,
    )


async def refused(db: Any, option: str = TOP_UP, **kwargs: Any) -> RequestRefused:
    with pytest.raises(RequestRefused) as info:
        await ask(db, option, **kwargs)
    return info.value


async def rows(db: Any) -> list[repo.PlanRequest]:
    return await repo.list_for(db, MANAGED)


class TestSubmit:
    async def test_the_request_is_emailed_and_recorded_pending(
        self, spark_db: Any, audited: list[Any]
    ) -> None:
        await setup(spark_db)
        mail = Recorder()
        made = await ask(spark_db, mail=mail)
        [(message, to)] = mail.sent
        assert (to, message.kind, message.reply_to) == (TO_ADDRESS, "plan_request", ADA.email)
        text = message.text
        assert f"Plan request {made.reference}" in text
        assert f"Client: {ph.CLIENT_ID}" in text
        assert f"Request: top-up for this plan month ({TOP_UP}, {TOP_UP})" in text
        assert "Amount: 100 AUD" in text
        assert f"Requested by: Ada Admin <{ADA.email}>" in text
        assert "Instance: https://spark.example.com" in text
        assert "Used this month: 0 of 47.25 AUD" in text
        assert made.reference in message.subject and ph.CLIENT_ID in message.subject
        [stored] = await rows(spark_db)
        assert stored == made
        assert (stored.state, stored.plan_month, stored.effective_month) == (
            "pending",
            "2026-11",
            "2026-11",
        )
        assert stored.requested_by == ADA.guid and stored.total_at_request == Decimal("47.25")
        [event] = [e for e in audited if e[0] == audit.PLANS_REQUEST_SENT]
        assert event[2]["user_guid"] == ADA.guid and event[2]["resource_id"] == made.reference
        assert ADA.email not in str(event[2]) and "Ada" not in str(event[2])

    async def test_a_plan_change_takes_effect_next_month(self, spark_db: Any) -> None:
        await setup(spark_db)
        made = await ask(spark_db, PLAN)
        assert (made.option_kind, made.plan_month, made.effective_month) == (
            "plan",
            "2026-11",
            "2026-12",
        )
        assert made.option_name == "Team" and made.option_amount == Decimal("2000")

    async def test_the_worker_is_asked_to_read_the_documents_soon(self, spark_db: Any) -> None:
        await setup(spark_db)
        await ask(spark_db)
        assert await plans_repo.get_state(spark_db, REFRESH_SOON_REASON) == "plan request"
        assert await plans_repo.get_state(spark_db, REFRESH_SOON_UNTIL) is not None


class TestRefusals:
    async def test_no_address_to_send_to_fails_visibly_and_records_nothing(
        self, spark_db: Any
    ) -> None:
        await setup(spark_db)
        mail = Recorder()
        err = await refused(spark_db, mail=mail, **{"plans.requests.to_address": ""})
        assert err.status == 409 and "no address" in err.message
        assert mail.sent == [] and await rows(spark_db) == []

    async def test_a_bad_address_is_refused_too(self, spark_db: Any) -> None:
        await setup(spark_db)
        err = await refused(spark_db, **{"plans.requests.to_address": "not an address"})
        assert err.status == 409 and await rows(spark_db) == []

    async def test_no_mail_transport_fails_visibly_and_records_nothing(self, spark_db: Any) -> None:
        await setup(spark_db)
        with pytest.raises(RequestRefused) as info:
            await requests.submit(
                spark_db,
                connection_id=MANAGED,
                option_id=TOP_UP,
                requester=ADA,
                get=getter(),
                transport=None,
                now=NOV,
            )
        assert info.value.status == 409 and "Mail is not set up" in info.value.message
        assert await rows(spark_db) == []
        assert await plans_repo.get_state(spark_db, REFRESH_SOON_UNTIL) is None

    async def test_a_refused_delivery_fails_visibly_and_records_nothing(
        self, spark_db: Any
    ) -> None:
        await setup(spark_db)
        err = await refused(spark_db, mail=Recorder(refuse=True))
        assert err.status == 502 and "the mail server refused the message" in err.message
        assert await rows(spark_db) == []
        await ask(spark_db)  # and the connection is free to ask again

    async def test_one_pending_request_at_a_time(self, spark_db: Any) -> None:
        await setup(spark_db)
        await ask(spark_db)
        mail = Recorder()
        err = await refused(spark_db, PLAN, mail=mail, who=GRACE)
        assert err.status == 409 and mail.sent == []
        assert len(await rows(spark_db)) == 1

    async def test_three_requests_in_24_hours_and_no_more(self, spark_db: Any) -> None:
        await setup(spark_db)
        for i in range(3):
            made = await ask(spark_db, at=NOV + timedelta(hours=i))
            await requests.cancel(
                spark_db, connection_id=MANAGED, request_id=made.id, actor=ADA.guid
            )
        mail = Recorder()
        err = await refused(spark_db, mail=mail, at=NOV + timedelta(hours=5))
        assert err.status == 429 and mail.sent == []
        made = await ask(spark_db, at=NOV + timedelta(hours=24, minutes=1))
        assert made.state == "pending"

    async def test_an_option_that_is_not_offered(self, spark_db: Any) -> None:
        await setup(spark_db, hidden=[TOP_UP], negotiated=[])
        for option in (TOP_UP, "nothing", "topup-100-usd", "starter-usd"):
            assert (await refused(spark_db, option)).status == 404

    async def test_the_clients_own_plan_is_not_an_option(self, spark_db: Any) -> None:
        await setup(spark_db, amount="2000")
        assert (await refused(spark_db, PLAN)).status == 404

    async def test_a_negotiated_option_is_offered(self, spark_db: Any) -> None:
        await setup(
            spark_db,
            negotiated=[
                {
                    "id": "nego-aud",
                    "name": "Special",
                    "kind": "top_up",
                    "currency": "AUD",
                    "amount": "250",
                }
            ],
        )
        made = await ask(spark_db, "nego-aud")
        assert made.option_name == "Special" and made.option_amount == Decimal("250")

    async def test_the_plan_not_read_yet(self, spark_db: Any) -> None:
        await setup(spark_db)
        await spark_db.execute("DELETE FROM plan_documents")
        assert (await refused(spark_db)).status == 503

    async def test_a_connection_with_no_plan(self, spark_db: Any) -> None:
        await setup(spark_db)
        with pytest.raises(RequestRefused) as info:
            await requests.submit(
                spark_db,
                connection_id="lab",
                option_id=TOP_UP,
                requester=ADA,
                get=getter(),
                transport=Recorder(),
                now=NOV,
            )
        assert info.value.status == 404


class TestCancel:
    async def test_cancelling_frees_the_connection_and_is_audited(
        self, spark_db: Any, audited: list[Any]
    ) -> None:
        await setup(spark_db)
        made = await ask(spark_db)
        done = await requests.cancel(
            spark_db, connection_id=MANAGED, request_id=made.id, actor=GRACE.guid
        )
        assert done.state == "cancelled" and done.resolved_at is not None
        [event] = [e for e in audited if e[0] == audit.PLANS_REQUEST_CANCELLED]
        assert event[2]["user_guid"] == GRACE.guid
        assert (await ask(spark_db, at=NOV + timedelta(minutes=1))).state == "pending"

    async def test_only_a_pending_one_known_to_the_connection(self, spark_db: Any) -> None:
        await setup(spark_db)
        made = await ask(spark_db)
        await requests.cancel(spark_db, connection_id=MANAGED, request_id=made.id, actor="x")
        for connection, request_id, status in (
            (MANAGED, made.id, 409),  # already cancelled
            (MANAGED, "nothing", 404),
            ("lab", made.id, 404),  # another connection's id
        ):
            with pytest.raises(RequestRefused) as info:
                await requests.cancel(
                    spark_db, connection_id=connection, request_id=request_id, actor="x"
                )
            assert info.value.status == status


async def recognise(
    db: Any, mail: Recorder, *, at: Any = NOV, directory: FakeDirectory | None = None
) -> list[tuple[str, str]]:
    return await requests.recognise(
        db, directory=directory or FakeDirectory(), get=getter(), transport=mail, now=at
    )


class TestApplied:
    async def test_a_top_up_with_its_reference_clears_the_request_and_tells_the_requester(
        self, spark_db: Any, audited: list[Any]
    ) -> None:
        await setup(spark_db)
        made = await ask(spark_db, who=LIN)
        mail = Recorder()
        assert await recognise(spark_db, mail) == []  # nothing changed yet
        assert mail.sent == []
        await store_documents(
            spark_db,
            top_ups={"2026-11": [{"amount": "5", "reference": f"{made.reference}x"}]},
        )
        # A reference that merely resembles it is not a match.
        assert await recognise(spark_db, mail) == []
        await store_documents(
            spark_db, top_ups={"2026-11": [{"amount": "5", "reference": made.reference}]}
        )
        assert await recognise(spark_db, mail) == [(made.reference, "applied")]
        assert mail.to() == [LIN.email]  # the requester alone
        [message] = mail.messages("plan_request")
        assert made.reference in message.subject and "applied" in message.subject
        assert [e[0] for e in audited].count(audit.PLANS_REQUEST_APPLIED) == 1
        [stored] = await rows(spark_db)
        assert stored.state == "applied" and stored.resolved_at is not None
        assert await recognise(spark_db, mail) == []  # and only once
        assert len(mail.sent) == 1
        await ask(spark_db, at=NOV + timedelta(minutes=1))  # no longer blocks a new request

    async def test_a_top_up_is_recognised_by_the_total_rising_by_its_amount(
        self, spark_db: Any
    ) -> None:
        await setup(spark_db)
        made = await ask(spark_db)
        mail = Recorder()
        await store_documents(
            spark_db, top_ups={"2026-11": [{"amount": "99.99", "reference": "other"}]}
        )
        assert await recognise(spark_db, mail) == []
        await store_documents(
            spark_db, top_ups={"2026-11": [{"amount": "100", "reference": "PR 123"}]}
        )
        assert await recognise(spark_db, mail) == [(made.reference, "applied")]

    async def test_a_top_up_for_another_month_does_not_count(self, spark_db: Any) -> None:
        await setup(spark_db)
        await ask(spark_db)
        await store_documents(
            spark_db, top_ups={"2026-12": [{"amount": "500", "reference": "next"}]}
        )
        assert await recognise(spark_db, Recorder()) == []

    async def test_the_requester_gone_tells_every_administrator(self, spark_db: Any) -> None:
        await setup(spark_db)
        await ask(spark_db, who=LIN)
        await store_documents(spark_db, top_ups={"2026-11": [{"amount": "100", "reference": "x"}]})
        mail = Recorder()
        await recognise(spark_db, mail, directory=FakeDirectory(others=[]))
        assert mail.to() == [ADA.email, GRACE.email]

    async def test_a_plan_change_is_applied_when_the_document_holds_the_plan(
        self, spark_db: Any
    ) -> None:
        await setup(spark_db)
        made = await ask(spark_db, PLAN)
        mail = Recorder()
        assert await recognise(spark_db, mail) == []
        # The new plan sits in the pending copy, effective from the first of December.
        pending = ph.client_doc(
            effective_from="2026-12-01", plan={"currency": "AUD", "amount": "2000"}
        )
        await _put_pending(spark_db, pending)
        assert await recognise(spark_db, mail) == [(made.reference, "applied")]
        assert mail.to() == [ADA.email]

    async def test_a_plan_change_effective_later_is_not_yet_applied(self, spark_db: Any) -> None:
        await setup(spark_db)
        await ask(spark_db, PLAN)
        pending = ph.client_doc(
            effective_from="2027-01-01", plan={"currency": "AUD", "amount": "2000"}
        )
        await _put_pending(spark_db, pending)
        assert await recognise(spark_db, Recorder()) == []

    async def test_a_plan_change_with_another_amount_is_not_applied(self, spark_db: Any) -> None:
        await setup(spark_db)
        await ask(spark_db, PLAN)
        await store_documents(spark_db, amount="1999")
        assert await recognise(spark_db, Recorder()) == []


async def _put_pending(db: Any, doc: dict[str, Any]) -> None:
    import json

    await plans_repo.put_document(
        db,
        "client",
        "pending",
        client_id=ph.CLIENT_ID,
        document=json.dumps(doc),
        version_id="client-v2",
        sha256="1" * 64,
        effective_from=doc["effective_from"],
        read_at="t",
    )


class TestExpiry:
    async def test_a_request_unanswered_for_thirty_days_expires_quietly(
        self, spark_db: Any
    ) -> None:
        await setup(spark_db)
        made = await ask(spark_db, PLAN)
        mail = Recorder()
        assert await recognise(spark_db, mail, at=NOV + timedelta(days=29)) == []
        later = NOV + requests.EXPIRES_AFTER
        assert await recognise(spark_db, mail, at=later) == [(made.reference, "expired")]
        assert mail.sent == []
        assert (await ask(spark_db, at=later)).state == "pending"

    async def test_a_top_up_expires_when_its_month_ends(self, spark_db: Any) -> None:
        await setup(spark_db)
        made = await ask(spark_db)
        mail = Recorder()
        assert await recognise(spark_db, mail, at=NOV + timedelta(days=10)) == []
        assert await recognise(spark_db, mail, at=NOV + timedelta(days=17)) == [
            (made.reference, "expired")
        ]
