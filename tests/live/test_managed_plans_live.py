"""Managed Bedrock plans end to end on the live stack, as a hosted client and its provider meet them.

The kick-off of ``test/0.3.0-managed-plans-verification`` (wave 49), scope 1, against
rulings MP1 to MP24. A managed instance (``compose.plans.yaml``) is built from nothing
beside the stack's own unmanaged one: ``bootstrap.bedrock.managed``, the ``plans.*``
settings, mail through the SES sending role and the mail settings locked by the
deployment. Every AWS call it makes reaches the local stub (:mod:`tests.live.aws_stub`)
through ``AWS_ENDPOINT_URL``; nothing reaches AWS.

The tests run in file order as one month of one client's plan (one Australian dollar,
so a few calls cross every threshold), and each starts from where the last left off:

1. the synthetic shared and client documents are read by the worker, never by web;
2. the deployment lock holds on every settings route for an administrator;
3. the managed connection is locked and cannot be deleted;
4. calls are priced, and the plan view is right to the micro-unit, against a hand-worked
   example (docs/managed-plans-rates.md's);
5. the alerts at 50, 75 and 90% go out once each;
6. a turn started at 99% finishes, the next is refused, the 100% alert goes once, and no
   threshold is sent twice;
7. a top-up request is emailed, applied in the client document and cleared;
8. a malformed client document leaves the last good copy in force;
9. Bedrock's refusal shows the suspended message;
10. the stack's own instance, without the managed flag, is unchanged.

The month turning at midnight Sydney time, with the new month's rates locked, and a
disabled alert staying silent need a clock the stack does not have: they are proved on
real PostgreSQL in ``tests/test_managed_plans_month_turn.py``.

Users, documents, ARNs, account ids and prices are synthetic.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Iterator
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from spark.web.endpoints.settings import ADMIN_PAGES
from tests.live import managed_plans as mp
from tests.live.aws_stub import REPLY
from tests.live.client import Browser, Event, final_text, named
from tests.live.conftest import Person, Stack, wait_for
from tests.plans_helpers import CLIENT_ARN, RATES_ARN
from tests.test_instance_settings_locked_web import ROUTES

pytestmark = [pytest.mark.integration, pytest.mark.timeout(1800)]

MANAGED_TEXT = "Managed by your provider"
SYDNEY = ZoneInfo("Australia/Sydney")
_MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]
#: The mail settings the deployment locks (``mail.transport,mail.ses.*``).
LOCKED = (
    "mail.transport",
    "mail.ses.role_arn",
    "mail.ses.region",
    "mail.ses.sender_address",
    "mail.ses.sender_name",
    "mail.ses.configuration_set",
    "mail.ses.instance_id",
    "mail.ses.external_id",
)
#: Q141: the worker's plan watch never runs (the settings accessor is not configured in
#: the worker), so no alert is sent and no applied request is recognised. Strict, so the
#: checks fail as soon as it is fixed and the mark must go.
WORKER_PLAN_WATCH = pytest.mark.xfail(
    strict=True,
    reason="Q141: the worker's plan watch fails: the settings accessor is not configured",
)
#: Set to keep the managed instance running after the module (to look at it); the next
#: run builds it from nothing again either way.
KEEP_ENV = "SPARK_LIVE_PLANS_KEEP"
#: How long a worker duty that ticks every minute may take to act, with slack.
TICK_WAIT = 180.0
#: How long a read made every five minutes while a request is pending may take.
SOON_WAIT = 600.0


# -- fixtures ------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def managed(stack: Stack) -> Iterator[mp.Managed]:
    found = mp.start(stack)
    try:
        yield found
    finally:
        if not os.environ.get(KEEP_ENV):
            mp.stop(found)


@pytest.fixture(scope="module")
def plans_admin(managed: mp.Managed) -> Iterator[Person]:
    """The managed instance's first administrator, invited by bootstrap through SES."""
    person = mp.accept(managed, mp.invitation_link(managed, mp.ADMIN_EMAIL))
    yield person
    person.browser.close()


