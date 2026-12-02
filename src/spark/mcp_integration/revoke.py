"""Revoking a person's OAuth tokens at the authorisation server (RFC 7009), best effort.

When a per-user sign-in is removed (the person signs out, an administrator revokes
them, they lose the server or their account, or the server is removed or switched
to a shared sign-in), Spark deletes the tokens first and then, where the
authorisation server offers it, asks it to revoke the refresh token (or the access
token when there is none), so the grant ends there too.

Only the issuer the tokens name (conduit binds it into ``token_type`` as
``Bearer;iss=<issuer>``) is asked, and only at the ``revocation_endpoint`` its own
metadata (RFC 8414) lists, which must be https (or http on a loopback host). The
request names the client the tokens were issued to. No redirect is followed, and
nothing here logs a token, the client secret or the server's text: a failure is
logged by its class only, and never stops the deletion.
"""

from __future__ import annotations

import logging
from typing import Any, Final
from urllib.parse import urlsplit, urlunsplit

import httpx2
from conduit.core.backends import TokenSet
from conduit.mcp.settings import check_endpoint_url

__all__ = ["issuer_of", "revoke_tokens"]

logger = logging.getLogger(__name__)

_TIMEOUT: Final = 10.0
_MARK: Final = ";iss="


def issuer_of(tokens: TokenSet) -> str | None:
    """The issuer conduit bound into ``tokens`` (``None`` when it named none)."""
    _, mark, issuer = tokens.token_type.partition(_MARK)
    return issuer or None if mark else None


def _metadata_urls(issuer: str) -> list[str]:
    parts = urlsplit(issuer)
    path = parts.path.rstrip("/")
    names = (
        "/.well-known/oauth-authorization-server",
        "/.well-known/openid-configuration",
    )
    urls = [urlunsplit((parts.scheme, parts.netloc, name + path, "", "")) for name in names]
    if path:
        urls.append(issuer.rstrip("/") + "/.well-known/openid-configuration")
    return urls


async def revoke_tokens(
    tokens: TokenSet,
    *,
    server: str,
    client_id: str | None,
    client_secret: str | None = None,
    http_transport: httpx2.AsyncBaseTransport | None = None,
) -> bool:
    """Ask the issuer of ``tokens`` to revoke them; True when it said it did."""
    issuer = issuer_of(tokens)
    if issuer is None or not client_id or check_endpoint_url(issuer) is not None:
        return False
    token = tokens.refresh_token or tokens.access_token
    hint = "refresh_token" if tokens.refresh_token is not None else "access_token"
    outcome = "unsupported"
    try:
        async with httpx2.AsyncClient(
            transport=http_transport,
            follow_redirects=False,
            trust_env=False,
            timeout=_TIMEOUT,
        ) as http:
            endpoint = await _endpoint(http, issuer)
            if endpoint is not None:
                form: dict[str, Any] = {
                    "token": token.get_secret_value(),
                    "token_type_hint": hint,
                    "client_id": client_id,
                }
                if client_secret:
                    form["client_secret"] = client_secret
                answer = await http.post(endpoint, data=form)
                outcome = "revoked" if answer.status_code == 200 else f"http_{answer.status_code}"
    except httpx2.HTTPError as exc:
        outcome = type(exc).__name__
    except Exception as exc:  # noqa: BLE001 - revocation is best effort
        outcome = type(exc).__name__
    if outcome != "revoked":
        logger.info("MCP server %s: token revocation not done (%s)", server, outcome)
    return outcome == "revoked"


async def _endpoint(http: httpx2.AsyncClient, issuer: str) -> str | None:
    for url in _metadata_urls(issuer):
        answer = await http.get(url)
        if answer.status_code != 200:
            continue
        try:
            data = answer.json()
        except ValueError:
            return None
        if not isinstance(data, dict) or data.get("issuer") != issuer:
            return None
        endpoint = data.get("revocation_endpoint")
        if not isinstance(endpoint, str) or check_endpoint_url(endpoint) is not None:
            return None
        return endpoint
    return None
