"""Plan requests (MP11): ask Cognisn for a top-up or a plan change.

A client administrator picks one of the options :meth:`spark.plans.Plans.current_options`
offers (less those in another currency): a top-up applies to this plan month, a plan
change from next month. SPARK emails the request to the deployment's
``plans.requests.to_address`` (a Cognisn address; start-up configuration, locked by the
deployment) naming the client (``plans.client_id``), the option and the requester, and
records it as pending only if the email was accepted: with no address or no mail
transport the request fails visibly and nothing is recorded. It then asks the worker to
read the plan documents every few minutes (MP7).

Cognisn approves a request by merging a change to the client's document in
``spark-plans``, so SPARK sees it only when the document changes.
:func:`recognise`, run by the worker's watch after each read, marks a request applied
and tells the requester when

* a top-up request: the plan month's total has risen by at least the option's amount
  since the request, or a top-up carries the request's reference;
* a plan request: the client document (the current or the pending copy, from its
  effective date) holds the option's amount and currency.

A request still pending after :data:`EXPIRES_AFTER`, or a top-up request whose plan
month has ended, is marked expired and no longer blocks a new one.

One request may be pending per connection (a database constraint); at most
:data:`MAX_PER_DAY` may be made per connection per rolling 24 hours, cancelled ones
included; any administrator may cancel a pending one. The permission is the endpoint's
(``spark.admin.connections``); these functions trust their caller for it.
"""

from __future__ import annotations

import logging
import secrets as _secrets
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from spark.database import plan_requests as repo
from spark.database import plans as plans_repo
from spark.db.engine import Executor
from spark.identity import audit
from spark.mail import (
    MAX_RECIPIENTS,
    MailNotConfigured,
    MailRefused,
    SystemMessage,
    is_address,
    system,
)
from spark.mail.ses import SecretReader
from spark.plans import months, schema
from spark.plans.alerts import UNSET, Directory, Person
from spark.plans.service import Option, Plans, PlansUnavailable
from spark.usage import plan as meter

__all__ = [
    "EXPIRES_AFTER",
    "MAX_PER_DAY",
    "TO_ADDRESS_KEY",
    "RequestRefused",
    "available_options",
    "cancel",
    "recognise",
    "submit",
]

logger = logging.getLogger(__name__)

TO_ADDRESS_KEY: Final = "plans.requests.to_address"
MAX_PER_DAY: Final = 3
EXPIRES_AFTER: Final = timedelta(days=30)
WINDOW: Final = timedelta(hours=24)

Get = Callable[[str], Any]


class RequestRefused(Exception):
    """A request was refused: ``status`` is the HTTP answer, ``message`` is shown to the user."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


async def _client_id(db: Executor, get: Get) -> str:
    stored = await plans_repo.get_document(db, "client", "current")
    if stored is not None and stored.client_id:
        return stored.client_id
    return str(get("plans.client_id") or "")


async def available_options(
    db: Executor, standing: meter.PlanStanding, get: Get, *, now: datetime
) -> list[Option]:
    """The options this client may ask for: the plan's currency, a plan other than its own."""
    plans = Plans(db, await _client_id(db, get), clock=lambda: now)
    try:
        offered = await plans.current_options()
    except (PlansUnavailable, ValueError):
        return []
    return [
        o
        for o in offered
        if o.currency == standing.currency
        and not (o.kind == "plan" and o.amount == standing.amount)
    ]


def _reference() -> str:
    return "SPK-" + _secrets.token_hex(4).upper()