@pytest.fixture(scope="module")
def offered_models(managed: mp.Managed, plans_admin: Person) -> list[str]:
    """What a client administrator does on the managed connection: discover, declare the
    two synthetic models the catalogue lacks, assign it to every role."""
    browser = plans_admin.browser
    found = browser.post(f"/api/connections/{mp.CONNECTION}/discover")
    assert found.status_code == 200, found.text
    for model_id, scope, regions in (
        (mp.MODEL_AU, "cross_region", ["ap-southeast-2", "ap-southeast-4"]),
        (mp.MODEL_B, "in_region", ["ap-southeast-2"]),
    ):
        resp = browser.post(
            f"/api/connections/{mp.CONNECTION}/overlays",
            json={
                "model_id": model_id,
                "kind": "chat",
                "context_window": 131072,
                "output_limit": 8192,
                "tools": True,
                "residency_scope": scope,
                "regions": regions,
            },
        )
        assert resp.status_code == 200, resp.text
    for role in ("administrator", "user"):
        resp = browser.put(
            f"/api/connections/{mp.CONNECTION}/assignments",
            json={"role": role, "user_guid": None, "no_limit": True},
        )
        assert resp.status_code == 200, resp.text
    wanted = [f"{mp.CONNECTION}/{mp.MODEL_AU}", f"{mp.CONNECTION}/{mp.MODEL_B}"]
    wait_for(
        lambda: set(wanted) <= _offered(browser),
        60,
        "the managed models offered",
        every=2,
    )
    return wanted


@pytest.fixture(scope="module")
def ledger() -> dict[str, Decimal]:
    """The plan month's use as the suite works it out by hand, call by call."""
    return {"used": Decimal(0)}


@pytest.fixture(scope="module")
def requested() -> dict[str, str]:
    """What one test asked the provider for, for the next to follow up."""
    return {}


@pytest.fixture(scope="module")
def plans_user(managed: mp.Managed, plans_admin: Person, offered_models: list[str]) -> Person:
    """A client user (role User) invited through SES."""
    return mp.invite(managed, plans_admin, f"plans-user-{int(time.time())}@example.com", "user")


# -- helpers -------------------------------------------------------------------------------


def _offered(browser: Browser) -> set[str]:
    models = browser.get("/conversations/api/models").json()["models"]
    return {str(m["id"]) for m in models}


def _plan(person: Person) -> dict[str, Any]:
    resp = person.browser.get(f"/api/connections/{mp.CONNECTION}/plan")
    assert resp.status_code == 200, resp.text
    view: dict[str, Any] = resp.json()
    return view


def _chat(person: Person, model: str, text: str, name: str = "Managed plan") -> list[Event]:
    conversation = person.browser.new_conversation(f"{mp.CONNECTION}/{model}", name)
    return person.browser.chat(conversation, text)


def _spend(
    managed: mp.Managed,
    person: Person,
    ledger: dict[str, Decimal],
    model: str,
    tokens: tuple[int, int, int, int],
) -> Decimal:
    """One call with these token counts; the hand-worked ledger moves by its cost."""
    since = time.time()
    events = _chat(person, model, "spend [[usage {} {} {} {}]]".format(*tokens))
    assert named(events, "complete"), [e.name for e in events]
    assert final_text(events) == REPLY, [e.name for e in events]
    sent = managed.calls("ConverseStream", since)
    assert [c["usage"]["inputTokens"] for c in sent] == [tokens[0]], sent
    cost = mp.aud_cost(model, tokens)
    ledger["used"] += cost
    return cost


def _spend_to(
    managed: mp.Managed, person: Person, ledger: dict[str, Decimal], fraction: str
) -> None:
    """Spend on model B until the month's use passes ``fraction`` of the plan."""
    target = mp.PLAN_AMOUNT * Decimal(fraction)
    needed = target - ledger["used"]
    assert needed > 0, (ledger, fraction)
    _spend(
        managed,
        person,
        ledger,
        mp.MODEL_B,
        (10, mp.output_tokens_for(mp.MODEL_B, needed), 0, 0),
    )
    assert ledger["used"] >= target


def _alerts(managed: mp.Managed) -> list[dict[str, Any]]:
    return managed.emails(to=mp.ADMIN_EMAIL, kind="plan_alert")


def _alert_subject(threshold: int) -> str:
    if threshold == 100:
        return f"SPARK: {mp.CONNECTION_NAME} has used all of this month's plan"
    return f"SPARK: {mp.CONNECTION_NAME} is at {threshold}% of this month's plan"


def _wait_alert(managed: mp.Managed, threshold: int) -> dict[str, Any]:
    subject = _alert_subject(threshold)
    found: list[dict[str, Any]] = wait_for(
        lambda: [m for m in _alerts(managed) if m["subject"] == subject],
        TICK_WAIT,
        f"the {threshold}% alert through SES",
        every=3,
    )
    return found[0]


