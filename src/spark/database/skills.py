"""Skills persistence: each user's on and off switches, and (server mode) user skills.

``skills`` and ``conversation_skills`` hold the switches, by skill name; both are unique
on their natural keys (revision vector_store_2) and the setters are single upserts.

In server mode a skill a user made or imported is stored here too (revision
skill_sharing): ``user_skills`` (one owner, the name unique per owner, a revision that
goes up with every content change) and ``user_skill_files`` (its files, ``SKILL.md``
included, as bytes). Who else may see or change one is decided in
:mod:`spark.database.skill_shares`. Built-in skills, and every skill in personal mode,
stay on disk (:mod:`spark.skills.manager`).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from spark.database import skill_shares
from spark.database.scope import (
    READABLE_CONVERSATIONS,
    Capability,
    allows,
    conversation_role,
)
from spark.db.dialect import upsert
from spark.db.engine import Executor

__all__ = [
    "FILE_MAX",
    "SETTING_DISABLED_BUILTIN",
    "SKILL_MAX",
    "SkillTooLarge",
    "create_user_skill",
    "delete_user_skill",
    "delete_user_skill_file",
    "disabled_builtin",
    "get_user_skill",
    "own_skill_id",
    "put_user_skill_file",
    "replace_user_skill",
    "user_skill_files",
    "user_view",
    "visible_skills",
    "visible_user_skills",
    "get_conversation_skill_states",
    "get_skill_states",
    "resolve_enabled",
    "set_conversation_skill_enabled",
    "set_skill_enabled",
]

#: The instance setting naming the built-in skills switched off for every user.
SETTING_DISABLED_BUILTIN = "skills.disabled_builtin"


def disabled_builtin() -> frozenset[str]:
    """The built-in skills the administrator has switched off (none when no settings
    source is configured, as in tools and tests that act for no instance)."""
    from spark.instance_settings import accessor

    try:
        value = accessor.get(SETTING_DISABLED_BUILTIN)
    except RuntimeError:
        return frozenset()
    return frozenset(str(name) for name in value or ())


_SET_SKILL = upsert(
    "skills",
    ("name", "enabled", "user_guid"),
    ("user_guid", "name"),
    update=("enabled",),
    extra_set=("updated_at = CURRENT_TIMESTAMP",),
)
_SET_CONVERSATION_SKILL = upsert(
    "conversation_skills",
    ("conversation_id", "skill_name", "enabled"),
    ("conversation_id", "skill_name"),
    update=("enabled",),
)


async def get_skill_states(db: Executor, user_guid: str) -> dict[str, bool]:
    """Global enable states keyed by skill name (absent means default on)."""
    rows = await db.fetch_all("SELECT name, enabled FROM skills WHERE user_guid = ?", (user_guid,))
    return {r["name"]: bool(r["enabled"]) for r in rows}


async def set_skill_enabled(db: Executor, name: str, enabled: bool, user_guid: str) -> None:
    """Set the global enable state for a skill."""
    await db.execute(_SET_SKILL, (name, 1 if enabled else 0, user_guid))


async def get_conversation_skill_states(
    db: Executor, user_guid: str, conversation_id: int
) -> dict[str, bool]:
    """Overrides on a conversation the user may read, keyed by skill name (absent: inherit).

    The overrides are the owner's settings; every participant's turn follows them.
    """
    rows = await db.fetch_all(
        f"""SELECT skill_name, enabled FROM conversation_skills WHERE conversation_id = ?
            AND conversation_id IN ({READABLE_CONVERSATIONS})""",
        (conversation_id, user_guid),
    )
    return {r["skill_name"]: bool(r["enabled"]) for r in rows}


async def set_conversation_skill_enabled(
    db: Executor, user_guid: str, conversation_id: int, skill_name: str, enabled: bool
) -> None:
    """Set a skill override on a conversation the user owns (nothing otherwise)."""
    async with db.transaction() as conn:
        role = await conversation_role(conn, user_guid, conversation_id)
        if allows(role, Capability.MANAGE):
            await conn.execute(
                _SET_CONVERSATION_SKILL, (conversation_id, skill_name, 1 if enabled else 0)
            )


async def user_view(db: Executor, manager: Any, user_guid: str) -> Any:
    """The skills ``user_guid`` can see, as a manager-like view
    (:func:`spark.skills.library.user_view`): in personal mode the manager itself; in
    server mode the built-in skills, the user's own and those shared with them."""
    from spark.skills.library import user_view as build

    return await build(db, manager, user_guid)


