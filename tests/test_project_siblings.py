"""Which of a project's other conversations a conversation draws context from (question 106).

The sibling set of a conversation in a project is every active conversation of the whole
project tree (parents, its own level and sub-projects) that **every person who can read
the conversation** may read, decided afresh on every call: at most
:data:`spark.projects.siblings.MAX_SIBLINGS`, most recently updated first. Nothing is
stored, so a move, a removed member, a changed scope or a deletion takes effect at once.

Each test runs on SQLite and (marked postgres) PostgreSQL.

Ada owns "Plan" with the sub-project "Detail", shared with Cora (Contributor, all
conversations), Vic (Read-only, all conversations) and Pat (Contributor, project only).
She also owns "Quiet", shared with Pat and Rae (Contributors, project only) and Vic
(Read-only, project only), and "Elsewhere", shared with nobody.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from spark.database import conversation_members, conversations
from spark.database import project_members as members_db
from spark.database import projects as projects_db
from spark.database.scope import NotOwned, Role
from spark.db import Database
from spark.projects.access import ProjectRole, ShareScope
from spark.projects.siblings import MAX_SIBLINGS, sibling_conversations

ADA = "user-ada-example"
CORA = "user-cora-example"
VIC = "user-vic-example"
PAT = "user-pat-example"
RAE = "user-rae-example"
SAM = "user-sam-example"


@dataclass
class World:
    plan: int
    detail: int
    quiet: int
    elsewhere: int
    ada_plan: int
    ada_detail: int
    cora_detail: int
    pat_plan: int
    ada_quiet: int
    pat_quiet: int
    rae_quiet: int
    ada_elsewhere: int
    ada_loose: int


async def _start(db: Database, who: str, name: str, project_id: int | None) -> int:
    cid = await conversations.create_conversation(db, name, "model-a", who)
    if project_id is not None:
        await projects_db.place_conversation(db, who, cid, project_id)
    return cid


async def build(db: Database) -> World:
    plan = await projects_db.create_project(db, ADA, "Plan")
    detail = await projects_db.create_project(db, ADA, "Detail", parent_id=plan)
    quiet = await projects_db.create_project(db, ADA, "Quiet")
    elsewhere = await projects_db.create_project(db, ADA, "Elsewhere")
    for who, role, scope in (
        (CORA, ProjectRole.CONTRIBUTOR, ShareScope.ALL_CONVERSATIONS),
        (VIC, ProjectRole.VIEWER, ShareScope.ALL_CONVERSATIONS),
        (PAT, ProjectRole.CONTRIBUTOR, ShareScope.PROJECT_ONLY),
    ):
        await members_db.share(db, ADA, plan, who, role, scope)
    for who, role in ((PAT, ProjectRole.CONTRIBUTOR), (RAE, ProjectRole.CONTRIBUTOR)):
        await members_db.share(db, ADA, quiet, who, role, ShareScope.PROJECT_ONLY)
    await members_db.share(db, ADA, quiet, VIC, ProjectRole.VIEWER, ShareScope.PROJECT_ONLY)
    return World(
        plan,
        detail,
        quiet,
        elsewhere,
        ada_plan=await _start(db, ADA, "Ada plan", plan),
        ada_detail=await _start(db, ADA, "Ada detail", detail),
        cora_detail=await _start(db, CORA, "Cora detail", detail),
        pat_plan=await _start(db, PAT, "Pat plan", plan),
        ada_quiet=await _start(db, ADA, "Ada quiet", quiet),
        pat_quiet=await _start(db, PAT, "Pat quiet", quiet),
        rae_quiet=await _start(db, RAE, "Rae quiet", quiet),
        ada_elsewhere=await _start(db, ADA, "Ada elsewhere", elsewhere),
        ada_loose=await _start(db, ADA, "Ada loose", None),
    )


async def ids(db: Database, who: str, cid: int) -> set[int]:
    return {int(r["id"]) for r in await sibling_conversations(db, who, cid)}


async def test_the_whole_tree_counts_when_everyone_reads_it(spark_db: Database) -> None:
    w = await build(spark_db)
    # Ada's Plan conversation is read by Ada, Cora and Vic, who all read the whole tree:
    # its own level, the sub-project, and Pat's conversation (seen through the project).
    expected = {w.ada_detail, w.cora_detail, w.pat_plan}
    assert await ids(spark_db, ADA, w.ada_plan) == expected
    # A sub-project's conversation reaches up to its parent too.
    assert await ids(spark_db, CORA, w.cora_detail) == {w.ada_plan, w.ada_detail, w.pat_plan}


async def test_never_another_project_or_no_project(spark_db: Database) -> None:
    w = await build(spark_db)
    for who, cid in ((ADA, w.ada_plan), (CORA, w.cora_detail), (ADA, w.ada_quiet)):
        found = await ids(spark_db, who, cid)
        assert w.ada_elsewhere not in found and w.ada_loose not in found
    assert await ids(spark_db, ADA, w.ada_loose) == set()
    assert await ids(spark_db, ADA, w.ada_elsewhere) == set()


async def test_a_project_only_member_sees_only_their_own(spark_db: Database) -> None:
    w = await build(spark_db)
    # Pat reads only the conversations he started; none of Ada's or Cora's reach his turn.
    assert await ids(spark_db, PAT, w.pat_plan) == set()
    assert await ids(spark_db, PAT, w.pat_quiet) == set()
    pat_second = await _start(spark_db, PAT, "Pat second", w.quiet)
    assert await ids(spark_db, PAT, w.pat_quiet) == {pat_second}


async def test_whoever_started_it_is_a_reader_too(spark_db: Database) -> None:
    w = await build(spark_db)
    # Cora and Ada read Pat's Plan conversation and the whole tree, but Pat reads it too
    # and sees none of the others: their turns there draw on none of them.
    assert await ids(spark_db, CORA, w.pat_plan) == set()
    assert await ids(spark_db, ADA, w.pat_plan) == set()


async def test_a_private_conversation_never_reaches_a_conversation_others_read(
    spark_db: Database,
) -> None:
    w = await build(spark_db)
    # Pat's Quiet conversation is read by Pat and by Ada (the project's owner). Ada's own
    # Quiet conversation and Rae's are private from Pat, so they stay out even of Ada's
    # turn there.
    assert w.ada_quiet not in await ids(spark_db, ADA, w.pat_quiet)
    assert w.rae_quiet not in await ids(spark_db, ADA, w.pat_quiet)
    # Ada alone reads her own Quiet conversation, and she reads every conversation of it.
    assert await ids(spark_db, ADA, w.ada_quiet) == {w.pat_quiet, w.rae_quiet}


async def test_a_viewer_reading_the_conversation_narrows_the_set(spark_db: Database) -> None:
    w = await build(spark_db)
    assert await ids(spark_db, ADA, w.ada_quiet) == {w.pat_quiet, w.rae_quiet}
    # Shared with Vic (Read-only, project only), Ada's conversation is read by Vic too,
    # and Vic reads none of the other Quiet conversations.
    await conversation_members.share(spark_db, ADA, w.ada_quiet, VIC, Role.VIEWER)
    assert await ids(spark_db, ADA, w.ada_quiet) == set()


async def test_an_individual_share_counts_for_its_reader(spark_db: Database) -> None:
    w = await build(spark_db)
    # Shared with Pat, Ada's Quiet conversation becomes one Pat reads.
    await conversation_members.share(spark_db, ADA, w.ada_quiet, PAT, Role.VIEWER)
    assert await ids(spark_db, PAT, w.pat_quiet) == {w.ada_quiet}


async def test_a_conversation_moved_out_leaves_at_once(spark_db: Database) -> None:
    w = await build(spark_db)
    assert w.ada_detail in await ids(spark_db, ADA, w.ada_plan)
    await projects_db.move_conversation(spark_db, ADA, w.ada_detail, None, confirm=True)
    assert w.ada_detail not in await ids(spark_db, ADA, w.ada_plan)
    assert await ids(spark_db, ADA, w.ada_detail) == set()


async def test_a_deleted_conversation_leaves_at_once(spark_db: Database) -> None:
    w = await build(spark_db)
    await conversations.delete_conversation(spark_db, w.ada_detail, ADA)
    assert w.ada_detail not in await ids(spark_db, ADA, w.ada_plan)


async def test_a_removed_member_loses_the_project_and_its_readers_change(
    spark_db: Database,
) -> None:
    w = await build(spark_db)
    cora_second = await _start(spark_db, CORA, "Cora second", w.plan)
    assert cora_second in await ids(spark_db, CORA, w.cora_detail)
    await members_db.remove(spark_db, ADA, w.plan, CORA)
    # Cora keeps her conversations, but no longer the project: no siblings in them, not
    # even her own other one.
    assert await ids(spark_db, CORA, w.cora_detail) == set()
    assert await ids(spark_db, CORA, cora_second) == set()
    # Everyone else still draws on it.
    assert w.cora_detail in await ids(spark_db, ADA, w.ada_plan)


async def test_a_scope_change_takes_effect_at_once(spark_db: Database) -> None:
    w = await build(spark_db)
    await members_db.share(
        spark_db, ADA, w.plan, CORA, ProjectRole.CONTRIBUTOR, ShareScope.PROJECT_ONLY
    )
    assert await ids(spark_db, CORA, w.cora_detail) == set()
    # Ada's conversation is no longer read by Cora; it still draws on Cora's.
    assert w.cora_detail in await ids(spark_db, ADA, w.ada_plan)


async def test_someone_who_cannot_read_the_conversation_is_refused(spark_db: Database) -> None:
    w = await build(spark_db)
    with pytest.raises(NotOwned):
        await sibling_conversations(spark_db, SAM, w.ada_plan)
    with pytest.raises(NotOwned):
        await sibling_conversations(spark_db, PAT, w.ada_plan)


async def test_the_set_is_bounded_most_recent_first(spark_db: Database) -> None:
    w = await build(spark_db)
    extra = [await _start(spark_db, ADA, f"Ada {i}", w.elsewhere) for i in range(MAX_SIBLINGS + 4)]
    for i, cid in enumerate(extra):
        await spark_db.execute(
            "UPDATE conversations SET last_updated = ? WHERE id = ?",
            (f"2026-01-{i + 1:02d} 10:00:00", cid),
        )
    found = [int(r["id"]) for r in await sibling_conversations(spark_db, ADA, w.ada_elsewhere)]
    assert len(found) == MAX_SIBLINGS
    assert found == list(reversed(extra))[:MAX_SIBLINGS]


async def test_rows_carry_the_name_and_project(spark_db: Database) -> None:
    w = await build(spark_db)
    rows = {int(r["id"]): r for r in await sibling_conversations(spark_db, ADA, w.ada_plan)}
    assert rows[w.cora_detail]["name"] == "Cora detail"
    assert int(rows[w.cora_detail]["project_id"]) == w.detail