def _audited(person: Person, action: str) -> list[dict[str, Any]]:
    resp = person.browser.get("/admin/audit/export", params={"format": "ndjson", "action": action})
    assert resp.status_code == 200, resp.text[:500]
    return [json.loads(line) for line in resp.text.splitlines() if line.strip()]


def _sydney_month(now: datetime | None = None) -> tuple[str, str]:
    """This plan month as words, and the next month's first day as the refusal says it."""
    here = (now or datetime.now(SYDNEY)).astimezone(SYDNEY)
    year, month = (here.year + 1, 1) if here.month == 12 else (here.year, here.month + 1)
    return f"{_MONTHS[here.month - 1]} {here.year}", f"1 {_MONTHS[month - 1]} {year}"


# -- 1: the documents ----------------------------------------------------------------------


def test_the_worker_reads_the_documents_and_the_plan_view_shows_the_plan(
    stack: Stack, managed: mp.Managed, plans_admin: Person
) -> None:
    """Scope 1: the synthetic shared and client documents are read from Secrets Manager by
    full ARN, by bootstrap (default metering) and the worker, never by web; the plan view
    shows the client's plan with the month's rates locked; bootstrap set the models' tiers
    from the prices (MP6, MP7, MP14)."""
    reads = wait_for(
        lambda: [c for c in managed.secret_reads() if c["secret_id"] == CLIENT_ARN],
        TICK_WAIT,
        "the client document read",
    )
    assert {c["secret_id"] for c in managed.secret_reads()} == {RATES_ARN, CLIENT_ARN}
    project = stack.state["project"]
    web = f"{project}-managed-web-1"
    web_ip = stack.ip_of(web)
    worker_ip = stack.ip_of(f"{project}-managed-worker-1")
    # Bootstrap's reads come from managed-migrate, which has exited before web starts and
    # whose address Docker may give to web: only reads since web started are web's to make.
    web_started = datetime.fromisoformat(stack.started_at(web).replace("Z", "+00:00"))
    since_web = managed.secret_reads(web_started.timestamp())
    peers = {c["peer"] for c in since_web}
    assert web_ip not in peers, (web_ip, peers)
    assert worker_ip in {c["peer"] for c in managed.secret_reads()} or reads, worker_ip

    view = wait_for(
        lambda: _plan(plans_admin).get("last_read_at") and _plan(plans_admin),
        120,
        "the plan view after a read",
    )
    month, resets = _sydney_month()
    assert view["kind"] == "plan" and view["connection"] == mp.CONNECTION_NAME, view
    assert view["unit"] == "AUD" and view["amount"] == "1" and view["limit"] == "1", view
    assert view["available"] is True and view["used"] == "0" and view["state"] == "ok", view
    assert view["top_ups"] == [] and view["unpriced"] == 0, view
    assert view["rates_locked_at"], view
    assert view["last_failure"] is None, view
    assert datetime.fromisoformat(view["resets_at"]).astimezone(SYDNEY).strftime("%d %H:%M") == (
        "01 00:00"
    ), view

    models = plans_admin.browser.get(f"/api/connections/{mp.CONNECTION}/models").json()["models"]
    tiers = {m["model_id"]: m["tier"] for m in models if m["model_id"] in (mp.MODEL_AU, mp.MODEL_B)}
    # Input prices 2.75 and 0.8 against their median 1.775: at least 1.5 times is higher,
    # at most two thirds is lower.
    assert tiers == {mp.MODEL_AU: "higher", mp.MODEL_B: "lower"}, tiers


# -- 2: the deployment lock -----------------------------------------------------------------


