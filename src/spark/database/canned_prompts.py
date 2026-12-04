"""Canned prompts, their folders and their shares (SC13, SC14; revision canned_prompts).

A canned prompt is a ``title`` and its ``instructions``: the text a user drops into the
prompt box. It belongs to one owner (``owner_guid``) and sits in one of the owner's
folders, or at the top level. A prompt or folder with no owner is a **System** one:
every user reads it, and only a caller who manages System (the
``spark.canned_prompts.system`` permission, passed here as ``manage_system``) creates,
changes, moves or deletes it.

Sharing follows the skills' model (:mod:`spark.database.skill_shares`), whose roles
this module reuses: ``canned_prompt_shares`` holds one row per grantee (a user guid, or
:data:`EVERYONE`) with the role :data:`READER` (see and use) or :data:`MODIFIER` (also
change the title and instructions). The owner has no row. Only the owner moves, deletes,
shares, changes or removes a share, or transfers a prompt; after a transfer the former
owner keeps a modifier share. System prompts are for everyone already: they are never
shared or transferred.

Folders belong to one owner (or System) and are never shared: a prompt shared with a
user is listed in their Shared section by its owner, and a transferred prompt goes to
the top level of the new owner's prompts. Folders nest at most :data:`FOLDER_DEPTH_MAX`
levels, and sibling folders have different names (ignoring case).

Every function takes the caller's guid and decides access first: something the caller
cannot see raises :class:`NotFound` (the endpoint answers 404), something they see
without the right raises :class:`NotPermitted` (403). An empty guid sees nothing.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from spark.database.scope import READABLE_CONVERSATIONS
from spark.database.skill_shares import (
    EVERYONE,
    MODIFIER,
    OWNER,
    READER,
    SHARE_ROLES,
    ShareChange,
    allows,
)
from spark.db.engine import Executor, Row

__all__ = [
    "CONTENTS_CHOICES",
    "FOLDER_DEPTH_MAX",
    "FOLDER_NAME_MAX",
    "INSTRUCTIONS_MAX",
    "TITLE_MAX",
    "TOOL_RESULTS_PREFIX",
    "FolderNameTaken",
    "FolderNotEmpty",
    "FolderTooDeep",
    "NotFound",
    "NotPermitted",
    "Visible",
    "create_folder",
    "create_prompt",
    "delete_folder",
    "delete_prompt",
    "edit_prompt",
    "get_prompt",
    "move_folder",
    "move_prompt",
    "owned_shares",
    "proposals_in",
    "recent_user_messages",
    "rename_folder",
    "require",
    "role_of",
    "share",
    "shares",
    "transfer",
    "unshare",
    "visible",
]

#: The longest title, in characters.
TITLE_MAX = 200
#: The longest instructions (the text dropped into the prompt box), in characters.
INSTRUCTIONS_MAX = 20_000
#: The longest folder name, in characters.
FOLDER_NAME_MAX = 100
#: How deep folders nest: a top-level folder is level 1.
FOLDER_DEPTH_MAX = 3
#: What :func:`delete_folder` does with a folder's contents.
CONTENTS_CHOICES = ("move", "delete")

# A guard on walking up a folder's parents (the tree is never deeper than the limit).
_WALK_LIMIT = 32

_PROMPT_COLUMNS = "id, owner_guid, folder_id, title, instructions, created_at, updated_at"


class NotFound(LookupError):
    """No such prompt or folder, or the caller cannot see it (404)."""


class NotPermitted(PermissionError):
    """The caller sees it, but their role does not allow this (403)."""


class FolderNameTaken(ValueError):
    """A sibling folder already has this name."""

    def __init__(self, name: str) -> None:
        super().__init__(f"A folder named '{name}' is already there")
        self.name = name


class FolderTooDeep(ValueError):
    """Folders would nest deeper than :data:`FOLDER_DEPTH_MAX` levels."""

    def __init__(self) -> None:
        super().__init__(f"Folders nest at most {FOLDER_DEPTH_MAX} levels deep")


class FolderNotEmpty(ValueError):
    """The folder holds prompts or folders: say whether to move or delete them."""

    def __init__(self, prompts: int, folders: int) -> None:
        super().__init__("The folder is not empty: move or delete what it holds")
        self.prompts = prompts
        self.folders = folders


@dataclass(slots=True)
class Visible:
    """What one user can see: System, their own and what is shared with them."""

    system_folders: list[dict[str, Any]] = field(default_factory=list)
    system_prompts: list[dict[str, Any]] = field(default_factory=list)
    folders: list[dict[str, Any]] = field(default_factory=list)
    prompts: list[dict[str, Any]] = field(default_factory=list)
    #: Prompts shared with the user, each with ``role`` and ``owner_guid``.
    shared: list[dict[str, Any]] = field(default_factory=list)


def _now() -> str:
    """UTC now as naive ISO text."""
    return datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ")


def _rank(role: str) -> int:
    return {READER: 1, MODIFIER: 2, OWNER: 3}.get(role, 0)


def _title(value: str) -> str:
    title = (value or "").strip()
    if not title:
        raise ValueError("Give the prompt a title")
    if len(title) > TITLE_MAX:
        raise ValueError(f"A title is at most {TITLE_MAX} characters")
    return title


def _instructions(value: str) -> str:
    text = value or ""
    if not text.strip():
        raise ValueError("Write the prompt's instructions")
    if len(text) > INSTRUCTIONS_MAX:
        raise ValueError(f"Instructions are at most {INSTRUCTIONS_MAX:,} characters")
    return text


def _folder_name(value: str) -> str:
    name = (value or "").strip()
    if not name:
        raise ValueError("Give the folder a name")
    if len(name) > FOLDER_NAME_MAX:
        raise ValueError(f"A folder name is at most {FOLDER_NAME_MAX} characters")
    return name


def _prompt_dict(row: Row) -> dict[str, Any]:
    owner = row["owner_guid"]
    folder = row["folder_id"]
    return {
        "id": int(row["id"]),
        "owner_guid": str(owner) if owner is not None else None,
        "folder_id": int(folder) if folder is not None else None,
        "title": str(row["title"]),
        "instructions": str(row["instructions"]),
        "system": owner is None,
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def _folder_dict(row: Row) -> dict[str, Any]:
    owner = row["owner_guid"]
    parent = row["parent_id"]
    return {
        "id": int(row["id"]),
        "owner_guid": str(owner) if owner is not None else None,
        "parent_id": int(parent) if parent is not None else None,
        "name": str(row["name"]),
        "system": owner is None,
    }


# -- The one access decision ----------------------------------------------------------------


async def _owner_of_prompt(db: Executor, prompt_id: int) -> tuple[bool, str | None]:
    """(exists, owner guid or None for System)."""
    row = await db.fetch_one("SELECT owner_guid FROM canned_prompts WHERE id = ?", (prompt_id,))
    if row is None:
        return False, None
    owner = row["owner_guid"]
    return True, str(owner) if owner is not None else None


async def role_of(
    db: Executor, user_guid: str, prompt_id: int, *, manage_system: bool = False
) -> str | None:
    """The caller's role on a prompt: ``owner``, ``modifier``, ``reader`` or ``None``.

    A System prompt is the ``owner``'s of whoever manages System and every other
    caller's to read.
    """
    if not user_guid:
        return None
    exists, owner = await _owner_of_prompt(db, prompt_id)
    if not exists:
        return None
    if owner is None:
        return OWNER if manage_system else READER
    if owner == user_guid:
        return OWNER
    rows = await db.fetch_all(
        "SELECT role FROM canned_prompt_shares WHERE prompt_id = ? AND grantee IN (?, ?)",
        (prompt_id, user_guid, EVERYONE),
    )
    best: str | None = None
    for row in rows:
        role = str(row["role"])
        if best is None or _rank(role) > _rank(best):
            best = role
    return best


async def require(
    db: Executor,
    user_guid: str,
    prompt_id: int,
    need: str,
    *,
    manage_system: bool = False,
) -> str:
    """The caller's role, when it covers ``need``; raises otherwise."""
    role = await role_of(db, user_guid, prompt_id, manage_system=manage_system)
    if role is None:
        raise NotFound(prompt_id)
    if not allows(role, need):
        raise NotPermitted(prompt_id)
    return role


