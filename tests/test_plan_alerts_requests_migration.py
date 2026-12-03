"""The plan_alerts_requests revision: on the chain after ``managed_connection``, the two
tables, one alert record per threshold, one pending request per connection, and its
upgrade and downgrade on both engines."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import psycopg
import pytest

from spark.db import migrate
from spark.mode import DatabaseSettings, Dialect

REVISION = "plan_alerts_requests"
PREVIOUS = "managed_connection"
TABLES = ("plan_alert_sent", "plan_requests")

_ALERT = (
    "INSERT INTO plan_alert_sent (connection_id, plan_month, threshold, state, sent_at)"
    " VALUES ('c', ?, ?, ?, 't')"
)
_REQUEST = (
    "INSERT INTO plan_requests (id, connection_id, reference, option_id, option_kind,"
    " option_name, currency, option_amount, plan_month, effective_month, total_at_request,"
    " requested_by, state, created_at) VALUES (?, ?, ?, 'o', ?, 'n', ?, '100', '2026-11',"
    " '2026-11', '50', 'g', ?, 't')"
)


def _bad_insert_sqlite(conn: sqlite3.Connection, sql: str, args: tuple[object, ...]) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(sql, args)


def test_revision_follows_managed_connection() -> None:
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
        conn.execute(_ALERT, ("2026-11", 50, "sent"))
        conn.execute(_ALERT, ("2026-11", 75, "failed"))
        conn.execute(_ALERT, ("2026-12", 50, "covered"))
        _bad_insert_sqlite(conn, _ALERT, ("2026-11", 50, "sent"))  # once per month
        _bad_insert_sqlite(conn, _ALERT, ("2026-11", 60, "sent"))  # a real threshold
        _bad_insert_sqlite(conn, _ALERT, ("2026-11", 90, "lost"))  # a real state
        conn.execute(_REQUEST, ("a", "c", "SPK-1", "top_up", "AUD", "pending"))
        conn.execute(_REQUEST, ("b", "c", "SPK-2", "plan", "USD", "cancelled"))
        conn.execute(_REQUEST, ("d", "c", "SPK-3", "plan", "USD", "cancelled"))
        conn.execute(_REQUEST, ("e", "other", "SPK-4", "plan", "USD", "pending"))
        _bad_insert_sqlite(conn, _REQUEST, ("f", "c", "SPK-5", "plan", "USD", "pending"))
        _bad_insert_sqlite(conn, _REQUEST, ("g", "x", "SPK-1", "plan", "USD", "applied"))
        _bad_insert_sqlite(conn, _REQUEST, ("h", "x", "SPK-6", "swap", "USD", "applied"))
        _bad_insert_sqlite(conn, _REQUEST, ("i", "x", "SPK-7", "plan", "NZD", "applied"))
        _bad_insert_sqlite(conn, _REQUEST, ("j", "x", "SPK-8", "plan", "USD", "done"))

    migrate.downgrade(settings, target=PREVIOUS)
    assert not set(TABLES) & _tables(path)
    migrate.upgrade(settings, target=REVISION)
    assert set(TABLES) <= _tables(path)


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
        alert, request = pg(_ALERT), pg(_REQUEST)
        conn.execute(alert, ("2026-11", 50, "sent"))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(alert, ("2026-11", 50, "sent"))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(alert, ("2026-11", 60, "sent"))
        conn.execute(request, ("a", "c", "SPK-1", "top_up", "AUD", "pending"))
        conn.execute(request, ("b", "c", "SPK-2", "plan", "USD", "cancelled"))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(request, ("f", "c", "SPK-5", "plan", "USD", "pending"))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(request, ("g", "x", "SPK-1", "plan", "USD", "applied"))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(request, ("h", "x", "SPK-6", "swap", "USD", "applied"))

    migrate.downgrade(settings, target=PREVIOUS)
    assert not exists()
