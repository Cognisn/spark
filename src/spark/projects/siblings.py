"""The project conversations a conversation draws context from (question 106).

A conversation in a project draws, every turn, on the retrieval context of the project's
other conversations, with no link stored. Which ones is decided afresh on every call:

* the **whole tree** of the conversation's top-level project counts (parents, its own
  level and sub-projects), active conversations only;
* a sibling counts only when **every person who can read this conversation** may read it
  (its owner, its members and everyone who sees it through its project), so a passage
  never reaches an answer someone reads who could not open its conversation. The person
  asking is always one of those readers, so the set is never more than they may see;
* someone who can no longer reach the project (a removed member keeps the conversations
  they started) gets no siblings, as they get no project instructions;
* at most :data:`MAX_SIBLINGS`, most recently updated first.

Reading is decided by :data:`spark.database.scope.READABLE_CONVERSATIONS`, the same rule
as every other read, so a move, a removed member, a changed scope or a deletion takes
effect on the next call.
"""

from __future__ import annotations

from typing import Final

from spark.database.scope import READABLE_CONVERSATIONS, NotOwned, conversation_role
from spark.db.engine import Executor, Row
from spark.projects.access import project_access

__all__ = ["MAX_SIBLINGS", "conversation_readers", "sibling_conversations"]

# How many of a project's other conversations one turn searches.
MAX_SIBLINGS: Final = 20


async def conversation_readers(db: Executor, conversation_id: int) -> set[str]:
    """Everyone who can read ``conversation_id``: its owner, its members, and those who see
    it through its project (the project's owner, and members of its top-level project with
    the scope ``all_conversations``). Deliberately unscoped: the caller has decided access
    to the conversation, and the guids never leave the server."""
    rows = await db.fetch_all(
        """SELECT c.user_guid AS guid FROM conversations c WHERE c.id = ?
            UNION SELECT cm.user_guid FROM conversation_members cm
                WHERE cm.conversation_id = ?
            UNION SELECT p.user_guid FROM conversations c
                JOIN projects p ON p.id = c.project_id WHERE c.id = ?
            UNION SELECT pm.user_guid FROM conversations c
                JOIN projects p ON p.id = c.project_id
                JOIN project_members pm ON pm.project_id = p.root_id
                WHERE c.id = ? AND pm.scope = 'all_conversations'""",
        (conversation_id, conversation_id, conversation_id, conversation_id),
    )
    return {str(r["guid"]) for r in rows if r["guid"]}


async def _readable_in_tree(
    db: Executor, user_guid: str, root_id: int, conversation_id: int
) -> list[Row]:
    return await db.fetch_all(
        f"""SELECT c.id, c.name, c.project_id, c.last_updated
            FROM conversations c JOIN projects p ON p.id = c.project_id
            WHERE p.root_id = ? AND c.id <> ? AND c.is_active = 1
            AND c.id IN ({READABLE_CONVERSATIONS})
            ORDER BY c.last_updated DESC, c.id DESC""",
        (root_id, conversation_id, user_guid),
    )


async def sibling_conversations(
    db: Executor, user_guid: str, conversation_id: int, *, limit: int = MAX_SIBLINGS
) -> list[Row]:
    """The project conversations ``conversation_id`` draws context from, for a turn
    ``user_guid`` sends or a screen they open (see the module docstring): ``id``,
    ``name`` and ``project_id``, most recently updated first.

    Empty for a conversation in no project, or when ``user_guid`` cannot reach its
    project. Raises :class:`~spark.database.scope.NotOwned` when they cannot read it.
    """
    if await conversation_role(db, user_guid, conversation_id) is None:
        raise NotOwned(f"conversation {conversation_id} not found")
    row = await db.fetch_one(
        """SELECT p.id AS project_id, p.root_id FROM conversations c
            JOIN projects p ON p.id = c.project_id WHERE c.id = ?""",
        (conversation_id,),
    )
    if row is None:
        return []
    if await project_access(db, user_guid, int(row["project_id"])) is None:
        return []
    root_id = int(row["root_id"])
    found = await _readable_in_tree(db, user_guid, root_id, conversation_id)
    readers = await conversation_readers(db, conversation_id)
    readers.discard(user_guid)
    for reader in sorted(readers):
        if not found:
            break
        theirs = {
            int(r["id"]) for r in await _readable_in_tree(db, reader, root_id, conversation_id)
        }
        found = [r for r in found if int(r["id"]) in theirs]
    return [
        {"id": int(r["id"]), "name": r["name"], "project_id": int(r["project_id"])}
        for r in found[: max(0, limit)]
    ]