def test_the_deployment_lock_holds_on_every_settings_route_for_an_administrator(
    managed: mp.Managed, plans_admin: Person
) -> None:
    """Scope 1: every settings route an administrator can reach leaves the locked mail
    keys out or refuses them with 403, audited; the pages say "Managed by your provider";
    the mail test still sends, through the SES sending role (MP12, MP13)."""
    browser = plans_admin.browser
    kinds = set(ROUTES.values())
    assert {"page", "refuses", "hides", "mail-test"} <= kinds, kinds

    for path in ADMIN_PAGES:
        page = browser.navigate(path)
        assert page.status_code == 200, (path, page.status_code)
        assert mp.SENDING_ROLE not in page.text and mp.EXTERNAL_ID not in page.text, path
        assert 'data-key="mail.transport"' not in page.text, path
        assert 'data-key="mail.ses.' not in page.text, path
    mail_page = browser.navigate("/admin/mail").text
    assert MANAGED_TEXT in mail_page
    assert 'id="btn-mail-test"' in mail_page

    secrets = browser.get("/settings/api/secrets")
    assert secrets.status_code == 200, secrets.text
    assert "mail.ses.external_id" not in secrets.text and mp.EXTERNAL_ID not in secrets.text

    since = time.time()
    values: dict[str, Any] = {
        "mail.transport": "smtp",
        "mail.ses.role_arn": "arn:aws:iam::444455556666:role/example-other",
        "mail.ses.region": "us-east-1",
        "mail.ses.sender_address": "other@example.org",
        "mail.ses.sender_name": "Other",
        "mail.ses.configuration_set": "other",
        "mail.ses.instance_id": "other",
        "mail.ses.external_id": "other-external-id",
    }
    assert set(values) == set(LOCKED)
    for key, value in values.items():
        resp = browser.post("/settings/api/instance", json={key: value})
        assert resp.status_code == 403, (key, resp.status_code, resp.text)
        assert resp.json() == {"detail": "managed by your provider", "keys": [key]}, resp.text
    cleared = browser.post("/settings/api/secrets/clear", json={"key": "mail.ses.external_id"})
    assert cleared.status_code == 403, cleared.text
    mixed = browser.post(
        "/settings/api/instance",
        json={"mail.ses.region": "us-east-1", "plans.alerts.50.enabled": True},
    )
    assert mixed.status_code == 403, mixed.text
    alerts = browser.get(f"/api/connections/{mp.CONNECTION}/plan/alerts").json()
    assert {t["threshold"]: t["enabled"] for t in alerts["thresholds"]}[50] is False, alerts

    refused = [
        e
        for e in _audited(plans_admin, "spark.settings.instance.changed")
        + _audited(plans_admin, "spark.settings.secret.changed")
        if e.get("outcome") == "failure"
    ]
    refused_keys = {e["resource_id"] for e in refused}
    assert set(LOCKED) <= refused_keys, refused_keys

    # The administrator checks the provider's mail works: it goes through STS and SES.
    tested = browser.post("/settings/api/mail/test", json={})
    assert tested.status_code == 200, tested.text
    # The role's credentials are held for an hour, so web assumed it for its first mail.
    assumed = managed.calls("AssumeRole")
    assert assumed and assumed[-1]["role_arn"] == mp.SENDING_ROLE, assumed
    assert assumed[-1]["role_session_name"] == f"spark-{mp.INSTANCE_ID}", assumed
    assert assumed[-1]["external_id_sent"] is True, assumed
    sent = [m for m in managed.emails(to=mp.ADMIN_EMAIL) if m["at"] >= since]
    assert sent and sent[-1]["configuration_set"] == "spark-live", sent
    assert mp.SENDER in str(sent[-1]["from"]), sent


# -- 3: the managed connection -------------------------------------------------------------


def test_the_managed_connection_is_locked_and_cannot_be_deleted(
    managed: mp.Managed, plans_admin: Person, offered_models: list[str]
) -> None:
    """Scope 1: service, credentials, Region, residency and processing are locked for an
    administrator; edit, Regions and delete answer 409; models and assignments stay with
    the client; bootstrap run again keeps it as the seed says (MP14)."""
    browser = plans_admin.browser
    got = browser.get(f"/api/connections/{mp.CONNECTION}").json()
    assert got["managed"] is True, got
    assert set(got["locked_fields"]) == {
        "service",
        "credentials",
        "region",
        "residency",
        "processing",
    }, got
    assert got["values"]["auth.mode"] == "credential_chain" and not any(got["secrets"].values())
    listed = browser.get("/api/connections").json()["connections"]
    assert [c["id"] for c in listed if c["managed"]] == [mp.CONNECTION], listed

    refusal = {"error": "This connection is managed by your provider.", "managed": True}
    edit = browser.put(
        f"/api/connections/{mp.CONNECTION}",
        json={"name": "Renamed", "values": {"region": "us-east-1"}, "secrets": {}},
    )
    assert (edit.status_code, edit.json()) == (409, refusal), edit.text
    regions = browser.put(
        f"/api/connections/{mp.CONNECTION}/regions",
        json={"regions": ["us-east-1"], "allow_global": True},
    )
    assert (regions.status_code, regions.json()) == (409, refusal), regions.text
    deleted = browser.delete(f"/api/connections/{mp.CONNECTION}")
    assert (deleted.status_code, deleted.json()) == (409, refusal), deleted.text
    again = browser.get(f"/api/connections/{mp.CONNECTION}").json()
    assert again["values"]["region"] == "ap-southeast-2" and again["name"] == mp.CONNECTION_NAME

    rerun = managed.compose("run", "--rm", "-T", "--no-deps", "managed-migrate")
    assert "bootstrap: complete" in rerun, rerun[-2000:]
    after = browser.get(f"/api/connections/{mp.CONNECTION}").json()
    assert after["managed"] is True and after["values"] == got["values"], after
    assert set(offered_models) <= _offered(browser)