def _request_message(
    *,
    to: str,
    client_id: str,
    request: repo.PlanRequest,
    standing: meter.PlanStanding,
    requester: Person,
    base_url: str,
) -> SystemMessage:
    what = "top-up for this plan month" if request.option_kind == "top_up" else "plan change"
    lines = [
        f"Plan request {request.reference}",
        "",
        f"Client: {client_id}",
        f"Request: {what} ({request.option_id}, {request.option_name})",
        f"Amount: {request.option_amount} {request.currency}",
        f"Plan month: {request.plan_month}"
        + (
            f", effective {request.effective_month}"
            if request.effective_month != request.plan_month
            else ""
        ),
        f"Used this month: {standing.used} of {standing.total} {standing.currency}",
        f"Connection: {standing.connection or standing.connection_id}",
        "",
        f"Requested by: {requester.name} <{requester.email}>",
        f"Instance: {base_url or 'not set'}",
    ]
    return SystemMessage(
        kind="plan_request",
        to=(to,),
        subject=f"SPARK plan request {request.reference} from {client_id}",
        text="\n".join(lines) + "\n",
        reply_to=requester.email or None,
    )


async def submit(
    db: Executor,
    *,
    connection_id: str,
    option_id: str,
    requester: Person,
    get: Get,
    secrets: SecretReader | None = None,
    transport: Any = UNSET,
    now: datetime | None = None,
) -> repo.PlanRequest:
    """Email a request to Cognisn and record it pending. Raises :class:`RequestRefused`."""
    when = now or datetime.now(UTC)
    standing = await meter.standing(db, connection_id, now=when)
    if standing is None:
        raise RequestRefused(404, "This connection has no plan.")
    if not standing.available:
        raise RequestRefused(
            503, "Your provider's plan has not been read yet. Try again in a few minutes."
        )
    to = str(get(TO_ADDRESS_KEY) or "").strip()
    if not to or not is_address(to):
        raise RequestRefused(
            409, "Requests are not set up on this instance: no address to send them to."
        )
    option = next(
        (o for o in await available_options(db, standing, get, now=when) if o.id == option_id),
        None,
    )
    if option is None:
        raise RequestRefused(404, "That option is not available.")
    since = plans_repo.stamp(when - WINDOW)
    if await repo.count_since(db, connection_id, since) >= MAX_PER_DAY:
        raise RequestRefused(
            429, f"At most {MAX_PER_DAY} requests can be made in 24 hours. Try again later."
        )
    request = repo.PlanRequest(
        id=uuid.uuid4().hex,
        connection_id=connection_id,
        reference=_reference(),
        option_id=option.id,
        option_kind=option.kind,
        option_name=option.name,
        currency=option.currency,
        option_amount=option.amount,
        plan_month=standing.month,
        effective_month=(
            standing.month if option.kind == "top_up" else months.next_month(standing.month)
        ),
        total_at_request=standing.total,
        requested_by=requester.guid,
        state="pending",
        created_at=plans_repo.stamp(when),
        resolved_at=None,
    )
    if not await repo.insert(db, request):
        raise RequestRefused(409, "A request is already waiting for your provider.")
    message = _request_message(
        to=to,
        client_id=await _client_id(db, get),
        request=request,
        standing=standing,
        requester=requester,
        base_url=str(get("server.public_base_url") or ""),
    )
    extra: dict[str, Any] = {} if transport is UNSET else {"transport": transport}
    try:
        await system.send(message, secrets, **extra)
    except MailNotConfigured:
        await repo.delete(db, request.id)
        raise RequestRefused(
            409, "Mail is not set up on this instance, so the request could not be sent."
        ) from None
    except MailRefused as exc:
        await repo.delete(db, request.id)
        raise RequestRefused(502, f"The request could not be sent: {exc.reason}") from None
    await audit.emit(
        audit.PLANS_REQUEST_SENT,
        user_guid=requester.guid,
        resource_type="plan_request",
        resource_id=request.reference,
        details=_details(request),
    )
    await meter.refresh_soon(db, "plan request")
    return request


def _details(request: repo.PlanRequest) -> dict[str, Any]:
    return {
        "connection_id": request.connection_id,
        "option_id": request.option_id,
        "kind": request.option_kind,
        "amount": str(request.option_amount),
        "currency": request.currency,
        "plan_month": request.plan_month,
    }


