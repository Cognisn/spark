"""Bootstrap stores no instance setting the deployment has locked (wave 45, question 134 (f)).

``spark bootstrap`` fills in the start-up mail values while the database holds no
transport. A key the deployment owns (``deployment.locked_keys``) is read from the
start-up configuration whatever the database holds, so bootstrap writes no row for
it; an unlocked key is stored as before. On SQLite and PostgreSQL.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from spark.bootstrap import run
from spark.identity import audit
from spark.identity import mail as identity_mail
from spark.instance_settings import locks
from tests.test_identity_runtime import Konfig


@pytest.fixture
def locked() -> Iterator[None]:
    locks.configure({identity_mail.HOST, identity_mail.SENDER_ADDRESS})
    try:
        yield
    finally:
        locks.reset()


@pytest.fixture(autouse=True)
def quiet_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    async def emit(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(audit, "emit", emit)


SEED = {
    identity_mail.HOST: "smtp.example.com",
    identity_mail.SENDER_ADDRESS: "noreply@example.com",
    identity_mail.PORT: 2525,
}


async def _stored(db: Any) -> set[str]:
    rows = await db.fetch_all("SELECT key FROM instance_settings WHERE key LIKE 'mail.%'")
    return {str(r["key"]) for r in rows}


async def test_a_locked_mail_key_is_not_stored(
    spark_db: Any, locked: None, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="spark.bootstrap.run")
    seeded = await run._seed_mail(spark_db, Konfig({}), SEED)
    assert seeded == (identity_mail.PORT,)
    assert await _stored(spark_db) == {identity_mail.PORT}
    assert identity_mail.HOST in caplog.text
    assert "smtp.example.com" not in caplog.text


async def test_unlocked_keys_are_stored_as_before(spark_db: Any) -> None:
    seeded = await run._seed_mail(spark_db, Konfig({}), SEED)
    assert set(seeded) == set(SEED)
    assert await _stored(spark_db) == set(SEED)


async def test_every_key_locked_stores_nothing(spark_db: Any) -> None:
    locks.configure(set(SEED))
    try:
        assert await run._seed_mail(spark_db, Konfig({}), SEED) == ()
    finally:
        locks.reset()
    assert await _stored(spark_db) == set()
