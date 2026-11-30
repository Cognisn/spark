"""Everyone who can read a conversation, for the chat page (``conversation_members.participants``).

On SQLite and (marked postgres) PostgreSQL. The page names each message's sender only
when it knows the conversation's people; a conversation reached through its project used
to list only its owner, so every message on every page read "You" (the root cause of the
"You" bug, 30 November 2026). The people are the owner, the conversation's own members,
and those who reach it through its project: the project's owner (as a contributor, when
someone else started the conversation) and its members with the scope all conversations.
Project-only members and strangers are not listed, and a stranger asking gets nothing.
"""

from __future__ import annotations

from spark.database import conversation_members, conversations
from spark.database import project_members as members_db
from spark.database.scope import Role
from spark.db import Database
from tests.test_projects_access import ADA, CORA, PAT, RAE, SAM, VIC, build


def _people(rows: list[object]) -> list[tuple[str, str]]:
    return [(str(r["user_guid"]), str(r["role"])) for r in rows]  # type: ignore[index]


async def test_a_conversation_in_a_project_lists_the_people_who_reach_it_through_it(
    spark_db: Database,
) -> None:
    w = await build(spark_db)
    expected = [
        (ADA, Role.OWNER.value),
        (CORA, Role.CONTRIBUTOR.value),
        (VIC, Role.VIEWER.value),
    ]
    for who in (ADA, CORA, VIC):
        got = await conversation_members.participants(spark_db, who, w.adas)
        assert _people(got) == expected, who
    # Pat started a conversation in Ada's project: Ada reaches it as a contributor
    got = await conversation_members.participants(spark_db, PAT, w.pats)
    assert _people(got) == [
        (PAT, Role.OWNER.value),
        (ADA, Role.CONTRIBUTOR.value),
        (CORA, Role.CONTRIBUTOR.value),
        (VIC, Role.VIEWER.value),
    ]


async def test_a_stranger_and_a_project_only_member_get_nothing(spark_db: Database) -> None:
    w = await build(spark_db)
    for who in (SAM, RAE):
        assert await conversation_members.participants(spark_db, who, w.adas) == []


async def test_direct_members_come_first_and_keep_their_higher_role(spark_db: Database) -> None:
    w = await build(spark_db)
    # Pat (project only) is shared the conversation directly; Vic, read-only through the
    # project, is made a contributor of the conversation itself.
    await conversation_members.share(spark_db, ADA, w.adas, PAT, Role.VIEWER)
    await conversation_members.share(spark_db, ADA, w.adas, VIC, Role.CONTRIBUTOR)
    got = await conversation_members.participants(spark_db, CORA, w.adas)
    assert _people(got) == [
        (ADA, Role.OWNER.value),
        (PAT, Role.VIEWER.value),
        (VIC, Role.CONTRIBUTOR.value),
        (CORA, Role.CONTRIBUTOR.value),
    ]


async def test_a_conversation_outside_any_project_lists_its_members(spark_db: Database) -> None:
    cid = await conversations.create_conversation(spark_db, "Plain", "model-a", ADA)
    assert _people(await conversation_members.participants(spark_db, ADA, cid)) == [
        (ADA, Role.OWNER.value)
    ]
    await conversation_members.share(spark_db, ADA, cid, CORA, Role.CONTRIBUTOR)
    for who in (ADA, CORA):
        assert _people(await conversation_members.participants(spark_db, who, cid)) == [
            (ADA, Role.OWNER.value),
            (CORA, Role.CONTRIBUTOR.value),
        ]


async def test_a_project_member_who_leaves_is_no_longer_listed(spark_db: Database) -> None:
    w = await build(spark_db)
    await members_db.remove(spark_db, ADA, w.plan, CORA)
    got = await conversation_members.participants(spark_db, ADA, w.adas)
    assert CORA not in [g for g, _ in _people(got)]