async def visible_skills(db: Executor, manager: Any, user_guid: str) -> list[dict[str, Any]]:
    """The valid skills offered to ``user_guid`` (one per name), with their own switch
    as ``enabled``: what the chat tools panel and the agents picker list."""
    view = await user_view(db, manager, user_guid)
    states = await get_skill_states(db, user_guid)
    return [{**skill, "enabled": states.get(skill["name"], True)} for skill in view.list_skills()]


async def resolve_enabled(
    db: Executor,
    manager: Any,
    user_guid: str,
    conversation_id: int | None = None,
) -> list[dict[str, Any]]:
    """Valid skills the user can see that are enabled globally and for the conversation.

    A built-in (bundled) skill the administrator has switched off for the instance
    (``skills.disabled_builtin``) is never offered, whatever the user chose. In server
    mode the user sees the built-in skills, their own and those shared with them
    (:func:`user_view`), and nothing else.
    """
    switched_off = disabled_builtin()
    view = await user_view(db, manager, user_guid)
    global_states = await get_skill_states(db, user_guid)
    conv_states = (
        await get_conversation_skill_states(db, user_guid, conversation_id)
        if conversation_id is not None
        else {}
    )
    out = []
    for skill in view.list_skills():
        name = skill["name"]
        if skill.get("source") == "bundled" and name in switched_off:
            continue
        if not global_states.get(name, True):
            continue
        if not conv_states.get(name, True):
            continue
        out.append(skill)
    return out


# -- User skills (server mode) ------------------------------------------------------------

#: The largest file a user skill may hold (a document template, for example).
FILE_MAX = 10 * 1024 * 1024
#: The largest a user skill may be, all its files together.
SKILL_MAX = 20 * 1024 * 1024

_SKILL_COLUMNS = (
    "s.id, s.owner_guid, s.name, s.description, s.version, s.revision, s.total_bytes, "
    "s.created_at, s.updated_at"
)


class SkillTooLarge(ValueError):
    """A file or the whole skill is over its limit."""


def _now() -> str:
    """UTC now as naive ISO text."""
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")


def _sizes(files: Mapping[str, bytes]) -> int:
    total = 0
    for path, data in files.items():
        if len(data) > FILE_MAX:
            raise SkillTooLarge(f"'{path}' is larger than {FILE_MAX // (1024 * 1024)} MB")
        total += len(data)
    if total > SKILL_MAX:
        raise SkillTooLarge(f"The skill is larger than {SKILL_MAX // (1024 * 1024)} MB")
    return total