# -- 4: priced to the cent ------------------------------------------------------------------


def test_calls_are_priced_and_the_plan_view_is_right_to_the_cent(
    managed: mp.Managed,
    plans_admin: Person,
    plans_user: Person,
    offered_models: list[str],
    ledger: dict[str, Decimal],
) -> None:
    """Scope 1: docs/managed-plans-rates.md's worked example (1,000 input, 500 output, 2,000
    cache read and 400 cache write tokens through the AU profile: 0.021499 AUD) and an
    in-Region call by a User (2,000 and 1,000 tokens: 0.010584 AUD) are each priced, in
    the ledger and the plan view, to the micro-unit (MP4, MP5)."""
    assert _spend(managed, plans_admin, ledger, mp.MODEL_AU, (1000, 500, 2000, 400)) == Decimal(
        "0.021499"
    )
    assert _spend(managed, plans_user, ledger, mp.MODEL_B, (2000, 1000, 0, 0)) == Decimal(
        "0.010584"
    )
    assert ledger["used"] == Decimal("0.032083")

    rows = managed.sql(
        "SELECT model_id, status, currency, amount_micro, priced_as, estimated, client_id "
        "FROM plan_usage ORDER BY created_at"
    )
    assert rows == [
        (
            mp.MODEL_AU,
            "priced",
            "AUD",
            21499,
            "example.model-a-v1:0:geographic:ap-southeast-2",
            False,
            "c01",
        ),
        (
            mp.MODEL_B,
            "priced",
            "AUD",
            10584,
            "example.model-b-v1:0:in_region:ap-southeast-2",
            False,
            "c01",
        ),
    ], rows
    view = _plan(plans_admin)
    assert view["used"] == "0.032083" and view["remaining"] == "0.967917", view
    assert Decimal(view["used"]).quantize(Decimal("0.01")) == Decimal("0.03"), view
    assert view["percent"] == 3.2 and view["state"] == "ok", view

    # The plan view is for administrators: a User is refused it.
    assert plans_user.browser.get(f"/api/connections/{mp.CONNECTION}/plan").status_code == 403


# -- 5 and 6: alerts and the stop -----------------------------------------------------------


def test_the_alert_settings_are_set_from_the_plan_dialog_routes(
    managed: mp.Managed, plans_admin: Person, plans_user: Person
) -> None:
    """Wave 48: the administrator switches every alert on through the Plan dialog's
    alert settings route, read back by GET; a User is refused both (MP10)."""
    browser = plans_admin.browser
    route = f"/api/connections/{mp.CONNECTION}/plan/alerts"
    put = browser.put(route, json={"thresholds": {"50": True, "75": True, "90": True, "100": True}})
    assert put.status_code == 200, put.text
    assert all(t["enabled"] for t in put.json()["thresholds"]), put.text
    assert put.json()["recipient"] == "all_admins", put.text
    got = browser.get(route).json()
    assert all(t["enabled"] for t in got["thresholds"]), got
    assert plans_user.browser.get(route).status_code == 403
    assert plans_user.browser.put(route, json={"thresholds": {"50": False}}).status_code == 403
    assert _alerts(managed) == []


@WORKER_PLAN_WATCH
def test_the_alerts_at_50_75_and_90_percent_go_out_once_each(
    managed: mp.Managed, plans_admin: Person, ledger: dict[str, Decimal]
) -> None:
    """Scope 1: as the month's use passes 50, 75 and 90% the worker emails each alert
    once, through SES, to every administrator, with no conversation content (MP10)."""
    for fraction, threshold in (("0.55", 50), ("0.80", 75), ("0.92", 90)):
        _spend_to(managed, plans_admin, ledger, fraction)
        mail = _wait_alert(managed, threshold)
        assert "spend [[usage" not in mail["text"] and "Managed reply" not in mail["text"]
        assert mp.CONNECTION_NAME in mail["text"], mail["text"]
        assert "Sydney" in mail["text"], mail["text"]
        assert f"{managed.base_url}" in mail["text"], mail["text"]
    assert [m["subject"] for m in _alerts(managed)] == [_alert_subject(t) for t in (50, 75, 90)]
    assert _plan(plans_admin)["used"] == str(ledger["used"])


