"""Buttons in tables: checked when the table is made, saved per row, drawn and read for the
rows on screen (TB4 to TB12).

Making a table (:func:`plan`, then the buttons store):

* each buttons column's definitions go through the buttons validator
  (:func:`spark.buttons.definition.validate`) with the sender's tools, the button policy
  and the table's column names, so ``{"$column": "<name>"}`` is accepted there only;
* each row then gets its own saved buttons, every column reference replaced by the
  row's value (hidden columns included) and the arguments checked again against the
  tool's schema with the real values. A button whose row has no value for a column it
  uses is left out of that row. All of a table's buttons are kept as one set
  (:func:`spark.buttons.store.create_set`), and each row's cell keeps its button ids;
* table-level buttons (:data:`spark.tables.schema.SCOPES`) are checked the same way, the
  argument they ``targets`` standing for the list of that column's values. They are
  kept with the table, not as saved buttons, because their arguments are only known
  when someone chooses the rows: :func:`bulk_definition` makes the call then, and it is
  checked again for the person clicking.

Drawing and reading (the table API, :mod:`spark.web.endpoints.tables`):

* :func:`button_view` is what the page draws for a saved button, the same view the
  buttons API gives (label, class, whether the viewer may use it and why not, and the
  hover detail from the saved call); the calls never leave the server;
* :func:`read_states` reads toggle states for the given buttons only (the rows on
  screen, TB5 and TB9), as the person viewing. Toggles whose state read is the same call
  (the toggles of one document's tags) share one read, kept for
  :data:`spark.buttons.clicks.STATE_TTL_SECONDS` unless a fresh read is asked for (after
  a click). It also answers the list each toggle read, for the tags column a buttons
  column names (``tags_column``).

Clicks on a row's buttons go to the buttons API unchanged: a saved button is clicked by
its id alone, and runs as the person clicking.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final

from spark.buttons import clicks, store
from spark.buttons.classes import ButtonPolicy, ToolClass
from spark.buttons.clicks import Clicker, Runner
from spark.buttons.definition import (
    COLUMN_KEY,
    MISSING,
    ActionButton,
    ButtonRefused,
    Call,
    check_arguments,
    is_on,
)
from spark.buttons.definition import validate as validate_buttons
from spark.buttons.definition import (
    value_at,
)
from spark.buttons.store import StoredButton
from spark.database import tool_permissions
from spark.db.engine import Executor
from spark.tables.artefact import StoredTable
from spark.tables.cells import coerce
from spark.tables.schema import LIMITS
from spark.tables.validate import Column, Definition, TableRefused, plain

__all__ = [
    "TOOLS_KEY",
    "Plan",
    "Viewer",
    "bulk_definition",
    "button_view",
    "forget",
    "has_buttons",
    "plan",
    "read_states",
    "row_cells",
    "set_buttons",
    "table_button_view",
    "target_values",
    "viewer",
]

#: The tool configuration key holding a callable that answers the sender's tools, by
#: name, in the turn's conversation (what a button may be bound to).
TOOLS_KEY: Final = "_button_tools"
_READS_AT_ONCE: Final = 4
_SETS_KEPT: Final = 16

Tools = Mapping[str, Mapping[str, Any]]


class _Empty(Exception):
    """A column a button uses has no value in the row."""


# -- Making a table ---------------------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    """A table's buttons, checked: the saved buttons in order with the cell each belongs
    to, the table-level buttons as stored, and notes for the model."""

    buttons: tuple[ActionButton, ...] = ()
    places: tuple[tuple[int, str], ...] = ()
    table_buttons: tuple[dict[str, Any], ...] = ()
    notes: tuple[str, ...] = ()


def has_buttons(spec: Definition) -> bool:
    """Whether a definition has a buttons column or table-level buttons."""
    return bool(spec.table_buttons) or any(c.type == "buttons" for c in spec.columns)


def _data_columns(columns: Sequence[Column]) -> list[str]:
    return [c.name for c in columns if c.type != "buttons"]


def _references(value: Any) -> list[str]:
    if isinstance(value, dict) and set(value) == {COLUMN_KEY}:
        return [str(value[COLUMN_KEY])]
    if isinstance(value, dict):
        return [name for item in value.values() for name in _references(item)]
    if isinstance(value, list):
        return [name for item in value for name in _references(item)]
    return []


def _fill(value: Any, row: Mapping[str, Any]) -> Any:
    if isinstance(value, dict) and set(value) == {COLUMN_KEY}:
        found = row.get(str(value[COLUMN_KEY]))
        if found is None or found == []:
            raise _Empty
        return found
    if isinstance(value, dict):
        return {k: _fill(v, row) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, row) for v in value]
    return value


def _filled(call: Call | None, row: Mapping[str, Any]) -> Call | None:
    return None if call is None else Call(call.tool, _fill(call.arguments, row))


def _placeholder(schema: Any, name: str) -> Any:
    props = schema.get("properties") if isinstance(schema, Mapping) else None
    prop = props.get(name) if isinstance(props, Mapping) else None
    kind = prop.get("type") if isinstance(prop, Mapping) else None
    return {"array": [], "integer": 0, "number": 0, "boolean": False}.get(str(kind), "")


def _for_row(template: ActionButton, row: Mapping[str, Any]) -> ActionButton | None:
    """``template`` with every column reference replaced by the row's value, or None when
    the row has no value for a column the button uses."""
    try:
        call = _filled(template.call, row)
        job = template.job
        if job is not None:
            status = _filled(job.status, row)
            assert status is not None
            job = replace(job, status=status)
        made = replace(
            template,
            call=call,
            on=_filled(template.on, row),
            off=_filled(template.off, row),
            state=_filled(template.state, row),
            job=job,
        )
    except _Empty:
        return None
    if made.targets is not None and made.call is not None:
        items = made.call.arguments.get(made.targets)
        made = replace(made, count=len(items) if isinstance(items, list) else 1)
    return made


def _check_filled(button: ActionButton, tools: Tools) -> str | None:
    """Why the filled arguments do not fit their tools' schemas, or None."""
    for call in button.calls():
        definition = tools.get(call.tool) or {}
        schema = definition.get("inputSchema") or definition.get("input_schema") or {}
        extra: dict[str, Any] = {}
        if button.is_list_toggle and call is button.on and button.list_argument:
            extra[button.list_argument] = _placeholder(schema, button.list_argument)
        if button.job is not None and call is button.job.status:
            extra[button.job.id_argument] = _placeholder(schema, button.job.id_argument)
        problem = check_arguments({**call.arguments, **extra}, schema)
        if problem:
            return f"{button.label} for {call.tool}: {problem}"
    return None


