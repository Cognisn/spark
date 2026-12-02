"""Server-Sent Events streaming for real-time chat responses, and live views of a turn.

A turn runs as its sender (CS28) and one at a time per conversation (CS29): the
sender takes the conversation's turn lock (:class:`RunningTurn`; on a server a lease
in ``conversation_turns`` refreshed every :data:`HEARTBEAT_SECONDS`, in personal mode
the turn registered on the app's bus), so a second send is refused with 409 and the
holder's name. The lock is given back when the turn ends, however it ends
(completed, cancelled or failed), even if the sender's page has gone.

A turn outlives its page. Its prompts, its agents and its cancel token are kept in a
:class:`spark.web.interactions.TurnRecord` until it ends, so a sender who moves to
another conversation and comes back finds it still running: the returning page
watches the conversation (``GET /stream/conversation``), is told the turn is its
own and given its state, answers its held prompts and can stop it.

While the turn runs its reply text and tool activity are published on the app's
live bus (:mod:`spark.web.live`); every member viewing the conversation follows it
and reloads the history when the turn ends. The sender's prompts and the turn's
state go to the sender's own pages only. On a server with several replicas an
answer or a stop sent to a replica that does not run the turn travels to the one
that does as a control message on the bus. Removing the sender cancels their turn;
removing a viewer closes their view.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import threading
import uuid
from collections.abc import AsyncGenerator
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sse_starlette.sse import EventSourceResponse

from spark.core.cancellation import CancellationToken
from spark.database import conversation_members
from spark.database.conversation_members import HEARTBEAT_SECONDS
from spark.database.scope import Capability, conversation_role
from spark.identity.access import current_user_guid, optional_user_guid
from spark.usage.budgets import BudgetExceeded
from spark.web import interactions
from spark.web.db import database
from spark.web.live import DELTA_INTERVAL, MAX_PAYLOAD, TurnHandle, bus_for
from spark.web.scope import ConversationAccess, conversation_access, is_server

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/stream")


def _with_inspection(payload: dict[str, Any], event_data: dict[str, Any]) -> dict[str, Any]:
    """Carry a tool result's inspection hit (if any) through to the chat sidecar."""
    if event_data.get("inspection"):
        payload["inspection"] = event_data["inspection"]
    return payload


def _with_mcp_status(payload: dict[str, Any], event_data: dict[str, Any]) -> dict[str, Any]:
    """``payload`` with an MCP server's state for the page's sign-in card or status line
    (``mcpStatus``, ``signInRequired``), each reduced to its server and status."""
    for key in ("mcpStatus", "signInRequired"):
        value = event_data.get(key)
        if isinstance(value, dict):
            payload[key] = {
                "server": str(value.get("server", "")),
                "status": str(value.get("status", "")),
            }
    return payload


def _sse_event(evt: dict[str, Any]) -> dict[str, Any] | None:
    """Map one event queued by the turn to the SSE event the page receives.

    The polling loop and the drain after the turn both use it, so an event of
    any kind is sent the same way whichever of them finds it. Returns None for
    a kind the page does not take.
    """
    event_type = evt["event"]
    event_data = evt["data"]

    if event_type == "tool_call":
        return {
            "event": "tool_start",
            "data": json.dumps(
                {
                    "tool_use_id": event_data.get("tool_use_id", ""),
                    "tool_name": event_data.get("tool_name", ""),
                    "params": event_data.get("params", {}),
                }
            ),
        }
    elif event_type == "tool_result":
        return {
            "event": "tool_complete",
            "data": json.dumps(
                _with_mcp_status(
                    _with_inspection(
                        {
                            "tool_use_id": event_data.get("tool_use_id", ""),
                            "tool_name": event_data.get("tool_name", ""),
                            "result": event_data.get("result", ""),
                            "status": event_data.get("status", "success"),
                        },
                        event_data,
                    ),
                    event_data,
                )
            ),
        }
    elif event_type == "reasoning":
        # A model's reasoning, shown beside its reply and never as part of it.
        return {
            "event": "reasoning",
            "data": json.dumps({"text": event_data.get("text", "")}),
        }
    elif event_type == "permission_request":
        return {
            "event": "permission_request",
            "data": json.dumps(event_data),
        }
    elif event_type == "compaction_start":
        return {
            "event": "compaction_status",
            "data": json.dumps({"status": "start", **event_data}),
        }
    elif event_type == "compaction_complete":
        return {
            "event": "compaction_status",
            "data": json.dumps({"status": "complete", **event_data}),
        }
    elif event_type == "tool_iteration_complete":
        return {"event": "progress", "data": json.dumps(event_data)}
    elif event_type == "agent_start":
        return {
            "event": "agent_start",
            "data": json.dumps(
                {
                    "agent_id": event_data.get("agent_id", ""),
                    "agent_name": event_data.get("agent_name", ""),
                    "task": event_data.get("task", ""),
                    "model_id": event_data.get("model_id", ""),
                    "mode": event_data.get("mode", ""),
                }
            ),
        }
    elif event_type == "agent_tool_call":
        return {
            "event": "agent_tool_call",
            "data": json.dumps(
                {
                    "agent_id": event_data.get("agent_id", ""),
                    "tool_name": event_data.get("tool_name", ""),
                    "params": event_data.get("params", {}),
                }
            ),
        }
    elif event_type == "agent_tool_result":
        return {
            "event": "agent_tool_result",
            "data": json.dumps(
                _with_inspection(
                    {
                        "agent_id": event_data.get("agent_id", ""),
                        "tool_name": event_data.get("tool_name", ""),
                        "result": event_data.get("result", ""),
                        "status": event_data.get("status", "success"),
                    },
                    event_data,
                )
            ),
        }
    elif event_type == "agent_complete":
        return {
            "event": "agent_complete",
            "data": json.dumps(
                {
                    "agent_id": event_data.get("agent_id", ""),
                    "agent_name": event_data.get("agent_name", ""),
                    "status": event_data.get("status", "completed"),
                    "result": event_data.get("result", ""),
                    "input_tokens": event_data.get("input_tokens", 0),
                    "output_tokens": event_data.get("output_tokens", 0),
                }
            ),
        }
    elif event_type == "agent_model_approval":
        return {
            "event": "agent_model_approval",
            "data": json.dumps(event_data),
        }
    return None


