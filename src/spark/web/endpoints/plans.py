"""Plan requests on the Connections page (MP11): ask your provider for a top-up or a plan.

* ``GET /api/connections/{id}/plan/requests``: the options this client may ask for, its
  requests (newest first) and whether requests are set up on this instance.
* ``POST /api/connections/{id}/plan/requests`` ``{"option_id": ...}``: email the request
  to the provider and record it pending. 409 while one is waiting, 409 with no address
  or mail transport, 429 past the day's limit, 503 while the plan has not been read.
* ``DELETE /api/connections/{id}/plan/requests/{request_id}``: cancel a pending request.

Server mode only (404 in personal mode and for a connection with no plan). Every route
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
from spark.plans import requests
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