def _templates(column: Column, tools: Tools, policy: ButtonPolicy, names: list[str]) -> Any:
    try:
        checked = validate_buttons(
            {"buttons": [dict(b) for b in column.buttons]}, tools, policy, columns=names
        )
    except ButtonRefused as refused:
        raise TableRefused(f"{plain(column.name)}: {refused}") from refused
    return checked.buttons


def _table_template(
    number: int, raw: Mapping[str, Any], tools: Tools, policy: ButtonPolicy, names: list[str]
) -> dict[str, Any]:
    where = f"Table button {number}"
    call = raw["call"]
    targets = str(raw["targets"])
    found = call.get("arguments") if isinstance(call, dict) else None
    arguments: dict[str, Any] = found if isinstance(found, dict) else {}
    target = arguments.get(targets)
    if not (isinstance(target, dict) and set(target) == {COLUMN_KEY}):
        raise TableRefused(
            f'{where}: targets names the argument whose value is {{"$column": "<name>"}}; '
            f"{plain(targets)} is not one."
        )
    column = str(target[COLUMN_KEY])
    others = [
        name for key, value in arguments.items() if key != targets for name in _references(value)
    ]
    if others:
        raise TableRefused(
            f"{where}: only the targets argument can take a column; the others are the same "
            "for every row."
        )
    try:
        validate_buttons(_as_definition(raw, [{COLUMN_KEY: column}]), tools, policy, columns=names)
    except ButtonRefused as refused:
        raise TableRefused(f"{where}: {refused}") from refused
    return {
        "kind": "action",
        "label": raw["label"],
        "call": {"tool": call["tool"], "arguments": dict(arguments)},
        "targets": targets,
        "scopes": list(raw["scopes"]),
    }


