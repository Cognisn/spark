"""One user's skills: the built-in skills, their own and those shared with them (SC6 to SC9).

On a server a skill a user makes or imports is kept in the database
(:mod:`spark.database.skills`, shared through :mod:`spark.database.skill_shares`), so
every web replica and the worker read the same content. A process that needs a skill
writes it once into its cache folder (:attr:`SkillsManager.cache_dir`), keyed by the
skill's id and revision, and lists and loads it from there through conduit's
filesystem source: conduit's ``SKILL.md`` validation and confined resource reads apply
to every skill a model can load.

:func:`user_view` builds a :class:`SkillView` for one user. A name is offered once
(decision 399): a built-in skill wins, then the user's own skill, then the instance
folder of earlier releases (until it has moved), then the skills shared with the user,
the one created first winning. A skill that loses its name is still listed (Shared
Skills) but not offered. In personal mode the view is the manager itself: the skills
folder is My Skills and nothing is shared.

:func:`adopt_instance_skills` moves the instance folder's skills of earlier releases into
an administrator's My Skills, shared read-only with everyone (decision 398).
"""

from __future__ import annotations

import asyncio
import io
import logging
import shutil
import uuid
import zipfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from conduit.skills import SkillDocument, SkillInvalid, parse_skill_md
from conduit.skills.format import resource_path_refusal

from spark.db.engine import Executor
from spark.skills.manager import (
    NAME_RE,
    SKILL_MD_MAX,
    SkillCatalogue,
    SkillValidationError,
    _parse_skill_dir,
    refusal_text,
)
from spark.skills.source import SparkSkillSource

__all__ = [
    "MINE",
    "SHARED",
    "SYSTEM",
    "SkillView",
    "adopt_instance_skills",
    "bad_path",
    "check_skill_files",
    "files_from_folder",
    "files_from_zip",
    "materialise",
    "user_view",
]

logger = logging.getLogger(__name__)

SYSTEM = "system"
MINE = "mine"
SHARED = "shared"

#: The owner shown for the instance folder's skills before they move.
INSTANCE_OWNER = "instance"

SHADOWED = "Not offered: another skill you can see has this name"

_adopt_lock = asyncio.Lock()


def _server() -> bool:
    from spark import mode

    try:
        return mode.is_server()
    except RuntimeError:
        return False


# -- Checking a skill's files ------------------------------------------------------------


def bad_path(path: str) -> str | None:
    """Why a skill file path is refused, or ``None``."""
    if not path or path.startswith("/") or "\\" in path or ":" in path:
        return f"'{path}' must be a relative path inside the skill"
    if ".." in PurePosixPath(path).parts:
        return f"'{path}' must stay inside the skill"
    if path != "SKILL.md" and resource_path_refusal(path) is not None:
        return (
            f"'{path}' must be a relative path of letters, digits, '_', '.' and '-' "
            "segments separated by '/'"
        )
    return None


def check_skill_files(
    name: str, files: Mapping[str, bytes], *, reserved: frozenset[str] = frozenset()
) -> SkillDocument:
    """Check a skill's name and files before they are stored; its parsed ``SKILL.md``.

    The name must be kebab-case and not a built-in skill's (``reserved``); ``SKILL.md``
    must pass conduit's parser with that name; every path must be a safe relative path
    under conduit's rule; the sizes are checked again when stored.
    """
    if not NAME_RE.match(name) or len(name) > 64:
        raise SkillValidationError(
            "Skill name must be kebab-case (letters, digits, hyphens), max 64 chars"
        )
    if name in reserved:
        raise SkillValidationError(f"A built-in skill is called '{name}'; choose another name")
    for path in files:
        refusal = bad_path(path)
        if refusal is not None:
            raise SkillValidationError(refusal)
    # Word and PowerPoint templates (SC11, SC12): no macro-enabled files, a limited count.
    from spark.skills.templates import check_skill_templates

    check_skill_templates(files)
    data = files.get("SKILL.md")
    if data is None:
        raise SkillValidationError("SKILL.md is missing")
    if len(data) > SKILL_MD_MAX:
        raise SkillValidationError(f"SKILL.md exceeds {SKILL_MD_MAX // 1024}KB")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SkillValidationError("SKILL.md is not UTF-8 text") from None
    try:
        return parse_skill_md(text, expected_name=name)
    except SkillInvalid as refused:
        raise SkillValidationError(f"Invalid skill: {refusal_text(refused, name)}") from None


def files_from_folder(folder: Path) -> dict[str, bytes]:
    """Every regular file under ``folder`` by relative path (links are left out)."""
    found: dict[str, bytes] = {}
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        found[path.relative_to(folder).as_posix()] = path.read_bytes()
    return found


