"""Each user's saved layout of a network chart (``chart_layouts``, CL1 to CL3).

A row is one user's arrangement of one chart: the lock and each node's normalised
position (:class:`spark.charts.layout.Layout`). Every read and write is scoped twice:
by the caller's guid (a user only ever reaches their own row, so a member of a shared
conversation keeps their own layout) and by a chart the caller may read (one of their
own files, or a file of a conversation they may read, of kind ``chart``). A chart the
caller may not read has no layout: reading answers None, saving and removing do
nothing and answer False. A layout goes with its chart (the table's foreign key).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Final

from spark.charts.layout import Layout
from spark.database.scope import READABLE_CONVERSATIONS
from spark.db.dialect import upsert
from spark.db.engine import Executor

__all__ = ["delete_layout", "get_layout", "save_layout"]

# The chart ``file_id`` when the caller may read it (two parameters: the caller twice).
_READABLE_CHART: Final = f"""SELECT id FROM user_files WHERE id = ? AND kind = 'chart'
    AND (user_guid = ? OR conversation_id IN ({READABLE_CONVERSATIONS}))"""

_SAVE: Final = upsert(
    "chart_layouts",
    ("user_guid", "file_id", "locked", "positions", "updated_at"),
    ("user_guid", "file_id"),
)


def _now() -> str:
    return datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ")


def _layout(locked: object, positions: object) -> Layout:
    raw = json.loads(str(positions))
    points = {
        str(name): (float(point[0]), float(point[1]))
        for name, point in (raw.items() if isinstance(raw, dict) else ())
        if isinstance(point, list) and len(point) == 2
    }
    return Layout(bool(locked), points)


async def get_layout(db: Executor, user_guid: str, file_id: int) -> Layout | None:
    """``user_guid``'s own layout of a chart they may read, or None."""
    row = await db.fetch_one(
        f"""SELECT locked, positions FROM chart_layouts
            WHERE user_guid = ? AND file_id IN ({_READABLE_CHART})""",
        (user_guid, file_id, user_guid, user_guid),
    )
    if row is None:
        return None
    return _layout(row["locked"], row["positions"])


async def save_layout(db: Executor, user_guid: str, file_id: int, layout: Layout) -> bool:
    """Keep ``layout`` as ``user_guid``'s own layout of a chart they may read, replacing
    theirs; False (nothing kept) when they may not read it."""
    positions = json.dumps(
        {name: [x, y] for name, (x, y) in layout.positions.items()},
        separators=(",", ":"),
    )
    async with db.transaction() as conn:
        readable = await conn.fetch_value(_READABLE_CHART, (file_id, user_guid, user_guid))
        if readable is None:
            return False
        await conn.execute(_SAVE, (user_guid, int(readable), int(layout.locked), positions, _now()))
    return True


async def delete_layout(db: Executor, user_guid: str, file_id: int) -> bool:
    """Remove ``user_guid``'s own layout of a chart they may read; True if there was one."""
    row = await db.fetch_one(
        f"""DELETE FROM chart_layouts WHERE user_guid = ? AND file_id IN ({_READABLE_CHART})
            RETURNING file_id""",
        (user_guid, file_id, user_guid, user_guid),
    )
    return row is not None