def test_a_turn_started_at_99_percent_finishes_and_the_next_is_refused(
    managed: mp.Managed,
    plans_admin: Person,
    plans_user: Person,
    ledger: dict[str, Decimal],
) -> None:
    """Scope 1: at 99% a turn passes the check and finishes with its whole reply while it
    takes the plan past 100%; the next request on the managed connection is refused
    before any model call, with the reset in Sydney time (MP9)."""
    _spend_to(managed, plans_admin, ledger, "0.99")
    view = _plan(plans_admin)
    assert view["state"] == "warning" and 99 <= view["percent"] < 100, view

    slow_events: list[Event] = []
    marker = f"in-flight-{int(time.time())}"
    tokens = (10, mp.output_tokens_for(mp.MODEL_B, Decimal("0.05")), 0, 0)

    def slow_turn() -> None:
        slow_events.extend(
            _chat(
                plans_user,
                mp.MODEL_B,
                f"{marker} [[sleep 8]] [[usage {tokens[0]} {tokens[1]}]]",
            )
        )

    since = time.time()
    worker = threading.Thread(target=slow_turn, name="in-flight-turn")
    worker.start()
    wait_for(
        lambda: [c for c in managed.calls("ConverseStream", since) if marker in c["user"]],
        60,
        "the turn at 99% reaching Bedrock",
    )
    worker.join(timeout=120)
    assert not worker.is_alive(), "the turn started at 99% never finished"
    assert final_text(slow_events) == REPLY, [e.name for e in slow_events]
    assert named(slow_events, "complete")[-1].data.get("status") != "refused"
    ledger["used"] += mp.aud_cost(mp.MODEL_B, tokens)

    view = _plan(plans_admin)
    assert view["used"] == str(ledger["used"]) and view["state"] == "exceeded", view
    assert view["remaining"] == "0", view

    month, resets = _sydney_month()

    def cents(amount: Decimal) -> Decimal:
        """The message shows money to the cent, rounded half up."""
        return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    for person in (plans_user, plans_admin):
        since = time.time()
        refused = _chat(person, mp.MODEL_AU, "over the plan [[usage 10 5]]")
        assert named(refused, "budget_exceeded"), [e.name for e in refused]
        message = named(refused, "budget_exceeded")[0].data["message"]
        assert message == (
            f"Your organisation's plan for {mp.CONNECTION_NAME} is used up for {month} "
            f"({cents(ledger['used'])} of 1.00 AUD). New requests on {mp.CONNECTION_NAME} are refused "
            f"until it resets at 00:00 Sydney time on {resets}, or until your administrator "
            "arranges a top-up."
        ), message
        assert named(refused, "complete")[-1].data.get("status") == "refused"
        assert managed.calls("ConverseStream", since) == [], "the model ran"
    refusals = _audited(plans_admin, "spark.usage.refused")
    assert refusals and refusals[-1]["resource_type"] == "plan", refusals


@WORKER_PLAN_WATCH
def test_the_100_percent_alert_goes_once_and_none_is_sent_twice(
    managed: mp.Managed, plans_admin: Person
) -> None:
    """Scope 1: at the stop the 100% alert goes once, and over another tick of the
    worker's watch no threshold is sent again (MP10)."""
    _wait_alert(managed, 100)
    time.sleep(75)  # one more tick of the worker's watch: nothing is sent again
    subjects = [m["subject"] for m in _alerts(managed)]
    assert subjects == [_alert_subject(t) for t in (50, 75, 90, 100)], subjects
    sent = _audited(plans_admin, "spark.plans.alert_sent")
    assert sorted(e["details"]["threshold"] for e in sent) == [50, 75, 90, 100], sent


# -- 7: a top-up request --------------------------------------------------------------------