async def _require_user_owned(db: Executor, user_guid: str, prompt_id: int) -> None:
    """The caller owns this user prompt (sharing and transfer). System: 403."""
    role = await role_of(db, user_guid, prompt_id)
    if role is None:
        raise NotFound(prompt_id)
    _, owner = await _owner_of_prompt(db, prompt_id)
    if owner is None or role != OWNER:
        raise NotPermitted(prompt_id)


async def _folder(
    db: Executor,
    user_guid: str,
    folder_id: int,
    *,
    write: bool,
    manage_system: bool,
) -> dict[str, Any]:
    """A folder the caller sees (and, with ``write``, may change)."""
    if not user_guid:
        raise NotFound(folder_id)
    row = await db.fetch_one(
        "SELECT id, owner_guid, parent_id, name FROM canned_prompt_folders WHERE id = ?",
        (folder_id,),
    )
    if row is None:
        raise NotFound(folder_id)
    folder = _folder_dict(row)
    if folder["system"]:
        if write and not manage_system:
            raise NotPermitted(folder_id)
        return folder
    if folder["owner_guid"] != user_guid:
        raise NotFound(folder_id)
    return folder


def _scope_of(system: bool, user_guid: str) -> str | None:
    """The owner column for a new row: None for System."""
    return None if system else user_guid


