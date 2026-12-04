"""The canned prompts page and its API (SC13, SC14).

``/canned-prompts`` is the management page; ``/api/canned-prompts`` lists what the
signed-in user sees (System, My Canned Prompts and Shared, the shape in
:mod:`spark.canned_prompts.listing`) and changes it:

* ``POST /api/canned-prompts``: create (``title``, ``instructions``, ``folder_id``,
  ``system``); ``GET``, ``PATCH`` and ``DELETE /api/canned-prompts/{id}``: read, edit
  (``title``, ``instructions``) and delete; ``POST .../{id}/move`` (``folder_id``);
* ``GET`` and ``POST /api/canned-prompts/preferences`` (``suggest``): whether the model
  may suggest a canned prompt unprompted (SC17), the user's own preference;
* ``GET .../{id}/shares``, ``POST .../{id}/share``, ``.../{id}/unshare`` and
  ``.../{id}/transfer``: sharing as on the skills page (server mode; 404 in personal
  mode);
* ``POST /api/canned-prompts/folders`` (``name``, ``parent_id``, ``system``),
  ``PATCH .../folders/{id}`` (``name``), ``POST .../folders/{id}/move`` (``parent_id``)
  and ``DELETE .../folders/{id}?contents=move|delete``: a folder holding prompts or
  folders answers 409 with what it holds until the caller chooses.

Every decision is the repository's (:mod:`spark.database.canned_prompts`): another
user's prompt or folder that is not shared with the caller answers 404 on every route,
one they see without the right answers 403. System prompts and folders are changed only
by holders of ``spark.canned_prompts.system``. Writes are CSRF protected by the request
guard, and every route answers 401 signed out on a server. Create, edit, delete, share,
share change, unshare and transfer are audited, without the title or instructions.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from spark import mode
from spark.canned_prompts import listing, suggestions
from spark.database import canned_prompts as repo
from spark.database.skill_shares import EVERYONE, SHARE_ROLES
from spark.identity import audit
from spark.identity.access import current_user_guid, has_permission
from spark.identity.permissions import CANNED_PROMPTS_SYSTEM
from spark.web.db import database

logger = logging.getLogger(__name__)

router = APIRouter()

API = "/api/canned-prompts"
RESOURCE = "canned_prompt"
_NO_STORE = {"Cache-Control": "no-store"}


class _BadRequest(ValueError):
    """The request itself is malformed (400)."""


def _server() -> bool:
    """Server mode? (False when the mode was never configured, as in some tests.)"""
    try:
        return mode.is_server()
    except RuntimeError:
        return False


def _error(status: int, message: str, **extra: Any) -> JSONResponse:
    return JSONResponse({"error": message, **extra}, status_code=status)


def _refused(error: Exception) -> JSONResponse:
    """The answer for a refusal from the repository or the request."""
    if isinstance(error, repo.NotFound):
        return _error(404, "Not found")
    if isinstance(error, repo.NotPermitted):
        return _error(403, "Your role does not allow this")
    if isinstance(error, repo.FolderNotEmpty):
        return _error(
            409,
            str(error),
            prompts=error.prompts,
            folders=error.folders,
            choices=list(repo.CONTENTS_CHOICES),
        )
    if isinstance(error, repo.FolderNameTaken):
        return _error(409, str(error))
    return _error(400, str(error))


_REFUSALS = (repo.NotFound, repo.NotPermitted, ValueError)


def _manages_system(request: Request) -> bool:
    return has_permission(request, CANNED_PROMPTS_SYSTEM)


async def _body(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError) as bad:
        raise _BadRequest("Send a JSON object") from bad
    if not isinstance(data, dict):
        raise _BadRequest("Send a JSON object")
    return data


def _optional_id(data: dict[str, Any], key: str) -> int | None:
    """A folder id from the body: a whole number, or null for the top level."""
    value = data.get(key)
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise _BadRequest(f"{key} must be a folder id")
    try:
        return int(value)
    except ValueError as bad:
        raise _BadRequest(f"{key} must be a folder id") from bad


def _text(data: dict[str, Any], key: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise _BadRequest(f"{key} must be text")
    return value


async def _audit(request: Request, action: str, prompt_id: int, **details: Any) -> None:
    await audit.emit_request(
        request,
        action,
        resource_type=RESOURCE,
        resource_id=str(prompt_id),
        details=details or None,
    )


# -- The page and the list ------------------------------------------------------------------


@router.get("/canned-prompts", response_class=HTMLResponse)
async def canned_prompts_page(request: Request) -> HTMLResponse:
    current_user_guid(request)  # 401 signed out on a server
    templates = request.app.state.templates
    page: HTMLResponse = templates.TemplateResponse(request, "canned_prompts.html")
    return page


@router.get(API)
async def list_canned_prompts(request: Request) -> JSONResponse:
    """Everything the user sees, in System, Mine and Shared (see the listing module)."""
    from spark.web.endpoints.conversations import display_names

    db = database(request)
    me = current_user_guid(request)
    server = _server()
    seen = await repo.visible(db, me)
    owned: dict[int, list[tuple[str, str]]] = {}
    names: dict[str, str] = {}
    if server:
        owned = await repo.owned_shares(db, me)
        found = await display_names(request, [str(p["owner_guid"]) for p in seen.shared])
        names = {guid: value["name"] for guid, value in found.items()}
    else:
        seen.shared = []
    body = listing.build(
        seen,
        server=server,
        manage_system=_manages_system(request),
        owned=owned,
        owner_names=names,
    )
    return JSONResponse(body, headers=_NO_STORE)


# -- The "Suggest canned prompts" preference (SC17) ------------------------------------------

PREFERENCES = API + "/preferences"


def _save_personal(request: Request, on: bool) -> None:
    """Personal mode: write the preference to ``config.yaml`` and reload the settings."""
    import yaml

    from spark.core.application import _get_config_path

    path = _get_config_path()
    raw = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}
    if not isinstance(raw, dict):
        raw = {}
    section = raw.get("canned_prompts")
    if not isinstance(section, dict):
        section = {}
        raw["canned_prompts"] = section
    section["suggest"] = on
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        yaml.safe_dump(raw, fh, default_flow_style=False, sort_keys=False)
    ctx = getattr(request.app.state, "ctx", None)
    if ctx is not None:
        ctx.settings.reload()


@router.get(PREFERENCES)
async def get_preferences(request: Request) -> JSONResponse:
    """Whether the model may suggest canned prompts to the signed-in user unprompted."""
    me = current_user_guid(request)
    on = await suggestions.suggestions_on(database(request), me, server=_server())
    return JSONResponse({"suggest": on}, headers=_NO_STORE)


@router.post(PREFERENCES)
async def save_preferences(request: Request) -> JSONResponse:
    """Turn the model's unprompted suggestions on or off for the signed-in user
    (``{"suggest": bool}``); an explicit request in the chat works either way."""
    me = current_user_guid(request)
    try:
        data = await _body(request)
    except _BadRequest as bad:
        return _error(400, str(bad))
    value = data.get("suggest")
    if not isinstance(value, bool):
        return _error(400, "suggest must be true or false")
    if _server():
        await suggestions.set_suggestions(database(request), me, value)
    else:
        try:
            _save_personal(request, value)
        except OSError:
            logger.exception("Could not save the canned prompt suggestions preference")
            return _error(500, "The preference could not be saved")
    return JSONResponse({"status": "ok", "suggest": value})


# -- Prompts --------------------------------------------------------------------------------


@router.post(API)
async def create_canned_prompt(request: Request) -> JSONResponse:
    me = current_user_guid(request)
    try:
        data = await _body(request)
        system = bool(data.get("system"))
        prompt_id = await repo.create_prompt(
            database(request),
            me,
            _text(data, "title") or "",
            _text(data, "instructions") or "",
            _optional_id(data, "folder_id"),
            system=system,
            manage_system=_manages_system(request),
        )
    except _REFUSALS as refused:
        return _refused(refused)
    await _audit(request, audit.CANNED_PROMPT_CREATED, prompt_id, system=system)
    return JSONResponse({"status": "ok", "id": prompt_id})


@router.get(API + "/{prompt_id}")
async def get_canned_prompt(request: Request, prompt_id: int) -> JSONResponse:
    me = current_user_guid(request)
    found = await repo.get_prompt(
        database(request), me, prompt_id, manage_system=_manages_system(request)
    )
    if found is None:
        return _error(404, "Not found")
    # A shared prompt's folder is its owner's, never shown to the grantee.
    own_folder = found["system"] or found["owner_guid"] == me
    return JSONResponse(
        {
            "id": found["id"],
            "title": found["title"],
            "instructions": found["instructions"],
            "folder_id": found["folder_id"] if own_folder else None,
            "system": found["system"],
            "role": found["role"],
        },
        headers=_NO_STORE,
    )


@router.patch(API + "/{prompt_id}")
async def edit_canned_prompt(request: Request, prompt_id: int) -> JSONResponse:
    me = current_user_guid(request)
    try:
        data = await _body(request)
        await repo.edit_prompt(
            database(request),
            me,
            prompt_id,
            title=_text(data, "title"),
            instructions=_text(data, "instructions"),
            manage_system=_manages_system(request),
        )
    except _REFUSALS as refused:
        return _refused(refused)
    await _audit(request, audit.CANNED_PROMPT_EDITED, prompt_id)
    return JSONResponse({"status": "ok"})


@router.post(API + "/{prompt_id}/move")
async def move_canned_prompt(request: Request, prompt_id: int) -> JSONResponse:
    me = current_user_guid(request)
    try:
        data = await _body(request)
        await repo.move_prompt(
            database(request),
            me,
            prompt_id,
            _optional_id(data, "folder_id"),
            manage_system=_manages_system(request),
        )
    except _REFUSALS as refused:
        return _refused(refused)
    return JSONResponse({"status": "ok"})


@router.delete(API + "/{prompt_id}")
async def delete_canned_prompt(request: Request, prompt_id: int) -> JSONResponse:
    me = current_user_guid(request)
    try:
        await repo.delete_prompt(
            database(request), me, prompt_id, manage_system=_manages_system(request)
        )
    except _REFUSALS as refused:
        return _refused(refused)
    await _audit(request, audit.CANNED_PROMPT_DELETED, prompt_id)
    return JSONResponse({"status": "ok"})


# -- Sharing and transfer (server mode) -----------------------------------------------------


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


async def _owned(request: Request, prompt_id: int) -> JSONResponse | None:
    """None when the caller owns this user prompt; the refusal otherwise (404 in personal
    mode, where nothing is shared)."""
    if not _server():
        return _error(404, "Not found")
    try:
        await repo.shares(database(request), current_user_guid(request), prompt_id)
    except _REFUSALS as refused:
        return _refused(refused)
    return None


@router.get(API + "/{prompt_id}/shares")
async def list_shares(request: Request, prompt_id: int) -> JSONResponse:
    """Who a prompt is shared with (the owner only)."""
    from spark.web.endpoints.conversations import display_names

    refused = await _owned(request, prompt_id)
    if refused is not None:
        return refused
    rows = await repo.shares(database(request), current_user_guid(request), prompt_id)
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


@router.post(API + "/{prompt_id}/share")
async def share_canned_prompt(request: Request, prompt_id: int) -> JSONResponse:
    """Share a prompt with everyone or one active user, read-only or as a modifier, or
    change the role of an existing share (the owner only)."""
    refused = await _owned(request, prompt_id)
    if refused is not None:
        return refused
    me = current_user_guid(request)
    try:
        data = await _body(request)
    except _BadRequest as bad:
        return _refused(bad)
    role = str(data.get("role", ""))
    if role not in SHARE_ROLES:
        return _error(400, "Choose read-only or modifier")
    grantee: str | None
    if data.get("everyone"):
        grantee = EVERYONE
    elif data.get("user_guid"):
        # A change of role for someone the prompt is already shared with.
        grantee = str(data["user_guid"])
        rows = await repo.shares(database(request), me, prompt_id)
        if grantee not in {str(r["grantee"]) for r in rows}:
            grantee = None
    else:
        grantee = await _person(request, data.get("user_id"))
    if not grantee:
        return _error(400, "No active user found")
    try:
        change = await repo.share(database(request), me, prompt_id, grantee, role)
    except _REFUSALS as error:
        return _refused(error)
    if change.outcome != "unchanged":
        action = (
            audit.CANNED_PROMPT_SHARED
            if change.outcome == "added"
            else audit.CANNED_PROMPT_SHARE_CHANGED
        )
        await _audit(
            request,
            action,
            prompt_id,
            grantee="everyone" if grantee == EVERYONE else grantee,
            role=role,
            previous_role=change.previous_role,
        )
    return JSONResponse({"status": "ok", "outcome": change.outcome})


@router.post(API + "/{prompt_id}/unshare")
async def unshare_canned_prompt(request: Request, prompt_id: int) -> JSONResponse:
    """Remove a share (the owner only)."""
    refused = await _owned(request, prompt_id)
    if refused is not None:
        return refused
    try:
        data = await _body(request)
    except _BadRequest as bad:
        return _refused(bad)
    grantee = EVERYONE if data.get("everyone") else str(data.get("user_guid") or "")
    if not grantee:
        return _error(400, "Name a share to remove")
    try:
        removed = await repo.unshare(
            database(request), current_user_guid(request), prompt_id, grantee
        )
    except _REFUSALS as error:
        return _refused(error)
    if not removed:
        return _error(404, "No such share")
    await _audit(
        request,
        audit.CANNED_PROMPT_UNSHARED,
        prompt_id,
        grantee="everyone" if grantee == EVERYONE else grantee,
    )
    return JSONResponse({"status": "ok"})


@router.post(API + "/{prompt_id}/transfer")
async def transfer_canned_prompt(request: Request, prompt_id: int) -> JSONResponse:
    """Give a prompt to another active user (the owner only); the former owner keeps a
    modifier share."""
    refused = await _owned(request, prompt_id)
    if refused is not None:
        return refused
    try:
        data = await _body(request)
    except _BadRequest as bad:
        return _refused(bad)
    new_owner = await _person(request, data.get("user_id"))
    if not new_owner:
        return _error(400, "No active user found")
    me = current_user_guid(request)
    try:
        await repo.transfer(database(request), me, prompt_id, new_owner)
    except _REFUSALS as error:
        return _refused(error)
    await _audit(
        request,
        audit.CANNED_PROMPT_TRANSFERRED,
        prompt_id,
        **{"from": me, "to": new_owner},
    )
    return JSONResponse({"status": "ok"})


# -- Folders --------------------------------------------------------------------------------


@router.post(API + "/folders")
async def create_folder(request: Request) -> JSONResponse:
    me = current_user_guid(request)
    try:
        data = await _body(request)
        folder_id = await repo.create_folder(
            database(request),
            me,
            _text(data, "name") or "",
            _optional_id(data, "parent_id"),
            system=bool(data.get("system")),
            manage_system=_manages_system(request),
        )
    except _REFUSALS as refused:
        return _refused(refused)
    return JSONResponse({"status": "ok", "id": folder_id})


@router.patch(API + "/folders/{folder_id}")
async def rename_folder(request: Request, folder_id: int) -> JSONResponse:
    me = current_user_guid(request)
    try:
        data = await _body(request)
        await repo.rename_folder(
            database(request),
            me,
            folder_id,
            _text(data, "name") or "",
            manage_system=_manages_system(request),
        )
    except _REFUSALS as refused:
        return _refused(refused)
    return JSONResponse({"status": "ok"})


@router.post(API + "/folders/{folder_id}/move")
async def move_folder(request: Request, folder_id: int) -> JSONResponse:
    me = current_user_guid(request)
    try:
        data = await _body(request)
        await repo.move_folder(
            database(request),
            me,
            folder_id,
            _optional_id(data, "parent_id"),
            manage_system=_manages_system(request),
        )
    except _REFUSALS as refused:
        return _refused(refused)
    return JSONResponse({"status": "ok"})


@router.delete(API + "/folders/{folder_id}")
async def delete_folder(request: Request, folder_id: int) -> JSONResponse:
    """Delete a folder; one holding prompts or folders answers 409 with what it holds
    until ``contents`` is ``move`` (up to its parent) or ``delete``."""
    me = current_user_guid(request)
    contents = request.query_params.get("contents") or None
    try:
        deleted = await repo.delete_folder(
            database(request),
            me,
            folder_id,
            contents,
            manage_system=_manages_system(request),
        )
    except _REFUSALS as refused:
        return _refused(refused)
    for prompt_id in deleted:
        await _audit(request, audit.CANNED_PROMPT_DELETED, prompt_id, folder_id=folder_id)
    return JSONResponse({"status": "ok", "deleted_prompts": deleted})