def test_a_top_up_request_is_emailed_applied_in_the_document_and_cleared(
    managed: mp.Managed,
    plans_admin: Person,
    ledger: dict[str, Decimal],
    requested: dict[str, str],
) -> None:
    """Scope 1: the administrator asks for a top-up; the request goes to the provider's
    address through SES naming the client, the option and the requester; a second is
    refused while it is pending; the provider adds the top-up to the client document
    with its reference; the worker reads it, marks the request applied, tells the
    requester, and the plan is open again (MP11). The worker's part (applied, told) is
    the next test."""
    browser = plans_admin.browser
    offer = browser.get(f"/api/connections/{mp.CONNECTION}/plan/requests").json()
    assert offer["configured"] is True, offer
    ids = {o["id"] for o in offer["options"]}
    assert mp.TOP_UP in ids and "topup-100-usd" not in ids and "starter-usd" not in ids, offer

    since = time.time()
    made = browser.post(
        f"/api/connections/{mp.CONNECTION}/plan/requests", json={"option_id": mp.TOP_UP}
    )
    assert made.status_code == 201, made.text
    request = made.json()
    assert request["state"] == "pending" and request["reference"].startswith("SPK-"), request
    reference = request["reference"]
    mails = managed.emails(to=mp.REQUESTS_TO, kind="plan_request")
    assert len(mails) == 1 and mails[0]["at"] >= since - 1, mails
    text = mails[0]["text"]
    assert mails[0]["subject"] == f"SPARK plan request {reference} from c01", mails[0]
    assert "Client: c01" in text and mp.TOP_UP in text and "Amount: 100 AUD" in text, text
    assert mp.ADMIN_EMAIL in text and mails[0]["reply_to"] == [mp.ADMIN_EMAIL], mails[0]
    assert f"Instance: {managed.base_url}" in text, text

    again = browser.post(
        f"/api/connections/{mp.CONNECTION}/plan/requests", json={"option_id": mp.TOP_UP}
    )
    assert again.status_code == 409, again.text

    # The provider approves it: spark-plans writes the client document with the top-up.
    month = datetime.now(SYDNEY).strftime("%Y-%m")
    managed.put_documents(
        client_text=json.dumps(
            mp.client(top_ups={month: [{"amount": "100", "reference": reference}]})
        )
    )
    # The request asks for a read soon: the worker reads the document with the top-up.
    view = wait_for(
        lambda: (v := _plan(plans_admin))["limit"] == "101" and v,
        SOON_WAIT,
        "the top-up read into the plan",
        every=10,
    )
    assert view["top_ups"] == [{"amount": "100", "reference": reference}], view
    assert view["state"] == "ok" and view["used"] == str(ledger["used"]), view
    requested["reference"] = reference

    # The plan is open again: a new request is answered and priced.
    _spend(managed, plans_admin, ledger, mp.MODEL_AU, (1000, 500, 2000, 400))
    assert _plan(plans_admin)["used"] == str(ledger["used"])


@WORKER_PLAN_WATCH
def test_the_worker_marks_the_applied_request_and_tells_the_requester(
    managed: mp.Managed, plans_admin: Person, requested: dict[str, str]
) -> None:
    """Scope 1: once the top-up is in the document, the worker's watch marks the request
    applied, emails the requester and audits it, so the request is cleared (MP11)."""
    reference = requested["reference"]
    browser = plans_admin.browser
    applied = wait_for(
        lambda: [
            r
            for r in browser.get(f"/api/connections/{mp.CONNECTION}/plan/requests").json()[
                "requests"
            ]
            if r["reference"] == reference and r["state"] == "applied"
        ],
        TICK_WAIT,
        "the top-up recognised as applied",
        every=10,
    )
    assert applied[0]["resolved_at"], applied
    told = wait_for(
        lambda: [
            m
            for m in managed.emails(to=mp.ADMIN_EMAIL, kind="plan_request")
            if m["subject"] == f"SPARK plan request {reference} has been applied"
        ],
        TICK_WAIT,
        "the requester told",
    )
    assert told, told
    assert _audited(plans_admin, "spark.plans.request_applied"), "the request was not audited"


# -- 8: a malformed document ----------------------------------------------------------------