def _same_scope(folder: dict[str, Any], owner: str | None) -> None:
    if folder["owner_guid"] != owner:
        raise ValueError("A prompt or folder and its folder belong to the same section")


# -- Prompts --------------------------------------------------------------------------------


async def get_prompt(
    db: Executor, user_guid: str, prompt_id: int, *, manage_system: bool = False
) -> dict[str, Any] | None:
    """A prompt the caller can see, with their ``role``; None otherwise."""
    role = await role_of(db, user_guid, prompt_id, manage_system=manage_system)
    if role is None:
        return None
    row = await db.fetch_one(
        f"SELECT {_PROMPT_COLUMNS} FROM canned_prompts WHERE id = ?", (prompt_id,)
    )
    if row is None:
        return None
    return {**_prompt_dict(row), "role": role}


async def create_prompt(
    db: Executor,
    user_guid: str,
    title: str,
    instructions: str,
    folder_id: int | None = None,
    *,
    system: bool = False,
    manage_system: bool = False,
) -> int:
    """A new prompt: the caller's own, or (``system``, managers only) a System one."""
    if not user_guid:
        raise NotFound(title)
    if system and not manage_system:
        raise NotPermitted(title)
    clean_title, text = _title(title), _instructions(instructions)
    owner = _scope_of(system, user_guid)
    now = _now()
    async with db.transaction() as conn:
        if folder_id is not None:
            folder = await _folder(
                conn, user_guid, folder_id, write=True, manage_system=manage_system
            )
            _same_scope(folder, owner)
        return int(
            await conn.fetch_value(
                "INSERT INTO canned_prompts (owner_guid, folder_id, title, instructions,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
                (owner, folder_id, clean_title, text, now, now),
            )
        )


async def edit_prompt(
    db: Executor,
    user_guid: str,
    prompt_id: int,
    *,
    title: str | None = None,
    instructions: str | None = None,
    manage_system: bool = False,
) -> None:
    """Change a prompt's title or instructions (a modifier or the owner)."""
    changes: list[tuple[str, str]] = []
    if title is not None:
        changes.append(("title", _title(title)))
    if instructions is not None:
        changes.append(("instructions", _instructions(instructions)))
    async with db.transaction() as conn:
        await require(conn, user_guid, prompt_id, MODIFIER, manage_system=manage_system)
        if not changes:
            return
        assignments = ", ".join(f"{column} = ?" for column, _ in changes)
        await conn.execute(
            f"UPDATE canned_prompts SET {assignments}, updated_at = ? WHERE id = ?",
            (*[value for _, value in changes], _now(), prompt_id),
        )


async def move_prompt(
    db: Executor,
    user_guid: str,
    prompt_id: int,
    folder_id: int | None,
    *,
    manage_system: bool = False,
) -> None:
    """Put a prompt in another of its owner's folders, or at the top level (the owner)."""
    async with db.transaction() as conn:
        await require(conn, user_guid, prompt_id, OWNER, manage_system=manage_system)
        _, owner = await _owner_of_prompt(conn, prompt_id)
        if folder_id is not None:
            folder = await _folder(
                conn, user_guid, folder_id, write=True, manage_system=manage_system
            )
            _same_scope(folder, owner)
        await conn.execute(
            "UPDATE canned_prompts SET folder_id = ?, updated_at = ? WHERE id = ?",
            (folder_id, _now(), prompt_id),
        )


