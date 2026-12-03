"""Server mode: the worker's plan watch reads the instance settings (Q141, MP10, MP11).

``spark worker`` registers :class:`spark.plans.alerts.PlanWatch` without a getter, so the
watch reads the process's settings accessor, and so does the mail transport it sends
through. Here the worker's own start-up (:func:`spark.worker._serve`) runs a real worker
on a PostgreSQL clone at head, with the settings in the database as the Plan dialog and
the settings page leave them and nothing passed by the test: an alert that crosses its
threshold is sent once, an applied top-up request is recognised and cleared, a change
saved elsewhere reaches the active worker through the settings listener, and a key the
deployment locks is read from the deployment, never the database.

The mail transport is the SMTP transport the instance settings choose, with only its
delivery replaced by a recording one. The scheduled actions are another test's concern.
Synthetic data only.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from warden.audit import set_recorder

from spark import mode, worker
from spark.database import plan_requests as requests_repo
from spark.db import Database
from spark.identity import mail as identity_mail
from spark.identity.permissions import ADMINISTRATOR
from spark.identity.runtime import IdentityRuntime
from spark.instance_settings import accessor, locks
from spark.instance_settings import repository as settings_repo
from spark.mode import DatabaseSettings, Dialect, Mode, RuntimeSettings
from spark.plans import alerts, months, requests
from spark.plans.alerts import Person, WardenDirectory
from tests import plans_helpers as ph
from tests.plan_alert_helpers import (
    MANAGED,
    MILLION,
    Recorder,
    getter,
    setup,
    store_documents,
    use,
)
from tests.test_identity_runtime import Konfig
from tests.test_instance_settings_web import MemorySecrets

pytestmark = pytest.mark.postgres

PUBLIC = "https://spark.example.com"
ADMIN = "plans-admin@example.com"
MAIL_HOST = "mail.example.org"
DEPLOYMENT_MAIL_HOST = "smtp.example.com"
TOP_UP = "topup-100-aud"
#: How long the worker may take to act (it ticks every fraction of a second here).
WAIT = 30.0


@pytest.fixture
def server_db(pg_server: str, _pg_template: str) -> Iterator[DatabaseSettings]:
    base, _, _ = pg_server.rpartition("/")
    name = f"t_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(pg_server, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}" TEMPLATE "{_pg_template}"')
    try:
        yield DatabaseSettings(Dialect.POSTGRESQL, url=f"{base}/{name}")
    finally:
        with psycopg.connect(pg_server, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture(autouse=True)
def clean_process(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """No registrations, settings source, locks or mode leak in or out of a test."""
    worker.clear_registrations()
    accessor.reset()
    locks.reset()
    previous = set_recorder(None)
    monkeypatch.setattr("spark.core.application._get_data_path", lambda: tmp_path)
    # Each check every fraction of a second, so "only once" spans several ticks.
    monkeypatch.setattr(alerts, "TICK_SECONDS", 0.2)
    monkeypatch.setattr(worker, "_wait_for_bootstrap", _bootstrapped)
    yield
    worker.clear_registrations()
    accessor.reset()
    locks.reset()
    mode.reset()
    set_recorder(previous)


@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    """The SMTP transport the instance settings choose, delivering to a recorder."""
    recorder = Recorder()
    chosen: list[Any] = []

    def transport(settings: identity_mail.SmtpSettings) -> Recorder:
        chosen.append(settings)
        return recorder

    monkeypatch.setattr(identity_mail, "SmtpTransport", transport)
    recorder.chosen = chosen  # type: ignore[attr-defined]
    return recorder


async def _bootstrapped(runtime: Any, app: Any) -> None:
    """Stands in for the worker's wait for ``spark bootstrap`` (tests/test_bootstrap.py)."""
    return


class App:
    def __init__(self, settings: Konfig) -> None:
        self.settings = settings
        self.secrets = MemorySecrets()


