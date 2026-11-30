"""Buttons in replies: the JSON API the chat page draws and clicks them through (TB6 to
TB13), and the administrator's tool classes page (TB7).

An ``add_buttons`` result carries a set's id (:data:`spark.buttons.tool.SET_MARKER`);
the page reads the set here and acts on it here. Routes (under ``/buttons``):

* ``GET /api/sets/{set_id}``: the set as the signed-in person sees it: each action
  button's id, kind, label, class and what hover shows (tool, target, change, from the
  saved call), and whether they may use it with the reason when not; the reply options,
  whether the set is locked and what was chosen. Anyone who may read the conversation;
  anyone else 404. The saved calls never leave the server.
* ``GET /api/state?ids=a,b``: toggle states (``on``, ``off`` or ``unknown``) for the
  buttons on screen, read as the person viewing, cached briefly (at most
  :data:`MAX_STATE_IDS` ids).
* ``POST /api/{button_id}/click``: run the button's saved call as the person clicking.
  The body names nothing but an optional ``row`` (buttons in tables, from wave 41) and
  the ``confirmation`` token of a bulk write; anything else is refused (400), so no
  argument from the page ever reaches a tool. ``refused`` answers 403 with the reason;
  ``confirm`` asks for the bulk confirmation first.
* ``POST /api/{set_id}/choose``: take a reply choice (``options``: option ids) for the
  person, who must be able to send; the page then sends the chosen label through the
  normal send path. Everyone viewing sees the set lock (``buttons_changed``).
* ``GET /api/tools``, and the page at ``/admin/button-tools``: every tool with its
  default and current class and switch, for an administrator
  (``spark.settings.instance``; personal mode's local user). Changes are saved through
  the settings API, which audits them.

Both state-changing routes are POST, so the CSRF token and the Origin check apply
(:mod:`spark.web.security`). Clicks, refusals and choices are audited in server mode.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Final

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from spark.buttons import classes, clicks, store
from spark.buttons.clicks import Clicker
from spark.buttons.runner import ManagerRunner
from spark.buttons.store import ButtonSet, ChoiceRefused, StoredButton
from spark.database.scope import Capability, NotOwned, NotPermitted, allows
from spark.identity import audit
from spark.identity.access import current_user_guid, has_permission, request_permissions
from spark.identity.permissions import SETTINGS_INSTANCE
from spark.web.db import database
from spark.web.scope import ConversationAccess, conversation_access, is_server, not_found

__all__ = ["MAX_STATE_IDS", "TOOLS_PAGE", "admin_router", "router"]

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/buttons")
# The Button tools page sits in the Administration area (personal mode: on its own).
admin_router = APIRouter()
TOOLS_PAGE: Final = "/admin/button-tools"

MAX_STATE_IDS: Final = 50
_NOT_FOUND: Final = "Button not found"
_NO_STORE: Final = {"Cache-Control": "no-store"}
_CLICK_FIELDS: Final = frozenset({"row", "confirmation"})


def _error(status: int, message: str, **extra: Any) -> JSONResponse:
    return JSONResponse({"error": message, **extra}, status_code=status)


def _runner(request: Request) -> ManagerRunner | None:
    manager = getattr(request.app.state, "conversation_manager", None)
    return ManagerRunner(manager) if manager is not None else None


def _readable(found: ConversationAccess | JSONResponse) -> ConversationAccess | None:
    """The access decision's answer for reading a conversation: the access, or None
    (not a member: the route answers 404, as for a button that does not exist)."""
    return found if isinstance(found, ConversationAccess) else None


def _clicker(request: Request, access: ConversationAccess) -> Clicker:
    return Clicker(access.user_guid, request_permissions(request), access.role)


async def _publish(request: Request, conversation_id: int, data: dict[str, Any]) -> None:
    try:
        from spark.web.live import bus_for

        await bus_for(request.app).publish(conversation_id, "buttons_changed", data)
    except Exception:  # noqa: BLE001 - the live update is a courtesy; the change stands
        logger.warning("Could not announce a button change", exc_info=True)


# -- Reading a set --------------------------------------------------------------------


async def _button_view(
    button: StoredButton,
    clicker: Clicker,
    tools: Any,
    policy: classes.ButtonPolicy,
    denied: set[str],
) -> dict[str, Any]:
    spec = button.spec
    reason = clicks.refusal(spec, clicker, tools, policy, denied.__contains__)
    return {
        "id": button.id,
        "kind": spec.kind,
        "label": spec.label,
        "class": clicks.current_class(spec, policy, tools).value,
        "count": spec.count,
        "enabled": reason is None,
        "reason": reason or "",
        "detail": clicks.detail(spec),
    }


async def _set_view(
    request: Request, button_set: ButtonSet, access: ConversationAccess
) -> dict[str, Any]:
    db = database(request)
    clicker = _clicker(request, access)
    runner = _runner(request)
    policy = classes.policy()
    tools = (
        await asyncio.to_thread(runner.tools, clicker, button_set.conversation_id)
        if runner is not None and button_set.buttons
        else {}
    )
    buttons = []
    for button in button_set.buttons:
        denied = await clicks.denied_tools(db, clicker, button.conversation_id, button.spec)
        buttons.append(await _button_view(button, clicker, tools, policy, denied))
    locked = await store.is_locked(db, button_set)
    reply = None
    if button_set.reply is not None:
        reply = {
            **button_set.reply.to_json(),
            "locked": locked,
            "chosen": list(button_set.chosen or []),
            "chosen_by_me": button_set.chosen_by == access.user_guid,
            "can_choose": not locked and allows(access.role, Capability.CONTRIBUTE),
        }
    return {
        "id": button_set.id,
        "conversation_id": button_set.conversation_id,
        "buttons": buttons,
        "reply": reply,
    }


@router.get("/api/sets/{set_id}")
async def get_set(request: Request, set_id: str) -> JSONResponse:
    """A button set as the signed-in person sees it."""
    button_set = await store.get_set(database(request), set_id)
    if button_set is None:
        return not_found(_NOT_FOUND)
    access = _readable(
        await conversation_access(request, button_set.conversation_id, Capability.READ)
    )
    if access is None:
        return not_found(_NOT_FOUND)
    view = await _set_view(request, button_set, access)
    return JSONResponse({"set": view}, headers=_NO_STORE)


@router.get("/api/state")
async def get_state(request: Request, ids: str = "") -> JSONResponse:
    """Toggle states for the buttons on screen, as the person viewing."""
    wanted = [i for i in dict.fromkeys(ids.split(",")) if i][:MAX_STATE_IDS]
    db = database(request)
    runner = _runner(request)
    policy = classes.policy()
    states: dict[str, str] = {}
    seen: dict[int, tuple[ConversationAccess | None, Any]] = {}
    for button_id in wanted:
        button = await store.get_button(db, button_id)
        if button is None or button.spec.kind != "toggle" or runner is None:
            continue
        if button.conversation_id not in seen:
            access = _readable(
                await conversation_access(request, button.conversation_id, Capability.READ)
            )
            tools = (
                await asyncio.to_thread(
                    runner.tools, _clicker(request, access), button.conversation_id
                )
                if access is not None
                else {}
            )
            seen[button.conversation_id] = (access, tools)
        access, tools = seen[button.conversation_id]
        if access is None:
            continue
        clicker = _clicker(request, access)
        denied = await clicks.denied_tools(db, clicker, button.conversation_id, button.spec)
        if clicks.refusal(button.spec, clicker, tools, policy, denied.__contains__):
            # A Read-only member sees a write toggle disabled; its state still shows when
            # their read call is allowed.
            if not _may_read_state(button, clicker, tools, policy, denied):
                continue
        on = await clicks.state(runner, clicker, button)
        states[button.id] = "unknown" if on is None else ("on" if on else "off")
    return JSONResponse({"states": states}, headers=_NO_STORE)


def _may_read_state(
    button: StoredButton,
    clicker: Clicker,
    tools: Any,
    policy: classes.ButtonPolicy,
    denied: set[str],
) -> bool:
    read = button.spec.state
    if read is None or read.tool not in tools or read.tool in denied:
        return False
    return policy.refusal(read.tool, tools.get(read.tool)) is None and (
        policy.tool_class(read.tool, tools.get(read.tool)) is classes.ToolClass.READ
    )


# -- Clicking -------------------------------------------------------------------------


async def _body(request: Request) -> dict[str, Any] | JSONResponse:
    try:
        data = await request.json()
    except ValueError:
        data = {}
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return _error(400, "A click names a button and nothing else.")
    extra = sorted(str(k) for k in data if k not in _CLICK_FIELDS)
    if extra:
        return _error(400, "A click names a button and nothing else.", refused=extra)
    return data


@router.post("/api/{button_id}/click")
async def click_button(request: Request, button_id: str) -> Response:
    """Run a button's saved call as the person clicking."""
    data = await _body(request)
    if isinstance(data, JSONResponse):
        return data
    db = database(request)
    button = await store.get_button(db, button_id)
    if button is None:
        return not_found(_NOT_FOUND)
    access = _readable(await conversation_access(request, button.conversation_id, Capability.READ))
    if access is None:
        return not_found(_NOT_FOUND)
    if data.get("row") is not None:
        return _error(400, "This button is not in a table.")
    confirmation = data.get("confirmation")
    if confirmation is not None and not isinstance(confirmation, str):
        return _error(400, "confirmation must be the token SPARK gave.")
    runner = _runner(request)
    if runner is None:
        return _error(503, "Tools are not available right now.")
    clicker = _clicker(request, access)
    outcome = await clicks.click(
        db, runner, button, clicker, policy=classes.policy(), confirmation=confirmation
    )
    details = {
        "conversation_id": button.conversation_id,
        "set_id": button.set_id,
        "kind": button.spec.kind,
        "tool": button.spec.tool,
        "status": outcome.status,
        "count": button.spec.count,
    }
    if outcome.status == "refused":
        await audit.emit_request(
            request,
            audit.BUTTON_REFUSED,
            "failure",
            resource_type="button",
            resource_id=button.id,
            details={**details, "reason": outcome.message[:200]},
        )
        return JSONResponse(outcome.to_json(), status_code=403)
    if outcome.status in ("done", "failed"):
        await audit.emit_request(
            request,
            audit.BUTTON_CLICKED,
            "success" if outcome.status == "done" else "failure",
            resource_type="button",
            resource_id=button.id,
            details={**details, "class": outcome.summary.get("class")},
        )
        if button.spec.kind == "toggle" and outcome.status == "done":
            await _publish(
                request,
                button.conversation_id,
                {"button_id": button.id, "set_id": button.set_id},
            )
    return JSONResponse(outcome.to_json(), headers=_NO_STORE)