async def delete_prompt(
    db: Executor, user_guid: str, prompt_id: int, *, manage_system: bool = False
) -> None:
    """Delete a prompt and its shares (the owner)."""
    async with db.transaction() as conn:
        await require(conn, user_guid, prompt_id, OWNER, manage_system=manage_system)
        await conn.execute("DELETE FROM canned_prompt_shares WHERE prompt_id = ?", (prompt_id,))
        await conn.execute("DELETE FROM canned_prompts WHERE id = ?", (prompt_id,))


# -- Sharing and transfer (user prompts, the owner only) ------------------------------------


async def shares(
    db: Executor, user_guid: str, prompt_id: int, *, manage_system: bool = False
) -> list[Row]:
    """The prompt's shares (grantee, role, shared_by, created_at), for its owner only.

    ``manage_system`` changes nothing here: System prompts are never shared.
    """
    del manage_system
    await _require_user_owned(db, user_guid, prompt_id)
    return await db.fetch_all(
        "SELECT grantee, role, shared_by, created_at FROM canned_prompt_shares "
        "WHERE prompt_id = ? ORDER BY grantee = '*' DESC, created_at, grantee",
        (prompt_id,),
    )


async def owned_shares(db: Executor, user_guid: str) -> dict[int, list[tuple[str, str]]]:
    """The shares of every prompt ``user_guid`` owns: ``{prompt_id: [(grantee, role)]}``."""
    if not user_guid:
        return {}
    rows = await db.fetch_all(
        "SELECT sh.prompt_id, sh.grantee, sh.role FROM canned_prompt_shares sh "
        "JOIN canned_prompts p ON p.id = sh.prompt_id WHERE p.owner_guid = ? "
        "ORDER BY sh.prompt_id, sh.grantee",
        (user_guid,),
    )
    found: dict[int, list[tuple[str, str]]] = {}
    for row in rows:
        found.setdefault(int(row["prompt_id"]), []).append((str(row["grantee"]), str(row["role"])))
    return found


async def share(
    db: Executor,
    user_guid: str,
    prompt_id: int,
    grantee: str,
    role: str,
    *,
    manage_system: bool = False,
) -> ShareChange:
    """Share a prompt with ``grantee`` (a user guid or :data:`EVERYONE`) as ``role``, or
    change the role of an existing share. The owner only; never with the owner."""
    del manage_system
    if role not in SHARE_ROLES:
        raise ValueError(f"role must be one of {', '.join(SHARE_ROLES)}")
    if not grantee:
        raise ValueError("a share needs a grantee")
    async with db.transaction() as conn:
        await _require_user_owned(conn, user_guid, prompt_id)
        if grantee == user_guid:
            raise ValueError("The owner already has the prompt")
        previous = await conn.fetch_value(
            "SELECT role FROM canned_prompt_shares WHERE prompt_id = ? AND grantee = ?",
            (prompt_id, grantee),
        )
        if previous is None:
            await conn.execute(
                "INSERT INTO canned_prompt_shares (prompt_id, grantee, role, shared_by,"
                " created_at) VALUES (?, ?, ?, ?, ?)",
                (prompt_id, grantee, role, user_guid, _now()),
            )
            return ShareChange("added")
        if str(previous) == role:
            return ShareChange("unchanged", str(previous))
        await conn.execute(
            "UPDATE canned_prompt_shares SET role = ? WHERE prompt_id = ? AND grantee = ?",
            (role, prompt_id, grantee),
        )
        return ShareChange("changed", str(previous))


async def unshare(
    db: Executor,
    user_guid: str,
    prompt_id: int,
    grantee: str,
    *,
    manage_system: bool = False,
) -> bool:
    """Remove a share (the owner only). True when there was one."""
    del manage_system
    async with db.transaction() as conn:
        await _require_user_owned(conn, user_guid, prompt_id)
        removed = await conn.execute(
            "DELETE FROM canned_prompt_shares WHERE prompt_id = ? AND grantee = ?",
            (prompt_id, grantee),
        )
    return removed > 0


