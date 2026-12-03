"""SPARK's system mail: one interface for warden's messages and SPARK's own notices (MP12).

Build a :class:`SystemMessage` (a registered kind, one to fifty recipients, a
subject, a text body and an optional HTML body) and hand it to :func:`send`
(raises when it was not delivered), :func:`send_quietly` (a notice: never
raises) or :func:`deliver` (what became of each recipient's copy)::

    from spark import mail

    message = mail.SystemMessage(
        kind="plan_alert", to=(address,), subject=subject, text=text, html=html
    )
    sent = await mail.send_quietly(message, secrets)

The transport, SMTP (``mail.smtp``) or Amazon SES through the sending role
(``mail.ses``, :mod:`spark.mail.ses`), is chosen by ``mail.transport`` at each
message. Every copy is audited as ``spark.mail.sent`` by kind, transport and
outcome, never an address or content.
"""

from __future__ import annotations

from spark.mail import ses, system
from spark.mail.message import (
    KINDS,
    MAX_RECIPIENTS,
    MailNotConfigured,
    MailRefused,
    SystemMessage,
    is_address,
)
from spark.mail.system import (
    Delivery,
    Transport,
    current_transport,
    deliver,
    send,
    send_quietly,
)

__all__ = [
    "KINDS",
    "MAX_RECIPIENTS",
    "Delivery",
    "MailNotConfigured",
    "MailRefused",
    "SystemMessage",
    "Transport",
    "current_transport",
    "deliver",
    "is_address",
    "send",
    "send_quietly",
    "ses",
    "system",
]
