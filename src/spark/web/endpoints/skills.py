"""The skills page and its API (SC6 to SC9).

The page has three sections: System Provided Skills (built in; an administrator switches
one off for the whole instance), My Skills (the signed-in user's own) and Shared Skills
(shared with them, with the owner and their role). Personal mode has System and My
Skills only: its skills folder is My Skills and nothing is shared.

On a server every route decides access through the user's view of their skills
(:func:`spark.database.skills.user_view`) and the repositories in
:mod:`spark.database.skill_shares`: another user's skill that is not shared with the
caller answers 404 on every route, a skill they see without the right answers 403. A
reader sees, uses and downloads; a modifier also changes content and resources; only
the owner shares, changes or removes a share, transfers or deletes. Share, unshare,
role change, transfer and delete are audited. Importing a skill needs the skill
authoring permission and writes to the importer's My Skills.

The first server request here after an upgrade moves the instance folder's skills of
earlier releases to the earliest active administrator's My Skills, shared read-only
with everyone (decision 398).
"""

from __future__ import annotations

import asyncio
import io
import logging
import shutil
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from spark import mode
from spark.database import skill_shares
from spark.database import skills as skills_db
from spark.database.skill_shares import (
    EVERYONE,
    MODIFIER,
    OWNER,
    SHARE_ROLES,
    SkillNameTaken,
    SkillNotFound,
    SkillNotPermitted,
)
from spark.identity.access import current_user_guid, has_permission, require_permission
from spark.identity.permissions import SETTINGS_INSTANCE
from spark.instance_settings import access
from spark.skills import library
from spark.skills.manager import SkillValidationError
from spark.tools.registry import permission_name
from spark.web.db import database

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/skills")

#: The largest skill ZIP an import accepts (the skill's own limit applies inside it).
_IMPORT_ZIP_MAX = skills_db.SKILL_MAX

#: Importing writes to the importer's My Skills: the skill authoring permission.
AUTHORING = permission_name("skill_authoring")

_RELOAD = [Depends(require_permission(SETTINGS_INSTANCE))]
_AUTHORING = [Depends(require_permission(AUTHORING))]
_NO_STORE = {"Cache-Control": "no-store"}


def _manager(request: Request) -> Any:
    m = getattr(request.app.state, "skills_manager", None)
    if m is not None:
        return m
    from spark.skills.manager import get_skills_manager

    return get_skills_manager()


def _server() -> bool:
    """Server mode? (False when the mode was never configured, as in some tests.)"""
    try:
        return mode.is_server()
    except RuntimeError:
        return False


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _refused(error: Exception) -> JSONResponse:
    """The answer for a refusal from the repositories or the checks."""
    if isinstance(error, SkillNotFound):
        return _error(404, "Unknown skill")
    if isinstance(error, SkillNotPermitted):
        return _error(403, "Your role on this skill does not allow this")
    if isinstance(error, SkillNameTaken):
        return _error(409, str(error))
    return _error(400, str(error))


_REFUSALS = (
    SkillNotFound,
    SkillNotPermitted,
    SkillNameTaken,
    SkillValidationError,
    skills_db.SkillTooLarge,
    ValueError,
)


# -- The move of the instance folder (server mode) ------------------------------------------


async def _earliest_administrator(request: Request) -> str | None:
    """The SPARK guid of the earliest-created active administrator, if there is one."""
    runtime = getattr(request.app.state, "identity_runtime", None)
    if runtime is None:
        return None
    from warden.identity import UserStatus

    from spark.database import user_identities

    after: str | None = None
    while True:
        page = await runtime.identity.users.list(status=UserStatus.ACTIVE, limit=100, after=after)
        for user in page:
            if await runtime.identity.roles.is_administrator(user.id):
                guid: str = await user_identities.user_guid_for(database(request), str(user.id))
                return guid
        if len(page) < 100:
            return None
        after = runtime.identity.users.cursor(page[-1])