def files_from_zip(payload: bytes, *, max_bytes: int) -> tuple[str, dict[str, bytes]]:
    """The one skill folder in a ZIP: its name and its files. Refuses unsafe entries,
    links, more than one top-level folder, a missing ``SKILL.md`` and an archive whose
    content is larger than ``max_bytes``."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile:
        raise SkillValidationError("Not a valid zip file") from None
    tops: set[str] = set()
    entries = []
    total = 0
    for info in archive.infolist():
        parts = PurePosixPath(info.filename.replace("\\", "/")).parts
        if not parts:
            continue
        if info.filename.startswith(("/", "\\")) or ".." in parts or ":" in parts[0]:
            raise SkillValidationError("Zip contains unsafe paths")
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise SkillValidationError("Zip contains symlinks")
        if parts[0] == "__MACOSX":
            continue
        tops.add(parts[0])
        if info.is_dir() or len(parts) < 2:
            continue
        total += info.file_size
        if total > max_bytes:
            raise SkillValidationError(f"The skill is larger than {max_bytes // (1024 * 1024)} MB")
        entries.append((info, "/".join(parts[1:])))
    if len(tops) != 1:
        raise SkillValidationError("Zip must contain exactly one skill folder")
    folder = tops.pop()
    files = {relative: archive.read(info) for info, relative in entries}
    if "SKILL.md" not in files:
        raise SkillValidationError("Skill folder must contain SKILL.md")
    return folder, files


# -- The cache of materialised skills ----------------------------------------------------


def _cached(cache_dir: Path, skill_id: int, revision: int) -> Path:
    return cache_dir / f"{skill_id}-r{revision}"


def materialise(
    cache_dir: Path, skill_id: int, revision: int, name: str, files: Mapping[str, bytes]
) -> Path:
    """Write a skill revision into the cache (once; atomically) and return the folder
    that holds its skill folder. Older revisions of the skill are removed."""
    target = _cached(cache_dir, skill_id, revision)
    if (target / name / "SKILL.md").is_file():
        return target
    cache_dir.mkdir(parents=True, exist_ok=True)
    staging = cache_dir / f".tmp-{skill_id}-{uuid.uuid4().hex[:8]}"
    try:
        for path, data in files.items():
            if bad_path(path) is not None:
                continue  # never stored: checked on the way in
            dest = staging / name / Path(*PurePosixPath(path).parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        try:
            staging.rename(target)
        except OSError:
            if not (target / name / "SKILL.md").is_file():
                raise  # not another process writing the same revision first
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    for old in cache_dir.glob(f"{skill_id}-r*"):
        if old != target:
            shutil.rmtree(old, ignore_errors=True)
    return target


def _materialised(cache_dir: Path, skill_id: int, revision: int, name: str) -> Path | None:
    target = _cached(cache_dir, skill_id, revision)
    return target if (target / name / "SKILL.md").is_file() else None


# -- One user's view -----------------------------------------------------------------------


class SkillView(SkillCatalogue):
    """The skills one user can see, as the manager's read interface (server mode).

    :meth:`list_skills` and :meth:`get_skill` give the offered skills, one per name;
    :meth:`records` gives every skill for the page, with its section, role and whether
    it is offered.
    """

    def __init__(self, manager: Any, records: Sequence[dict[str, Any]]) -> None:
        self._manager = manager
        self._records = [dict(r) for r in records]
        self._skills = {r["name"]: r for r in self._records if r["valid"] and r["offered"]}
        self._invalid = [r for r in self._records if not r["valid"]]

    def records(self) -> list[dict[str, Any]]:
        """Every skill the user can see, offered or not, valid or not, in order."""
        return [dict(r) for r in self._records]

    def record(self, skill_id: int) -> dict[str, Any] | None:
        """The user skill ``skill_id`` if the user can see it."""
        for r in self._records:
            if r.get("id") == skill_id:
                return dict(r)
        return None

    def source(self, enabled: Any = None) -> SparkSkillSource:
        """The offered skills as a conduit skill source, limited to ``enabled`` names."""
        extra: list[Path] = []
        legacy_added = False
        for r in self._records:
            if r["section"] == SYSTEM or not (r["valid"] and r["offered"]):
                continue
            if r.get("legacy"):
                if not legacy_added:
                    extra.append(Path(self._manager.user_dir))
                    legacy_added = True
                continue
            extra.append(Path(r["path"]).parent)
        return SparkSkillSource(None, self._manager.bundled_dir, enabled=enabled, extra=extra)


def _system_and_legacy(
    manager: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    system: list[dict[str, Any]] = []
    legacy: list[dict[str, Any]] = []
    for record in manager.list_skills(include_invalid=True):
        if record["source"] == "bundled":
            system.append({**record, "section": SYSTEM, "role": None, "id": None})
        else:
            legacy.append(
                {
                    **record,
                    "section": SHARED,
                    "role": "reader",
                    "id": None,
                    "owner_guid": INSTANCE_OWNER,
                    "legacy": True,
                }
            )
    return system, legacy


def build_view(manager: Any, entries: Sequence[tuple[dict[str, Any], Path]]) -> SkillView:
    """A view over the manager's built-in skills, its instance folder (server mode,
    until it moves) and the user skills in ``entries`` (row, materialised folder)."""
    system, legacy = _system_and_legacy(manager)
    own: list[dict[str, Any]] = []
    shared: list[dict[str, Any]] = []
    for row, folder in entries:
        record = _parse_skill_dir(folder / row["name"], "user")
        record.update(
            {
                "id": row["id"],
                "owner_guid": row["owner_guid"],
                "role": row["role"],
                "revision": row["revision"],
                "section": MINE if row["role"] == "owner" else SHARED,
                "created_at": row["created_at"],
            }
        )
        (own if row["role"] == "owner" else shared).append(record)
    taken: set[str] = set()
    ordered: list[dict[str, Any]] = []
    for record in [*system, *own, *legacy, *shared]:
        record.setdefault("offered", True)
        record.setdefault("note", None)
        if record["valid"]:
            if record["name"] in taken:
                record["offered"] = False
                record["note"] = SHADOWED
            else:
                taken.add(record["name"])
        ordered.append(record)
    return SkillView(manager, ordered)


async def user_view(db: Executor, manager: Any, user_guid: str) -> Any:
    """``user_guid``'s skills: the manager in personal mode, a :class:`SkillView` on a
    server (built-in, own, shared with them; materialised into the cache as needed)."""
    if not _server():
        return manager
    from spark.database import skills as skills_db

    entries: list[tuple[dict[str, Any], Path]] = []
    cache_dir = Path(manager.cache_dir)
    for row in await skills_db.visible_user_skills(db, user_guid):
        folder = _materialised(cache_dir, row["id"], row["revision"], row["name"])
        if folder is None:
            files = await skills_db.user_skill_files(db, user_guid, row["id"])
            folder = await asyncio.to_thread(
                materialise, cache_dir, row["id"], row["revision"], row["name"], files
            )
        entries.append((row, folder))
    view = build_view(manager, entries)
    manager.remember_view(user_guid, view)
    return view


def system_view(manager: Any) -> Any:
    """What a server offers a caller it cannot name: the built-in skills and the
    instance folder until it moves (personal mode: the manager)."""
    if not _server():
        return manager
    return build_view(manager, [])


# -- Writing a user's skills (server mode) -----------------------------------------------


async def create_skill(
    db: Executor, manager: Any, user_guid: str, name: str, files: Mapping[str, bytes]
) -> int:
    """Check and store a new skill in ``user_guid``'s My Skills; its id."""
    from spark.database import skills as skills_db

    document = check_skill_files(name, files, reserved=manager.bundled_names())
    return await skills_db.create_user_skill(
        db, user_guid, name, document.description, document.version, files
    )


