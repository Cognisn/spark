"""Approval-gated skill authoring: create_skill and update_skill.

Authoring stays SPARK's own, above conduit. What it writes is checked by conduit's
``SKILL.md`` parser before anything reaches the disk, so an authored skill is always one
the model can load; resource paths follow conduit's path rule.

Both write to the acting user's My Skills: the skills folder in personal mode, the
database on a server (:mod:`spark.skills.library`; the turn passes the user's guid and
the database bridge in its tool config). ``update_skill`` changes the user's own skill
or one shared with them as a modifier, never a built-in skill, and keeps any binary
file (a template, for example) the update does not name.
"""

from __future__ import annotations

import logging
import shutil
import uuid
from pathlib import Path, PureWindowsPath
from typing import Any

from conduit.skills import SkillInvalid, parse_skill_md
from conduit.skills.format import resource_path_refusal

from spark.skills.manager import NAME_RE, get_skills_manager, refusal_text

logger = logging.getLogger(__name__)

FILE_MAX = 256 * 1024
SKILL_TOTAL_MAX = 2 * 1024 * 1024

_COMMON_PROPS = {
    "name": {"type": "string", "description": "kebab-case skill name"},
    "description": {
        "type": "string",
        "description": "One-line trigger description shown in every system prompt",
    },
    "instructions": {"type": "string", "description": "Full SKILL.md body in markdown"},
    "resources": {
        "type": "array",
        "description": "Optional bundled text files",
        "items": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
    },
}

_CREATE = {
    "name": "create_skill",
    "description": (
        "Create a new user skill (folder with SKILL.md and optional resources). "
        "The user is always asked to approve this action."
    ),
    "inputSchema": {
        "type": "object",
        "properties": _COMMON_PROPS,
        "required": ["name", "description", "instructions"],
    },
}

_UPDATE = {
    "name": "update_skill",
    "description": (
        "Replace an existing USER skill's contents. Bundled skills cannot be "
        "updated. The user is always asked to approve this action."
    ),
    "inputSchema": _CREATE["inputSchema"],
}


def get_write_tools() -> list[dict[str, Any]]:
    return [dict(_CREATE), dict(_UPDATE)]


def _escapes_skill(raw_path: str) -> bool:
    """True when a resource path could leave the skill folder on any platform.

    Judged under Windows rules, the stricter of the two (both slashes separate
    and drives exist), so a rooted path, a drive or drive-relative path, a UNC
    path, or a parent step in either separator style is refused wherever SPARK runs.
    """
    if not raw_path.strip():
        return True
    parsed = PureWindowsPath(raw_path)
    return bool(parsed.drive or parsed.root or ".." in parsed.parts)