async def _adopt(request: Request) -> None:
    """Move the instance folder's skills to an administrator, once (server mode)."""
    if not _server():
        return
    manager = _manager(request)
    if not any(r["source"] == "user" for r in manager.list_skills()):
        return
    try:
        owner = await _earliest_administrator(request)
        if owner:
            await library.adopt_instance_skills(database(request), manager, owner)
    except Exception:
        logger.warning("The instance skills could not be moved yet", exc_info=True)


# -- Resolving a skill a request names ---------------------------------------------------


async def _view(request: Request) -> Any:
    if not _server():
        return _manager(request)  # personal mode: the skills folder is My Skills
    await _adopt(request)
    return await skills_db.user_view(
        database(request), _manager(request), current_user_guid(request)
    )


def _skill_id(value: Any) -> int | None:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


def _target(view: Any, ident: Any, name: Any) -> dict[str, Any] | None:
    """The skill a request names by ``id`` (a user skill on a server; a name in personal
    mode) or ``name`` (the skill offered under that name), if the caller can see it."""
    if _server():
        if ident not in (None, ""):
            skill_id = _skill_id(ident)
            found = view.record(skill_id) if skill_id is not None else None
            return dict(found) if found is not None else None
        record = view.get_skill(str(name)) if name else None
        return dict(record) if record is not None else None
    key = str(ident if ident not in (None, "") else (name or ""))
    record = view.get_skill(key)
    if record is None:
        return None
    return {**record, "id": key, "role": OWNER if record["source"] == "user" else None}


def _user_skill_id(record: dict[str, Any]) -> int | None:
    """The database id of a server user skill (``None`` for a built-in or folder one)."""
    ident = record.get("id")
    return ident if _server() and isinstance(ident, int) else None


def _can_edit(record: dict[str, Any]) -> bool:
    if record.get("source") != "user" or record.get("legacy"):
        return False
    return skill_shares.allows(record.get("role"), MODIFIER)


# -- The page and the list ---------------------------------------------------------------


@router.get("", response_class=HTMLResponse)
async def skills_page(request: Request) -> HTMLResponse:
    await _adopt(request)
    templates = request.app.state.templates
    page: HTMLResponse = templates.TemplateResponse(request, "skills.html")
    return page


def _shared_summary(shares: list[tuple[str, str]]) -> dict[str, Any]:
    everyone = next((role for grantee, role in shares if grantee == EVERYONE), None)
    people = sum(1 for grantee, _ in shares if grantee != EVERYONE)
    return {"everyone": everyone, "people": people}


@router.get("/api/list")
async def list_skills(request: Request) -> JSONResponse:
    """Every skill the user can see (including invalid and not offered), joined with
    their switch, in three sections: ``system``, ``mine`` and ``shared``.

    ``enabled`` is the user's own switch. ``instance_enabled`` is the administrator's
    (``skills.disabled_builtin``, built-in skills only): a skill the instance has
    switched off is offered to nobody. ``can_switch_builtin`` says whether this user may
    change it, and ``server`` which setting endpoint saves it (``/settings/api/instance``
    on a server, ``/settings/api/save`` in personal mode); both check the administrator
    again on the server. ``offered`` is false for a skill that loses its name to
    another skill the user sees (``note`` says so).
    """
    from spark.web.endpoints.conversations import display_names

    db = database(request)
    me = current_user_guid(request)
    view = await _view(request)
    switched_off = skills_db.disabled_builtin()
    states = await skills_db.get_skill_states(db, me)
    server = _server()
    owned: dict[int, list[tuple[str, str]]] = {}
    owners: dict[str, dict[str, str]] = {}
    if server:
        records = view.records()
        owned = await skill_shares.owned_shares(db, me)
        owners = await display_names(
            request,
            [
                r["owner_guid"]
                for r in records
                if r["section"] == library.SHARED and not r.get("legacy")
            ],
        )
    else:
        records = [
            {
                **r,
                "section": library.SYSTEM if r["source"] == "bundled" else library.MINE,
                "role": OWNER if r["source"] == "user" else None,
                "id": r["name"] if r["source"] == "user" else None,
                "offered": True,
                "note": None,
            }
            for r in view.list_skills(include_invalid=True)
        ]
    out = []
    for skill in records:
        entry: dict[str, Any] = {
            "name": skill["name"],
            "description": skill["description"],
            "source": skill["source"],
            "valid": skill["valid"],
            "error": skill["error"],
            "enabled": states.get(skill["name"], True),
            "instance_enabled": not (
                skill["source"] == "bundled" and skill["name"] in switched_off
            ),
            "section": skill["section"],
            "id": skill.get("id"),
            "role": skill.get("role"),
            "offered": skill.get("offered", True),
            "note": skill.get("note"),
            "can_edit": _can_edit(skill),
        }
        if skill["section"] == library.SHARED:
            if skill.get("legacy"):
                entry["owner"] = "Instance skills folder"
            else:
                entry["owner"] = owners.get(skill["owner_guid"], {}).get("name", "")
        if skill["section"] == library.MINE and server:
            entry["shared"] = _shared_summary(owned.get(skill["id"], []))
        out.append(entry)
    return JSONResponse(
        {
            "skills": out,
            "server": server,
            "sharing": server,
            "can_author": (not server) or has_permission(request, AUTHORING),
            "can_switch_builtin": access.access_check().is_administrator(request),
            "setting": skills_db.SETTING_DISABLED_BUILTIN,
            "switched_off": sorted(switched_off),
        },
        headers=_NO_STORE,
    )