async def replace_skill(
    db: Executor,
    manager: Any,
    user_guid: str,
    skill_id: int,
    files: Mapping[str, bytes],
) -> int:
    """Check and store new content for a skill the caller may change; the revision."""
    from spark.database import skill_shares
    from spark.database import skills as skills_db

    skill = await skills_db.get_user_skill(db, user_guid, skill_id)
    if skill is None:
        raise skill_shares.SkillNotFound(skill_id)
    if not skill_shares.allows(skill["role"], skill_shares.MODIFIER):
        raise skill_shares.SkillNotPermitted(skill_id)
    document = check_skill_files(skill["name"], files)
    return await skills_db.replace_user_skill(
        db, user_guid, skill_id, document.description, document.version, files
    )


async def adopt_instance_skills(db: Executor, manager: Any, owner_guid: str) -> list[str]:
    """Move the instance folder's valid skills into ``owner_guid``'s My Skills, each
    shared read-only with everyone, then set the folders aside (kept, never deleted)
    in a ``.adopted-<UTC time>`` folder. Idempotent per owner and name; returns the
    names moved. A folder that is not a valid skill stays where it is."""
    from spark.database import skill_shares
    from spark.database import skills as skills_db

    async with _adopt_lock:
        legacy = [r for r in manager.list_skills() if r["source"] == "user"]
        if not legacy or not owner_guid:
            return []
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        aside = Path(manager.user_dir) / f".adopted-{stamp}"
        moved: list[str] = []
        for record in legacy:
            folder = Path(record["path"])
            name = record["name"]
            files = await asyncio.to_thread(files_from_folder, folder)
            try:
                document = check_skill_files(name, files, reserved=manager.bundled_names())
                if await skills_db.own_skill_id(db, owner_guid, name) is None:
                    skill_id = await skills_db.create_user_skill(
                        db,
                        owner_guid,
                        name,
                        document.description,
                        document.version,
                        files,
                    )
                    await skill_shares.share(
                        db,
                        owner_guid,
                        skill_id,
                        skill_shares.EVERYONE,
                        skill_shares.READER,
                    )
            except (SkillValidationError, skills_db.SkillTooLarge) as refused:
                logger.warning("Instance skill %s stays in the folder: %s", name, refused)
                continue
            aside.mkdir(parents=True, exist_ok=True)
            folder.rename(aside / folder.name)
            moved.append(name)
        manager.reload()
        if moved:
            logger.info("Moved %d instance skills to an administrator's My Skills", len(moved))
        return moved