def _record(row: Any, role: str) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "owner_guid": str(row["owner_guid"]),
        "name": str(row["name"]),
        "description": str(row["description"]),
        "version": row["version"],
        "revision": int(row["revision"]),
        "total_bytes": int(row["total_bytes"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "role": role,
    }


async def visible_user_skills(db: Executor, user_guid: str) -> list[dict[str, Any]]:
    """The user skills ``user_guid`` can see (their own, then those shared with them),
    each with the caller's ``role``, oldest first within each group."""
    if not user_guid:
        return []
    rows = await db.fetch_all(
        f"""SELECT {_SKILL_COLUMNS},
                   (SELECT MAX(CASE sh.role WHEN 'modifier' THEN 2 ELSE 1 END)
                      FROM skill_shares sh
                     WHERE sh.skill_id = s.id AND sh.grantee IN (?, '*')) AS share_rank
              FROM user_skills s
             WHERE s.id IN ({skill_shares.VISIBLE_SKILLS})
             ORDER BY CASE WHEN s.owner_guid = ? THEN 0 ELSE 1 END, s.id""",
        (user_guid, user_guid, user_guid, user_guid),
    )
    out = []
    for row in rows:
        if str(row["owner_guid"]) == user_guid:
            role = skill_shares.OWNER
        else:
            role = skill_shares.MODIFIER if row["share_rank"] == 2 else skill_shares.READER
        out.append(_record(row, role))
    return out


async def get_user_skill(db: Executor, user_guid: str, skill_id: int) -> dict[str, Any] | None:
    """One user skill the caller can see, with their ``role``; ``None`` otherwise."""
    role = await skill_shares.role_of(db, user_guid, skill_id)
    if role is None:
        return None
    row = await db.fetch_one(
        f"SELECT {_SKILL_COLUMNS} FROM user_skills s WHERE s.id = ?", (skill_id,)
    )
    return _record(row, role) if row is not None else None


async def own_skill_id(db: Executor, user_guid: str, name: str) -> int | None:
    """The id of the caller's own skill called ``name``, if they have one."""
    value = await db.fetch_value(
        "SELECT id FROM user_skills WHERE owner_guid = ? AND name = ?", (user_guid, name)
    )
    return int(value) if value is not None else None


async def user_skill_files(db: Executor, user_guid: str, skill_id: int) -> dict[str, bytes]:
    """Every file of a skill the caller can see (reader or above), by path."""
    await skill_shares.require(db, user_guid, skill_id, skill_shares.READER)
    rows = await db.fetch_all(
        "SELECT path, content FROM user_skill_files WHERE skill_id = ? ORDER BY path",
        (skill_id,),
    )
    return {str(r["path"]): bytes(r["content"]) for r in rows}


async def _write_files(conn: Any, skill_id: int, files: Mapping[str, bytes]) -> None:
    await conn.execute("DELETE FROM user_skill_files WHERE skill_id = ?", (skill_id,))
    await conn.execute_many(
        "INSERT INTO user_skill_files (skill_id, path, content, size) VALUES (?, ?, ?, ?)",
        [(skill_id, path, data, len(data)) for path, data in sorted(files.items())],
    )


async def create_user_skill(
    db: Executor,
    user_guid: str,
    name: str,
    description: str,
    version: str | None,
    files: Mapping[str, bytes],
) -> int:
    """Store a new skill owned by ``user_guid`` (``files`` holds ``SKILL.md``, checked by
    the caller). Raises :class:`~spark.database.skill_shares.SkillNameTaken` when the
    user already has a skill of that name, :class:`SkillTooLarge` over the limits."""
    if not user_guid:
        raise skill_shares.SkillNotFound(name)
    total = _sizes(files)
    now = _now()
    async with db.transaction() as conn:
        if await own_skill_id(conn, user_guid, name) is not None:
            raise skill_shares.SkillNameTaken(name)
        skill_id = int(
            await conn.fetch_value(
                "INSERT INTO user_skills (owner_guid, name, description, version, revision,"
                " total_bytes, created_at, updated_at) VALUES (?, ?, ?, ?, 1, ?, ?, ?)"
                " RETURNING id",
                (user_guid, name, description, version, total, now, now),
            )
        )
        await _write_files(conn, skill_id, files)
    return skill_id


async def replace_user_skill(
    db: Executor,
    user_guid: str,
    skill_id: int,
    description: str,
    version: str | None,
    files: Mapping[str, bytes],
) -> int:
    """Replace every file of a skill (modifier or owner); the revision goes up. The name
    never changes here. Returns the new revision."""
    total = _sizes(files)
    async with db.transaction() as conn:
        await skill_shares.require(conn, user_guid, skill_id, skill_shares.MODIFIER)
        await _write_files(conn, skill_id, files)
        await conn.execute(
            "UPDATE user_skills SET description = ?, version = ?, total_bytes = ?,"
            " revision = revision + 1, updated_at = ? WHERE id = ?",
            (description, version, total, _now(), skill_id),
        )
        return int(
            await conn.fetch_value("SELECT revision FROM user_skills WHERE id = ?", (skill_id,))
        )


async def put_user_skill_file(
    db: Executor, user_guid: str, skill_id: int, path: str, data: bytes
) -> int:
    """Add or replace one resource file (modifier or owner; never ``SKILL.md``, which
    changes through :func:`replace_user_skill`). Returns the new revision."""
    if path == "SKILL.md":
        raise ValueError("SKILL.md changes with the skill's instructions")
    async with db.transaction() as conn:
        await skill_shares.require(conn, user_guid, skill_id, skill_shares.MODIFIER)
        rows = await conn.fetch_all(
            "SELECT path, size FROM user_skill_files WHERE skill_id = ?", (skill_id,)
        )
        sizes = {str(r["path"]): int(r["size"]) for r in rows}
        sizes[path] = len(data)
        if len(data) > FILE_MAX:
            raise SkillTooLarge(f"'{path}' is larger than {FILE_MAX // (1024 * 1024)} MB")
        total = sum(sizes.values())
        if total > SKILL_MAX:
            raise SkillTooLarge(f"The skill is larger than {SKILL_MAX // (1024 * 1024)} MB")
        await conn.execute(
            "DELETE FROM user_skill_files WHERE skill_id = ? AND path = ?", (skill_id, path)
        )
        await conn.execute(
            "INSERT INTO user_skill_files (skill_id, path, content, size) VALUES (?, ?, ?, ?)",
            (skill_id, path, data, len(data)),
        )
        await conn.execute(
            "UPDATE user_skills SET total_bytes = ?, revision = revision + 1, updated_at = ?"
            " WHERE id = ?",
            (total, _now(), skill_id),
        )
        return int(
            await conn.fetch_value("SELECT revision FROM user_skills WHERE id = ?", (skill_id,))
        )


async def delete_user_skill_file(db: Executor, user_guid: str, skill_id: int, path: str) -> bool:
    """Remove one resource file (modifier or owner; never ``SKILL.md``). True when it
    was there."""
    if path == "SKILL.md":
        raise ValueError("A skill always has its SKILL.md")
    async with db.transaction() as conn:
        await skill_shares.require(conn, user_guid, skill_id, skill_shares.MODIFIER)
        removed = await conn.execute(
            "DELETE FROM user_skill_files WHERE skill_id = ? AND path = ?", (skill_id, path)
        )
        if removed:
            total = await conn.fetch_value(
                "SELECT COALESCE(SUM(size), 0) FROM user_skill_files WHERE skill_id = ?",
                (skill_id,),
            )
            await conn.execute(
                "UPDATE user_skills SET total_bytes = ?, revision = revision + 1,"
                " updated_at = ? WHERE id = ?",
                (int(total), _now(), skill_id),
            )
    return removed > 0


async def delete_user_skill(db: Executor, user_guid: str, skill_id: int) -> str:
    """Delete a skill, its files and its shares (the owner only). Returns its name."""
    async with db.transaction() as conn:
        await skill_shares.require(conn, user_guid, skill_id, skill_shares.OWNER)
        name = str(await conn.fetch_value("SELECT name FROM user_skills WHERE id = ?", (skill_id,)))
        await conn.execute("DELETE FROM skill_shares WHERE skill_id = ?", (skill_id,))
        await conn.execute("DELETE FROM user_skill_files WHERE skill_id = ?", (skill_id,))
        await conn.execute("DELETE FROM user_skills WHERE id = ?", (skill_id,))
    return name