@router.post("/api/toggle")
async def toggle_skill(request: Request) -> JSONResponse:
    data = await request.json()
    name = str(data.get("name", "")).strip()
    if not name:
        return JSONResponse({"error": "name required"}, status_code=400)
    await skills_db.set_skill_enabled(
        database(request),
        name,
        bool(data.get("enabled", True)),
        current_user_guid(request),
    )
    return JSONResponse({"status": "ok"})


# -- Reading a skill ---------------------------------------------------------------------


def _body(folder: Path) -> str:
    from conduit.skills import parse_skill_md

    text = (folder / "SKILL.md").read_text(encoding="utf-8")
    return parse_skill_md(text, expected_name=folder.name).body


@router.get("/api/view")
async def view_skill(request: Request, name: str = "", id: str = "") -> JSONResponse:
    view = await _view(request)
    skill = _target(view, id, name)
    if not skill or not skill["valid"]:
        return _error(404, "Unknown skill")
    folder = Path(skill["path"])
    body: dict[str, Any] = {
        "name": skill["name"],
        "description": skill["description"],
        "source": skill["source"],
        "section": skill.get("section"),
        "id": skill.get("id"),
        "role": skill.get("role"),
        "can_edit": _can_edit(skill),
        "body": _body(folder),
        "resources": sorted(
            p.relative_to(folder).as_posix()
            for p in folder.rglob("*")
            if p.is_file() and p.name != "SKILL.md"
        ),
    }
    if body["can_edit"]:
        body["skill_md"] = (folder / "SKILL.md").read_text(encoding="utf-8")
    return JSONResponse(body, headers=_NO_STORE)


@router.get("/api/download")
async def download_skill(request: Request, name: str = "", id: str = "") -> Any:
    view = await _view(request)
    skill = _target(view, id, name)
    if not skill or not skill["valid"]:
        return _error(404, "Unknown skill")
    root = Path(skill["path"])
    skill_name = skill["name"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                zf.write(path, f"{skill_name}/{path.relative_to(root).as_posix()}")
    buf.seek(0)
    from spark.identity import audit

    await audit.emit_request(
        request,
        audit.EXPORT_DOWNLOADED,
        resource_type="skill",
        resource_id=str(skill.get("id") or skill_name),
        details={"kind": "skill", "source": skill.get("source"), "name": skill_name},
    )
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{skill_name}.zip"'},
    )


# -- Importing and changing a skill ------------------------------------------------------