@router.post("/api/{set_id}/choose")
async def choose(request: Request, set_id: str) -> JSONResponse:
    """Take a reply choice for the person, who then sends it as their message."""
    try:
        data = await request.json()
    except ValueError:
        data = None
    options = data.get("options") if isinstance(data, dict) else None
    if (
        not isinstance(options, list)
        or not all(isinstance(o, str) for o in options)
        or set(data) - {"options"}
    ):
        return _error(400, "options must be a list of option ids, and nothing else.")
    db = database(request)
    me = current_user_guid(request)
    try:
        chosen = await store.choose(db, me, set_id, options)
    except NotPermitted:
        return _error(403, "Your role in this conversation does not allow sending.")
    except NotOwned:
        return not_found(_NOT_FOUND)
    except ChoiceRefused as refused:
        existing = await store.get_set(db, set_id)
        access = (
            _readable(await conversation_access(request, existing.conversation_id, Capability.READ))
            if existing
            else None
        )
        if existing is None or access is None:
            return not_found(_NOT_FOUND)
        return _error(409, str(refused), set=await _set_view(request, existing, access))
    access = _readable(await conversation_access(request, chosen.conversation_id, Capability.READ))
    if access is None:  # pragma: no cover - they could send a moment ago
        return not_found(_NOT_FOUND)
    labels = [o.label for o in (chosen.option(i) for i in chosen.chosen or ()) if o is not None]
    await audit.emit_request(
        request,
        audit.BUTTON_REPLY_CHOSEN,
        resource_type="button_set",
        resource_id=chosen.id,
        details={"conversation_id": chosen.conversation_id, "options": list(chosen.chosen or ())},
    )
    await _publish(request, chosen.conversation_id, {"set_id": chosen.id})
    return JSONResponse(
        {"set": await _set_view(request, chosen, access), "message": ", ".join(labels)}
    )


