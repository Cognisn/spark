"""A person's own MCP servers: their status, and signing in to per-user servers.

* ``GET /mcp/servers``: each MCP server the caller may use (its grant, in server
  mode), with its sign-in mode and its state for them (see
  :mod:`spark.mcp_integration.status`). Never a token.
* ``POST /mcp/servers/{name}/sign-in``: start the caller's own sign-in to a per-user
  server; answers the authorisation address to open and sets a binding cookie of
  its own (``spark-mcp-oauth-<12 hex>``, ``SameSite=Lax``, path the callback), so
  the callback (:mod:`spark.web.endpoints.mcp_servers`) stores tokens for this
  person alone, on whichever replica it reaches.
* ``POST /mcp/servers/{name}/sign-out``: remove the caller's sign-in (revoked at the
  authorisation server where it offers revocation).

Every route needs a signed-in session: an API key is refused (403), as a sign-in
opens a browser. A server the caller is not granted answers 404, as one that does
not exist. Signing in and out is audited (``spark.mcp.oauth.user_signed_in``,
``spark.mcp.oauth.user_signed_out``), never with token material.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from spark.mcp_integration import oauth
from spark.mcp_integration.manager import MCPManager, is_per_user
from spark.mcp_integration.servers import is_granted

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/mcp/servers")


def _server() -> bool:
    from spark.web.scope import is_server

    return is_server()


def _person(request: Request) -> tuple[str, frozenset[str] | None]:
    """The caller's guid and permissions; 401 signed out, 403 with an API key."""
    from spark.identity.access import current_identity, current_user_guid
    from spark.identity.web import via_api_key

    if _server():
        identity = current_identity(request)
        if identity is None:
            raise HTTPException(status_code=401, detail="not signed in")
        if via_api_key(request):
            raise HTTPException(status_code=403, detail="a signed-in session is required")
        return identity.user_guid, identity.permissions
    return current_user_guid(request), None


def _manager(request: Request) -> MCPManager | None:
    manager = getattr(request.app.state, "mcp_manager", None)
    return manager if isinstance(manager, MCPManager) else None


def _usable(name: str, permissions: frozenset[str] | None) -> bool:
    return not _server() or is_granted(name, permissions)


def _per_user_server(request: Request, name: str) -> MCPManager:
    """The manager, when ``name`` is a per-user server the caller may use; else 404."""
    _guid, permissions = _person(request)
    manager = _manager(request)
    if manager is None or not _usable(name, permissions):
        raise HTTPException(status_code=404, detail="not found")
    client = manager.servers.get(name)
    if client is None:
        raise HTTPException(status_code=404, detail="not found")
    if not is_per_user(client.config):
        raise HTTPException(status_code=400, detail="this server has one shared sign-in")
    return manager


@router.get("")
async def my_servers(request: Request) -> JSONResponse:
    """The MCP servers the caller may use, with their state for the caller."""
    guid, permissions = _person(request)
    manager = _manager(request)
    shown: list[dict[str, Any]] = []
    if manager is not None:
        for name, client in sorted(manager.servers.items()):
            if not _usable(name, permissions):
                continue
            per_user = is_per_user(client.config)
            status = (
                await manager.user_status(name, guid) if per_user else manager.server_status(name)
            )
            shown.append(
                {
                    "name": name,
                    "sign_in_mode": "per_user" if per_user else "shared",
                    "status": status,
                }
            )
    response = JSONResponse(shown)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/{name}/sign-in")
async def sign_in(request: Request, name: str) -> JSONResponse:
    """Start the caller's own sign-in to per-user server ``name``."""
    from spark.web.endpoints.mcp_servers import _public_base, _requester, _secure_cookie

    manager = _per_user_server(request, name)
    guid, _ = _person(request)
    redirect_uri = _public_base(request) + oauth.CALLBACK_PATH
    started = await manager.start_user_sign_in(name, guid, redirect_uri, actor=_requester(request))
    if started.state == "redirect" and started.nonce:
        response = JSONResponse(
            {"status": "redirect", "authorization_url": started.authorization_url}
        )
        response.set_cookie(
            oauth.user_cookie_name(started.nonce),
            started.nonce,
            max_age=oauth.SIGN_IN_SECONDS,
            path=oauth.CALLBACK_PATH,
            secure=_secure_cookie(request),
            httponly=True,
            samesite="lax",
        )
        response.headers["Cache-Control"] = "no-store"
        return response
    if started.state == "signed_in":
        await manager.user_signed_in(name, guid)
        return JSONResponse({"status": "signed_in"})
    from spark.identity import audit

    await audit.emit_request(
        request,
        audit.MCP_OAUTH_USER_SIGNED_IN,
        "failure",
        resource_type="mcp_server",
        resource_id=name,
        details={"server": name, "reason": started.reason},
    )
    return JSONResponse(
        {
            "status": "failed",
            "reason": started.reason,
            "message": oauth.reason_text(started.reason),
        },
        status_code=400,
    )


@router.post("/{name}/sign-out")
async def sign_out(request: Request, name: str) -> JSONResponse:
    """Remove the caller's own sign-in to per-user server ``name``."""
    manager = _per_user_server(request, name)
    guid, _ = _person(request)
    removed = await manager.remove_user_tokens(name, guid, reason="signed_out")
    from spark.identity import audit

    await audit.emit_request(
        request,
        audit.MCP_OAUTH_USER_SIGNED_OUT,
        resource_type="mcp_server",
        resource_id=name,
        details={"server": name, "held": removed},
    )
    return JSONResponse({"status": "ok"})