async def transfer(
    db: Executor,
    user_guid: str,
    prompt_id: int,
    new_owner: str,
    *,
    manage_system: bool = False,
) -> str:
    """Make ``new_owner`` the prompt's owner (the owner only). The prompt goes to the top
    level of the new owner's prompts; the former owner keeps a modifier share and the new
    owner's own share, if any, goes. Returns the prompt's title."""
    del manage_system
    if not new_owner or new_owner == EVERYONE:
        raise ValueError("Name the person who will own the prompt")
    async with db.transaction() as conn:
        await _require_user_owned(conn, user_guid, prompt_id)
        if new_owner == user_guid:
            raise ValueError("You already own this prompt")
        title = str(
            await conn.fetch_value("SELECT title FROM canned_prompts WHERE id = ?", (prompt_id,))
        )
        await conn.execute(
            "UPDATE canned_prompts SET owner_guid = ?, folder_id = NULL, updated_at = ?"
            " WHERE id = ?",
            (new_owner, _now(), prompt_id),
        )
        await conn.execute(
            "DELETE FROM canned_prompt_shares WHERE prompt_id = ? AND grantee IN (?, ?)",
            (prompt_id, new_owner, user_guid),
        )
        await conn.execute(
            "INSERT INTO canned_prompt_shares (prompt_id, grantee, role, shared_by, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (prompt_id, user_guid, MODIFIER, user_guid, _now()),
        )
    return title


# -- Folders --------------------------------------------------------------------------------


async def _depth(db: Executor, folder_id: int | None) -> int:
    """How deep a folder is (a top-level folder is 1; the top level itself is 0)."""
    depth = 0
    current = folder_id
    while current is not None and depth < _WALK_LIMIT:
        depth += 1
        parent = await db.fetch_value(
            "SELECT parent_id FROM canned_prompt_folders WHERE id = ?", (current,)
        )
        current = int(parent) if parent is not None else None
    return depth


async def _subtree(db: Executor, folder_id: int) -> list[tuple[int, int]]:
    """The folder and every folder below it, as (id, level below the folder) pairs."""
    found = [(folder_id, 0)]
    frontier = [folder_id]
    level = 0
    while frontier and level < _WALK_LIMIT:
        level += 1
        marks = ", ".join("?" for _ in frontier)
        rows = await db.fetch_all(
            f"SELECT id FROM canned_prompt_folders WHERE parent_id IN ({marks})",
            tuple(frontier),
        )
        frontier = [int(r["id"]) for r in rows]
        found.extend((child, level) for child in frontier)
    return found


async def _check_name(
    db: Executor,
    owner: str | None,
    parent_id: int | None,
    name: str,
    *,
    ignore: Sequence[int] = (),
) -> None:
    """Refuse a name a sibling already has (ignoring case)."""
    owner_sql = "owner_guid IS NULL" if owner is None else "owner_guid = ?"
    parent_sql = "parent_id IS NULL" if parent_id is None else "parent_id = ?"
    params: list[Any] = []
    if owner is not None:
        params.append(owner)
    if parent_id is not None:
        params.append(parent_id)
    rows = await db.fetch_all(
        f"SELECT id, name FROM canned_prompt_folders WHERE {owner_sql} AND {parent_sql}",
        tuple(params),
    )
    for row in rows:
        if int(row["id"]) not in ignore and str(row["name"]).casefold() == name.casefold():
            raise FolderNameTaken(name)


async def create_folder(
    db: Executor,
    user_guid: str,
    name: str,
    parent_id: int | None = None,
    *,
    system: bool = False,
    manage_system: bool = False,
) -> int:
    """A new folder: the caller's own, or (``system``, managers only) a System one."""
    if not user_guid:
        raise NotFound(name)
    if system and not manage_system:
        raise NotPermitted(name)
    clean = _folder_name(name)
    owner = _scope_of(system, user_guid)
    now = _now()
    async with db.transaction() as conn:
        if parent_id is not None:
            parent = await _folder(
                conn, user_guid, parent_id, write=True, manage_system=manage_system
            )
            _same_scope(parent, owner)
        if await _depth(conn, parent_id) + 1 > FOLDER_DEPTH_MAX:
            raise FolderTooDeep()
        await _check_name(conn, owner, parent_id, clean)
        return int(
            await conn.fetch_value(
                "INSERT INTO canned_prompt_folders (owner_guid, parent_id, name, created_at,"
                " updated_at) VALUES (?, ?, ?, ?, ?) RETURNING id",
                (owner, parent_id, clean, now, now),
            )
        )