def _as_definition(template: Mapping[str, Any], values: list[Any]) -> dict[str, Any]:
    """A table-level button as an ``add_buttons`` definition, its targets the values."""
    call = template["call"]
    arguments = {**call["arguments"], template["targets"]: values}
    return {
        "buttons": [
            {
                "kind": "action",
                "label": template["label"],
                "call": {"tool": call["tool"], "arguments": arguments},
                "targets": template["targets"],
            }
        ]
    }


def plan(
    spec: Definition, rows: Sequence[Sequence[Any]], tools: Tools, policy: ButtonPolicy
) -> Plan:
    """The table's buttons, checked for the sender; raises :class:`TableRefused`."""
    if not has_buttons(spec):
        return Plan()
    if len(rows) > LIMITS.button_rows:
        raise TableRefused(
            f"A table with buttons has at most {LIMITS.button_rows:,} rows (this one has "
            f"{len(rows):,}). Filter first, or leave the buttons out."
        )
    names = _data_columns(spec.columns)
    columns = [c for c in spec.columns if c.type == "buttons"]
    templates = {c.key: _templates(c, tools, policy, names) for c in columns}
    positions = {c.name: n for n, c in enumerate(spec.columns)}
    made: list[ActionButton] = []
    places: list[tuple[int, str]] = []
    missing: dict[str, int] = {}
    for index, row in enumerate(rows):
        values = {name: row[positions[name]] for name in names}
        for column in columns:
            for template in templates[column.key]:
                button = _for_row(template, values)
                if button is None:
                    missing[column.name] = missing.get(column.name, 0) + 1
                    continue
                problem = _check_filled(button, tools)
                if problem:
                    raise TableRefused(
                        f"Row {index + 1}, {plain(column.name)}: {problem}. Check the column "
                        "the button takes its value from."
                    )
                made.append(button)
                places.append((index, column.key))
                if len(made) > LIMITS.buttons_total:
                    raise TableRefused(
                        f"A table has at most {LIMITS.buttons_total:,} buttons in all; use "
                        "fewer rows or fewer buttons a row."
                    )
    table_buttons = tuple(
        _table_template(n, raw, tools, policy, names) for n, raw in enumerate(spec.table_buttons, 1)
    )
    notes = tuple(
        f"{name}: {count} buttons were left out because their row has no value for a "
        "column they use"
        for name, count in missing.items()
    )
    return Plan(tuple(made), tuple(places), table_buttons, notes)


def row_cells(
    rows: Sequence[Sequence[Any]],
    columns: Sequence[Column],
    places: Sequence[tuple[int, str]],
    ids: Sequence[str],
) -> tuple[tuple[Any, ...], ...]:
    """``rows`` with each buttons cell holding its row's saved button ids, in order."""
    positions = {c.key: n for n, c in enumerate(columns)}
    cells: dict[tuple[int, str], list[str]] = {}
    for (index, key), button_id in zip(places, ids, strict=True):
        cells.setdefault((index, key), []).append(button_id)
    out: list[tuple[Any, ...]] = []
    for index, row in enumerate(rows):
        values = list(row)
        for column in columns:
            if column.type == "buttons":
                values[positions[column.key]] = cells.get((index, column.key), [])
        out.append(tuple(values))
    return tuple(out)


# -- Reading a table's buttons ----------------------------------------------------------

_sets: OrderedDict[str, dict[str, StoredButton]] = OrderedDict()
_sets_lock = threading.Lock()


