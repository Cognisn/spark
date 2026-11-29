"""Links and projects (question 106, part e): a project conversation already draws on the
rest of its project, so links are offered, and made, only to conversations outside its
project tree. Links made before stay and keep working. SQLite and (marked postgres)
PostgreSQL."""

from __future__ import annotations

from spark.database import conversation_links, conversations
from spark.database import projects as projects_db
from spark.db import Database

ADA = "user-ada-example"


async def _conv(db: Database, name: str, project_id: int | None) -> int:
    cid = await conversations.create_conversation(db, name, "m", ADA)
    if project_id is not None:
        await projects_db.place_conversation(db, ADA, cid, project_id)
    return cid


async def world(db: Database) -> dict[str, int]:
    top = await projects_db.create_project(db, ADA, "Plan")
    low = await projects_db.create_project(db, ADA, "Detail", parent_id=top)
    other = await projects_db.create_project(db, ADA, "Other")
    return {
        "a": await _conv(db, "A", top),
        "b": await _conv(db, "B", low),
        "o": await _conv(db, "O", other),
        "loose": await _conv(db, "Loose", None),
    }


async def linkable(db: Database, cid: int) -> set[int]:
    rows = await conversation_links.get_linkable_conversations(db, cid, ADA)
    return {int(r["id"]) for r in rows}


async def test_the_same_tree_is_not_offered(spark_db: Database) -> None:
    w = await world(spark_db)
    assert await linkable(spark_db, w["a"]) == {w["o"], w["loose"]}
    assert await linkable(spark_db, w["b"]) == {w["o"], w["loose"]}
    # Outside a project, every other conversation is offered as before.
    assert await linkable(spark_db, w["loose"]) == {w["a"], w["b"], w["o"]}


async def test_the_same_tree_is_not_linked(spark_db: Database) -> None:
    w = await world(spark_db)
    assert await conversation_links.add_link(spark_db, w["a"], w["b"], ADA) is False
    assert await conversation_links.add_link(spark_db, w["a"], w["o"], ADA) is True
    assert await conversation_links.add_link(spark_db, w["loose"], w["a"], ADA) is True
    assert await conversation_links.add_link(spark_db, w["a"], w["loose"], ADA) is True


async def test_an_earlier_link_into_the_project_still_counts(spark_db: Database) -> None:
    w = await world(spark_db)
    loose2 = await _conv(spark_db, "Later", None)
    assert await conversation_links.add_link(spark_db, w["a"], loose2, ADA)
    top = await spark_db.fetch_value("SELECT project_id FROM conversations WHERE id = ?", (w["a"],))
    await projects_db.move_conversation(spark_db, ADA, loose2, int(top), confirm=True)
    linked = await conversation_links.get_links(spark_db, w["a"], ADA)
    assert [int(r["id"]) for r in linked] == [loose2]