def _import_to_folder(manager: Any, folder: str, files: dict[str, bytes]) -> None:
    """Personal mode: write an imported skill into the skills folder."""
    if manager.exists(folder) or (manager.user_dir / folder).exists():
        raise SkillNameTaken(folder)
    library.check_skill_files(folder, files, reserved=manager.bundled_names())
    staging = manager.user_dir / f".import-{uuid.uuid4().hex[:6]}"
    try:
        for path, data in files.items():
            dest = staging / folder / Path(*PurePosixPath(path).parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        (staging / folder).rename(manager.user_dir / folder)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    manager.reload()


@router.post("/api/import", dependencies=_AUTHORING)
async def import_skill(request: Request, file: UploadFile = File(...)) -> JSONResponse:
    """A skill folder as a ZIP, into the importer's My Skills."""
    manager = _manager(request)
    payload = await file.read(_IMPORT_ZIP_MAX + 1)
    if len(payload) > _IMPORT_ZIP_MAX:
        return _error(400, f"Zip exceeds the {_IMPORT_ZIP_MAX // (1024 * 1024)}MB import cap")
    folder = ""
    try:
        folder, files = library.files_from_zip(payload, max_bytes=skills_db.SKILL_MAX)
        if _server():
            await _adopt(request)
            await library.create_skill(
                database(request), manager, current_user_guid(request), folder, files
            )
        else:
            await asyncio.to_thread(_import_to_folder, manager, folder, files)
    except SkillNameTaken:
        return _error(400, f"A skill named '{folder}' already exists")
    except _REFUSALS as refused:
        return _refused(refused)
    return JSONResponse({"status": "ok", "name": folder})


async def _editable(request: Request, data: Any) -> dict[str, Any] | JSONResponse:
    """The skill a change names, when the caller may change it (owner or modifier)."""
    view = await _view(request)
    skill = _target(view, data.get("id"), data.get("name"))
    if not skill:
        return _error(404, "Unknown skill")
    if not _can_edit(skill):
        if skill.get("source") != "user" or skill.get("legacy"):
            return _error(400, "Built-in skills cannot be changed")
        return _error(403, "Your role on this skill does not allow this")
    return skill


@router.post("/api/update")
async def update_skill(request: Request) -> JSONResponse:
    """Replace a skill's SKILL.md (owner or modifier); the name stays."""
    data = await request.json()
    skill = await _editable(request, data)
    if isinstance(skill, JSONResponse):
        return skill
    text = str(data.get("skill_md", ""))
    manager = _manager(request)
    try:
        skill_id = _user_skill_id(skill)
        if skill_id is not None:
            db, me = database(request), current_user_guid(request)
            files = await skills_db.user_skill_files(db, me, skill_id)
            files["SKILL.md"] = text.encode("utf-8")
            await library.replace_skill(db, manager, me, skill_id, files)
        else:
            library.check_skill_files(skill["name"], {"SKILL.md": text.encode("utf-8")})
            target = Path(skill["path"]) / "SKILL.md"
            target.write_text(text, encoding="utf-8", newline="\n")
            manager.reload()
    except _REFUSALS as refused:
        return _refused(refused)
    return JSONResponse({"status": "ok"})


@router.post("/api/resource")
async def put_resource(
    request: Request,
    path: str = Form(...),
    file: UploadFile = File(...),
    id: str = Form(""),
    name: str = Form(""),
) -> JSONResponse:
    """Add or replace one resource file of a skill (owner or modifier)."""
    skill = await _editable(request, {"id": id, "name": name})
    if isinstance(skill, JSONResponse):
        return skill
    path = path.strip().replace("\\", "/")
    refusal = library.bad_path(path)
    if path == "SKILL.md" or refusal:
        return _error(400, refusal or "Change SKILL.md with Edit")
    data = await file.read(skills_db.FILE_MAX + 1)
    if len(data) > skills_db.FILE_MAX:
        return _error(400, f"The file is larger than {skills_db.FILE_MAX // (1024 * 1024)} MB")
    try:
        skill_id = _user_skill_id(skill)
        if skill_id is not None:
            await skills_db.put_user_skill_file(
                database(request), current_user_guid(request), skill_id, path, data
            )
        else:
            dest = Path(skill["path"]).joinpath(*PurePosixPath(path).parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
    except _REFUSALS as refused:
        return _refused(refused)
    return JSONResponse({"status": "ok", "path": path})


@router.post("/api/resource/delete")
async def delete_resource(request: Request) -> JSONResponse:
    """Remove one resource file of a skill (owner or modifier)."""
    data = await request.json()
    skill = await _editable(request, data)
    if isinstance(skill, JSONResponse):
        return skill
    path = str(data.get("path", "")).strip()
    if path == "SKILL.md" or library.bad_path(path):
        return _error(400, "Name a resource file of the skill")
    try:
        skill_id = _user_skill_id(skill)
        if skill_id is not None:
            removed = await skills_db.delete_user_skill_file(
                database(request), current_user_guid(request), skill_id, path
            )
        else:
            target = Path(skill["path"]).joinpath(*PurePosixPath(path).parts)
            removed = target.is_file()
            if removed:
                target.unlink()
    except _REFUSALS as refused:
        return _refused(refused)
    if not removed:
        return _error(404, "No such resource")
    return JSONResponse({"status": "ok"})


@router.post("/api/delete")
async def delete_skill(request: Request) -> JSONResponse:
    """Delete one of the user's own skills (the owner only)."""
    data = await request.json()
    view = await _view(request)
    skill = _target(view, data.get("id"), data.get("name"))
    if not skill:
        return _error(404, "Unknown skill")
    if skill["source"] != "user" or skill.get("legacy"):
        return _error(400, "Bundled skills cannot be deleted: they are built in")
    if skill.get("role") != OWNER:
        return _error(403, "Only the skill's owner may delete it")
    skill_id = _user_skill_id(skill)
    if skill_id is None:
        shutil.rmtree(skill["path"])
        _manager(request).reload()
        return JSONResponse({"status": "ok"})
    try:
        name = await skills_db.delete_user_skill(
            database(request), current_user_guid(request), skill_id
        )
    except _REFUSALS as refused:
        return _refused(refused)
    from spark.identity import audit

    await audit.emit_request(
        request,
        audit.SKILL_DELETED,
        resource_type="skill",
        resource_id=str(skill_id),
        details={"name": name},
    )
    return JSONResponse({"status": "ok"})


@router.post("/api/reload", dependencies=_RELOAD)
async def reload_skills(request: Request) -> JSONResponse:
    _manager(request).reload()
    return JSONResponse({"status": "ok"})


# -- Sharing and transfer (server mode) ----------------------------------------------------


async def _owned(request: Request, ident: Any) -> int | JSONResponse:
    """The id of a user skill the caller owns; 404 unseen, 403 seen without owning."""
    if not _server():
        return _error(404, "Not found")
    skill_id = _skill_id(ident)
    if skill_id is None:
        return _error(404, "Unknown skill")
    await _adopt(request)
    try:
        await skill_shares.require(database(request), current_user_guid(request), skill_id, OWNER)
    except _REFUSALS as refused:
        return _refused(refused)
    return skill_id


async def _person(request: Request, warden_id: Any) -> str | None:
    """The SPARK guid of the active user a request names by warden user id."""
    from spark.database import user_identities
    from spark.web.endpoints.conversations import _active_user

    if not warden_id:
        return None
    user = await _active_user(request, str(warden_id))
    if user is None:
        return None
    guid: str = await user_identities.user_guid_for(database(request), str(user.id))
    return guid


@router.get("/api/shares")
async def list_shares(request: Request, id: str = "") -> JSONResponse:
    """Who a skill is shared with (the owner only)."""
    from spark.web.endpoints.conversations import display_names

    skill_id = await _owned(request, id)
    if isinstance(skill_id, JSONResponse):
        return skill_id
    rows = await skill_shares.shares(database(request), current_user_guid(request), skill_id)
    people = [r for r in rows if r["grantee"] != EVERYONE]
    names = await display_names(request, [str(r["grantee"]) for r in people])
    return JSONResponse(
        {
            "everyone": next((r["role"] for r in rows if r["grantee"] == EVERYONE), None),
            "people": [
                {
                    "user_guid": r["grantee"],
                    "name": names[str(r["grantee"])]["name"],
                    "role": r["role"],
                }
                for r in people
            ],
        },
        headers=_NO_STORE,
    )


@router.post("/api/share")
async def share_skill(request: Request) -> JSONResponse:
    """Share a skill with everyone or one active user, read-only or as a modifier, or
    change the role of an existing share (the owner only)."""
    from spark.identity import audit

    data = await request.json()
    skill_id = await _owned(request, data.get("id"))
    if isinstance(skill_id, JSONResponse):
        return skill_id
    role = str(data.get("role", ""))
    if role not in SHARE_ROLES:
        return _error(400, "Choose read-only or modifier")
    grantee: str | None
    if data.get("everyone"):
        grantee = EVERYONE
    elif data.get("user_guid"):
        # A change of role for someone the skill is already shared with.
        grantee = str(data["user_guid"])
        rows = await skill_shares.shares(database(request), current_user_guid(request), skill_id)
        if grantee not in {str(r["grantee"]) for r in rows}:
            grantee = None
    else:
        grantee = await _person(request, data.get("user_id"))
    if not grantee:
        return _error(400, "No active user found")
    try:
        change = await skill_shares.share(
            database(request), current_user_guid(request), skill_id, grantee, role
        )
    except _REFUSALS as refused:
        return _refused(refused)
    if change.outcome != "unchanged":
        action = audit.SKILL_SHARED if change.outcome == "added" else audit.SKILL_SHARE_CHANGED
        await audit.emit_request(
            request,
            action,
            resource_type="skill",
            resource_id=str(skill_id),
            details={
                "grantee": "everyone" if grantee == EVERYONE else grantee,
                "role": role,
                "previous_role": change.previous_role,
            },
        )
    return JSONResponse({"status": "ok", "outcome": change.outcome})


@router.post("/api/unshare")
async def unshare_skill(request: Request) -> JSONResponse:
    """Remove a share (the owner only)."""
    from spark.identity import audit

    data = await request.json()
    skill_id = await _owned(request, data.get("id"))
    if isinstance(skill_id, JSONResponse):
        return skill_id
    grantee = EVERYONE if data.get("everyone") else str(data.get("user_guid") or "")
    if not grantee:
        return _error(400, "Name a share to remove")
    try:
        removed = await skill_shares.unshare(
            database(request), current_user_guid(request), skill_id, grantee
        )
    except _REFUSALS as refused:
        return _refused(refused)
    if not removed:
        return _error(404, "No such share")
    await audit.emit_request(
        request,
        audit.SKILL_UNSHARED,
        resource_type="skill",
        resource_id=str(skill_id),
        details={"grantee": "everyone" if grantee == EVERYONE else grantee},
    )
    return JSONResponse({"status": "ok"})


@router.post("/api/transfer")
async def transfer_skill(request: Request) -> JSONResponse:
    """Give a skill to another active user (the owner only); the former owner keeps a
    modifier share."""
    from spark.identity import audit

    data = await request.json()
    skill_id = await _owned(request, data.get("id"))
    if isinstance(skill_id, JSONResponse):
        return skill_id
    new_owner = await _person(request, data.get("user_id"))
    if not new_owner:
        return _error(400, "No active user found")
    me = current_user_guid(request)
    try:
        name = await skill_shares.transfer(database(request), me, skill_id, new_owner)
    except SkillNameTaken as taken:
        return _error(409, f"They already have a skill named '{taken.name}'")
    except _REFUSALS as refused:
        return _refused(refused)
    await audit.emit_request(
        request,
        audit.SKILL_TRANSFERRED,
        resource_type="skill",
        resource_id=str(skill_id),
        details={"name": name, "from": me, "to": new_owner},
    )
    return JSONResponse({"status": "ok"})
