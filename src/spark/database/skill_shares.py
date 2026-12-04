"""Who a user's skill is shared with, and the one access decision (server mode; SC9).

A skill in ``user_skills`` has one owner (``owner_guid``). ``skill_shares`` holds one
row per grantee: a user guid, or :data:`EVERYONE` (``*``) for every user of the
instance, with a role:

* :data:`READER`: see the skill, use it and download it;
* :data:`MODIFIER`: also change its content and resources.

The owner has no row. Only the owner shares, changes or removes a share, deletes the
skill or transfers it to another user; after a transfer the former owner keeps a
modifier share (the new owner may remove it). A user's role on a skill is the highest
of their own share and the everyone share.

Every function takes the caller's guid and decides access through :func:`role_of`
first: a skill the caller cannot see raises :class:`SkillNotFound` (the endpoint
answers 404), one they see without the right raises :class:`SkillNotPermitted` (403).
The model is kept general on purpose: canned prompts follow the same roles.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from spark.db.engine import Executor, Row

__all__ = [
    "EVERYONE",
    "MODIFIER",
    "OWNER",
    "READER",
    "SHARE_ROLES",
    "VISIBLE_SKILLS",
    "ShareChange",
    "SkillNameTaken",
    "SkillNotFound",
    "SkillNotPermitted",
    "allows",
    "require",
    "role_of",
    "share",
    "shares",
    "transfer",
    "unshare",
]

OWNER = "owner"
MODIFIER = "modifier"
READER = "reader"
EVERYONE = "*"

#: The roles a share may grant.
SHARE_ROLES = (READER, MODIFIER)

_RANK = {READER: 1, MODIFIER: 2, OWNER: 3}

#: The ids of the skills a user can see: their own and those shared with them or with
#: everyone. Takes the user guid twice; callers never pass an empty guid.
VISIBLE_SKILLS = (
    "SELECT id FROM user_skills WHERE owner_guid = ? "
    "UNION SELECT skill_id FROM skill_shares WHERE grantee IN (?, '*')"
)


class SkillNotFound(LookupError):
    """No such skill, or the caller cannot see it (404)."""


class SkillNotPermitted(PermissionError):
    """The caller sees the skill, but their role does not allow this (403)."""


class SkillNameTaken(ValueError):
    """The owner already has a skill of this name."""

    def __init__(self, name: str) -> None:
        super().__init__(f"A skill named '{name}' already exists")
        self.name = name


@dataclass(frozen=True, slots=True)
class ShareChange:
    """What a share did: ``outcome`` is ``added``, ``changed`` or ``unchanged``."""

    outcome: str
    previous_role: str | None = None


def _now() -> str:
    """UTC now as naive ISO text."""
    return datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ")


def allows(role: str | None, need: str) -> bool:
    """Whether ``role`` (``owner``, ``modifier``, ``reader`` or ``None``) covers ``need``."""
    return role is not None and _RANK.get(role, 0) >= _RANK[need]


async def role_of(db: Executor, user_guid: str, skill_id: int) -> str | None:
    """The caller's role on a skill: ``owner``, ``modifier``, ``reader`` or ``None``."""
    if not user_guid:
        return None
    owner = await db.fetch_value("SELECT owner_guid FROM user_skills WHERE id = ?", (skill_id,))
    if owner is None:
        return None
    if str(owner) == user_guid:
        return OWNER
    rows = await db.fetch_all(
        "SELECT role FROM skill_shares WHERE skill_id = ? AND (grantee = ? OR grantee = '*')",
        (skill_id, user_guid),
    )
    best: str | None = None
    for row in rows:
        role = str(row["role"])
        if best is None or _RANK.get(role, 0) > _RANK[best]:
            best = role
    return best


async def require(db: Executor, user_guid: str, skill_id: int, need: str) -> str:
    """The caller's role, when it covers ``need``; raises otherwise."""
    role = await role_of(db, user_guid, skill_id)
    if role is None:
        raise SkillNotFound(skill_id)
    if not allows(role, need):
        raise SkillNotPermitted(skill_id)
    return role