async def cancel(
    db: Executor,
    *,
    connection_id: str,
    request_id: str,
    actor: str,
    now: datetime | None = None,
) -> repo.PlanRequest:
    """Cancel a pending request. Raises :class:`RequestRefused` (404 unknown, 409 not pending)."""
    when = now or datetime.now(UTC)
    request = await repo.get(db, connection_id, request_id)
    if request is None:
        raise RequestRefused(404, "No such request.")
    if not await repo.resolve(db, request_id, "cancelled", at=plans_repo.stamp(when)):
        raise RequestRefused(409, "That request is not waiting any more.")
    await audit.emit(
        audit.PLANS_REQUEST_CANCELLED,
        user_guid=actor,
        resource_type="plan_request",
        resource_id=request.reference,
        details=_details(request),
    )
    cancelled = await repo.get(db, connection_id, request_id)
    assert cancelled is not None
    return cancelled


async def _document_applies(db: Executor, request: repo.PlanRequest) -> bool:
    first = months.first_day(request.effective_month)
    for slot in ("current", "pending"):
        stored = await plans_repo.get_document(db, "client", slot)
        if stored is None:
            continue
        try:
            doc = schema.parse_client(stored.document)
        except schema.DocumentInvalid:
            continue
        plan = doc.plan
        if (
            doc.effective_from <= first
            and plan.currency == request.currency
            and plan.amount == request.option_amount
        ):
            return True
    return False


async def _top_up_applies(
    db: Executor, request: repo.PlanRequest, client_id: str, now: datetime
) -> bool:
    plans = Plans(db, client_id, clock=lambda: now)
    try:
        plan = await plans.plan_for(request.plan_month)
    except (PlansUnavailable, ValueError):
        return False
    if any(t.reference == request.reference for t in plan.top_ups):
        return True
    return plan.total >= request.total_at_request + request.option_amount


async def _tell_applied(
    request: repo.PlanRequest,
    directory: Directory,
    secrets: SecretReader | None,
    transport: Any,
) -> None:
    people: list[Person] = []
    one = await directory.person(request.requested_by)
    if one is not None and one.email:
        people = [one]
    else:
        people = [p for p in await directory.administrators() if p.email]
    if not people:
        return
    what = "top-up" if request.option_kind == "top_up" else "plan change"
    text = (
        f"Your provider has applied your {what} request {request.reference}: "
        f"{request.option_name}, {request.option_amount} {request.currency}, "
        f"for {request.effective_month}.\n"
    )
    extra: dict[str, Any] = {} if transport is UNSET else {"transport": transport}
    await system.send_quietly(
        SystemMessage(
            kind="plan_request",
            to=tuple(p.email for p in people[:MAX_RECIPIENTS]),
            subject=f"SPARK plan request {request.reference} has been applied",
            text=text,
        ),
        secrets,
        **extra,
    )


async def recognise(
    db: Executor,
    *,
    directory: Directory,
    get: Get,
    secrets: SecretReader | None = None,
    transport: Any = UNSET,
    now: datetime | None = None,
) -> list[tuple[str, str]]:
    """Resolve pending requests: applied, or expired. Returns (reference, new state) pairs."""
    when = now or datetime.now(UTC)
    stamp = plans_repo.stamp(when)
    current = months.plan_month(when)
    client_id = await _client_id(db, get)
    done: list[tuple[str, str]] = []
    for request in await repo.pending_all(db):
        if request.option_kind == "top_up":
            applied = await _top_up_applies(db, request, client_id, when)
        else:
            applied = await _document_applies(db, request)
        if applied:
            if await repo.resolve(db, request.id, "applied", at=stamp):
                done.append((request.reference, "applied"))
                await audit.emit(
                    audit.PLANS_REQUEST_APPLIED,
                    user_guid=request.requested_by,
                    resource_type="plan_request",
                    resource_id=request.reference,
                    details=_details(request),
                )
                await _tell_applied(request, directory, secrets, transport)
            continue
        age = when - datetime.fromisoformat(request.created_at)
        lapsed = request.option_kind == "top_up" and request.plan_month != current
        if (age >= EXPIRES_AFTER or lapsed) and await repo.resolve(
            db, request.id, "expired", at=stamp
        ):
            done.append((request.reference, "expired"))
    return done