# -- The administrator's tool classes --------------------------------------------------


def _may_administer(request: Request) -> bool:
    return not is_server() or has_permission(request, SETTINGS_INSTANCE)


async def _all_tools(request: Request) -> list[dict[str, Any]]:
    manager = getattr(request.app.state, "conversation_manager", None)
    if manager is None:
        return []

    def listing() -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = manager.deployment_tools()
        return found

    return await asyncio.to_thread(listing)


@router.get("/api/tools")
async def list_tools(request: Request) -> JSONResponse:
    """Every tool with its default and current class and switch (administrators)."""
    if not _may_administer(request):
        return _error(403, "Only an administrator can class tools for buttons.")
    policy = classes.policy()
    rows = []
    for tool in sorted(await _all_tools(request), key=lambda t: str(t.get("name"))):
        name = str(tool.get("name", ""))
        if not name or name in classes.NEVER_BOUND:
            continue
        rows.append(
            {
                "name": name,
                "source": "built-in" if classes.builtin_class(name) else "mcp",
                "default": classes.default_class(name, tool).value,
                "class": policy.tool_class(name, tool).value,
                "overridden": name in policy.overrides,
                "switched_off": name in policy.disabled,
            }
        )
    return JSONResponse(
        {
            "tools": rows,
            "settings": {"classes": classes.CLASSES_SETTING, "disabled": classes.DISABLED_SETTING},
            "save_url": "/settings/api/instance" if is_server() else "/settings/api/save",
        },
        headers=_NO_STORE,
    )


@admin_router.get(TOOLS_PAGE, response_class=HTMLResponse)
async def tools_page(request: Request) -> Response:
    """The tool classes page."""
    if not _may_administer(request):
        return not_found()
    templates = request.app.state.templates
    page: Response = templates.TemplateResponse(
        request, "button_tools.html", {"active_page": "settings"}
    )
    return page
