"""What state an MCP connection is in, in words for people and for the model.

Every connection the manager keeps (a shared server's, or one person's to a
``per_user`` server) has a :class:`Link` holding its state:

* ``connected``: open, or its session was lost and the next use re-opens it;
* ``signed_in``: a per-user server the person has tokens for, not connected now (it
  opens on their next use);
* ``connecting``: the first connection is being made;
* ``reconnecting``: the connection was lost, or did not open, or its tokens could not
  be refreshed for a reason that may pass; tried again after :func:`backoff` (2, 4,
  8 ... seconds, at most :data:`BACKOFF_CAP`, with jitter);
* ``failed``: tried for :data:`GIVE_UP_SECONDS` without success: tried again at the
  next use or settings change;
* ``not_signed_in``: no tokens (a per-user server the person has not signed in to,
  or a shared OAuth server no administrator has signed in to);
* ``sign_in_expired``: the tokens were refused (the authorisation server would not
  refresh them): the person, or for a shared server an administrator, signs in again;
* ``busy``: the replica's limit of per-user connections is reached and every one is
  in use.

:func:`model_text` is what the model is told instead of "not connected": plain words,
the state, and that it should not retry or guess.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Final

__all__ = [
    "BACKOFF_CAP",
    "BACKOFF_START",
    "GIVE_UP_SECONDS",
    "SIGN_IN_STATES",
    "STATES",
    "Link",
    "backoff",
    "model_text",
    "state_text",
]

STATES: Final = (
    "connected",
    "signed_in",
    "connecting",
    "reconnecting",
    "failed",
    "not_signed_in",
    "sign_in_expired",
    "busy",
)
#: The states in which the person (or an administrator) must sign in again.
SIGN_IN_STATES: Final = frozenset({"not_signed_in", "sign_in_expired"})
#: conduit's failure classes that mean the tokens are gone, not that the server is.
SIGN_IN_FAILURES: Final = frozenset({"sign_in_required", "issuer_changed", "token_rejected"})
BACKOFF_START: Final = 2.0
BACKOFF_CAP: Final = 300.0
GIVE_UP_SECONDS: Final = 1800.0


def backoff(attempt: int, rng: Callable[[], float] = random.random) -> float:
    """Seconds before retry ``attempt`` (1, 2, ...): doubling from 2, capped, +-20%."""
    base = min(BACKOFF_START * (2 ** max(attempt - 1, 0)), BACKOFF_CAP)
    return float(base * (0.8 + 0.4 * rng()))


@dataclass
class Link:
    """One connection's state (see the module); ``client`` is the manager's client."""

    client: Any
    state: str = "connecting"
    reason: str | None = None
    attempts: int = 0
    first_failure: float | None = None
    next_at: float | None = None
    lost: bool = False
    in_use: int = 0
    last_used: float = 0.0
    task: asyncio.Task[Any] | None = field(default=None, repr=False)

    def as_dict(self, now: float) -> dict[str, Any]:
        shown: dict[str, Any] = {
            "state": self.state,
            "reason": self.reason,
            "message": state_text(self.state, self.reason),
            "attempts": self.attempts,
            "next_attempt_in": (
                max(round(self.next_at - now), 0)
                if self.next_at is not None and self.state == "reconnecting"
                else None
            ),
        }
        return shown

    def stop(self) -> None:
        task, self.task = self.task, None
        if task is not None and not task.done():
            task.cancel()


_TEXT: Final[dict[str, str]] = {
    "connected": "Connected.",
    "signed_in": "Signed in.",
    "connecting": "Connecting.",
    "reconnecting": "The connection was lost or could not be made; Spark is trying again.",
    "failed": (
        "Spark could not connect after trying for 30 minutes. It tries again at the next "
        "use or when the server's settings change."
    ),
    "not_signed_in": "Not signed in.",
    "sign_in_expired": "The sign-in has expired: sign in again.",
    "busy": "Too many connections are open on this server just now: try again shortly.",
}


def state_text(state: str, reason: str | None = None) -> str:
    """The sentence a page shows for ``state`` (conduit's reason class is shown apart)."""
    return _TEXT.get(state, "Unknown.")


def model_text(server: str, state: str, *, per_user: bool) -> str:
    """What the model is told when ``server`` cannot take a call in ``state``."""
    if state in SIGN_IN_STATES and per_user:
        status = "sign-in expired" if state == "sign_in_expired" else "not signed in"
        return (
            f"The MCP server '{server}' needs the user to sign in to it (status: {status}). "
            f"Tell the user to sign in to '{server}' from the tools panel. Do not retry the "
            "tool and do not guess why."
        )
    if state in SIGN_IN_STATES:
        return (
            f"The MCP server '{server}' is not connected: it needs an administrator to sign "
            "in to it. Tell the user; do not retry the tool and do not guess why."
        )
    if state == "reconnecting":
        return (
            f"The MCP server '{server}' is not connected: its connection was lost and Spark "
            "is reconnecting. Tell the user it is reconnecting and to try again shortly; do "
            "not guess why."
        )
    if state == "busy":
        return (
            f"The MCP server '{server}' is not connected: this Spark server has too many "
            "connections open to it just now. Tell the user to try again shortly."
        )
    return (
        f"The MCP server '{server}' is not connected (status: {state.replace('_', ' ')}). "
        "Tell the user; do not retry the tool and do not guess why."
    )