async def shares(db: Executor, user_guid: str, skill_id: int) -> list[Row]:
    """The skill's shares (grantee, role, shared_by, created_at), for its owner only."""
    await require(db, user_guid, skill_id, OWNER)
    return await db.fetch_all(
        "SELECT grantee, role, shared_by, created_at FROM skill_shares "
        "WHERE skill_id = ? ORDER BY grantee = '*' DESC, created_at, grantee",
        (skill_id,),
    )


async def owned_shares(db: Executor, user_guid: str) -> dict[int, list[tuple[str, str]]]:
    """The shares of every skill ``user_guid`` owns: ``{skill_id: [(grantee, role)]}``."""
    if not user_guid:
        return {}
    rows = await db.fetch_all(
        "SELECT sh.skill_id, sh.grantee, sh.role FROM skill_shares sh "
        "JOIN user_skills s ON s.id = sh.skill_id WHERE s.owner_guid = ? "
        "ORDER BY sh.skill_id, sh.grantee",
        (user_guid,),
    )
    found: dict[int, list[tuple[str, str]]] = {}
    for row in rows:
        found.setdefault(int(row["skill_id"]), []).append((str(row["grantee"]), str(row["role"])))
    return found


async def share(
    db: Executor, user_guid: str, skill_id: int, grantee: str, role: str
) -> ShareChange:
    """Share a skill with ``grantee`` (a user guid or :data:`EVERYONE`) as ``role``, or
    change the role of an existing share. The owner only; never with the owner."""
    if role not in SHARE_ROLES:
        raise ValueError(f"role must be one of {', '.join(SHARE_ROLES)}")
    if not grantee:
        raise ValueError("a share needs a grantee")
    async with db.transaction() as conn:
        await require(conn, user_guid, skill_id, OWNER)
        if grantee == user_guid:
            raise ValueError("The owner already has the skill")
        previous = await conn.fetch_value(
            "SELECT role FROM skill_shares WHERE skill_id = ? AND grantee = ?",
            (skill_id, grantee),
        )
        if previous is None:
            await conn.execute(
                "INSERT INTO skill_shares (skill_id, grantee, role, shared_by, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (skill_id, grantee, role, user_guid, _now()),
            )
            return ShareChange("added")
        if str(previous) == role:
            return ShareChange("unchanged", str(previous))
        await conn.execute(
            "UPDATE skill_shares SET role = ? WHERE skill_id = ? AND grantee = ?",
            (role, skill_id, grantee),
        )
        return ShareChange("changed", str(previous))


async def unshare(db: Executor, user_guid: str, skill_id: int, grantee: str) -> bool:
    """Remove a share (the owner only). True when there was one."""
    async with db.transaction() as conn:
        await require(conn, user_guid, skill_id, OWNER)
        removed = await conn.execute(
            "DELETE FROM skill_shares WHERE skill_id = ? AND grantee = ?",
            (skill_id, grantee),
        )
    return removed > 0


async def transfer(db: Executor, user_guid: str, skill_id: int, new_owner: str) -> str:
    """Make ``new_owner`` the skill's owner (the owner only). The former owner keeps a
    modifier share; the new owner's own share, if any, goes. Returns the skill's name.

    Raises :class:`SkillNameTaken` when the new owner already has a skill of that name.
    """
    if not new_owner or new_owner == EVERYONE:
        raise ValueError("Name the person who will own the skill")
    async with db.transaction() as conn:
        await require(conn, user_guid, skill_id, OWNER)
        if new_owner == user_guid:
            raise ValueError("You already own this skill")
        name = str(await conn.fetch_value("SELECT name FROM user_skills WHERE id = ?", (skill_id,)))
        taken = await conn.fetch_value(
            "SELECT id FROM user_skills WHERE owner_guid = ? AND name = ?",
            (new_owner, name),
        )
        if taken is not None:
            raise SkillNameTaken(name)
        await conn.execute(
            "UPDATE user_skills SET owner_guid = ?, updated_at = ? WHERE id = ?",
            (new_owner, _now(), skill_id),
        )
        await conn.execute(
            "DELETE FROM skill_shares WHERE skill_id = ? AND grantee IN (?, ?)",
            (skill_id, new_owner, user_guid),
        )
        await conn.execute(
            "INSERT INTO skill_shares (skill_id, grantee, role, shared_by, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (skill_id, user_guid, MODIFIER, user_guid, _now()),
        )
    return name
