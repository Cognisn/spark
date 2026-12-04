"""The skill_sharing revision: on the chain after ``plan_alerts_requests``, the three
tables (user skills, their files and their shares), a name unique per owner, one share
per grantee, the two roles, files and shares going with their skill, and the upgrade
and downgrade on both engines."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import psycopg
import pytest

from spark.db import migrate
from spark.mode import DatabaseSettings, Dialect

REVISION = "skill_sharing"
PREVIOUS = "plan_alerts_requests"
TABLES = ("user_skills", "user_skill_files", "skill_shares")

_SKILL = (
    "INSERT INTO user_skills (id, owner_guid, name, description, created_at, updated_at)"
    " VALUES (?, ?, ?, 'd', 't', 't')"
)
_FILE = "INSERT INTO user_skill_files (skill_id, path, content, size) VALUES (?, ?, ?, ?)"
_SHARE = (
    "INSERT INTO skill_shares (skill_id, grantee, role, shared_by, created_at)"
    " VALUES (?, ?, ?, 'o', 't')"
)


def test_revision_follows_plan_alerts_requests() -> None:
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
        conn.execute(_SKILL, (1, "ada", "report-writer"))
        conn.execute(_SKILL, (2, "grace", "report-writer"))  # unique per owner only
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_SKILL, (3, "ada", "report-writer"))
        conn.execute(_FILE, (1, "SKILL.md", b"---\n", 4))
        conn.execute(_FILE, (1, "templates/a.docx", b"PK\x03\x04\x00\x00", 6))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_FILE, (1, "SKILL.md", b"again", 5))
        conn.execute(_SHARE, (1, "*", "reader"))
        conn.execute(_SHARE, (1, "grace", "modifier"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_SHARE, (1, "grace", "reader"))  # one share per grantee
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_SHARE, (2, "ada", "owner"))  # reader or modifier only
        stored = conn.execute(
            "SELECT content FROM user_skill_files WHERE path = 'templates/a.docx'"
        ).fetchone()
        assert stored[0] == b"PK\x03\x04\x00\x00"
        conn.execute("DELETE FROM user_skills WHERE id = 1")
        assert conn.execute("SELECT COUNT(*) FROM user_skill_files").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM skill_shares").fetchone()[0] == 0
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
        conn.execute(pg(_SKILL), (1, "ada", "report-writer"))
        conn.execute(pg(_SKILL), (2, "grace", "report-writer"))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(pg(_SKILL), (3, "ada", "report-writer"))
        conn.execute(pg(_FILE), (1, "templates/a.docx", b"PK\x03\x04\x00\x00", 6))
        conn.execute(pg(_SHARE), (1, "grace", "modifier"))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(pg(_SHARE), (1, "grace", "reader"))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(pg(_SHARE), (2, "ada", "owner"))
        row = conn.execute("SELECT content FROM spark.user_skill_files").fetchone()
        assert row is not None and bytes(row[0]) == b"PK\x03\x04\x00\x00"
        conn.execute("DELETE FROM spark.user_skills WHERE id = 1")
        assert conn.execute("SELECT COUNT(*) FROM spark.user_skill_files").fetchone() == (0,)
        assert conn.execute("SELECT COUNT(*) FROM spark.skill_shares").fetchone() == (0,)
        # A new skill after explicit ids still gets an id of its own.
        conn.execute(
            "SELECT setval(pg_get_serial_sequence('spark.user_skills', 'id'),"
            " (SELECT MAX(id) FROM spark.user_skills))"
        )
        conn.execute(
            "INSERT INTO spark.user_skills (owner_guid, name, description, created_at,"
            " updated_at) VALUES ('ada', 'other', 'd', 't', 't')"
        )

    migrate.downgrade(settings, target=PREVIOUS)
    assert not exists()
