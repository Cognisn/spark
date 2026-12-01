"""The action_buttons revision: on the chain after ``project_cards``, the closed kinds
and classes at the database boundary, everything leaving with its conversation, and its
upgrade and downgrade on both engines."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import psycopg
import pytest

from spark.db import migrate
from spark.mode import DatabaseSettings, Dialect

REVISION = "action_buttons"
PREVIOUS = "project_cards"
TABLES = ("button_sets", "buttons", "button_clicks", "button_confirmations", "button_documents")

_SET = (
    "INSERT INTO button_sets (id, conversation_id, user_guid, created_at) VALUES (?, ?, 'ada', 't')"
)
_BUTTON = (
    "INSERT INTO buttons (id, set_id, conversation_id, position, kind, label, tool, tool_class,"
    " spec, created_at) VALUES (?, ?, ?, 0, ?, 'L', 'web_search', ?, '{}', 't')"
)
_CLICK = (
    "INSERT INTO button_clicks (conversation_id, button_id, user_guid, kind, outcome, summary,"
    " created_at) VALUES (?, ?, 'ada', ?, ?, '{}', 't')"
)
_CONFIRM = (
    "INSERT INTO button_confirmations (id, button_id, conversation_id, user_guid, count,"
    " created_at, expires_at) VALUES (?, ?, ?, 'ada', 2, 't', 't')"
)
_DOCUMENT = (
    "INSERT INTO button_documents (button_id, user_guid, conversation_id, link, file_id, card,"
    " updated_at) VALUES (?, 'ada', ?, 'https://k.example.com/d', 1, '{}', 't')"
)


def test_revision_follows_project_cards() -> None:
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
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO conversations (name, user_guid) VALUES ('a', 'ada')")
        conn.execute("INSERT INTO conversations (name, user_guid) VALUES ('b', 'ada')")
    assert not set(TABLES) & _tables(path)

    migrate.upgrade(settings, target=REVISION)
    assert set(TABLES) <= _tables(path)
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        for cid, sid in ((1, "s1"), (2, "s2")):
            conn.execute(_SET, (sid, cid))
            conn.execute(_BUTTON, (f"b{cid}", sid, cid, "toggle", "write"))
            conn.execute(_CLICK, (cid, f"b{cid}", "reply", "done"))
            conn.execute(_CONFIRM, (f"c{cid}", f"b{cid}", cid))
            conn.execute(_DOCUMENT, (f"b{cid}", cid))
        for bad in (("x1", "s1", 1, "link", "read"), ("x2", "s1", 1, "action", "unknown")):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(_BUTTON, bad)
        for bad in (("delete", "done"), ("action", "maybe")):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(_CLICK, (1, "b1", *bad))
        conn.execute("DELETE FROM conversations WHERE id = 1")
        for table in TABLES:
            count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            assert count == 1, table

    migrate.downgrade(settings, target=PREVIOUS)
    assert not set(TABLES) & _tables(path)
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT name FROM conversations").fetchall() == [("b",)]


# A migration chain run from base on a loaded machine can outlast the suite's 60 s: 600 s.
@pytest.mark.postgres
@pytest.mark.timeout(600)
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
        for table in sorted(TABLES, key=len, reverse=True):
            sql = sql.replace(f"INTO {table} ", f"INTO spark.{table} ")
        return sql.replace("?", "%s")

    migrate.upgrade(settings, target=PREVIOUS)
    assert not exists()
    migrate.upgrade(settings, target=REVISION)
    assert exists() == set(TABLES)
    with psycopg.connect(pg_url, autocommit=True) as conn:
        row = conn.execute(
            "INSERT INTO spark.conversations (name, user_guid) VALUES ('a', 'ada') RETURNING id"
        ).fetchone()
        assert row is not None
        cid = row[0]
        conn.execute(pg(_SET), ("s1", cid))
        conn.execute(pg(_BUTTON), ("b1", "s1", cid, "open", "read"))
        conn.execute(pg(_CLICK), (cid, "b1", "action", "refused"))
        conn.execute(pg(_CONFIRM), ("c1", "b1", cid))
        conn.execute(pg(_DOCUMENT), ("b1", cid))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(pg(_BUTTON), ("b2", "s1", cid, "link", "read"))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(pg(_BUTTON), ("b3", "s1", cid, "action", "unknown"))
        conn.execute("DELETE FROM spark.conversations WHERE id = %s", (cid,))
        for table in TABLES:
            assert conn.execute(f"SELECT COUNT(*) FROM spark.{table}").fetchone() == (0,)

    migrate.downgrade(settings, target=PREVIOUS)
    assert not exists()