def _konfig(**extra: Any) -> Konfig:
    values: dict[str, Any] = {
        "server": {"public_base_url": PUBLIC},
        "warden": {},
        "plans": {
            "client_id": ph.CLIENT_ID,
            "requests": {"to_address": "plans@example.net"},
        },
        "worker": {"standby_seconds": 0.1, "check_seconds": 0.1},
    }
    for dotted, value in extra.items():
        node = values
        *parents, leaf = dotted.split("__")
        for part in parents:
            node = node.setdefault(part, {})
        node[leaf] = value
    return Konfig(values)


async def _with_database(
    settings: DatabaseSettings, body: Callable[[Database], Awaitable[Any]]
) -> Any:
    database = await Database.open(settings)
    try:
        return await body(database)
    finally:
        await database.close()


async def _administrator(database: Database, settings: Konfig) -> Person:
    """One active warden administrator, as the plan watch's directory lists them."""
    runtime = await IdentityRuntime.start(database, settings, MemorySecrets())
    try:
        user = await runtime.identity.users.create(ADMIN, actor="test")
        await runtime.identity.roles.assign(user.id, ADMINISTRATOR, actor="test")
    finally:
        runtime.close()
    [admin] = await WardenDirectory(database).administrators()
    return admin


async def _save(database: Database, **values: Any) -> None:
    """Instance settings saved as the settings page saves them (keys with ``__`` for dots)."""
    for key, value in values.items():
        await settings_repo.save_instance(database, key.replace("__", "."), value, actor="test")


def _serve(
    server_db: DatabaseSettings,
    settings: Konfig,
    until: Callable[[Database], Awaitable[bool]],
) -> bool:
    """Run ``spark worker``'s start-up and serve until ``until`` holds (or the wait ends)."""
    done: list[bool] = []

    class StoppingWorker(worker.Worker):
        def __init__(self, database: DatabaseSettings, **kwargs: Any) -> None:
            # The scheduled actions need the whole application (tests/test_worker_actions.py).
            kwargs["services"] = [s for s in kwargs["services"] if s.name != "scheduled-actions"]
            super().__init__(database, **kwargs)

        async def run(self, stop: asyncio.Event) -> None:
            async def watch() -> None:
                deadline = asyncio.get_running_loop().time() + WAIT
                async with _Opened(server_db) as database:
                    while asyncio.get_running_loop().time() < deadline:
                        if await until(database):
                            done.append(True)
                            break
                        await asyncio.sleep(0.1)
                stop.set()

            watcher = asyncio.create_task(watch())
            try:
                await super().run(stop)
            finally:
                watcher.cancel()

    def with_app(body: Any) -> tuple[Any, Any]:
        return None, asyncio.run(body(App(settings)))

    original = (worker.Worker, worker._with_app)
    worker.Worker, worker._with_app = StoppingWorker, with_app  # type: ignore[misc]
    try:
        worker._serve(RuntimeSettings(Mode.SERVER, server_db))
    finally:
        worker.Worker, worker._with_app = original  # type: ignore[misc]
    return bool(done)


class _Opened:
    def __init__(self, settings: DatabaseSettings) -> None:
        self._settings = settings
        self._database: Database | None = None

    async def __aenter__(self) -> Database:
        self._database = await Database.open(self._settings)
        return self._database

    async def __aexit__(self, *exc: object) -> None:
        assert self._database is not None
        await self._database.close()


