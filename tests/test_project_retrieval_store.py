"""Context search follows who may read the conversation, on both engines (question 106).

Index rows carry the guid of whoever sent the turn. A search returns the rows of the
conversations named that the caller may read (``READABLE_CONVERSATIONS``), whoever wrote
them, so a project sibling or a shared conversation started by someone else is found in
server mode as in personal mode; a conversation the caller may not read gives nothing.
SQLite and (marked postgres) PostgreSQL with pgvector.
"""

from __future__ import annotations

from spark.database import conversation_members, conversations
from spark.database import project_members as members_db
from spark.database import projects as projects_db
from spark.database.scope import Role
from spark.db import Database
from spark.index.vectors import CONTEXT, vector_store
from spark.projects.access import ProjectRole, ShareScope
from tests.test_vector_store import add_element, unit

ADA = "user-ada-example"
CORA = "user-cora-example"
PAT = "user-pat-example"
SAM = "user-sam-example"


async def found(db: Database, who: str, ids: list[int]) -> list[int]:
    store = vector_store(CONTEXT, db.dialect)
    hits = await store.search(db, who, unit(1), threshold=-1.0, where={"conversation_id": ids})
    return [int(h["id"]) for h in hits]


async def test_a_project_member_finds_what_another_person_wrote(spark_db: Database) -> None:
    plan = await projects_db.create_project(spark_db, ADA, "Plan")
    await members_db.share(
        spark_db, ADA, plan, CORA, ProjectRole.CONTRIBUTOR, ShareScope.ALL_CONVERSATIONS
    )
    await members_db.share(
        spark_db, ADA, plan, PAT, ProjectRole.CONTRIBUTOR, ShareScope.PROJECT_ONLY
    )
    adas = await conversations.create_conversation(spark_db, "Ada's", "m", ADA)
    await projects_db.place_conversation(spark_db, ADA, adas, plan)
    written = await add_element(spark_db, ADA, adas, "high water at noon", unit(1))
    # Cora reads the whole tree; Pat only his own; Sam nothing.
    assert await found(spark_db, CORA, [adas]) == [written]
    assert await found(spark_db, PAT, [adas]) == []
    assert await found(spark_db, SAM, [adas]) == []


async def test_a_shared_conversation_finds_every_participants_turns(spark_db: Database) -> None:
    adas = await conversations.create_conversation(spark_db, "Ada's", "m", ADA)
    await conversation_members.share(spark_db, ADA, adas, CORA, Role.CONTRIBUTOR)
    by_ada = await add_element(spark_db, ADA, adas, "from ada", unit(1))
    by_cora = await add_element(spark_db, CORA, adas, "from cora", unit(1, 0.2))
    assert await found(spark_db, ADA, [adas]) == [by_ada, by_cora]
    assert await found(spark_db, CORA, [adas]) == [by_ada, by_cora]
    await conversation_members.remove_member(spark_db, ADA, adas, CORA)
    assert await found(spark_db, CORA, [adas]) == []
