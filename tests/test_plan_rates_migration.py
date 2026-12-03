"""The plan_rates revision: on the chain after ``mcp_user_tokens``, the four plan tables,
one lock per client and month, and its upgrade and downgrade on both engines."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import psycopg
import pytest

from spark.db import migrate
from spark.mode import DatabaseSettings, Dialect

REVISION = "plan_rates"
PREVIOUS = "mcp_user_tokens"
TABLES = ("plan_documents", "plan_month_locks", "plan_state", "plan_reports")

_LOCK = (
    "INSERT INTO plan_month_locks (client_id, plan_month, currency, plan_amount, rates,"
    " rates_version, client_version, locked_at) VALUES (?, ?, ?, '500', '{}', 'r', 'c', 't')"
)
_DOC = (
    "INSERT INTO plan_documents (kind, slot, client_id, document, version_id, sha256,"
    " effective_from, read_at) VALUES (?, ?, '', '{}', 'v', 's', '2026-01-01', 't')"
)


def test_revision_follows_mcp_user_tokens() -> None:
    script = migrate._scripts().get_revision(REVISION)
    assert script is not None
    assert script.down_revision == PREVIOUS


def test_on_the_chain_to_head() -> None:
    chain = migrate._scripts().walk_revisions(base="base", head=migrate.head())
    assert REVISION in {r.revision for r in chain}


def _tables(path: Path) -> set[str]:
    with sqlite3.connect(path) as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {r[0] for r in rows}


def test_upgrade_and_downgrade_on_sqlite(tmp_path: Path) -> None:
    path = tmp_path / "spark.db"
    settings = DatabaseSettings(Dialect.SQLITE, sqlite_path=path)
    migrate.upgrade(settings, target=PREVIOUS)
    assert not set(TABLES) & _tables(path)

    migrate.upgrade(settings, target=REVISION)
    assert set(TABLES) <= _tables(path)
    with sqlite3.connect(path) as conn:
        conn.execute(_LOCK, ("c01", "2026-03", "AUD"))
        conn.execute(_LOCK, ("c01", "2026-04", "USD"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_LOCK, ("c01", "2026-03", "AUD"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_LOCK, ("c01", "2026-05", "NZD"))
        conn.execute(_DOC, ("rates", "current"))
        conn.execute(_DOC, ("rates", "pending"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_DOC, ("rates", "current"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_DOC, ("rates", "draft"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_DOC, ("other", "current"))

    migrate.downgrade(settings, target=PREVIOUS)
    assert not set(TABLES) & _tables(path)


@pytest.mark.postgres
def test_upgrade_and_downgrade_on_postgresql(pg_url: str) -> None:
    settings = DatabaseSettings(Dialect.POSTGRESQL, url=pg_url)

    def exists() -> set[str]:
        found: set[str] = set()
        with psycopg.connect(pg_url, autocommit=True) as conn:
            for table in TABLES:
                row = conn.execute(f"SELECT to_regclass('spark.{table}') IS NOT NULL").fetchone()
                if row and row[0]:
                    found.add(table)
        return found

    def pg(sql: str) -> str:
        for table in TABLES:
            sql = sql.replace(f"INTO {table} ", f"INTO spark.{table} ")
        return sql.replace("?", "%s")

    migrate.upgrade(settings, target=PREVIOUS)
    assert not exists()
    migrate.upgrade(settings, target=REVISION)
    assert exists() == set(TABLES)
    with psycopg.connect(pg_url, autocommit=True) as conn:
        conn.execute(pg(_LOCK), ("c01", "2026-03", "AUD"))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(pg(_LOCK), ("c01", "2026-03", "USD"))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(pg(_LOCK), ("c01", "2026-06", "NZD"))
        conn.execute(pg(_DOC), ("client", "current"))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(pg(_DOC), ("client", "draft"))

    migrate.downgrade(settings, target=PREVIOUS)
    assert not exists()