def status_of(work: asyncio.Future[Any]) -> str:
    """How a turn's work ended: its result's status, ``cancelled`` or ``failed``."""
    if work.cancelled():
        return "cancelled"
    if work.exception() is not None:
        return "failed"
    result = work.result()
    return str(result.get("status", "ok")) if isinstance(result, dict) else "ok"


# What a page still open from before the chat message moved into the request body is told.
RELOAD_MESSAGE = "Spark has been updated. Reload the page, then send your message again."

_BAD_BODY = (
    'The message must be sent as a JSON object: {"conversation_id": <number>, '
    '"message": <text>, "attachments": [<file ids>]}.'
)


def _one_event(event: str, data: dict[str, Any]) -> EventSourceResponse:
    async def one() -> AsyncGenerator[dict[str, Any], None]:
        yield {"event": event, "data": json.dumps(data)}

    return EventSourceResponse(one())


def _bad_body(reason: str) -> JSONResponse:
    """A 400 for a body that is not a chat send. It never echoes what was sent."""
    return JSONResponse({"error": f"{reason} {_BAD_BODY}"}, status_code=400)


def _whole_number(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


MAX_MESSAGE_KB_KEY = "chat.max_message_kb"


def max_message_kb(request: Request) -> int:
    """The largest chat send body in KB: the instance setting, read afresh on each request."""
    from spark.instance_settings import registry
    from spark.instance_settings.accessor import FileSettings

    default = int(registry.spec(MAX_MESSAGE_KB_KEY).default)
    source = getattr(request.app.state, "instance_settings", None)
    if source is None:
        # No mode was configured (an app built without create_and_serve): konfig's settings.
        konfig = getattr(getattr(request.app.state, "ctx", None), "settings", None)
        if konfig is None:
            return default
        source = FileSettings(konfig)
    try:
        value = source.get(MAX_MESSAGE_KB_KEY)
        return default if value is None else int(registry.coerce(MAX_MESSAGE_KB_KEY, value))
    except (ValueError, TypeError):
        return default


def _too_large(kb: int) -> JSONResponse:
    """A 413 naming the limit. It never echoes any of what was sent."""
    return JSONResponse(
        {"error": f"The message is too large. The limit is {kb} KB."}, status_code=413
    )


async def read_capped_body(request: Request) -> bytes | JSONResponse:
    """The request body, or the 413 refusing it when it is over ``chat.max_message_kb``.

    A declared ``Content-Length`` over the cap is refused without reading a byte; a body
    with no length (chunked) or a wrong one is counted as it arrives, and reading stops
    at the first byte over the cap.
    """
    kb = max_message_kb(request)
    cap = kb * 1024
    declared = request.headers.get("content-length")
    if declared is not None and declared.strip().isdigit() and int(declared) > cap:
        return _too_large(kb)
    received = bytearray()
    async for chunk in request.stream():
        received += chunk
        if len(received) > cap:
            return _too_large(kb)
    return bytes(received)


async def _chat_send(request: Request) -> dict[str, Any] | JSONResponse:
    """A chat send's JSON body checked: ``conversation_id`` (an int), ``message`` (text)
    and ``attachments`` (as sent), or the refusal: 413 over the size cap, else 400 (not
    JSON, not an object, a field of the wrong type)."""
    raw = await read_capped_body(request)
    if isinstance(raw, JSONResponse):
        return raw
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return _bad_body("The request body is not JSON.")
    if not isinstance(data, dict):
        return _bad_body("The request body is not a JSON object.")
    conversation_id = _whole_number(data.get("conversation_id"))
    if conversation_id is None:
        return _bad_body("conversation_id is missing or not a whole number.")
    message = data.get("message", "")
    if message is None:
        message = ""
    if not isinstance(message, str):
        return _bad_body("message must be text.")
    raw_attachments = data.get("attachments")
    if raw_attachments is not None and not isinstance(raw_attachments, (list, str)):
        return _bad_body("attachments must be a list of file ids.")
    return {
        "conversation_id": conversation_id,
        "message": message,
        "attachments": raw_attachments,
        "page": page_id(data.get("page")),
        "visible": _visibility(data.get("visible")),
    }


_PAGE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def page_id(value: Any) -> str | None:
    """A page's own id as it sent it (letters, digits, ``-`` and ``_``, at most 64), or
    None: absent or not one (a page from before pages reported their visibility)."""
    if isinstance(value, str) and _PAGE_ID.fullmatch(value):
        return value
    return None


def _visibility(value: Any) -> bool | None:
    """Whether a page says the user can see it: True, False, or None (not said)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "visible"):
            return True
        if lowered in ("0", "false", "hidden"):
            return False
    return None


@router.get("/chat")
async def stream_chat_reload() -> EventSourceResponse:
    """The chat stream as it was opened before the message moved into the request body.

    A page still open from an earlier version sends its message here, in the query
    string. That is never read, logged or echoed: the page is told to reload, and
    nothing is stored, no turn starts and no lock is taken. The path stays registered so
    the old page shows that message rather than a bare 404.
    """
    return _one_event("error", {"message": RELOAD_MESSAGE, "reload": True})


@router.post("/chat")
async def stream_chat(request: Request) -> EventSourceResponse:
    """SSE: send a chat message, taken from the JSON body, and stream the turn.

    The body is ``{"conversation_id": int, "message": str, "attachments": [ids] or
    "1,2", "page": id, "visible": bool}``; ``page`` and ``visible`` say which page sent
    it and whether the user can see it (a held prompt counts from when they can). The message is never sent in a URL: proxies refuse long URLs, and every
    URL log on the way would record it. As every POST, it needs the CSRF token.
    """
    conv_mgr = getattr(request.app.state, "conversation_manager", None)
    if not conv_mgr:
        return _one_event("error", {"message": "Not initialised"})

    sent = await _chat_send(request)
    if isinstance(sent, JSONResponse):
        return sent  # type: ignore[return-value]
    conversation_id: int = sent["conversation_id"]

    from spark.web.endpoints.chat import refuse_send

    access = await conversation_access(request, conversation_id, Capability.CONTRIBUTE)
    if not isinstance(access, ConversationAccess):
        if access.status_code == 403:
            await refuse_send(request, conversation_id, "role")
        return access  # type: ignore[return-value]
    return await _chat_turn(
        request,
        conv_mgr,
        conversation_id,
        access,
        sent["message"],
        sent["attachments"],
        page=sent["page"],
        visible=sent["visible"],
    )


async def _chat_turn(
    request: Request,
    conv_mgr: Any,
    conversation_id: int,
    access: ConversationAccess,
    message: str,
    raw_attachments: Any,
    *,
    page: str | None = None,
    visible: bool | None = None,
) -> EventSourceResponse:
    """Start the sender's turn in a conversation they may contribute to and stream it.

    In order: the model refusal, the skill trigger, the attachments, then the turn lock
    (409 while another turn runs). Each refusal is answered before anything of the turn
    is stored.
    """
    user_guid = current_user_guid(request)
    # The sender must be able to use the conversation's model (M9, CS28): refused
    # before anything of the turn is stored, and before the turn lock is taken.
    from spark.identity.access import request_permissions as _request_permissions
    from spark.web.endpoints.chat import refuse_send
    from spark.web.endpoints.usage import request_roles as _request_roles

    refusal = (
        await asyncio.to_thread(
            conv_mgr.model_refusal,
            access.conversation.get("model_id") or "",
            user_guid,
            _request_roles(request),
            _request_permissions(request),
        )
        if is_server()
        else None
    )
    if refusal is not None:
        await refuse_send(request, conversation_id, "model")
        return JSONResponse({"error": refusal}, status_code=403)  # type: ignore[return-value]

    # Resolve an explicit /skill-name invocation at the start of the message
    from spark.skills.trigger import resolve_trigger_for_conversation

    message = await resolve_trigger_for_conversation(
        database(request), user_guid, conversation_id, message
    )

    # Files attached in the composer: the user's own only, named in the message by id.
    from spark.web.attachments import attach

    attached = await attach(request, user_guid, raw_attachments, message)
    if isinstance(attached, JSONResponse):
        return attached  # type: ignore[return-value]
    message = attached

    # Allocate a unique stream id and per-turn cancellation token.
    stream_id = uuid.uuid4().hex
    turn_token = CancellationToken()

    # One turn at a time in a conversation (CS29), on every replica. The turn's record
    # (its prompts, agents and cancel token) lives until the turn ends, not the stream.
    try:
        turn = await RunningTurn.start(request, conversation_id, user_guid, stream_id, turn_token)
    except TurnRefused as busy:
        await refuse_send(request, conversation_id, "turn")
        return JSONResponse(  # type: ignore[return-value]
            {"error": str(busy), "holder": busy.holder}, status_code=409
        )
    record = turn.record
    if page is not None:
        # The sending page, and whether the user can see it (its later reports follow).
        record.present(page, visible)

    async def event_generator() -> AsyncGenerator[dict[str, Any], None]:
        yield {
            "event": "status",
            "data": json.dumps({"status": "processing", "stream_id": stream_id}),
        }

        tool_events: list[dict[str, Any]] = []
        final_content = ""

        def status_callback(event_type: str, data: dict[str, Any]) -> None:
            """Collect tool events from the conversation manager."""
            tool_events.append({"event": event_type, "data": data})
            turn.observe(event_type, data)

        def stream_callback(text: str) -> None:
            nonlocal final_content
            final_content += text
            turn.push_text(text)

        def permission_callback(tool_name: str, tool_input: dict[str, Any]) -> str:
            """Called from the tool execution thread when permission is needed.

            The prompt is held with the turn, offered to every page of the sender's
            that has the conversation open, and answered through /permission/respond.
            """
            from spark.core.conversation_manager import PERMISSION_UNANSWERED

            request_id = str(uuid.uuid4())[:8]

            # Viewers see that the sender is answering a tool prompt (never its input).
            turn.observe("permission_request", {"tool_name": tool_name})
            # This page's own stream shows the dialog at once.
            tool_events.append(
                {
                    "event": "permission_request",
                    "data": {
                        "request_id": request_id,
                        "tool_name": tool_name,
                        "params": tool_input,
                    },
                }
            )
            logger.info(
                "Permission requested for tool %s (id=%s), waiting for user...",
                tool_name,
                request_id,
            )
            answer = record.ask(
                interactions.PERMISSION,
                request_id,
                {"tool_name": tool_name, "params": _fitting(tool_input)},
            )
            if answer is None:
                # Not a deny: the call is refused and nothing is stored (the user may
                # never have seen the prompt), so the next call asks again.
                logger.warning(
                    "Permission request %s for tool %s in conversation %s ended unanswered",
                    request_id,
                    tool_name,
                    conversation_id,
                )
            decision = answer or PERMISSION_UNANSWERED
            logger.info("Permission for %s: %s", tool_name, decision)
            return decision

        def agent_model_callback(
            agent_name: str,
            task: str,
            suggested_model: str,
            available_models: list[dict[str, Any]],
            justification: str = "",
        ) -> str:
            """Called from the agent spawn thread when auto_select model approval is needed.

            Held with the turn as a tool prompt is, and answered through
            /agent/model-approve.
            """
            request_id = str(uuid.uuid4())[:8]
            data = {
                "request_id": request_id,
                "agent_name": agent_name,
                "task": task,
                "suggested_model": suggested_model,
                "available_models": available_models,
                "justification": justification,
            }
            tool_events.append({"event": "agent_model_approval", "data": data})
            logger.info(
                "Agent model approval requested for '%s' (model=%s, id=%s), waiting...",
                agent_name,
                suggested_model,
                request_id,
            )
            held = {k: v for k, v in data.items() if k != "request_id"}
            answer = record.ask(interactions.AGENT_MODEL, request_id, _fitting_approval(held))
            if answer is None:
                logger.warning(
                    "Agent model approval %s ended unanswered: using suggested model %s",
                    request_id,
                    suggested_model,
                )
            approved = answer or suggested_model
            logger.info("Agent model approved: %s", approved)
            return approved

        def register_agent_cancel(agent_id: str) -> CancellationToken:
            """A cancellation token for a spawned agent, kept with the turn (the cancel
            endpoints address it by agent id until the turn ends)."""
            return record.register_agent(agent_id)

        # This turn's permission, model approval and agent cancel callbacks travel
        # with the turn: the shared manager is never changed, so concurrent streams
        # never answer each other's prompts.
        from spark.core.conversation_manager import TurnCallbacks
        from spark.identity.access import request_permissions

        callbacks = TurnCallbacks(
            tool_permission=permission_callback,
            agent_model=agent_model_callback,
            agent_cancel_register=register_agent_cancel,
        )

        # The turn's tools follow the signed-in user's roles (server mode), and so
        # does its token budget.
        from spark.web.endpoints.usage import refused_event, request_roles

        permissions = request_permissions(request)
        roles = request_roles(request)
        result_future: asyncio.Future[Any] | None = None
        try:
            loop = asyncio.get_event_loop()
            result_future = loop.run_in_executor(
                None,
                lambda: conv_mgr.send_message(
                    conversation_id,
                    message,
                    user_guid,
                    status_callback=status_callback,
                    stream_callback=stream_callback,
                    cancel_token=turn_token,
                    permissions=permissions,
                    callbacks=callbacks,
                    roles=roles,
                ),
            )
            # The lock is given back when the turn ends, whether or not this page stays.
            turn.finish_after(result_future)

            # Poll for events while waiting for completion
            while not result_future.done():
                # This page has the conversation open: a held prompt counts from now,
                # unless the page has said the user cannot see it.
                record.present(page)
                if turn.handle.removed.is_set():
                    # The sender was removed from the conversation: their turn is
                    # cancelled and their view closes at once.
                    yield {"event": "removed", "data": json.dumps({})}
                    return
                while tool_events:
                    mapped = _sse_event(tool_events.pop(0))
                    if mapped is not None:
                        yield mapped

                if final_content:
                    yield {
                        "event": "response",
                        "data": json.dumps({"content": final_content, "final": False}),
                    }
                    final_content = ""

                await asyncio.sleep(0.2)

            # Get the final result
            try:
                result = result_future.result()

                # The turn can queue events after the polling loop's last look (the
                # compactor reports at the end of a turn): forward every one still
                # queued, of every kind, in order, before the final event.
                while tool_events:
                    mapped = _sse_event(tool_events.pop(0))
                    if mapped is not None:
                        yield mapped

                # The turn is over: its lock and registries are given back before the
                # page is told so.
                await turn.finish(status_of(result_future))
                if result.get("status") == "cancelled":
                    yield {
                        "event": "cancelled",
                        "data": json.dumps({"reason": turn_token.reason or "user"}),
                    }
                else:
                    yield {
                        "event": "response",
                        "data": json.dumps(
                            {
                                "content": result.get("content", ""),
                                "final": True,
                                "usage": result.get("usage", {}),
                                "tool_calls": len(result.get("tool_calls", [])),
                                "iterations": result.get("iterations", 1),
                                "budget": result.get("budget"),
                            }
                        ),
                    }
                yield {
                    "event": "complete",
                    "data": json.dumps({"status": result.get("status", "ok")}),
                }

            except BudgetExceeded as refused:
                # Refused at turn start: nothing of the turn was stored or sent.
                await turn.finish("refused")
                yield refused_event(refused)
                yield {"event": "complete", "data": json.dumps({"status": "refused"})}
            except Exception as e:
                logger.error("Streaming error: %s", e)
                await turn.finish("failed")
                yield {"event": "error", "data": json.dumps({"message": str(e)})}

        finally:
            if result_future is None:
                # The turn never started (the page went first): give everything back.
                await turn.finish("not_started")
            # Otherwise the turn's record stays until the turn ends (finish_after), so
            # a page that comes back can still answer its prompts and stop it.

    return EventSourceResponse(event_generator())


def _fitting(params: dict[str, Any]) -> Any:
    """A tool's input as a held prompt carries it: whole, or as a shortened text when it
    would not fit in one live notification."""
    text = json.dumps(params, default=str)
    if len(text.encode("utf-8")) <= _PROMPT_ROOM:
        return params
    return text[: _PROMPT_ROOM // 4] + " ..."


def _fitting_approval(data: dict[str, Any]) -> dict[str, Any]:
    """An agent model approval as a held prompt carries it: the offered models are cut
    (the suggested one kept first) until it fits in one live notification."""
    models = list(data.get("available_models") or [])
    suggested = str(data.get("suggested_model", ""))
    models.sort(key=lambda m: 0 if str(m.get("id", "")) == suggested else 1)
    out = {**data, "task": str(data.get("task", ""))[:1500]}
    out["justification"] = str(data.get("justification", ""))[:1500]
    while True:
        out["available_models"] = models
        if len(json.dumps(out, default=str).encode("utf-8")) <= _PROMPT_ROOM or len(models) <= 1:
            return out
        models = models[:-1]


# Bytes a held prompt may take, leaving room for the envelope within MAX_PAYLOAD.
_PROMPT_ROOM = MAX_PAYLOAD - 1000


async def turn_is_callers(request: Request, conversation_id: int, stream_id: str) -> bool:
    """Whether the request's user holds the running turn ``stream_id`` of
    ``conversation_id``, wherever it runs (the turn lease, server mode)."""
    guid = optional_user_guid(request)
    if guid is None or not stream_id or not conversation_id:
        return False
    holder = await conversation_members.current_turn(database(request), guid, conversation_id)
    return (
        holder is not None
        and str(holder["user_guid"]) == guid
        and str(holder["stream_id"]) == stream_id
    )


def _conversation_id(data: dict[str, Any]) -> int:
    try:
        return int(data.get("conversation_id") or 0)
    except (TypeError, ValueError):
        return 0


@router.post("/cancel")
async def cancel_stream(request: Request) -> JSONResponse:
    """API: cancel a running turn and all of its child agents, from any of the sender's
    pages and on any replica (the replica running the turn acts on it)."""
    data = await request.json()
    stream_id = str(data.get("stream_id", "") or "")
    from spark.web.scope import not_found

    if interactions.belongs_to_caller(request, interactions.STREAM, stream_id):
        turn_tokens = getattr(request.app.state, "turn_cancel_tokens", {})
        stream_agents = getattr(request.app.state, "stream_agent_sets", {})

        tok = turn_tokens.get(stream_id)
        if tok is not None:
            tok.cancel("user")
            logger.info("Turn cancel requested for stream %s", stream_id)

        for agent_id, agent_tok in (stream_agents.get(stream_id) or {}).items():
            agent_tok.cancel("user")
            logger.info("Cascade cancel for agent %s in stream %s", agent_id, stream_id)
        return JSONResponse({"status": "ok"})

    conversation_id = _conversation_id(data)
    if is_server() and await turn_is_callers(request, conversation_id, stream_id):
        await bus_for(request.app).publish_control(
            conversation_id,
            "cancel",
            {"user_guid": current_user_guid(request), "stream_id": stream_id},
        )
        logger.info("Turn cancel for stream %s sent to the replica running it", stream_id)
        return JSONResponse({"status": "ok"})
    return not_found()


@router.get("/running")
async def running_turns(request: Request) -> JSONResponse:
    """API: the conversations where a turn of the signed-in user is running (the
    "working" marker of the Conversations page and the projects tree)."""
    guid = current_user_guid(request)
    if is_server():
        ids = await conversation_members.running_turns(database(request), guid)
    else:
        ids = bus_for(request.app).turns_of(guid)
    return JSONResponse({"conversations": sorted(int(i) for i in ids)})


# -- The turn lock and live publishing ---------------------------------------------------------


class TurnRefused(Exception):
    """Another turn is running in the conversation."""

    def __init__(self, message: str, holder: dict[str, str]) -> None:
        super().__init__(message)
        self.holder = holder


class RunningTurn:
    """One participant's turn: it holds the conversation's turn lock while it runs, keeps
    its interactions (:attr:`record`) and publishes its events to everyone viewing it.

    Made by :meth:`start` (which takes the lock or raises :class:`TurnRefused`). The
    turn's worker thread reports reply text (:meth:`push_text`) and tool activity
    (:meth:`observe`); a task on the event loop publishes them, coalesced every
    :data:`spark.web.live.DELTA_INTERVAL` seconds, and on a server refreshes the lease
    every :data:`HEARTBEAT_SECONDS`. :meth:`finish` (or :meth:`finish_after` a future)
    publishes the last text, gives the lock and the record back and tells viewers the
    turn ended. Personal mode has no lease: the turn registered on the app's bus is its
    lock.
    """

    def __init__(
        self,
        app: Any,
        database_: Any,
        conversation_id: int,
        user_guid: str,
        stream_id: str,
        token: CancellationToken,
    ) -> None:
        self._app = app
        self._db = database_
        self._server = is_server()
        self.conversation_id = conversation_id
        self.user_guid = user_guid
        self.stream_id = stream_id
        self.token = token
        self.bus = bus_for(app)
        self.record = interactions.TurnRecord(
            app, conversation_id, user_guid, stream_id, token, publish=self._private
        )
        self.handle = TurnHandle(
            conversation_id,
            user_guid,
            cancel=self.record.cancel,
            stream_id=stream_id,
            control=self._control,
        )
        self._lock = threading.Lock()
        self._text: list[str] = []
        self._events: list[tuple[str, dict[str, Any], str | None]] = []
        self._seq = 0
        self._finished = False
        self._ended = asyncio.Event()
        self._pump: asyncio.Task[None] | None = None
        self._finishing: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    @classmethod
    async def start(
        cls,
        request: Request,
        conversation_id: int,
        user_guid: str,
        stream_id: str | None = None,
        token: CancellationToken | None = None,
    ) -> RunningTurn:
        """Take the turn lock for ``user_guid`` and announce the turn; :class:`TurnRefused`
        (naming the holder) while another turn runs."""
        turn = cls(
            request.app,
            database(request),
            conversation_id,
            user_guid,
            stream_id or uuid.uuid4().hex,
            token or CancellationToken(),
        )
        from spark.web.endpoints.conversations import display_names

        if turn._server:
            holder = await conversation_members.acquire_turn(
                turn._db,
                user_guid,
                conversation_id,
                turn.stream_id,
                turn.bus.replica_id,
            )
            if holder is not None:
                guid = str(holder["user_guid"])
                name = (await display_names(request, [guid]))[guid]["name"]
                raise TurnRefused(
                    f"Waiting for {name}'s turn to finish",
                    {"user_guid": guid, "name": name},
                )
        elif turn.bus.turn(conversation_id) is not None:
            # Personal mode: one turn at a time per conversation, on this process.
            running = turn.bus.turn(conversation_id)
            assert running is not None
            raise TurnRefused(
                "Your earlier message in this conversation is still being answered",
                {"user_guid": running.user_guid, "name": "You"},
            )
        turn.record.open()
        turn.bus.register_turn(turn.handle)
        name = (await display_names(request, [user_guid]))[user_guid]["name"]
        await turn.bus.publish(
            conversation_id,
            "turn_started",
            {"user_guid": user_guid, "name": name, "stream_id": turn.stream_id},
        )
        turn._pump = asyncio.get_running_loop().create_task(
            turn._run(), name=f"spark-turn-{turn.stream_id}"
        )
        return turn

    # Called from the turn's worker thread.

    def push_text(self, text: str) -> None:
        with self._lock:
            self._text.append(text)

    def observe(self, event_type: str, data: dict[str, Any]) -> None:
        """Note a turn event: a tool starting or ending, or a prompt, for every viewer;
        an agent or compaction for the sender's own pages; and what the turn is doing,
        for a page of the sender's that attaches."""
        record = self.record
        if event_type == "agent_start":
            agent_id = str(data.get("agent_id", ""))
            name = str(data.get("agent_name", ""))
            record.name_agent(agent_id, name)
            self._private("agent", {"phase": "start", "agent_id": agent_id, "agent_name": name})
            return
        if event_type == "agent_complete":
            agent_id = str(data.get("agent_id", ""))
            record.agent_done(agent_id)
            self._private(
                "agent",
                {
                    "phase": "end",
                    "agent_id": agent_id,
                    "agent_name": str(data.get("agent_name", "")),
                },
            )
            return
        if event_type in ("compaction_start", "compaction_complete"):
            starting = event_type == "compaction_start"
            record.activity = {"kind": "compaction"} if starting else {"kind": "thinking"}
            self._private("compaction", {"phase": "start" if starting else "end"})
            return
        phase = {
            "tool_call": "start",
            "tool_result": "end",
            "permission_request": "approval",
        }.get(event_type)
        if phase is None:
            return
        event: dict[str, Any] = {
            "phase": phase,
            "tool_name": str(data.get("tool_name", "")),
        }
        if data.get("tool_use_id"):
            event["tool_use_id"] = str(data.get("tool_use_id"))
        if phase == "start":
            record.activity = {"kind": "tool", "tool_name": event["tool_name"]}
        elif phase == "end":
            record.activity = {"kind": "thinking"}
        if (
            phase == "end"
            and event["tool_name"] == "show_document"
            and data.get("status") != "error"
        ):
            # A document shown opens in every viewer's preview pane (CS39): its card only.
            from dataclasses import asdict

            from spark.preview.service import parse_card

            card = parse_card(str(data.get("result", "")))
            if card is not None and card.conversation_id == self.conversation_id:
                event["card"] = asdict(card)
        with self._lock:
            if phase == "start" and self._text:
                # The text before the tool reaches the viewers before the tool does.
                self._events.append(("delta", {"text": "".join(self._text)}, None))
                self._text = []
            self._events.append(("tool", event, None))

    def _private(self, event: str, data: dict[str, Any]) -> None:
        """Queue an event for the sender's own pages only (any thread)."""
        with self._lock:
            self._events.append((event, {**data, "stream_id": self.stream_id}, self.user_guid))

    # On the event loop.

    def _control(self, event: str, data: dict[str, Any]) -> None:
        """A control message for this turn, from any replica (the bus has checked it
        names this turn's sender and stream)."""
        record = self.record
        if event == "answer":
            kind = str(data.get("kind", ""))
            if kind in (interactions.PERMISSION, interactions.AGENT_MODEL):
                record.answer(kind, str(data.get("request_id", "")), str(data.get("value", "")))
        elif event == "cancel":
            agent_id = data.get("agent_id")
            if agent_id:
                record.cancel_agent(str(agent_id))
            else:
                record.cancel("user")
        elif event == "presence":
            record.present(page_id(data.get("page")), _visibility(data.get("visible")))
        elif event == "sync":
            record.present(page_id(data.get("page")), _visibility(data.get("visible")))
            self._spawn(self._sync())

    def _spawn(self, work: Any) -> None:
        task: asyncio.Task[None] = asyncio.get_running_loop().create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _sync(self) -> None:
        """Send the sender's pages the turn's state and its reply so far."""
        await self._flush()
        snapshot = self.record.snapshot()
        text = snapshot.pop("text")
        await self.bus.publish(self.conversation_id, "turn_state", snapshot, to=self.user_guid)
        await self.bus.publish(
            self.conversation_id,
            "turn_text",
            {"stream_id": self.stream_id, "text": text},
            to=self.user_guid,
        )

    async def _flush(self) -> None:
        with self._lock:
            text = "".join(self._text)
            events, self._events, self._text = self._events, [], []
        for event, data, to in events:
            if event == "delta":
                await self._publish_text(str(data.get("text", "")))
                continue
            if event == "tool" and data.get("phase") == "start":
                self.record.text = ""
            payload = data if to is not None else {**data, "stream_id": self.stream_id}
            await self.bus.publish(self.conversation_id, event, payload, to=to)
        if text:
            await self._publish_text(text)

    async def _publish_text(self, text: str) -> None:
        """Publish reply text to every viewer, and keep it as the reply so far."""
        self._seq += 1
        self.record.text += text
        await self.bus.publish(
            self.conversation_id,
            "delta",
            {"seq": self._seq, "text": text, "stream_id": self.stream_id},
        )

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        beat = loop.time()
        while not self._finished:
            await asyncio.sleep(DELTA_INTERVAL)
            try:
                await self._flush()
                if self._server and loop.time() - beat >= HEARTBEAT_SECONDS:
                    beat = loop.time()
                    if not await conversation_members.heartbeat_turn(
                        self._db, self.conversation_id, self.stream_id
                    ):
                        logger.warning(
                            "Turn %s lost its lease in conversation %s",
                            self.stream_id,
                            self.conversation_id,
                        )
            except Exception:  # noqa: BLE001 - a live view never breaks a turn
                logger.warning("Live publishing of turn %s failed", self.stream_id)

    async def finish(self, status: str) -> None:
        """End the turn: publish what is left, give the lock and the record back, tell the
        viewers. Once; a second call waits until the first has finished."""
        if self._finished:
            await self._ended.wait()
            return
        self._finished = True
        pump, self._pump = self._pump, None
        if pump is not None:
            pump.cancel()
            with contextlib.suppress(BaseException):
                await pump
        try:
            await self._flush()
        except Exception:  # noqa: BLE001
            logger.warning("Live publishing of turn %s failed", self.stream_id)
        try:
            self.record.close()
            if self._server:
                await conversation_members.release_turn(
                    self._db, self.conversation_id, self.stream_id
                )
        finally:
            self.bus.unregister_turn(self.handle)
            try:
                await self.bus.publish(
                    self.conversation_id,
                    "turn_finished",
                    {
                        "status": status,
                        "user_guid": self.user_guid,
                        "stream_id": self.stream_id,
                    },
                )
            finally:
                self._ended.set()

    def finish_after(self, future: asyncio.Future[Any]) -> None:
        """Finish the turn when ``future`` (the turn's work) is done, however it ends."""

        def done(fut: asyncio.Future[Any]) -> None:
            self._finishing = asyncio.ensure_future(self.finish(status_of(fut)))

        future.add_done_callback(done)


# -- Watching a conversation -------------------------------------------------------------------

# Seconds between checks that a watcher still has access (a removal whose notice was lost).
WATCH_RECHECK = 10.0
# Seconds between a watching page's signs of presence while its sender's turn runs.
PRESENCE_EVERY = 10.0


async def _holder(request: Request, user_guid: str, conversation_id: int) -> dict[str, Any] | None:
    """The running turn's holder in a conversation the user may read: ``user_guid``,
    ``stream_id`` and ``started_at``, or None."""
    if is_server():
        row = await conversation_members.current_turn(database(request), user_guid, conversation_id)
        if row is None:
            return None
        return {
            "user_guid": str(row["user_guid"]),
            "stream_id": str(row["stream_id"]),
            "started_at": str(row["started_at"]),
        }
    handle = bus_for(request.app).turn(conversation_id)
    if handle is None:
        return None
    record = interactions.record_for_stream(request.app, handle.stream_id)
    return {
        "user_guid": handle.user_guid,
        "stream_id": handle.stream_id,
        "started_at": record.started_at if record is not None else "",
    }


@router.get("/conversation")
async def watch_conversation(request: Request) -> EventSourceResponse:
    """SSE: follow a conversation the signed-in user may read, live, in both modes.

    Sends ``ready`` (``me``, and the running turn's holder, if any), then the live
    events of :mod:`spark.web.live` as they happen. When the running turn is the
    user's own, the page is a page of its sender: the turn is asked for its state
    (``turn_state`` and ``turn_text`` follow, to this user's pages only), and the
    page's presence is reported while the turn runs, so a held prompt knows a page is
    open. Closes with ``removed`` when the user loses access, and ``deleted`` when the
    conversation is deleted.

    A page names itself (``page``, an id of its own) and says whether the user can see
    it (``visible``, 1 or 0); its later changes come through ``POST /stream/presence``
    and go with every sign of presence, so a hidden page does not count as open. A page
    that names nothing counts as open, as before.

    The turn's answer reaches this page only once its replica listens: the state is
    asked for when it does (at once if it already does), and asked for again each time
    the replica listens on a new connection, since what was sent meanwhile was missed.
    """
    try:
        conversation_id = int(request.query_params.get("conversation_id", "0"))
    except ValueError:
        conversation_id = 0
    access = await conversation_access(request, conversation_id, Capability.READ)
    if not isinstance(access, ConversationAccess):
        return access  # type: ignore[return-value]
    user_guid = access.user_guid
    db = database(request)
    bus = bus_for(request.app)
    sub = bus.subscribe(conversation_id, user_guid)
    holder = await _holder(request, user_guid, conversation_id)
    ready: dict[str, Any] = {"turn": None, "me": user_guid}
    if holder is not None:
        from spark.web.endpoints.conversations import display_names

        guid = holder["user_guid"]
        ready["turn"] = {
            **holder,
            "name": (await display_names(request, [guid]))[guid]["name"],
        }
    server = is_server()
    page = page_id(request.query_params.get("page"))
    visible = _visibility(request.query_params.get("visible"))

    def presence() -> dict[str, Any]:
        """A sign of this page's presence, with its visibility when it reports it."""
        sign: dict[str, Any] = {"user_guid": user_guid}
        if page is not None:
            sign["page"] = page
            if visible is not None:
                sign["visible"] = visible
        return sign

    async def events() -> AsyncGenerator[dict[str, Any], None]:
        nonlocal visible
        loop = asyncio.get_running_loop()
        mine = holder is not None and holder["user_guid"] == user_guid
        # The LISTEN connection the turn's state was last asked for on (None: not yet).
        synced: int | None = None

        async def sync(connection: int | None) -> None:
            nonlocal synced
            if not mine or connection is None:
                return
            if synced is not None and connection <= synced:
                return
            synced = connection
            await bus.publish_control(conversation_id, "sync", presence())

        try:
            yield {"event": "ready", "data": json.dumps(ready)}
            await sync(bus.connection())
            last_presence = loop.time()
            last_check = loop.time()
            while True:
                timeout = PRESENCE_EVERY if mine else WATCH_RECHECK
                item: dict[str, Any] | None
                try:
                    item = await asyncio.wait_for(sub.queue.get(), timeout=timeout)
                except TimeoutError:
                    item = None
                now = loop.time()
                if mine and now - last_presence >= PRESENCE_EVERY:
                    last_presence = now
                    await bus.publish_control(conversation_id, "presence", presence())
                if server and (item is None or now - last_check >= WATCH_RECHECK):
                    last_check = now
                    if await conversation_role(db, user_guid, conversation_id) is None:
                        yield {"event": "removed", "data": json.dumps({})}
                        return
                if item is None:
                    continue
                listened = sub.is_listening(item)
                if listened is not None:
                    await sync(listened)
                    continue
                kind = item["event"]
                data = item["data"]
                if kind == VISIBILITY_EVENT:
                    # One of the user's pages can be seen or not: never shown to a page.
                    if page is not None and data.get("page") == page:
                        visible = _visibility(data.get("visible"))
                        if mine:
                            last_presence = now
                            await bus.publish_control(conversation_id, "presence", presence())
                    continue
                if kind == "turn_started" and data.get("user_guid") == user_guid:
                    mine = True
                    if page is not None:
                        # The turn learns at once whether this page can be seen.
                        last_presence = now
                        await bus.publish_control(conversation_id, "presence", presence())
                elif kind == "turn_finished" and data.get("user_guid") == user_guid:
                    mine = False
                yield {"event": kind, "data": json.dumps(data)}
                if sub.closed.is_set() and kind in ("removed", "deleted", "closed"):
                    return
        finally:
            bus.unsubscribe(sub)

    return EventSourceResponse(events())


# The private event telling a user's watching pages that one of them can be seen or not.
VISIBILITY_EVENT = "page_visibility"


@router.post("/presence")
async def page_presence(request: Request) -> Response:
    """API: a page of the signed-in user's says whether they can see it now.

    The body is ``{"conversation_id": int, "page": id, "visible": bool}``. The page's
    live view (``GET /stream/conversation``, on whichever replica serves it) and the
    user's own running turn in the conversation (wherever it runs) take note: a hidden
    page does not count as having the conversation open, so a held prompt waits
    :data:`spark.web.interactions.AWAY_LIMIT` until a page of the user's can be seen.
    Only the user's own turn hears it (another member's report changes nothing of
    it). A reader of the conversation may report; a stranger or an unknown
    conversation answers 404, a body without a page id or a visibility 400. Nothing is
    stored or audited.
    """
    try:
        data = await request.json()
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    conversation_id = _conversation_id(data)
    access = await conversation_access(request, conversation_id, Capability.READ)
    if not isinstance(access, ConversationAccess):
        return access
    page = page_id(data.get("page"))
    visible = data.get("visible")
    if page is None or not isinstance(visible, bool):
        return JSONResponse(
            {"error": 'The body must be {"conversation_id", "page", "visible": true or false}.'},
            status_code=400,
        )
    guid = access.user_guid
    bus = bus_for(request.app)
    await bus.publish(
        conversation_id, VISIBILITY_EVENT, {"page": page, "visible": visible}, to=guid
    )
    await bus.publish_control(
        conversation_id, "presence", {"user_guid": guid, "page": page, "visible": visible}
    )
    return Response(status_code=204)


# -- Typing --------------------------------------------------------------------------------------


@router.post("/typing")
async def typing_signal(request: Request) -> Response:
    """API: tell the other members watching a shared conversation that the signed-in user
    is typing in its composer (``typing``, true by default) or has stopped (false).

    The body names the conversation (``conversation_id``); anything else it carries,
    the text typed above all, is ignored and never sent on. Every member's pages
    receive a ``typing`` event (``user_guid``, ``name``, ``typing``) on their live view,
    on every replica; the sender's own pages ignore it. Only a member who may send in
    the conversation is heard (a read-only member is refused 403, a stranger or an
    unknown conversation answers 404). Server mode only (404 in personal mode, where
    no one else can watch). The page sends at most one signal every few seconds while
    its user types and the other pages let the dots go after a few seconds without one,
    so nothing is stored, and a keystroke is never audited.
    """
    from spark.web.endpoints.conversations import display_names
    from spark.web.scope import not_found

    if not is_server():
        return not_found()
    try:
        data = await request.json()
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    conversation_id = _conversation_id(data)
    access = await conversation_access(request, conversation_id, Capability.CONTRIBUTE)
    if not isinstance(access, ConversationAccess):
        return access
    guid = access.user_guid
    name = (await display_names(request, [guid]))[guid]["name"]
    await bus_for(request.app).publish(
        conversation_id,
        "typing",
        {
            "user_guid": guid,
            "name": name,
            "typing": data.get("typing", True) is not False,
        },
    )
    return Response(status_code=204)