def _quoted(value: str) -> str:
    """``value`` as a double-quoted front matter value (conduit's parser reads it back)."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def skill_md(name: str, description: str, instructions: str) -> str:
    """The SKILL.md an authored skill is written as."""
    return (
        f"---\nname: {name}\ndescription: {_quoted(description.strip())}\n---\n\n"
        f"{instructions.strip()}\n"
    )


def _validate(name: str, description: str, instructions: str, resources: list[dict]) -> str | None:
    """Return an error message, or None when the input is acceptable."""
    if not NAME_RE.match(name) or len(name) > 64:
        return "Skill name must be kebab-case (letters, digits, hyphens), max 64 chars"
    if not description.strip() or len(description) > 1024:
        return "A description of 1 to 1024 characters is required"
    if not instructions.strip():
        return "Instructions must not be empty"
    try:
        parse_skill_md(skill_md(name, description, instructions), expected_name=name)
    except SkillInvalid as refused:
        return f"The skill is not valid: {refusal_text(refused, name)}"
    total = len(instructions.encode("utf-8"))
    for res in resources:
        raw_path = str(res.get("path", ""))
        path = Path(raw_path)
        if _escapes_skill(raw_path):
            return f"Resource path '{res.get('path')}' must be relative, inside the skill"
        if resource_path_refusal(raw_path) is not None:
            return (
                f"Resource path '{res.get('path')}' must be a relative path of letters, "
                "digits, '_', '.' and '-' segments separated by '/'"
            )
        content = res.get("content")
        if not isinstance(content, str):
            return f"Resource '{path}' content must be text"
        size = len(content.encode("utf-8"))
        if size > FILE_MAX:
            return f"Resource '{path}' exceeds the 256KB per-file cap"
        total += size
    if total > SKILL_TOTAL_MAX:
        return "Skill exceeds the 2MB total size cap"
    return None


def write_skill(
    name: str,
    description: str,
    instructions: str,
    resources: list[dict],
    *,
    overwrite: bool,
) -> str:
    """Write the skill folder atomically and reload the manager."""
    manager = get_skills_manager()
    target = manager.user_dir / name
    tmp = manager.user_dir / f".tmp-{name}-{uuid.uuid4().hex[:6]}"
    tmp.mkdir(parents=True)
    try:
        (tmp / "SKILL.md").write_text(
            skill_md(name, description, instructions), encoding="utf-8", newline="\n"
        )
        for res in resources:
            dest = tmp / Path(str(res["path"]))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(res["content"], encoding="utf-8", newline="\n")
        backup = None
        if target.exists():
            if not overwrite:
                raise FileExistsError(name)
            backup = manager.user_dir / f".bak-{name}-{uuid.uuid4().hex[:6]}"
            target.rename(backup)
        tmp.rename(target)
        if backup:
            shutil.rmtree(backup, ignore_errors=True)
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    manager.reload()
    return str(target)


def _server() -> bool:
    from spark import mode

    try:
        return mode.is_server()
    except RuntimeError:
        return False


def _is_text(data: bytes) -> bool:
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _files(name: str, description: str, instructions: str, resources: list[dict]) -> dict:
    files = {"SKILL.md": skill_md(name, description, instructions).encode("utf-8")}
    for res in resources:
        files[str(res["path"]).replace("\\", "/")] = str(res["content"]).encode("utf-8")
    return files


def _write_to_database(
    tool_name: str, name: str, files: dict[str, bytes], config: dict
) -> tuple[str, bool]:
    """create_skill or update_skill in the acting user's My Skills (server mode)."""
    from spark.database import skill_shares
    from spark.database import skills as skills_db
    from spark.skills.library import create_skill, replace_skill
    from spark.skills.manager import SkillValidationError

    user_guid = str(config.get("_user_guid") or "")
    bridge = config.get("_kg_db")
    if not user_guid or bridge is None:
        return "Skills can be written only in a signed-in user's chat", True
    manager = get_skills_manager()
    try:
        if tool_name == "create_skill":
            bridge.call(create_skill, manager, user_guid, name, files)
            return f"Skill '{name}' created in your My Skills and is now available.", False
        view = bridge.call(skills_db.user_view, manager, user_guid)
        skill = view.get_skill(name)
        if not skill or skill.get("id") is None:
            return (
                f"'{name}' is not one of your skills or a skill shared with you "
                "(built-in skills cannot be updated)",
                True,
            )
        if not skill_shares.allows(skill.get("role"), skill_shares.MODIFIER):
            return f"'{name}' is shared with you read-only; ask its owner to change it", True
        existing = bridge.call(skills_db.user_skill_files, user_guid, skill["id"])
        for path, data in existing.items():
            if path not in files and not _is_text(data):
                files[path] = data  # a template or other binary file stays
        bridge.call(replace_skill, manager, user_guid, skill["id"], files)
        return f"Skill '{name}' updated.", False
    except skill_shares.SkillNameTaken:
        return f"A skill named '{name}' already exists; choose another name", True
    except (SkillValidationError, skills_db.SkillTooLarge, ValueError) as refused:
        return str(refused), True
    except (skill_shares.SkillNotFound, skill_shares.SkillNotPermitted):
        return f"'{name}' is not a skill you may change", True


def execute_write(tool_name: str, tool_input: dict, config: dict | None = None) -> tuple[str, bool]:
    """Dispatch create_skill or update_skill. Returns (result_text, is_error)."""
    manager = get_skills_manager()
    name = str(tool_input.get("name", "")).strip()
    description = str(tool_input.get("description", ""))
    instructions = str(tool_input.get("instructions", ""))
    resources = tool_input.get("resources") or []
    if not isinstance(resources, list):
        return "resources must be a list of {path, content} items", True

    error = _validate(name, description, instructions, resources)
    if error:
        return error, True
    if _server():
        return _write_to_database(
            tool_name, name, _files(name, description, instructions, resources), config or {}
        )

    if tool_name == "create_skill":
        if manager.exists(name) or (manager.user_dir / name).exists():
            return f"A skill named '{name}' already exists; choose another name", True
        path = write_skill(name, description, instructions, resources, overwrite=False)
        return f"Skill '{name}' created at {path} and is now available.", False

    # update_skill: user skills only
    existing = manager.get_skill(name)
    if not existing or existing["source"] != "user":
        return (
            f"'{name}' is not an existing user skill (bundled skills cannot be updated)",
            True,
        )
    path = write_skill(name, description, instructions, resources, overwrite=True)
    return f"Skill '{name}' updated at {path}.", False
