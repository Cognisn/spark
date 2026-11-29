"""Knowledge graph scopes of a project conversation (question 106, part d).

A conversation in a project also sees the local graphs of the project's other
conversations, but only those its sender started (graphs are personal) and only while
the conversation is not shared (no graph context reaches what others read). The sibling
set is :mod:`spark.projects.siblings`'s; when it cannot be decided there are none.
SQLite and (marked postgres) PostgreSQL.
"""

from __future__ import annotations

from typing import Any

import pytest

from spark.database import conversations
from spark.database import project_members as members_db
from spark.database import projects as projects_db
from spark.db import Database
from spark.knowledge import store
from spark.knowledge.resolve import available_scopes
from spark.projects.access import ProjectRole, ShareScope

ADA = "user-ada-example"
PAT = "user-pat-example"
CORA = "user-cora-example"


async def _conv(db: Database, who: str, project_id: int | None, name: str = "c") -> int:
    cid = await conversations.create_conversation(db, name, "m", who)
    await db.execute("UPDATE conversations SET kg_local_enabled = ? WHERE id = ?", (True, cid))
    if project_id is not None:
        await projects_db.place_conversation(db, who, cid, project_id)
    return cid


async def _seed(db: Database, scope: str, who: str) -> None:
    await store.upsert_node(db, scope, f"seed-{scope}-{who}", "concept", "", None, who)


async def test_the_senders_sibling_graphs_join(spark_db: Database) -> None:
    top = await projects_db.create_project(spark_db, ADA, "Plan")
    low = await projects_db.create_project(spark_db, ADA, "Detail", parent_id=top)
    a = await _conv(spark_db, ADA, top)
    b = await _conv(spark_db, ADA, low)
    loose = await _conv(spark_db, ADA, None)
    for cid in (a, b, loose):
        await _seed(spark_db, f"conv:{cid}", ADA)
    scopes = await available_scopes(spark_db, a, ADA)
    assert scopes == [f"conv:{a}", f"conv:{b}"]
    assert f"conv:{loose}" not in await available_scopes(spark_db, b, ADA)


async def test_none_while_shared(spark_db: Database) -> None:
    top = await projects_db.create_project(spark_db, ADA, "Plan")
    a = await _conv(spark_db, ADA, top)
    b = await _conv(spark_db, ADA, top)
    await _seed(spark_db, f"conv:{b}", ADA)
    assert f"conv:{b}" in await available_scopes(spark_db, a, ADA)
    await members_db.share(
        spark_db, ADA, top, CORA, ProjectRole.VIEWER, ShareScope.ALL_CONVERSATIONS
    )
    assert f"conv:{b}" not in await available_scopes(spark_db, a, ADA)


async def test_only_conversations_the_sender_started(spark_db: Database) -> None:
    quiet = await projects_db.create_project(spark_db, ADA, "Quiet")
    await members_db.share(
        spark_db, ADA, quiet, PAT, ProjectRole.CONTRIBUTOR, ShareScope.PROJECT_ONLY
    )
    a = await _conv(spark_db, ADA, quiet)
    p = await _conv(spark_db, PAT, quiet)
    # Ada alone reads her conversation, and she reads Pat's: a sibling, but not hers, so
    # its graph scope stays out even where nodes under her name exist for it.
    await _seed(spark_db, f"conv:{p}", ADA)
    assert f"conv:{p}" not in await available_scopes(spark_db, a, ADA)


async def test_no_sibling_scopes_when_the_set_cannot_be_decided(
    spark_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    import spark.projects.siblings as siblings

    async def broken(*_: Any, **__: Any) -> list[dict[str, Any]]:
        raise RuntimeError("access check failed")

    top = await projects_db.create_project(spark_db, ADA, "Plan")
    a = await _conv(spark_db, ADA, top)
    b = await _conv(spark_db, ADA, top)
    await _seed(spark_db, f"conv:{a}", ADA)
    await _seed(spark_db, f"conv:{b}", ADA)
    await _seed(spark_db, "global", ADA)
    monkeypatch.setattr(siblings, "sibling_conversations", broken)
    assert await available_scopes(spark_db, a, ADA) == [f"conv:{a}", "global"]
