"""Query-time scope resolution: which graphs a conversation can see.

Pooling and toggles resolve here at query time, never by copying data, so
linking or unlinking conversations changes graph visibility instantly. A conversation in
a project also sees the local graphs of the project's other conversations its user
started (:mod:`spark.projects.siblings`, decided afresh every call), while it is not
shared: graphs are personal, and no graph context reaches what others read.
"""

from __future__ import annotations

import logging

from spark.db.engine import Executor
from spark.knowledge import store

__all__ = ["available_scopes", "conversation_kg_settings"]

logger = logging.getLogger(__name__)

_DEFAULTS = {"kg_local_enabled": False, "kg_use_global": True, "kg_auto_context": True}


async def conversation_kg_settings(
    db: Executor, conversation_id: int, user_guid: str
) -> dict[str, bool]:
    """The three knowledge graph flags for a conversation (defaults when missing)."""
    row = await db.fetch_one(
        """SELECT kg_local_enabled, kg_use_global, kg_auto_context
            FROM conversations WHERE id = ? AND user_guid = ?""",
        (conversation_id, user_guid),
    )
    if row is None:
        return dict(_DEFAULTS)
    return {key: bool(row[key]) for key in _DEFAULTS}


async def _own_project_siblings(db: Executor, conversation_id: int, user_guid: str) -> list[int]:
    """The project siblings of ``conversation_id`` that ``user_guid`` started, while the
    conversation is not shared; none when that cannot be decided (fail closed)."""
    from spark.database import conversation_members
    from spark.projects import siblings

    try:
        if await conversation_members.is_shared(db, user_guid, conversation_id):
            return []
        found = await siblings.sibling_conversations(db, user_guid, conversation_id)
        ids = [int(s["id"]) for s in found]
        if not ids:
            return []
        marks = ", ".join("?" for _ in ids)
        rows = await db.fetch_all(
            f"SELECT id FROM conversations WHERE id IN ({marks}) AND user_guid = ?",
            (*ids, user_guid),
        )
        own = {int(r["id"]) for r in rows}
        return [i for i in ids if i in own]
    except Exception:  # noqa: BLE001 - no sibling graphs rather than a broken resolution
        logger.warning("Project conversations unavailable for graph scopes", exc_info=True)
        return []


async def available_scopes(db: Executor, conversation_id: int | None, user_guid: str) -> list[str]:
    """Scopes visible to a conversation: local, linked locals, the user's own project
    siblings' locals (not while shared), then global."""

    async def has_nodes(scope: str) -> bool:
        return await store.count_nodes(db, scope, user_guid) > 0

    if conversation_id is None:
        return ["global"] if await has_nodes("global") else []

    scopes: list[str] = []
    settings = await conversation_kg_settings(db, conversation_id, user_guid)

    local_scope = f"conv:{conversation_id}"
    if settings["kg_local_enabled"] and await has_nodes(local_scope):
        scopes.append(local_scope)

    try:
        from spark.database import conversation_links

        for linked in await conversation_links.get_links(db, conversation_id, user_guid):
            linked_scope = f"conv:{linked['id']}"
            if linked_scope not in scopes and await has_nodes(linked_scope):
                scopes.append(linked_scope)
    except Exception:  # noqa: BLE001 - link problems must not break resolution
        pass

    for sibling_id in await _own_project_siblings(db, conversation_id, user_guid):
        sibling_scope = f"conv:{sibling_id}"
        if sibling_scope not in scopes and await has_nodes(sibling_scope):
            scopes.append(sibling_scope)

    if settings["kg_use_global"] and await has_nodes("global"):
        scopes.append("global")

    return scopes