async def set_buttons(
    db: Executor, table: StoredTable, conversation_id: int | None
) -> dict[str, StoredButton]:
    """The table's saved buttons by id: only those of its own set, in its own
    conversation (anything else in a cell is not drawn). Saved buttons never change,
    so a few sets are kept in memory."""
    set_id = table.buttons_set
    if set_id is None or conversation_id is None:
        return {}
    with _sets_lock:
        hit = _sets.get(set_id)
        if hit is not None:
            _sets.move_to_end(set_id)
    if hit is None:
        found = await store.get_set(db, set_id)
        hit = (
            {b.id: b for b in found.buttons if b.conversation_id == found.conversation_id}
            if found is not None
            else {}
        )
        with _sets_lock:
            _sets[set_id] = hit
            while len(_sets) > _SETS_KEPT:
                _sets.popitem(last=False)
    return {k: b for k, b in hit.items() if b.conversation_id == conversation_id}


@dataclass
class Viewer:
    """The person viewing, with the tools they have now, the policy and the tools they
    have set to never be allowed."""

    clicker: Clicker
    conversation_id: int
    tools: Tools
    policy: ButtonPolicy
    denied: set[str] = field(default_factory=set)


async def viewer(
    db: Executor,
    runner: Runner | None,
    clicker: Clicker,
    conversation_id: int,
    policy: ButtonPolicy,
    tool_names: Iterable[str],
) -> Viewer:
    """The viewer's tools (once) and which of ``tool_names`` they never allow."""
    tools: Tools = await asyncio.to_thread(runner.tools, clicker, conversation_id) if runner else {}
    denied: set[str] = set()
    for name in sorted(set(tool_names)):
        allowed = await tool_permissions.is_tool_allowed(
            db, clicker.user_guid, conversation_id, name
        )
        if allowed is False:
            denied.add(name)
    return Viewer(clicker, conversation_id, tools, policy, denied)


def _refusal(spec: ActionButton, who: Viewer) -> str | None:
    return clicks.refusal(spec, who.clicker, who.tools, who.policy, who.denied.__contains__)


def button_view(button: StoredButton, who: Viewer) -> dict[str, Any]:
    """A saved button as the viewer sees it (the buttons API's view of a button)."""
    spec = button.spec
    reason = _refusal(spec, who)
    return {
        "id": button.id,
        "kind": spec.kind,
        "label": spec.label,
        "class": clicks.current_class(spec, who.policy, who.tools).value,
        "count": spec.count,
        "enabled": reason is None,
        "reason": reason or "",
        "detail": clicks.detail(spec),
    }


def _template_spec(
    template: Mapping[str, Any], who: Viewer, names: list[str]
) -> tuple[ActionButton | None, str]:
    call = template["call"]
    target = call["arguments"][template["targets"]]
    try:
        checked = validate_buttons(
            _as_definition(template, [target]), who.tools, who.policy, columns=names
        )
    except ButtonRefused as refused:
        return None, str(refused)
    return checked.buttons[0], ""


def table_button_view(
    table: StoredTable, index: int, who: Viewer, matched: int, total: int
) -> dict[str, Any]:
    """A table-level button as the viewer sees it, with the rows each scope covers."""
    template = table.table_buttons[index]
    names = _data_columns(table.columns)
    spec, why = _template_spec(template, who, names)
    column = str(template["call"]["arguments"][template["targets"]][COLUMN_KEY])
    reason = why if spec is None else (_refusal(spec, who) or "")
    detail = clicks.detail(spec) if spec is not None else {"change": ""}
    return {
        "index": index,
        "label": str(template["label"]),
        "class": (
            clicks.current_class(spec, who.policy, who.tools).value
            if spec is not None
            else ToolClass.DESTRUCTIVE.value
        ),
        "scopes": list(template["scopes"]),
        "enabled": not reason,
        "reason": reason,
        "detail": {
            "tool": str(template["call"]["tool"]),
            "target": f"the {plain(column)} of each row chosen",
            "change": detail.get("change", ""),
        },
        "counts": {"view": matched, "all": total},
    }


