"""Plan requests on the Connections page (MP11): ask your provider for a top-up or a plan.

* ``GET /api/connections/{id}/plan/requests``: the options this client may ask for, its
  requests (newest first) and whether requests are set up on this instance.
* ``POST /api/connections/{id}/plan/requests`` ``{"option_id": ...}``: email the request
  to the provider and record it pending. 409 while one is waiting, 409 with no address
  or mail transport, 429 past the day's limit, 503 while the plan has not been read.
* ``DELETE /api/connections/{id}/plan/requests/{request_id}``: cancel a pending request.
* ``GET /api/connections/{id}/plan/alerts``: the plan alert switches (50, 75, 90 and 100%),
  who is told, which of these the deployment locks, and the active users to choose from.
* ``PUT /api/connections/{id}/plan/alerts`` ``{"thresholds": {"50": true, ...},
  "recipient": "all_admins" | <user guid>}``: write the ``plans.alerts.*`` instance settings
  through the settings layer (validation, audit, lock refusal). Either part may be left
  out; one bad part refuses the whole request.

Server mode only (404 in personal mode and for a connection with no plan; the alert
routes answer only for the managed connection). Every route
needs ``spark.admin.connections`` (401 signed out, 403 without it). A plan belongs to the
client, so a request is the instance's, not a user's: any administrator sees and may
cancel it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from spark.database import plan_requests as repo
from spark.identity.access import SparkIdentity, require_permission
from spark.identity.permissions import ADMIN_CONNECTIONS
from spark.plans import alerts, requests
from spark.plans.alerts import Person, WardenDirectory
from spark.usage import plan as meter
from spark.web.db import database

__all__ = ["router"]

API: Final = "/api/connections"
administrator = require_permission(ADMIN_CONNECTIONS)
router = APIRouter(dependencies=[Depends(administrator)])


def _server() -> bool:
    from spark import mode

    try:
        return mode.is_server()
    except RuntimeError:
        return False


def _error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _get(key: str) -> Any:
    from spark.instance_settings import accessor

    return accessor.get(key)


async def _body(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _transport(request: Request) -> Any:
    """A mail transport a test installed on the app (None keeps the instance's own)."""
    from spark.plans.alerts import UNSET

    return getattr(request.app.state, "plan_mail_transport", UNSET)


@router.get(API + "/{connection_id}/plan/requests")
async def list_requests(connection_id: str, request: Request) -> JSONResponse:
    """The options on offer and the connection's requests."""
    if not _server():
        return _error("No such connection.", 404)
    db = database(request)
    now = datetime.now(UTC)
    standing = await meter.standing(db, connection_id, now=now)
    if standing is None:
        return _error("No such connection.", 404)
    options = await requests.available_options(db, standing, _get, now=now)
    to = str(_get(requests.TO_ADDRESS_KEY) or "").strip()
    return JSONResponse(
        {
            "configured": bool(to),
            "options": [
                {
                    "id": o.id,
                    "kind": o.kind,
                    "name": o.name,
                    "currency": o.currency,
                    "amount": str(o.amount),
                    "negotiated": o.negotiated,
                }
                for o in options
            ],
            "requests": [r.as_dict() for r in await repo.list_for(db, connection_id)],
            "limit_per_day": requests.MAX_PER_DAY,
        }
    )


@router.post(API + "/{connection_id}/plan/requests")
async def make_request(
    connection_id: str,
    request: Request,
    identity: SparkIdentity = Depends(administrator),
) -> JSONResponse:
    """Email a request to the provider and record it pending."""
    if not _server():
        return _error("No such connection.", 404)
    option_id = str((await _body(request)).get("option_id") or "")
    if not option_id:
        return _error("Choose an option.", 400)
    db = database(request)
    me = await WardenDirectory(db).person(identity.user_guid)
    requester = me or Person(identity.user_guid, identity.email, identity.email)
    try:
        made = await requests.submit(
            db,
            connection_id=connection_id,
            option_id=option_id,
            requester=requester,
            get=_get,
            secrets=getattr(getattr(request.app.state, "ctx", None), "secrets", None),
            transport=_transport(request),
        )
    except requests.RequestRefused as exc:
        return _error(exc.message, exc.status)
    return JSONResponse(made.as_dict(), status_code=201)


@router.delete(API + "/{connection_id}/plan/requests/{request_id}")
async def cancel_request(
    connection_id: str,
    request_id: str,
    request: Request,
    identity: SparkIdentity = Depends(administrator),
) -> JSONResponse:
    """Cancel a pending request."""
    if not _server():
        return _error("No such connection.", 404)
    db = database(request)
    if await meter.standing(db, connection_id) is None:
        return _error("No such connection.", 404)
    try:
        cancelled = await requests.cancel(
            db, connection_id=connection_id, request_id=request_id, actor=identity.user_guid
        )
    except requests.RequestRefused as exc:
        return _error(exc.message, exc.status)
    return JSONResponse(cancelled.as_dict())


class _Users(WardenDirectory):
    """Every active user, for the recipient list (an instance-wide list, administrators only)."""

    async def active(self) -> list[Person]:
        rows = await self._db.fetch_all(self._SELECT + " ORDER BY u.email")
        return [self._person(r) for r in rows]


async def _is_managed(db: Any, connection_id: str) -> bool:
    row = await alerts.managed(db)
    return row is not None and row.id == connection_id


def _locked_parts() -> list[int | str]:
    from spark.instance_settings import locks

    parts: list[int | str] = [t for t in alerts.THRESHOLDS if locks.is_locked(alerts.ALERT_KEYS[t])]
    if locks.is_locked(alerts.RECIPIENTS_KEY):
        parts.append("recipient")
    return parts


async def _alert_state(db: Any) -> dict[str, Any]:
    from spark.instance_settings import locks

    config = alerts.AlertConfig.read(_get)
    users = await _Users(db).active()
    return {
        "thresholds": [{"threshold": t, "enabled": t in config.enabled} for t in alerts.THRESHOLDS],
        "recipient": config.recipients,
        "locked": _locked_parts(),
        "reason": locks.REASON,
        "users": [{"guid": u.guid, "name": u.name, "email": u.email} for u in users],
    }


@router.get(API + "/{connection_id}/plan/alerts")
async def get_alerts(connection_id: str, request: Request) -> JSONResponse:
    """The alert switches, who is told and what the deployment locks."""
    if not _server():
        return _error("No such connection.", 404)
    db = database(request)
    if not await _is_managed(db, connection_id):
        return _error("No such connection.", 404)
    return JSONResponse(await _alert_state(db))


async def _checked_alerts(
    db: Any, data: dict[str, Any]
) -> tuple[dict[str, Any], None] | tuple[None, JSONResponse]:
    """The settings a request asks to write, or the refusal. Nothing is written here."""
    changes: dict[str, Any] = {}
    if "thresholds" in data:
        wanted = data["thresholds"]
        if not isinstance(wanted, dict) or not wanted:
            return None, _error("thresholds must be an object of switches.", 400)
        names = {str(t): t for t in alerts.THRESHOLDS}
        for name, value in wanted.items():
            if name not in names:
                return None, _error(f"{name}% is not a plan alert threshold.", 400)
            if not isinstance(value, bool):
                return None, _error(f"The {name}% switch must be true or false.", 400)
            changes[alerts.ALERT_KEYS[names[name]]] = value
    if "recipient" in data:
        who = data["recipient"]
        if not isinstance(who, str) or not who.strip():
            return None, _error("Choose every administrator or one user.", 400)
        who = who.strip()
        if who != alerts.ALL_ADMINS and await WardenDirectory(db).person(who) is None:
            return None, _error("The recipient must be an active user of this instance.", 400)
        changes[alerts.RECIPIENTS_KEY] = who
    if not changes:
        return None, _error("Nothing to change.", 400)
    return changes, None


@router.put(API + "/{connection_id}/plan/alerts")
async def put_alerts(
    connection_id: str,
    request: Request,
    identity: SparkIdentity = Depends(administrator),
) -> JSONResponse:
    """Write the alert switches and the recipient; the new state is the answer."""
    from spark import instance_settings
    from spark.identity import audit
    from spark.instance_settings import locks
    from spark.instance_settings.registry import SettingsError

    if not _server():
        return _error("No such connection.", 404)
    db = database(request)
    if not await _is_managed(db, connection_id):
        return _error("No such connection.", 404)
    changes, refusal = await _checked_alerts(db, await _body(request))
    if refusal is not None or changes is None:
        return refusal or _error("Nothing to change.", 400)
    locked = sorted(key for key in changes if locks.is_locked(key))
    if locked:
        for key in locked:
            await audit.emit_request(
                request,
                audit.SETTING_CHANGED,
                "failure",
                resource_type="setting",
                resource_id=key,
                details={"scope": "instance", "change": "set", "reason": "locked"},
            )
        return JSONResponse(
            {"error": f"These settings are {locks.REASON}.", "keys": locked}, status_code=403
        )
    source = await instance_settings.server_settings(
        request.app, db, request.app.state.ctx.settings
    )
    try:
        for key, value in changes.items():
            await source.set(key, value, actor=identity.user_guid)
    except SettingsError as exc:
        return _error(str(exc), 400)
    return JSONResponse(await _alert_state(db))
