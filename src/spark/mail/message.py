"""One system message: what SPARK mails, to whom, and the kind it is audited under."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from email.utils import parseaddr
from typing import Final

from warden.identity import MailKind

__all__ = [
    "KINDS",
    "MAX_RECIPIENTS",
    "MailNotConfigured",
    "MailRefused",
    "SystemMessage",
    "is_address",
]

#: Every kind of system message. warden's own, the administrator's test message,
#: SPARK's sharing and project notices, and the plan notices of wave 47. A new kind of
#: message is a new entry here.
KINDS: Final[frozenset[str]] = frozenset(
    {kind.value for kind in MailKind}
    | {
        "test",
        "conversation_shared",
        "conversation_transferred",
        "project_shared",
        "project_transferred",
        "project_deleted",
        "plan_alert",
        "plan_request",
    }
)

#: The most recipients one message may name (Amazon SES's limit for one SendEmail call).
MAX_RECIPIENTS: Final = 50

_ADDRESS = re.compile(r"[^@\s<>,;\"()]+@[^@\s<>,;\"()]+\.[^@\s<>,;\"()]+")


def is_address(text: str) -> bool:
    """Whether ``text`` is exactly one email address, with no spaces or line breaks."""
    return bool(_ADDRESS.fullmatch(text))


def _one_line(text: str | None) -> bool:
    return text is None or not any(ch in text for ch in "\r\n\x00")


class MailRefused(Exception):
    """A message was not delivered; ``reason`` is fixed text, never a server's reply."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class MailNotConfigured(Exception):
    """No mail transport is configured."""


@dataclass(frozen=True, slots=True)
class SystemMessage:
    """One message to each of ``to``: plain text, with an optional HTML alternative.

    Every recipient gets their own copy, so no one sees another's address. The
    sender is the configured transport's; ``from_name`` names it only when the
    transport has no sender name (warden's ``mail.from_name``). The repr shows
    the kind alone.
    """

    kind: str
    to: tuple[str, ...] = field(repr=False)
    subject: str = field(repr=False)
    text: str = field(repr=False)
    html: str | None = field(default=None, repr=False)
    reply_to: str | None = field(default=None, repr=False)
    from_name: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError("unknown kind of system message")
        if not self.to or len(self.to) > MAX_RECIPIENTS:
            raise ValueError(f"a system message names 1 to {MAX_RECIPIENTS} recipients")
        if not all(isinstance(to, str) and is_address(to) for to in self.to):
            raise ValueError("each recipient must be one email address")
        if self.reply_to is not None and not (
            _one_line(self.reply_to) and is_address(parseaddr(self.reply_to)[1])
        ):
            raise ValueError("the reply-to must be one email address")
        if not (_one_line(self.subject) and _one_line(self.from_name)):
            raise ValueError("the subject and the sender's name hold no line breaks")