async def rename_folder(
    db: Executor,
    user_guid: str,
    folder_id: int,
    name: str,
    *,
    manage_system: bool = False,
) -> None:
    """Rename a folder (its owner, or a manager for a System folder)."""
    clean = _folder_name(name)
    async with db.transaction() as conn:
        folder = await _folder(conn, user_guid, folder_id, write=True, manage_system=manage_system)
        await _check_name(
            conn, folder["owner_guid"], folder["parent_id"], clean, ignore=(folder_id,)
        )
        await conn.execute(
            "UPDATE canned_prompt_folders SET name = ?, updated_at = ? WHERE id = ?",
            (clean, _now(), folder_id),
        )


async def move_folder(
    db: Executor,
    user_guid: str,
    folder_id: int,
    parent_id: int | None,
    *,
    manage_system: bool = False,
) -> None:
    """Move a folder, with everything in it, into another folder of the same owner or to
    the top level. Never into itself or below itself, and never deeper than the limit."""
    async with db.transaction() as conn:
        folder = await _folder(conn, user_guid, folder_id, write=True, manage_system=manage_system)
        subtree = await _subtree(conn, folder_id)
        if parent_id is not None:
            parent = await _folder(
                conn, user_guid, parent_id, write=True, manage_system=manage_system
            )
            _same_scope(parent, folder["owner_guid"])
            if parent_id in {ident for ident, _ in subtree}:
                raise ValueError("A folder cannot go inside itself")
        height = max(level for _, level in subtree)
        if await _depth(conn, parent_id) + 1 + height > FOLDER_DEPTH_MAX:
            raise FolderTooDeep()
        await _check_name(
            conn, folder["owner_guid"], parent_id, folder["name"], ignore=(folder_id,)
        )
        await conn.execute(
            "UPDATE canned_prompt_folders SET parent_id = ?, updated_at = ? WHERE id = ?",
            (parent_id, _now(), folder_id),
        )


async def delete_folder(
    db: Executor,
    user_guid: str,
    folder_id: int,
    contents: str | None = None,
    *,
    manage_system: bool = False,
) -> list[int]:
    """Delete a folder. One holding prompts or folders raises :class:`FolderNotEmpty`
    unless ``contents`` says what to do with them: ``move`` them up to the folder's
    parent (the top level for a top-level folder) or ``delete`` them all. Returns the ids
    of the prompts deleted with it."""
    if contents is not None and contents not in CONTENTS_CHOICES:
        raise ValueError("Choose to move or delete what the folder holds")
    async with db.transaction() as conn:
        folder = await _folder(conn, user_guid, folder_id, write=True, manage_system=manage_system)
        subtree = await _subtree(conn, folder_id)
        ids = [ident for ident, _ in subtree]
        marks = ", ".join("?" for _ in ids)
        inside = await conn.fetch_all(
            f"SELECT id FROM canned_prompts WHERE folder_id IN ({marks})", tuple(ids)
        )
        prompt_ids = sorted(int(r["id"]) for r in inside)
        below = len(ids) - 1
        if (prompt_ids or below) and contents is None:
            raise FolderNotEmpty(len(prompt_ids), below)
        if contents == "move":
            parent = folder["parent_id"]
            children = await conn.fetch_all(
                "SELECT id, name FROM canned_prompt_folders WHERE parent_id = ?",
                (folder_id,),
            )
            for child in children:
                await _check_name(
                    conn,
                    folder["owner_guid"],
                    parent,
                    str(child["name"]),
                    ignore=(folder_id,),
                )
            await conn.execute(
                "UPDATE canned_prompt_folders SET parent_id = ? WHERE parent_id = ?",
                (parent, folder_id),
            )
            await conn.execute(
                "UPDATE canned_prompts SET folder_id = ? WHERE folder_id = ?",
                (parent, folder_id),
            )
            await conn.execute("DELETE FROM canned_prompt_folders WHERE id = ?", (folder_id,))
            return []
        if prompt_ids:
            pmarks = ", ".join("?" for _ in prompt_ids)
            await conn.execute(
                f"DELETE FROM canned_prompt_shares WHERE prompt_id IN ({pmarks})",
                tuple(prompt_ids),
            )
            await conn.execute(
                f"DELETE FROM canned_prompts WHERE id IN ({pmarks})", tuple(prompt_ids)
            )
        for ident, _ in sorted(subtree, key=lambda pair: pair[1], reverse=True):
            await conn.execute("DELETE FROM canned_prompt_folders WHERE id = ?", (ident,))
        return prompt_ids


# -- What a user sees -----------------------------------------------------------------------


