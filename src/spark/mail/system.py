"""Sending a system message: the transport in force, one copy per recipient, each audited.

The transport is chosen at each message from the instance settings, so a change
applies to the next message on every replica without a restart:

* ``mail.transport`` ``ses_role``: :class:`spark.mail.ses.SesRoleTransport`;
* ``smtp`` (the default) with ``mail.smtp.host`` set:
  :class:`spark.identity.mail.SmtpTransport`;
* otherwise none. SPARK's own notices are then not sent (``not_configured``);
  warden's messages go to :class:`spark.identity.mail.LinkCapture` as before.

Every recipient's copy is audited as ``spark.mail.sent`` with the kind, the
transport and the delivery (``sent``, ``failed`` with its fixed reason, or
``not_configured``), never an address, a subject or content.
"""

from __future__ import annotations

import asyncio
import enum
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal, Protocol

from spark.mail import ses
from spark.mail.message import MailNotConfigured, MailRefused, SystemMessage
from spark.mail.ses import SecretReader

__all__ = [
    "NO_TRANSPORT",
    "Delivery",
    "Transport",
    "current_transport",
    "deliver",
    "send",
    "send_quietly",
]

logger = logging.getLogger(__name__)

#: The transport recorded in the audit trail when none is configured.
NO_TRANSPORT: Final = "none"
_NOT_SENT: Final = "the message could not be sent"

Status = Literal["sent", "failed", "not_configured"]


class Transport(Protocol):
    """One way out: ``name`` for the audit trail, ``label`` for people."""

    @property
    def name(self) -> str: ...

    @property
    def label(self) -> str: ...

    async def deliver(self, message: SystemMessage, to: str) -> None:
        """Send ``message`` to ``to`` alone; raise MailRefused with a fixed reason if not sent."""
        ...


@dataclass(frozen=True, slots=True)
class Delivery:
    """What became of one recipient's copy; the address never appears in the repr."""

    to: str = field(repr=False)
    status: Status
    reason: str | None = None


def _choose(secrets: SecretReader | None) -> Transport | None:
    from spark.instance_settings import accessor

    try:
        source = accessor.current()
    except RuntimeError:
        return None
    if source.get(ses.TRANSPORT) == ses.SES_ROLE:
        return ses.SesRoleTransport(ses.settings_from(source.get, secrets))
    # spark.identity.mail builds on this module, so it is imported when first needed.
    from spark.identity import mail as identity_mail

    smtp = identity_mail.smtp_settings(secrets)
    return None if smtp is None else identity_mail.SmtpTransport(smtp)


async def current_transport(secrets: SecretReader | None) -> Transport | None:
    """The transport the instance settings choose now, or None when there is none.

    The secrets store may be remote (AWS Secrets Manager), so it is read off the loop.
    """
    return await asyncio.to_thread(_choose, secrets)


async def _audit(
    message: SystemMessage, transport: str, status: Status, reason: str | None
) -> None:
    from spark.identity import audit

    details: dict[str, Any] = {
        "kind": message.kind,
        "transport": transport,
        "delivery": status,
    }
    if reason is not None:
        details["reason"] = reason
    await audit.emit(
        audit.MAIL_SENT,
        "success" if status == "sent" else "failure",
        resource_type="mail",
        resource_id=message.kind,
        details=details,
    )


class _Choose(enum.Enum):
    """The default of a ``transport`` argument: the transport the settings choose now."""

    CURRENT = "current"


_CURRENT: Final = _Choose.CURRENT
_Given = Transport | None | Literal[_Choose.CURRENT]


async def _chosen(transport: _Given, secrets: SecretReader | None) -> Transport | None:
    return await current_transport(secrets) if transport is _CURRENT else transport


async def deliver(
    message: SystemMessage,
    secrets: SecretReader | None,
    *,
    transport: _Given = _CURRENT,
) -> list[Delivery]:
    """Send one copy of ``message`` to each recipient; what became of each, in order.

    Never raises for a copy that was not delivered. ``transport`` replaces the
    one the settings choose (bootstrap, tests).
    """
    chosen = await _chosen(transport, secrets)
    results: list[Delivery] = []
    for to in message.to:
        if chosen is None:
            result = Delivery(to, "not_configured")
        else:
            try:
                await chosen.deliver(message, to)
            except MailRefused as exc:
                result = Delivery(to, "failed", exc.reason)
            except Exception:  # noqa: BLE001 - a fixed reason, never the error's text
                logger.warning("Mail not delivered (%s message): %s", message.kind, _NOT_SENT)
                result = Delivery(to, "failed", _NOT_SENT)
            else:
                result = Delivery(to, "sent")
        name = chosen.name if chosen is not None else NO_TRANSPORT
        await _audit(message, name, result.status, result.reason)
        results.append(result)
    return results


async def send(
    message: SystemMessage,
    secrets: SecretReader | None,
    *,
    transport: _Given = _CURRENT,
) -> str:
    """Send ``message`` to every recipient; the label of the transport used.

    Raises :class:`MailNotConfigured` when there is no transport and
    :class:`MailRefused` with the first refusal's reason when any copy was not
    delivered (the others are still sent).
    """
    chosen = await _chosen(transport, secrets)
    results = await deliver(message, secrets, transport=chosen)
    if chosen is None:
        raise MailNotConfigured("no mail transport is configured")
    failed: Sequence[Delivery] = [r for r in results if r.status == "failed"]
    if failed:
        raise MailRefused(failed[0].reason or _NOT_SENT)
    return chosen.label


async def send_quietly(
    message: SystemMessage,
    secrets: SecretReader | None,
    *,
    transport: _Given = _CURRENT,
) -> int:
    """Send ``message`` for a notice: how many copies were delivered. Never raises."""
    try:
        results = await deliver(message, secrets, transport=transport)
    except Exception:  # noqa: BLE001 - a notice never undoes what was done
        logger.warning("A %s notice was not delivered", message.kind)
        return 0
    return sum(1 for r in results if r.status == "sent")
