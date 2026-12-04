"""Panel endpoints: page, state, state-aware prompt, and the SSE stream."""

from __future__ import annotations

import asyncio
import json
import logging
import queue
import uuid
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sse_starlette.sse import EventSourceResponse

from spark.core.cancellation import CancellationToken
from spark.identity.access import current_user_guid
from spark.web.db import database

logger = logging.getLogger(__name__)

router = APIRouter(prefix="", tags=["panel"])


def _orchestrator(request: Request, status_callback: Any = None):
    """Build a PanelOrchestrator wired to the app's shared services."""
    from spark.core.panel.orchestrator import PanelOrchestrator
    from spark.identity.access import tools_config_for

    conv_mgr = request.app.state.conversation_manager
    return PanelOrchestrator(
        conv_mgr._db,
        conv_mgr._get_llm_service_for_model,
        # Participants' tools follow the signed-in user's roles (server mode).
        tools_config_for(request, getattr(conv_mgr, "_embedded_tools_config", {}) or {}),
        mcp_manager=getattr(conv_mgr, "_mcp_manager", None),
        mcp_loop=getattr(request.app.state, "_mcp_loop", None),
        status_callback=status_callback,
        tool_permission_callback=getattr(conv_mgr, "_tool_permission_callback", None),
        prompt_caching=getattr(conv_mgr, "_prompt_caching_enabled", True),
    )


async def _panel_config(request: Request, conversation_id: int) -> dict | None:
    """The panel config, or None when the conversation is not a panel."""
    from spark.database import conversations, debates

    db = database(request)
    user_guid = current_user_guid(request)
    if await conversations.get_conversation_type(db, user_guid, conversation_id) != "panel":
        return None
    return await debates.get_debate(db, user_guid, conversation_id)


@router.get("/panel/{conversation_id}")
async def panel_page(request: Request, conversation_id: int) -> HTMLResponse:
    """Render the threaded panel page."""
    templates = request.app.state.templates
    return templates.TemplateResponse(request, "panel.html", {"conversation_id": conversation_id})


@router.get("/panel/api/state")
async def panel_state(request: Request, conversation_id: int) -> JSONResponse:
    """Full panel record: config, agents, turns, and exhibits."""
    from spark.database import debates

    cfg = await _panel_config(request, conversation_id)
    if not cfg:
        return JSONResponse({"error": "Not a panel conversation"}, status_code=404)
    db = database(request)
    user_guid = current_user_guid(request)
    turns = await debates.get_turns(db, user_guid, conversation_id)
    exhibits = await debates.get_exhibits(db, user_guid, conversation_id)
    orch = _orchestrator(request)
    awaiting = await asyncio.to_thread(
        orch.awaiting_human, conversation_id, current_user_guid(request)
    )
    return JSONResponse(
        {
            "config": cfg,
            "turns": turns,
            "exhibits": {str(k): v for k, v in exhibits.items()},
            "awaiting_human": awaiting,
        }
    )


@router.post("/panel/api/prompt")
async def panel_prompt(request: Request) -> JSONResponse:
    """Route user input by panel state.

    During a human panellist's turn the message is their contribution; in QA
    it is answered synchronously by the moderator; otherwise it queues as a
    directive turn.
    """
    data = await request.json()
    cid = data.get("conversation_id")
    message = (data.get("message") or "").strip()
    if not cid or not message:
        return JSONResponse({"error": "conversation_id and message required"}, status_code=400)

    cfg = await _panel_config(request, cid)
    if not cfg:
        return JSONResponse({"error": "Not a panel conversation"}, status_code=404)

    orch = _orchestrator(request)
    user_guid = current_user_guid(request)

    pending = await asyncio.to_thread(orch.awaiting_human, cid, user_guid)
    if pending:
        turn_id = await asyncio.to_thread(orch.submit_contribution, cid, user_guid, message)
        return JSONResponse({"accepted": "contribution", "turn_id": turn_id})

    from spark.skills.trigger import resolve_trigger_for_conversation

    message = await resolve_trigger_for_conversation(database(request), user_guid, cid, message)

    from spark.usage import budgets
    from spark.web.endpoints.usage import page_standing, refused_response, request_roles

    roles = request_roles(request)
    if cfg["state"] == "qa":
        # A question in QA is a new request: refused at 100% of the allowance, or of
        # the managed plan, on the moderator's connection, unstored.
        standing = await page_standing(
            request, user_guid, model=cfg["agents"]["moderator"]["model_id"]
        )
        if standing.state == "exceeded":
            return refused_response(budgets.BudgetExceeded(standing))
    turn_id = await asyncio.to_thread(orch.submit_user_prompt, cid, user_guid, message)
    if cfg["state"] == "qa":
        try:
            answer = await asyncio.get_running_loop().run_in_executor(
                None, lambda: orch.answer_qa(cid, user_guid, turn_id, roles=roles)
            )
        except budgets.BudgetExceeded as refused:
            return refused_response(refused)
        return JSONResponse({"queued": False, "answer": answer})
    return JSONResponse({"queued": True, "turn_id": turn_id})


@router.get("/stream/panel", response_model=None)
async def stream_panel(
    request: Request, conversation_id: int
) -> EventSourceResponse | JSONResponse:
    """Drive the panel loop, translating orchestrator events to SSE.

    Mirrors stream_debate: a worker thread runs the orchestrator, a queue
    carries events, and the poller emits them. A human turn ends the run
    with a human_turn event already emitted; the client posts the
    contribution then reconnects to resume.
    """
    if not await _panel_config(request, conversation_id):
        return JSONResponse({"error": "Not a panel conversation"}, status_code=404)
    stream_id = uuid.uuid4().hex
    turn_token = CancellationToken()
    if not hasattr(request.app.state, "turn_cancel_tokens"):
        request.app.state.turn_cancel_tokens = {}
    request.app.state.turn_cancel_tokens[stream_id] = turn_token

    events: queue.Queue = queue.Queue()
    orch = _orchestrator(request, status_callback=lambda t, d: events.put((t, d)))
    user_guid = current_user_guid(request)
    loop = asyncio.get_running_loop()

    from spark.usage.budgets import BudgetExceeded
    from spark.web.endpoints.usage import refused_event, request_roles

    roles = request_roles(request)

    async def event_generator():
        yield {"event": "stream_start", "data": json.dumps({"stream_id": stream_id})}
        run = loop.run_in_executor(
            None,
            lambda: orch.run(conversation_id, user_guid, cancel_token=turn_token, roles=roles),
        )
        try:
            while True:
                try:
                    etype, data = events.get_nowait()
                    yield {"event": etype, "data": json.dumps(data)}
                except queue.Empty:
                    if run.done():
                        break
                    await asyncio.sleep(0.2)
            # Drain any remaining events after the run finishes
            while not events.empty():
                etype, data = events.get_nowait()
                yield {"event": etype, "data": json.dumps(data)}
            exc = run.exception()
            if isinstance(exc, BudgetExceeded):
                yield refused_event(exc)
            elif exc:
                logger.error("Panel stream failed: %s", exc)
                yield {"event": "error", "data": json.dumps({"error": str(exc)})}
            elif turn_token.is_cancelled():
                yield {"event": "cancelled", "data": "{}"}
            else:
                yield {"event": "complete", "data": "{}"}
        finally:
            request.app.state.turn_cancel_tokens.pop(stream_id, None)

    return EventSourceResponse(event_generator())
