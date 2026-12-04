"""The list of canned prompts one user sees, in three sections (SC13, SC14).

:func:`build` turns :class:`spark.database.canned_prompts.Visible` into the answer of
``GET /api/canned-prompts``, which the management page and the chat page's drop-down
both read::

    {
      "server": bool, "sharing": bool, "can_manage_system": bool,
      "limits": {"title": 200, "instructions": 20000, "folder_name": 100, "folder_depth": 3},
      "system": Section,
      "mine": Section,
      "shared": {"owners": [{"owner_guid": str, "owner": str, "prompts": [Prompt]}]} | None,
    }

    Section = {"folders": [Folder], "prompts": [Prompt]}      # prompts at the top level
    Folder  = {"id", "name", "parent_id", "folders": [Folder], "prompts": [Prompt]}
    Prompt  = {"id", "title", "instructions", "folder_id", "section", "role",
               "can_edit", "can_manage"}
              + "shared": {"everyone": role | None, "people": int}   (mine, on a server)
              + "owner_guid", "owner"                                (shared)

Folders and prompts are sorted by name and title, ignoring case. ``can_edit`` says the
caller may change the title and instructions, ``can_manage`` that they may also move and
delete it (and, for their own prompts on a server, share and transfer it). ``shared`` is
None in personal mode, where nothing is shared.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from spark.database import canned_prompts as repo
from spark.database.skill_shares import EVERYONE, MODIFIER, OWNER, READER, allows

__all__ = ["MINE", "SHARED", "SYSTEM", "build", "limits", "shared_summary"]

SYSTEM = "system"
MINE = "mine"
SHARED = "shared"


def limits() -> dict[str, int]:
    """The limits the page states and checks before sending."""
    return {
        "title": repo.TITLE_MAX,
        "instructions": repo.INSTRUCTIONS_MAX,
        "folder_name": repo.FOLDER_NAME_MAX,
        "folder_depth": repo.FOLDER_DEPTH_MAX,
    }


def shared_summary(shares: Iterable[tuple[str, str]]) -> dict[str, Any]:
    """Who one of the user's prompts is shared with: the everyone role and a count."""
    pairs = list(shares)
    everyone = next((role for grantee, role in pairs if grantee == EVERYONE), None)
    return {
        "everyone": everyone,
        "people": sum(1 for grantee, _ in pairs if grantee != EVERYONE),
    }


def _prompt(prompt: Mapping[str, Any], section: str, role: str) -> dict[str, Any]:
    return {
        "id": prompt["id"],
        "title": prompt["title"],
        "instructions": prompt["instructions"],
        "folder_id": prompt["folder_id"],
        "section": section,
        "role": role,
        "can_edit": allows(role, MODIFIER),
        "can_manage": allows(role, OWNER),
    }


def _by_title(prompts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(prompts, key=lambda p: (str(p["title"]).casefold(), p["id"]))


def _section(
    folders: list[dict[str, Any]],
    prompts: list[dict[str, Any]],
    entry: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    """A section: its folders as a tree, each holding its prompts, and the top level's."""
    nodes = {
        f["id"]: {
            "id": f["id"],
            "name": f["name"],
            "parent_id": f["parent_id"],
            "folders": [],
            "prompts": [],
        }
        for f in folders
    }
    top: list[dict[str, Any]] = []
    for node in nodes.values():
        parent = nodes.get(node["parent_id"]) if node["parent_id"] is not None else None
        (parent["folders"] if parent is not None else top).append(node)
    loose: list[dict[str, Any]] = []
    for prompt in prompts:
        shown = entry(prompt)
        holder = nodes.get(prompt["folder_id"]) if prompt["folder_id"] is not None else None
        (holder["prompts"] if holder is not None else loose).append(shown)

    def tidy(level: list[dict[str, Any]]) -> list[dict[str, Any]]:
        level.sort(key=lambda f: (str(f["name"]).casefold(), f["id"]))
        for node in level:
            node["folders"] = tidy(node["folders"])
            node["prompts"] = _by_title(node["prompts"])
        return level

    return {"folders": tidy(top), "prompts": _by_title(loose)}


def build(
    seen: repo.Visible,
    *,
    server: bool,
    manage_system: bool,
    owned: Mapping[int, list[tuple[str, str]]],
    owner_names: Mapping[str, str],
) -> dict[str, Any]:
    """The list one user sees (the shape in the module docstring).

    ``owned`` holds the shares of the user's own prompts and ``owner_names`` the
    display name of each owner of a prompt shared with them (both server only).
    """
    system_role = OWNER if manage_system else READER

    def system_entry(prompt: dict[str, Any]) -> dict[str, Any]:
        return _prompt(prompt, SYSTEM, system_role)

    def mine_entry(prompt: dict[str, Any]) -> dict[str, Any]:
        shown = _prompt(prompt, MINE, OWNER)
        if server:
            shown["shared"] = shared_summary(owned.get(prompt["id"], []))
        return shown

    shared: dict[str, Any] | None = None
    if server:
        groups: dict[str, list[dict[str, Any]]] = {}
        for prompt in seen.shared:
            shown = _prompt(prompt, SHARED, str(prompt["role"]))
            owner_guid = str(prompt["owner_guid"])
            shown["owner_guid"] = owner_guid
            shown["owner"] = owner_names.get(owner_guid, "")
            groups.setdefault(owner_guid, []).append(shown)
        owners = [
            {
                "owner_guid": guid,
                "owner": owner_names.get(guid, ""),
                "prompts": _by_title(prompts),
            }
            for guid, prompts in groups.items()
        ]
        owners.sort(key=lambda o: (str(o["owner"]).casefold(), o["owner_guid"]))
        shared = {"owners": owners}

    return {
        "server": server,
        "sharing": server,
        "can_manage_system": manage_system,
        "limits": limits(),
        SYSTEM: _section(seen.system_folders, seen.system_prompts, system_entry),
        MINE: _section(seen.folders, seen.prompts, mine_entry),
        SHARED: shared,
    }
