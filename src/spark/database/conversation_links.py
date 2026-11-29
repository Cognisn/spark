"""Conversation link operations: one-directional cross-conversation context sharing.

A conversation in a project already draws on the rest of its project tree
(:mod:`spark.projects.siblings`), so a link is offered and made only to a conversation
outside that tree. A link made before a conversation joined the tree stays and counts.
"""

from __future__ import annotations

from spark.db.engine import Executor, Row

__all__ = ["add_link", "get_linkable_conversations", "get_links", "remove_link"]

# True unless both conversations (aliases s and t) sit in the same project tree.
_OUTSIDE_THE_TREE = """COALESCE((SELECT sp.root_id FROM projects sp WHERE sp.id = s.project_id), -1)
    <> COALESCE((SELECT tp.root_id FROM projects tp WHERE tp.id = t.project_id), -2)"""


async def add_link(db: Executor, source_id: int, target_id: int, user_guid: str) -> bool:
    """Link one of the user's conversations to another of theirs (one-directional).

    Returns True on success. A duplicate link, a link from or to a conversation that does
    not exist or is another user's, and a link within one project tree are refused.
    """
    if source_id == target_id:
        return False
    try:
        async with db.transaction() as conn:
            new_id = await conn.fetch_value(
                f"""INSERT INTO conversation_links
                    (source_conversation_id, target_conversation_id, user_guid)
                    SELECT s.id, t.id, s.user_guid
                    FROM conversations s, conversations t
                    WHERE s.id = ? AND t.id = ? AND s.user_guid = ? AND t.user_guid = ?
                    AND {_OUTSIDE_THE_TREE}
                    ON CONFLICT (source_conversation_id, target_conversation_id) DO NOTHING
                    RETURNING id""",
                (source_id, target_id, user_guid, user_guid),
            )
    except Exception:  # foreign key: the conversation does not exist
        return False
    return new_id is not None


async def remove_link(db: Executor, source_id: int, target_id: int, user_guid: str) -> None:
    """Remove a conversation link."""
    await db.execute(
        """DELETE FROM conversation_links
            WHERE source_conversation_id = ?
            AND target_conversation_id = ?
            AND user_guid = ?""",
        (source_id, target_id, user_guid),
    )


async def get_links(db: Executor, source_id: int, user_guid: str) -> list[Row]:
    """The user's conversations linked from the source (never another user's)."""
    return await db.fetch_all(
        """SELECT c.id, c.name, c.model_id, c.created_at
            FROM conversation_links l
            JOIN conversations c ON c.id = l.target_conversation_id
            WHERE l.source_conversation_id = ? AND l.user_guid = ?
            AND c.user_guid = ? AND c.is_active = 1
            ORDER BY c.name""",
        (source_id, user_guid, user_guid),
    )


async def get_linkable_conversations(db: Executor, source_id: int, user_guid: str) -> list[Row]:
    """Active conversations of the user's that can be linked to: not the source, not
    already linked, and not in the source's project tree."""
    return await db.fetch_all(
        f"""SELECT t.id, t.name, t.model_id, t.created_at
            FROM conversations t
            LEFT JOIN conversations s ON s.id = ? AND s.user_guid = ?
            WHERE t.is_active = 1
            AND t.user_guid = ?
            AND t.id != ?
            AND t.id NOT IN (
                SELECT target_conversation_id FROM conversation_links
                WHERE source_conversation_id = ? AND user_guid = ?
            )
            AND {_OUTSIDE_THE_TREE}
            ORDER BY t.name""",
        (source_id, user_guid, user_guid, source_id, source_id, user_guid),
    )