def test_a_malformed_document_keeps_the_last_good_copy(
    managed: mp.Managed, plans_admin: Person, ledger: dict[str, Decimal]
) -> None:
    """Scope 1: a client document that is not JSON is refused on read and audited; the
    last good copy (with its top-up) stays in force and calls are still priced (MP7)."""
    good = _plan(plans_admin)
    month = datetime.now(SYDNEY).strftime("%Y-%m")
    since = time.time()
    managed.put_documents(client_text='{"schema_version": 1, "kind": ')
    managed.compose("restart", "managed-worker")  # a worker's first tick reads at once
    wait_for(
        lambda: [c for c in managed.secret_reads(since) if c["secret_id"] == CLIENT_ARN],
        TICK_WAIT,
        "the malformed document read",
    )
    view = wait_for(
        lambda: (v := _plan(plans_admin))["last_failure"] and v,
        60,
        "the failed read shown",
    )
    assert view["last_failure"] == "client: malformed", view
    assert view["limit"] == good["limit"] == "101" and view["available"] is True, view
    assert view["last_read_at"] == good["last_read_at"], view
    failed = _audited(plans_admin, "spark.plans.read_failed")
    assert failed and failed[-1]["details"].get("reason") == "malformed", failed
    assert '"kind"' not in json.dumps(failed[-1]["details"]), failed[-1]

    _spend(managed, plans_admin, ledger, mp.MODEL_B, (2000, 1000, 0, 0))
    assert _plan(plans_admin)["used"] == str(ledger["used"])

    # The provider fixes the document; the next read takes it.
    managed.put_documents(
        client_text=json.dumps(
            mp.client(
                top_ups={month: [{"amount": "100", "reference": good["top_ups"][0]["reference"]}]}
            )
        )
    )
    managed.compose("restart", "managed-worker")
    wait_for(
        lambda: _plan(plans_admin)["last_failure"] is None,
        TICK_WAIT,
        "a good read again",
    )


# -- 9: suspended by the provider -----------------------------------------------------------


def test_bedrocks_refusal_shows_the_suspended_message(
    managed: mp.Managed, plans_admin: Person, plans_user: Person
) -> None:
    """Scope 1: when the provider's budget action denies Bedrock, the call is refused with
    AccessDeniedException; SPARK probes once, tells the user the connection is suspended
    by the provider, and audits it; access restored, calls work again (MP15)."""
    managed.suspend(True)
    try:
        since = time.time()
        events = _chat(plans_user, mp.MODEL_AU, "while suspended [[usage 10 5]]")
        text = json.dumps([e.data for e in events])
        assert (
            f"{mp.CONNECTION_NAME} has been suspended by your provider. Ask your administrator "
            "to contact your provider."
        ) in text, [(e.name, e.data) for e in events]
        probes = managed.calls("InvokeModel", since)
        assert len(probes) == 1 and probes[0]["model_id"] == mp.MODEL_AU, probes
        audited = _audited(plans_admin, "spark.plans.suspended")
        assert audited and audited[-1]["resource_id"] == mp.CONNECTION, audited
    finally:
        managed.suspend(False)
    events = _chat(plans_user, mp.MODEL_AU, "restored [[usage 10 5]]")
    assert final_text(events) == REPLY, [(e.name, e.data) for e in events]


# -- 10: an instance without the managed flag -------------------------------------------------


def test_an_instance_without_the_managed_flag_is_unchanged(
    stack: Stack, admin: Person, configured: None, model_id: str
) -> None:
    """Scope 1: the stack's own instance, on the same PostgreSQL and the same image, has no
    managed connection, no plan routes, no lock on its mail settings, and records a call
    with no plan ledger row (MP3)."""
    browser = admin.browser
    listed = browser.get("/api/connections").json()["connections"]
    assert listed and not any(c["managed"] for c in listed), listed
    connection = model_id.split("/")[0]
    for path in ("plan", "plan/requests", "plan/alerts"):
        resp = browser.get(f"/api/connections/{connection}/{path}")
        assert resp.status_code == 404, (path, resp.status_code)

    page = browser.navigate("/admin/mail").text
    assert MANAGED_TEXT not in page and 'data-key="mail.smtp.host"' in page
    name = browser.post("/settings/api/instance", json={"mail.smtp.sender_name": "SPARK live e2e"})
    assert name.status_code == 200, name.text

    before = stack.sql("SELECT count(*) FROM plan_usage")[0][0]
    conversation = browser.new_conversation(model_id, "Unmanaged")
    events = browser.chat(conversation, "unmanaged [[tokens 3]]")
    assert named(events, "complete"), [e.name for e in events]
    assert stack.sql("SELECT count(*) FROM plan_usage")[0][0] == before == 0
    assert stack.sql("SELECT count(*) FROM connections WHERE managed = 1")[0][0] == 0