class TestThePlanWatchReadsTheInstanceSettings:
    def test_an_alert_is_sent_once_and_an_applied_request_is_cleared(
        self, server_db: DatabaseSettings, outbox: Recorder
    ) -> None:
        mode.configure(RuntimeSettings(Mode.SERVER, server_db))
        settings = _konfig()
        now = datetime.now(UTC)
        month = months.plan_month(now)

        async def arrange(database: Database) -> str:
            await setup(database)
            admin = await _administrator(database, settings)
            # The 50% alert is off unless the instance settings switch it on (MP10).
            await _save(
                database,
                plans__alerts__50__enabled=True,
                plans__alerts__recipients="all_admins",
                mail__smtp__host=MAIL_HOST,
            )
            made = await requests.submit(
                database,
                connection_id=ph.CONNECTION_ID if hasattr(ph, "CONNECTION_ID") else "aws-bedrock",
                option_id=TOP_UP,
                requester=admin,
                get=getter(),
                transport=Recorder(),
                now=now,
            )
            # Cognisn applies it: the client document carries a top-up with its reference.
            await store_documents(
                database,
                top_ups={month: [{"amount": "5", "reference": made.reference}]},
            )
            # 7 million tokens: 33.08 of 52.25 AUD, past 50% and short of 75%.
            await use(database, 7 * MILLION, at=now)
            return made.reference

        reference = asyncio.run(_with_database(server_db, arrange))

        async def settled(database: Database) -> bool:
            [row] = await requests_repo.list_for(database, MANAGED)
            return row.state == "applied" and bool(outbox.messages("plan_alert"))

        assert _serve(server_db, settings, settled), outbox.sent
        alerts_sent = outbox.messages("plan_alert")
        assert len(alerts_sent) == 1 and "50%" in alerts_sent[0].subject
        assert outbox.to("plan_alert") == [ADMIN]
        [told] = outbox.messages("plan_request")
        assert reference in told.subject and "applied" in told.subject
        assert outbox.to("plan_request") == [ADMIN]
        # The transport is the one the instance settings name.
        assert {s.host for s in outbox.chosen} == {MAIL_HOST}  # type: ignore[attr-defined]

    def test_a_change_saved_elsewhere_reaches_the_active_worker(
        self, server_db: DatabaseSettings, outbox: Recorder
    ) -> None:
        mode.configure(RuntimeSettings(Mode.SERVER, server_db))
        settings = _konfig()
        now = datetime.now(UTC)

        async def arrange(database: Database) -> None:
            await setup(database)
            await _administrator(database, settings)
            await _save(database, mail__smtp__host=MAIL_HOST)
            await use(database, 4 * MILLION, at=now)  # 40%: nothing crossed yet

        asyncio.run(_with_database(server_db, arrange))
        phase: list[str] = []

        async def later(database: Database) -> bool:
            if not phase:
                # Wait for the active worker's settings, then switch the 50% alert on
                # from this connection, as the Plan dialog of a web replica would.
                try:
                    accessor.current()
                except RuntimeError:
                    return False
                await _save(database, plans__alerts__50__enabled=True)
                phase.append("saved")
                return False
            if phase == ["saved"]:
                if accessor.get("plans.alerts.50.enabled") is not True:
                    return False
                await use(database, 1 * MILLION, at=now)  # 50%
                phase.append("crossed")
                return False
            return bool(outbox.messages("plan_alert"))

        assert _serve(server_db, settings, later), (phase, outbox.sent)
        [sent] = outbox.messages("plan_alert")
        assert "50%" in sent.subject

    def test_a_key_the_deployment_locks_is_read_from_the_deployment(
        self, server_db: DatabaseSettings, outbox: Recorder
    ) -> None:
        mode.configure(RuntimeSettings(Mode.SERVER, server_db))
        settings = _konfig(
            deployment__locked_keys=["mail.smtp.host"],
            mail__smtp__host=DEPLOYMENT_MAIL_HOST,
        )
        now = datetime.now(UTC)

        async def arrange(database: Database) -> None:
            await setup(database)
            await _administrator(database, settings)
            # A row left from before the lock: the deployment's value wins.
            await _save(database, mail__smtp__host=MAIL_HOST)
            await use(database, 8 * MILLION, at=now)  # 80%: the 75% alert

        asyncio.run(_with_database(server_db, arrange))

        async def sent(database: Database) -> bool:
            return bool(outbox.messages("plan_alert"))

        assert _serve(server_db, settings, sent), outbox.sent
        [alert] = outbox.messages("plan_alert")
        assert "75%" in alert.subject
        assert {s.host for s in outbox.chosen} == {DEPLOYMENT_MAIL_HOST}  # type: ignore[attr-defined]
