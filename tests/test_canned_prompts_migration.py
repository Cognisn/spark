"""The canned_prompts revision: on the chain after ``skill_sharing``, the three tables
(folders, prompts and their shares), System rows with no owner, the shipped examples,
one share per grantee, the two roles, shares going with their prompt, and the upgrade
and downgrade on both engines."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import psycopg
import pytest

from spark.db import migrate
from spark.mode import DatabaseSettings, Dialect

REVISION = "canned_prompts"
PREVIOUS = "skill_sharing"
TABLES = ("canned_prompt_folders", "canned_prompts", "canned_prompt_shares")

_PROMPT = (
    "INSERT INTO canned_prompts (id, owner_guid, folder_id, title, instructions,"
    " created_at, updated_at) VALUES (?, ?, NULL, ?, 'Do it.', 't', 't')"
)
_SHARE = (
    "INSERT INTO canned_prompt_shares (prompt_id, grantee, role, shared_by, created_at)"
    " VALUES (?, ?, ?, 'o', 't')"
)


def test_revision_follows_skill_sharing() -> None:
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
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        # The shipped examples: System rows (no owner) in the System folder "Examples".
        folders = conn.execute(
            "SELECT id, name, owner_guid, parent_id FROM canned_prompt_folders"
        ).fetchall()
        assert [(f[1], f[2], f[3]) for f in folders] == [("Examples", None, None)]
        examples = conn.execute(
            "SELECT owner_guid, folder_id, title, instructions FROM canned_prompts"
        ).fetchall()
        assert len(examples) == 3
        assert all(e[0] is None and e[1] == folders[0][0] and e[2] and e[3] for e in examples)
        assert not any("—" in e[3] or "–" in e[3] for e in examples)

        conn.execute(_PROMPT, (100, "ada", "Summarise"))
        conn.execute(_SHARE, (100, "*", "reader"))
        conn.execute(_SHARE, (100, "grace", "modifier"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_SHARE, (100, "grace", "reader"))  # one share per grantee
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_SHARE, (100, "rita", "owner"))  # reader or modifier only
        conn.execute("DELETE FROM canned_prompts WHERE id = 100")
        assert conn.execute("SELECT COUNT(*) FROM canned_prompt_shares").fetchone()[0] == 0
        conn.commit()
    finally:
        conn.close()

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
        row = conn.execute(
            "SELECT COUNT(*) FROM spark.canned_prompts WHERE owner_guid IS NULL"
        ).fetchone()
        assert row == (3,)
        conn.execute(pg(_PROMPT), (100, "ada", "Summarise"))
        conn.execute(pg(_SHARE), (100, "grace", "modifier"))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(pg(_SHARE), (100, "grace", "reader"))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(pg(_SHARE), (100, "rita", "owner"))
        conn.execute("DELETE FROM spark.canned_prompts WHERE id = 100")
        assert conn.execute("SELECT COUNT(*) FROM spark.canned_prompt_shares").fetchone() == (0,)
        # A new prompt after the examples gets an id of its own.
        conn.execute(
            "INSERT INTO spark.canned_prompts (owner_guid, title, instructions, created_at,"
            " updated_at) VALUES ('ada', 'other', 'x', 't', 't')"
        )

    migrate.downgrade(settings, target=PREVIOUS)
    assert not exists()
