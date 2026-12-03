"""The managed_connection revision: after ``plan_rates``, the managed flag on connections
and the plan ledger, with its upgrade and downgrade on both engines."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import psycopg
import pytest

from spark.db import migrate
from spark.mode import DatabaseSettings, Dialect

REVISION = "managed_connection"
PREVIOUS = "plan_rates"

_CONNECTION = (
    "INSERT INTO connections (id, name, kind, settings, residency, enabled, created_at,"
    " updated_at) VALUES (?, 'n', 'bedrock', '{}', '{}', 1, 't', 't')"
)
_LEDGER = (
    "INSERT INTO plan_usage (call_id, client_id, plan_month, connection_id, model_id, region,"
    " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, status, currency,"
    " amount_micro, usd_micro, created_at) VALUES (?, 'c01', '2026-03', 'aws-bedrock', 'm',"
    " 'ap-southeast-2', 1, 1, 0, 0, ?, ?, 5, 4, 't')"
)


def test_revision_follows_plan_rates() -> None:
    script = migrate._scripts().get_revision(REVISION)
    assert script is not None
    assert script.down_revision == PREVIOUS


def test_on_the_chain_to_head() -> None:
    chain = migrate._scripts().walk_revisions(base="base", head=migrate.head())
    assert REVISION in {r.revision for r in chain}


def _shape(path: Path) -> tuple[bool, set[str]]:
    with sqlite3.connect(path) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        columns = {r[1] for r in conn.execute("PRAGMA table_info(connections)")}
    return "plan_usage" in tables, columns


def test_upgrade_and_downgrade_on_sqlite(tmp_path: Path) -> None:
    path = tmp_path / "spark.db"
    settings = DatabaseSettings(Dialect.SQLITE, sqlite_path=path)
    migrate.upgrade(settings, target=PREVIOUS)
    with sqlite3.connect(path) as conn:
        conn.execute(_CONNECTION, ("before",))
    ledger, columns = _shape(path)
    assert not ledger and "managed" not in columns

    migrate.upgrade(settings, target=REVISION)
    ledger, columns = _shape(path)
    assert ledger and "managed" in columns
    with sqlite3.connect(path) as conn:
        # A connection stored before the revision is not managed.
        assert conn.execute("SELECT managed FROM connections WHERE id = 'before'").fetchone() == (
            0,
        )
        conn.execute(_LEDGER, ("call-1", "priced", "AUD"))
        conn.execute(_LEDGER, ("call-2", "unpriced", None))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_LEDGER, ("call-1", "priced", "AUD"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_LEDGER, ("call-3", "pending", "AUD"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_LEDGER, ("call-4", "priced", "NZD"))

    migrate.downgrade(settings, target=PREVIOUS)
    ledger, columns = _shape(path)
    assert not ledger and "managed" not in columns


@pytest.mark.postgres
def test_upgrade_and_downgrade_on_postgresql(pg_url: str) -> None:
    settings = DatabaseSettings(Dialect.POSTGRESQL, url=pg_url)

    def shape() -> tuple[bool, bool]:
        with psycopg.connect(pg_url, autocommit=True) as conn:
            row = conn.execute("SELECT to_regclass('spark.plan_usage') IS NOT NULL").fetchone()
            column = conn.execute(
                "SELECT 1 FROM information_schema.columns WHERE table_schema = 'spark'"
                " AND table_name = 'connections' AND column_name = 'managed'"
            ).fetchone()
        return bool(row and row[0]), column is not None

    def pg(sql: str) -> str:
        sql = sql.replace("INTO plan_usage ", "INTO spark.plan_usage ")
        sql = sql.replace("INTO connections ", "INTO spark.connections ")
        return sql.replace("?", "%s")

    migrate.upgrade(settings, target=PREVIOUS)
    assert shape() == (False, False)
    migrate.upgrade(settings, target=REVISION)
    assert shape() == (True, True)
    with psycopg.connect(pg_url, autocommit=True) as conn:
        conn.execute(pg(_CONNECTION), ("before",))
        row = conn.execute("SELECT managed FROM spark.connections WHERE id = 'before'").fetchone()
        assert row == (0,)
        conn.execute(pg(_LEDGER), ("call-1", "priced", "AUD"))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(pg(_LEDGER), ("call-1", "priced", "AUD"))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(pg(_LEDGER), ("call-2", "pending", "AUD"))
        conn.execute("DELETE FROM spark.connections")

    migrate.downgrade(settings, target=PREVIOUS)
    assert shape() == (False, False)
