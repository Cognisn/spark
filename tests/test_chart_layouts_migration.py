"""The chart_layouts revision: on the chain after ``canned_prompts``, one table of each
user's layout of a chart (one row per user and chart), going with its chart, and the
upgrade and downgrade on both engines."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import psycopg
import pytest

from spark.db import migrate
from spark.mode import DatabaseSettings, Dialect

REVISION = "chart_layouts"
PREVIOUS = "canned_prompts"

_FILE = (
    "INSERT INTO user_files (id, user_guid, storage_key, filename, size_bytes, kind, title)"
    " VALUES (?, 'ada', ?, 'c.json', 1, 'chart', 'C')"
)
_LAYOUT = (
    "INSERT INTO chart_layouts (user_guid, file_id, locked, positions, updated_at)"
    " VALUES (?, ?, ?, '{}', 't')"
)


def test_revision_follows_canned_prompts() -> None:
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
    assert "chart_layouts" not in _tables(path)

    migrate.upgrade(settings, target=REVISION)
    assert "chart_layouts" in _tables(path)
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(_FILE, (7, "charts/c"))
        conn.execute(_LAYOUT, ("ada", 7, 1))
        conn.execute(_LAYOUT, ("cora", 7, 0))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_LAYOUT, ("ada", 7, 0))  # one layout per user and chart
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_LAYOUT, ("ada", 999, 0))  # only for a recorded file
        conn.execute("DELETE FROM user_files WHERE id = 7")
        assert conn.execute("SELECT COUNT(*) FROM chart_layouts").fetchone()[0] == 0
        conn.commit()
    finally:
        conn.close()

    migrate.downgrade(settings, target=PREVIOUS)
    assert "chart_layouts" not in _tables(path)
    migrate.upgrade(settings, target=REVISION)
    assert "chart_layouts" in _tables(path)


@pytest.mark.postgres
def test_upgrade_and_downgrade_on_postgresql(pg_url: str) -> None:
    settings = DatabaseSettings(Dialect.POSTGRESQL, url=pg_url)

    def exists() -> bool:
        with psycopg.connect(pg_url, autocommit=True) as conn:
            row = conn.execute("SELECT to_regclass('spark.chart_layouts') IS NOT NULL").fetchone()
        return bool(row and row[0])

    def pg(sql: str) -> str:
        sql = sql.replace("INTO user_files ", "INTO spark.user_files ")
        return sql.replace("INTO chart_layouts ", "INTO spark.chart_layouts ").replace("?", "%s")

    migrate.upgrade(settings, target=PREVIOUS)
    assert not exists()
    migrate.upgrade(settings, target=REVISION)
    assert exists()
    with psycopg.connect(pg_url, autocommit=True) as conn:
        conn.execute(pg(_FILE), (7, "charts/c"))
        conn.execute(pg(_LAYOUT), ("ada", 7, 1))
        conn.execute(pg(_LAYOUT), ("cora", 7, 0))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(pg(_LAYOUT), ("ada", 7, 0))
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute(pg(_LAYOUT), ("ada", 999, 0))
        conn.execute("DELETE FROM spark.user_files WHERE id = 7")
        assert conn.execute("SELECT COUNT(*) FROM spark.chart_layouts").fetchone() == (0,)

    migrate.downgrade(settings, target=PREVIOUS)
    assert not exists()
    migrate.upgrade(settings, target=REVISION)
    assert exists()