def target_values(table: StoredTable, index: int, rows: Sequence[int]) -> list[Any]:
    """The values a table-level button acts on: its column in each row chosen, without
    empty values or repeats, in the rows' order."""
    template = table.table_buttons[index]
    name = str(template["call"]["arguments"][template["targets"]][COLUMN_KEY])
    position = next(n for n, c in enumerate(table.columns) if c.name == name)
    seen: set[str] = set()
    out: list[Any] = []
    for row in rows:
        value = table.rows[row][position]
        if value is None or value == []:
            continue
        key = json.dumps(value, sort_keys=True)
        if key not in seen:
            seen.add(key)
            out.append(value)
    return out


def bulk_definition(table: StoredTable, index: int, values: list[Any], who: Viewer) -> ActionButton:
    """The table-level button's call over ``values``, checked for the person clicking
    through the buttons validator; raises :class:`ButtonRefused`."""
    checked = validate_buttons(
        _as_definition(table.table_buttons[index], values), who.tools, who.policy
    )
    return checked.buttons[0]


# -- Toggle states ----------------------------------------------------------------------

_reads: dict[tuple[str, int, str, str], tuple[float, Any]] = {}
_reads_lock = threading.Lock()


def forget() -> None:
    """Drop every kept state read and set (tests)."""
    with _reads_lock:
        _reads.clear()
    with _sets_lock:
        _sets.clear()


def _may_read(spec: ActionButton, who: Viewer) -> bool:
    """Whether the viewer may see a toggle's state: they may use it, or its state read is
    a read call they may run (a Read-only member's view of a write toggle)."""
    if _refusal(spec, who) is None:
        return True
    read = spec.state
    if read is None or read.tool not in who.tools or read.tool in who.denied:
        return False
    definition = who.tools.get(read.tool)
    return who.policy.refusal(read.tool, definition) is None and (
        who.policy.tool_class(read.tool, definition) is ToolClass.READ
    )


def _parsed(text: str) -> Any:
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return MISSING


async def read_states(
    runner: Runner | None,
    who: Viewer,
    buttons: Sequence[StoredButton],
    *,
    fresh: bool = False,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, tuple[str, list[Any] | None]]:
    """The state of each toggle in ``buttons`` the viewer may see, ``on``, ``off`` or
    ``unknown``, with the list its read found there (for a tags column), reading each
    distinct state call once."""
    groups: dict[tuple[str, str], list[StoredButton]] = {}
    for button in buttons:
        spec = button.spec
        if spec.kind != "toggle" or spec.state is None or not _may_read(spec, who):
            continue
        key = (spec.state.tool, json.dumps(spec.state.arguments, sort_keys=True))
        groups.setdefault(key, []).append(button)
    if runner is None or not groups:
        return {}
    gate = asyncio.Semaphore(_READS_AT_ONCE)

    async def read(tool: str, arguments: str) -> Any:
        cache = (who.clicker.user_guid, who.conversation_id, tool, arguments)
        with _reads_lock:
            kept = _reads.get(cache)
        if not fresh and kept is not None and kept[0] > clock():
            return kept[1]
        async with gate:
            text, error = await asyncio.to_thread(
                runner.run, who.clicker, who.conversation_id, tool, json.loads(arguments)
            )
        data = MISSING if error else _parsed(text)
        with _reads_lock:
            _reads[cache] = (clock() + clicks.STATE_TTL_SECONDS, data)
        return data

    keys = list(groups)
    results = await asyncio.gather(*(read(tool, args) for tool, args in keys))
    out: dict[str, tuple[str, list[Any] | None]] = {}
    for key, data in zip(keys, results, strict=True):
        for button in groups[key]:
            found = value_at(data, button.spec.path) if data is not MISSING else MISSING
            on = is_on(found, button.spec.value) if found is not MISSING else None
            state = "unknown" if on is None else ("on" if on else "off")
            out[button.id] = (state, list(found) if isinstance(found, list) else None)
    return out


def tags_cell(found: list[Any] | None) -> list[str] | None:
    """A list a toggle read, as a tags cell shows it, or None."""
    if found is None:
        return None
    value: list[str] = coerce("tags", found).value
    return value
