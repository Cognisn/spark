"""Running a button for the person who clicks it (TB6 to TB12).

A click names a button by id and nothing else: the call it runs is the one kept on the
server when the button was made. Before anything runs, :func:`refusal` decides, for the
person clicking (:class:`Clicker`) and every call the button can make:

* the tool is one the person has now (their roles' tool categories and MCP grants,
  through the tool decision point; :class:`Runner` lists them);
* the button policy allows it now: not switched off, not ``destructive`` under the
  current class (an administrator may have reclassified it since);
* the person's role in the conversation: a Read-only member runs read buttons only;
* the person has not set the tool to never be allowed (their own tool permission, in
  the conversation or for every conversation). A click is the approval for that one
  call, so an unanswered tool does not prompt.

A write acting on more than one item asks first (:class:`Outcome` with status
``confirm`` and a single-use token); the click with that token runs it. A toggle reads
its state immediately before it writes; a list toggle writes the whole list read then,
with its one value added or removed. An open button fetches its document into the
preview pane through ``show_document`` (the fetch guard and the person's own MCP
servers), waiting for a rendition job, and reuses the document while the link its call
returns is unchanged. Every click that runs is logged for the next turn's note.

The calls run on a worker thread through :class:`Runner`, which is the conversation
manager's tool dispatch (the registry's decision point) for the clicker.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Literal, Protocol

from spark.buttons import store
from spark.buttons.classes import ButtonPolicy, ToolClass, strongest
from spark.buttons.definition import MISSING, ActionButton, Call, is_on, toggled, value_at
from spark.buttons.store import StoredButton
from spark.database import tool_permissions
from spark.database.scope import Role
from spark.db.engine import Executor

__all__ = [
    "JOB_POLL_SECONDS",
    "JOB_TIMEOUT_SECONDS",
    "STATE_TTL_SECONDS",
    "Clicker",
    "Outcome",
    "Runner",
    "click",
    "current_class",
    "detail",
    "forget_state",
    "refusal",
    "state",
    "targets_of",
]

#: How long a toggle's state read is reused for the same person (TB9).
STATE_TTL_SECONDS: Final = 15.0
#: How often an open button asks about a rendition job, and for how long in all.
JOB_POLL_SECONDS: Final = 2.0
JOB_TIMEOUT_SECONDS: Final = 120.0
_RESULT_CHARS: Final = 300
_DETAIL_CHARS: Final = 160


@dataclass(frozen=True, slots=True)
class Clicker:
    """The person clicking: their guid, permissions and role in the conversation."""

    user_guid: str
    permissions: Any
    role: Role


class Runner(Protocol):
    """How buttons reach the tools, for the person clicking (synchronous; run on a
    worker thread)."""

    def tools(self, clicker: Clicker, conversation_id: int) -> Mapping[str, Mapping[str, Any]]:
        """The tools the clicker has in this conversation now, by name."""
        ...

    def run(
        self, clicker: Clicker, conversation_id: int, tool: str, arguments: dict[str, Any]
    ) -> tuple[str, bool]:
        """Run one call as the clicker: (text, is_error)."""
        ...

    def show(
        self, clicker: Clicker, conversation_id: int, link: str, title: str
    ) -> tuple[dict[str, Any] | None, str]:
        """Show a document link in the preview pane as the clicker: (card, message)."""
        ...


Status = Literal["done", "failed", "refused", "confirm"]


@dataclass(slots=True)
class Outcome:
    """What a click did, for the page."""

    status: Status
    message: str = ""
    state: bool | None = None
    result: str = ""
    card: dict[str, Any] | None = None
    confirmation: dict[str, Any] | None = None
    reused: bool = False
    summary: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {"status": self.status, "message": self.message}
        if self.state is not None:
            data["state"] = "on" if self.state else "off"
        if self.result:
            data["result"] = self.result
        if self.card is not None:
            data["card"] = self.card
            data["reused"] = self.reused
        if self.confirmation is not None:
            data["confirmation"] = self.confirmation
        return data


# -- Deciding -------------------------------------------------------------------------


def current_class(
    button: ActionButton, policy: ButtonPolicy, tools: Mapping[str, Mapping[str, Any]]
) -> ToolClass:
    """The button's class now: the strongest current class of its calls."""
    return strongest(policy.tool_class(c.tool, tools.get(c.tool)) for c in button.calls())


def refusal(
    button: ActionButton,
    clicker: Clicker,
    tools: Mapping[str, Mapping[str, Any]],
    policy: ButtonPolicy,
    denied: Callable[[str], bool],
) -> str | None:
    """Why ``clicker`` may not use ``button`` now, or None when they may."""
    for call in button.calls():
        if call.tool not in tools:
            return f"You do not have the {call.tool} tool."
        reason = policy.refusal(call.tool, tools.get(call.tool))
        if reason is not None:
            return reason
    if clicker.role is Role.VIEWER and current_class(button, policy, tools) is not ToolClass.READ:
        return "Read-only members can use read buttons only."
    for call in button.calls():
        if denied(call.tool):
            return f"You have set {call.tool} to not be allowed."
    return None