async def visible(db: Executor, user_guid: str) -> Visible:
    """Everything ``user_guid`` can see: System folders and prompts, their own folders and
    prompts, and the prompts shared with them (with their best ``role`` and the
    ``owner_guid``). An empty guid sees nothing."""
    found = Visible()
    if not user_guid:
        return found
    folder_sql = "SELECT id, owner_guid, parent_id, name FROM canned_prompt_folders WHERE "
    prompt_sql = f"SELECT {_PROMPT_COLUMNS} FROM canned_prompts WHERE "
    found.system_folders = [
        _folder_dict(r) for r in await db.fetch_all(folder_sql + "owner_guid IS NULL")
    ]
    found.system_prompts = [
        _prompt_dict(r) for r in await db.fetch_all(prompt_sql + "owner_guid IS NULL")
    ]
    found.folders = [
        _folder_dict(r) for r in await db.fetch_all(folder_sql + "owner_guid = ?", (user_guid,))
    ]
    found.prompts = [
        _prompt_dict(r) for r in await db.fetch_all(prompt_sql + "owner_guid = ?", (user_guid,))
    ]
    rows = await db.fetch_all(
        "SELECT p.id, p.owner_guid, p.folder_id, p.title, p.instructions, p.created_at,"
        " p.updated_at, s.role FROM canned_prompts p"
        " JOIN canned_prompt_shares s ON s.prompt_id = p.id"
        " WHERE s.grantee IN (?, ?) AND p.owner_guid IS NOT NULL AND p.owner_guid <> ?",
        (user_guid, EVERYONE, user_guid),
    )
    best: dict[int, dict[str, Any]] = {}
    for row in rows:
        prompt = {**_prompt_dict(row), "role": str(row["role"])}
        held = best.get(prompt["id"])
        if held is None or _rank(prompt["role"]) > _rank(held["role"]):
            best[prompt["id"]] = prompt
    # A shared prompt's folder is its owner's: never shown to the grantee.
    found.shared = [{**p, "folder_id": None} for p in sorted(best.values(), key=lambda p: p["id"])]
    return found


# -- The user's own recent prompts (SC17) ---------------------------------------------------

#: Opens a message holding tool results, stored in the user's place with the role ``user``.
TOOL_RESULTS_PREFIX = "[TOOL_RESULTS]"


async def recent_user_messages(
    db: Executor, user_guid: str, since: str, limit: int
) -> list[dict[str, Any]]:
    """The newest messages ``user_guid`` wrote themselves since ``since``, newest first.

    Only rows with the role ``user`` sent by ``user_guid``, in conversations they may
    still read: the model's messages, other members' messages and conversations the user
    has left never come back. Tool results are stored in the user's place with the role
    ``user``, so the caller still filters those out (:mod:`spark.canned_prompts.suggestions`).
    An empty guid sees nothing.
    """
    if not user_guid or limit <= 0:
        return []
    rows = await db.fetch_all(
        "SELECT id, conversation_id, content, timestamp FROM messages"
        " WHERE user_guid = ? AND role = 'user' AND timestamp >= ?"
        f" AND conversation_id IN ({READABLE_CONVERSATIONS})"
        " ORDER BY id DESC LIMIT ?",
        (user_guid, since, user_guid, int(limit)),
    )
    return [
        {
            "id": int(r["id"]),
            "conversation_id": int(r["conversation_id"]),
            "content": str(r["content"] or ""),
            "timestamp": str(r["timestamp"]),
        }
        for r in rows
    ]


async def proposals_in(db: Executor, user_guid: str, conversation_id: int, marker: str) -> int:
    """How many tool results in a conversation ``user_guid`` may read carry ``marker``.

    Tool results are stored with the role ``user``, opened by :data:`TOOL_RESULTS_PREFIX`;
    a message a person typed never counts, and a conversation the user may not read
    counts nothing.
    """
    if not user_guid:
        return 0
    if "%" in marker or "_" in marker:
        raise ValueError("a marker holds no LIKE wildcards")
    value = await db.fetch_value(
        "SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND role = 'user'"
        " AND content LIKE ? AND content LIKE ?"
        f" AND conversation_id IN ({READABLE_CONVERSATIONS})",
        (conversation_id, TOOL_RESULTS_PREFIX + "%", "%" + marker + "%", user_guid),
    )
    return int(value or 0)
