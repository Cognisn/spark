"""The mcp_user_tokens revision: on the chain after ``action_buttons``, one token row per
server and user, the closed sign-in outcomes, and its upgrade and downgrade on both
engines."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import psycopg
import pytest

from spark.db import migrate
from spark.mode import DatabaseSettings, Dialect

REVISION = "mcp_user_tokens"
PREVIOUS = "action_buttons"
TABLES = ("mcp_user_tokens", "mcp_sign_ins")

_TOKEN = (
    "INSERT INTO mcp_user_tokens (server_name, user_guid, key_id, nonce, ciphertext,"
    " created_at, refreshed_at) VALUES (?, ?, 'k1', 'bm9uY2U=', 'c2VhbGVk', 't', 't')"
)
_SIGN_IN = (
    "INSERT INTO mcp_sign_ins (binding, server_name, user_guid, replica, expires_at, outcome,"
    " created_at) VALUES (?, 'docs', 'ada', 'r1', 't', ?, 't')"
)


def test_revision_follows_action_buttons() -> None:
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
        conn.execute(_TOKEN, ("docs", "ada"))
        conn.execute(_TOKEN, ("docs", "bob"))
        conn.execute(_TOKEN, ("search", "ada"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_TOKEN, ("docs", "ada"))
        version = conn.execute(
            "SELECT version FROM mcp_user_tokens WHERE user_guid = 'bob'"
        ).fetchone()
        assert version == (1,)
        conn.execute(_SIGN_IN, ("b1", None))
        conn.execute(_SIGN_IN, ("b2", "signed_in"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_SIGN_IN, ("b3", "maybe"))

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
        conn.execute(pg(_TOKEN), ("docs", "ada"))
        conn.execute(pg(_TOKEN), ("docs", "bob"))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(pg(_TOKEN), ("docs", "ada"))
        conn.execute(pg(_SIGN_IN), ("b1", "failed"))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(pg(_SIGN_IN), ("b2", "maybe"))

    migrate.downgrade(settings, target=PREVIOUS)
    assert not exists()