async def denied_tools(
    db: Executor, clicker: Clicker, conversation_id: int, button: ActionButton
) -> set[str]:
    """The button's tools the clicker has set to never be allowed."""
    found: set[str] = set()
    for call in button.calls():
        allowed = await tool_permissions.is_tool_allowed(
            db, clicker.user_guid, conversation_id, call.tool
        )
        if allowed is False:
            found.add(call.tool)
    return found


# -- What a button does, for hover and the note ---------------------------------------


def _short(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"))
    text = " ".join(str(text).split())
    return text if len(text) <= 60 else text[:57] + "..."


def _id_like(name: str) -> bool:
    return name == "id" or name.endswith(("_id", "_ids", "Id", "Ids"))


def targets_of(call: Call | None, targets: str | None = None) -> list[str]:
    """The items a call acts on: its ``targets`` argument, else its id arguments."""
    if call is None:
        return []
    names = [targets] if targets else [n for n in call.arguments if _id_like(n)]
    found: list[str] = []
    for name in names:
        value = call.arguments.get(name)
        for item in value if isinstance(value, list) else [value]:
            if item is not None:
                found.append(_short(item))
    return found


def detail(button: ActionButton) -> dict[str, str]:
    """What hover and focus show: the tool, the target and the change, from the saved
    call (never from the model's own words)."""
    main = button.call or button.on
    target = ", ".join(targets_of(button.call or button.state or button.on, button.targets))
    if button.kind == "toggle" and button.is_list_toggle:
        change = f"adds or removes {_short(button.value)} in {button.list_argument}"
    elif button.kind == "toggle":
        change = "turns it on or off"
    elif button.kind == "open":
        change = "opens the document in the preview pane"
    else:
        skip = (
            {button.targets}
            if button.targets
            else {n for n in (main.arguments if main else {}) if _id_like(n)}
        )
        parts = [
            f"{k}: {_short(v)}"
            for k, v in (main.arguments if main else {}).items()
            if k not in skip
        ]
        change = "; ".join(parts) or "runs it"
    if button.count > 1:
        target = f"{button.count} items: {target}"
    return {
        "tool": main.tool if main else "",
        "target": target[:_DETAIL_CHARS],
        "change": change[:_DETAIL_CHARS],
    }


# -- Running --------------------------------------------------------------------------


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return MISSING


def _plain(text: str) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= _RESULT_CHARS else flat[: _RESULT_CHARS - 3] + "..."


_states: dict[tuple[str, str], tuple[float, bool | None]] = {}


def forget_state() -> None:
    """Drop every cached state (tests)."""
    _states.clear()


async def _read_state(
    runner: Runner, clicker: Clicker, button: StoredButton
) -> tuple[bool | None, Any, str]:
    """(on, the list read, why unknown) from the toggle's read call, run now."""
    spec = button.spec
    assert spec.state is not None
    text, error = await asyncio.to_thread(
        runner.run, clicker, button.conversation_id, spec.state.tool, dict(spec.state.arguments)
    )
    if error:
        return None, MISSING, f"The state check failed: {_plain(text)}"
    found = value_at(_json(text), spec.path)
    on = is_on(found, spec.value)
    if on is None:
        return None, found, "SPARK could not tell from the state check whether this is on."
    _states[(button.id, clicker.user_guid)] = (time.monotonic() + STATE_TTL_SECONDS, on)
    return on, found, ""


async def state(
    runner: Runner, clicker: Clicker, button: StoredButton, *, fresh: bool = False
) -> bool | None:
    """A toggle's state for the person viewing it, cached for :data:`STATE_TTL_SECONDS`."""
    key = (button.id, clicker.user_guid)
    cached = _states.get(key)
    if not fresh and cached is not None and cached[0] > time.monotonic():
        return cached[1]
    on, _, _ = await _read_state(runner, clicker, button)
    if on is None:
        _states[key] = (time.monotonic() + STATE_TTL_SECONDS, None)
    return on


async def _run(
    runner: Runner, clicker: Clicker, button: StoredButton, call: Call, extra: Mapping[str, Any]
) -> tuple[str, bool]:
    return await asyncio.to_thread(
        runner.run, clicker, button.conversation_id, call.tool, {**call.arguments, **extra}
    )


async def _toggle(runner: Runner, clicker: Clicker, button: StoredButton) -> Outcome:
    spec = button.spec
    on, found, why = await _read_state(runner, clicker, button)
    if on is None:
        return Outcome("failed", why)
    turning_on = not on
    if spec.is_list_toggle:
        assert spec.on is not None and spec.list_argument is not None
        if not isinstance(found, list):
            return Outcome("failed", "SPARK could not read the list this button changes.")
        new = toggled(found, spec.value, on=turning_on)
        text, error = await _run(runner, clicker, button, spec.on, {spec.list_argument: new})
    else:
        call = spec.on if turning_on else spec.off
        assert call is not None
        text, error = await _run(runner, clicker, button, call, {})
    summary = {"change": "on" if turning_on else "off"}
    if error:
        return Outcome("failed", f"Not changed: {_plain(text)}", state=on, summary=summary)
    after, _, _ = await _read_state(runner, clicker, button)
    return Outcome("done", "", state=after if after is not None else turning_on, summary=summary)


async def _wait_for_job(
    runner: Runner, clicker: Clicker, button: StoredButton, data: Any
) -> tuple[str | None, str]:
    job = button.spec.job
    assert job is not None
    job_id = value_at(data, job.id_path)
    if job_id is MISSING:
        return None, "The result held no document link and no job."
    deadline = time.monotonic() + JOB_TIMEOUT_SECONDS
    while True:
        text, error = await _run(runner, clicker, button, job.status, {job.id_argument: job_id})
        if error:
            return None, f"The rendition could not be checked: {_plain(text)}"
        status = _json(text)
        current = value_at(status, job.state_path)
        if current == job.ready:
            link = value_at(status, job.link_path)
            if isinstance(link, str) and link:
                return link, ""
            return None, "The rendition finished without a document link."
        if job.failed is not None and current == job.failed:
            return None, "The rendition failed."
        if time.monotonic() >= deadline:
            return None, "The rendition is taking too long; try again shortly."
        await asyncio.sleep(JOB_POLL_SECONDS)


async def _open(db: Executor, runner: Runner, clicker: Clicker, button: StoredButton) -> Outcome:
    spec = button.spec
    assert spec.call is not None
    text, error = await _run(runner, clicker, button, spec.call, {})
    if error:
        return Outcome("failed", f"Not opened: {_plain(text)}")
    data = _json(text)
    link = value_at(data, spec.link_path)
    if not (isinstance(link, str) and link):
        if spec.job is None:
            return Outcome("failed", "The result held no document link.")
        found, why = await _wait_for_job(runner, clicker, button, data)
        if found is None:
            return Outcome("failed", why)
        link = found
    kept = await store.kept_document(db, button.id, clicker.user_guid)
    if kept is not None and kept.link == link:
        return Outcome("done", "", card=kept.card, reused=True)
    card, message = await asyncio.to_thread(
        runner.show, clicker, button.conversation_id, link, spec.label
    )
    if card is None:
        return Outcome("failed", message or "The document could not be shown.")
    await store.keep_document(
        db, button.id, clicker.user_guid, button.conversation_id, link, int(card["file_id"]), card
    )
    return Outcome("done", "", card=card)


async def click(
    db: Executor,
    runner: Runner,
    button: StoredButton,
    clicker: Clicker,
    *,
    policy: ButtonPolicy,
    confirmation: str | None = None,
) -> Outcome:
    """Run ``button`` for ``clicker`` (whose role the caller has read from the
    conversation's access decision), or say why not. Logs every click that runs."""
    spec = button.spec
    tools = await asyncio.to_thread(runner.tools, clicker, button.conversation_id)
    denied = await denied_tools(db, clicker, button.conversation_id, spec)
    reason = refusal(spec, clicker, tools, policy, denied.__contains__)
    if reason is not None:
        return Outcome("refused", reason)
    if spec.count > 1 and current_class(spec, policy, tools) is not ToolClass.READ:
        if confirmation is None:
            token = await store.create_confirmation(db, button, clicker.user_guid, spec.count)
            return Outcome(
                "confirm",
                f"This changes {spec.count} items. Confirm to go ahead.",
                confirmation={
                    "token": token,
                    "count": spec.count,
                    "expires_in": int(store.CONFIRMATION_LIFETIME.total_seconds()),
                },
            )
        if not await store.use_confirmation(db, confirmation, button.id, clicker.user_guid):
            return Outcome(
                "refused", "That confirmation was used or has expired. Click the button again."
            )
    if spec.kind == "toggle":
        outcome = await _toggle(runner, clicker, button)
    elif spec.kind == "open":
        outcome = await _open(db, runner, clicker, button)
    else:
        assert spec.call is not None
        text, error = await _run(runner, clicker, button, spec.call, {})
        outcome = (
            Outcome("failed", f"The tool reported a problem: {_plain(text)}")
            if error
            else Outcome("done", "", result=_plain(text))
        )
    targets = targets_of(spec.call or spec.state or spec.on, spec.targets)
    outcome.summary = {
        "label": spec.label,
        "class": current_class(spec, policy, tools).value,
        "targets": targets,
        "count": spec.count,
        **outcome.summary,
    }
    await store.record_click(
        db,
        conversation_id=button.conversation_id,
        user_guid=clicker.user_guid,
        button_id=button.id,
        set_id=button.set_id,
        kind=spec.kind,
        tool=spec.tool,
        outcome=outcome.status,
        summary=outcome.summary,
    )
    return outcome
