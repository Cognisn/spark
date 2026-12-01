"""Buttons in tables, front end, under Node (the logic of tables.js and buttons.js's
hooks for table cells, with buttons.js's small fake DOM).

* tables.js: the rows endpoint's URL (row ids only) and its groups (at most 10 rows when
  read again now), what a table button sends for ticked rows, the view and all rows,
  the counts and labels of each scope, which scopes the buttons offer, when a table
  button is disabled and why, a cell's set view, the buttons columns among the drawn
  columns, the arrow keys across the grid of buttons, and the confirmation text.
* buttons.js in a table cell: drawing with the states the table read and no state
  request of its own, showing states the table reads later, and telling the table once
  each click has its answer: a failed toggle shows the state as it was, with a notice;
  a button that could not be reached says so.
* Static: the new code writes no markup and fetches only the table and buttons APIs.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.test_buttons_frontend import _DOM, BUTTONS_JS, needs_node
from tests.test_tables_frontend import NODE, TABLES_JS

TOGGLE = "TglAbCdEfGhIjKlMnOpQrStUv"
OPEN = "OpnAbCdEfGhIjKlMnOpQrStUv"

_SCRIPT = r"""
const T = require(process.argv[2]);
const B = require(process.argv[3]);
const ids = JSON.parse(process.argv[4]);
const out = {};
(async () => {
  const state = { page: 2, size: 50, sort: 'c0', dir: 'desc', filters: { c0: { contains: 'memo' } } };
  out.rowsUrl = [T.rowsUrl(7, [3, 5, -1, 'x', 2.5], false), T.rowsUrl('7/x', [3], true)];
  const rows = [...Array(23).keys()];
  out.groups = [T.rowGroups(rows, true).map(g => g.length), T.rowGroups(rows, false).map(g => g.length)];
  out.bulkUrl = T.bulkUrl(7);
  out.bodies = [
    T.bulkBody(0, 'selected', new Set([5, 2, 11]), state),
    T.bulkBody(1, 'view', new Set([1]), state),
    T.bulkBody(1, 'view', new Set(), T.newState()),
    T.bulkBody(0, 'all', new Set([1]), state),
  ];
  out.counts = T.scopeCounts(2, { matched: 12, total: 40 });
  out.labels = ['selected', 'view', 'all'].map(s => T.scopeLabel(s, 1234));
  out.scopes = [T.tableScopes([{ scopes: ['all', 'view'] }, { scopes: ['all'] }]), T.tableScopes([])];
  const tb = { enabled: true, reason: '', scopes: ['selected', 'view'] };
  const counts = { selected: 0, view: 4, all: 9 };
  out.states = [
    T.bulkState(tb, 'view', counts),
    T.bulkState(tb, 'selected', counts),
    T.bulkState(tb, 'all', counts),
    T.bulkState({ ...tb, enabled: false, reason: 'Read-only members can use read buttons only.' }, 'view', counts),
    T.bulkState(tb, 'view', { ...counts, view: 0 }),
  ];
  out.cell = T.cellView(7, 3, 'c3', [{ id: ids.toggle }]);
  out.emptyCell = T.cellView(7, 4, 'c3', null);
  out.places = T.buttonPlaces([{ type: 'text' }, { type: 'buttons' }, { type: 'tags' }, { type: 'buttons' }]);
  const grid = [3, 0, 2, 3];
  out.grid = [
    T.gridMove('ArrowRight', { row: 0, index: 0 }, grid),
    T.gridMove('ArrowRight', { row: 0, index: 2 }, grid),
    T.gridMove('ArrowLeft', { row: 0, index: 0 }, grid),
    T.gridMove('ArrowDown', { row: 0, index: 2 }, grid),
    T.gridMove('ArrowDown', { row: 2, index: 1 }, grid),
    T.gridMove('ArrowUp', { row: 2, index: 0 }, grid),
    T.gridMove('ArrowUp', { row: 0, index: 1 }, grid),
    T.gridMove('ArrowDown', { row: 3, index: 1 }, grid),
    T.gridMove('End', { row: 3, index: 0 }, grid),
    T.gridMove('Home', { row: 3, index: 2 }, grid),
    T.gridMove('Enter', { row: 0, index: 0 }, grid),
  ];
  out.confirm = [T.confirmText(1), T.confirmText(1200)];

  // buttons.js drawing a table cell.
  const toggle = { id: ids.toggle, kind: 'toggle', label: 'Relevant', class: 'write', count: 1,
    enabled: true, reason: '', detail: { tool: 'update_document_tags', target: 'doc-2', change: 'adds' } };
  const open = { id: ids.open, kind: 'open', label: 'Open PDF', class: 'read', count: 1,
    enabled: true, reason: '', detail: { tool: 'get_document_binary', target: 'doc-2', change: 'opens' } };
  const done = [];
  const cell = document.createElement('td');
  B.draw(cell, T.cellView(7, 1, 'c3', [open, toggle]), {
    refresh: false, states: { [ids.toggle]: 'on' }, onDone: (m, a) => done.push([m.id, a.status]),
  });
  await settle();
  const node = cell.querySelector(`[data-button-id="${ids.toggle}"]`);
  out.drawn = { requests: requests.length, pressed: node.getAttribute('aria-pressed'),
    labels: cell.querySelectorAll('BUTTON').map(b => b.textContent) };
  B.apply({ [ids.toggle]: 'off', nothing: 'on' });
  out.applied = node.getAttribute('aria-pressed');
  B.apply({ [ids.toggle]: 'on' });
  answers.push({ ok: true, data: { status: 'failed', message: 'Not changed: the server is down', state: 'on' } });
  node.fire('click');
  await settle();
  const notice = node.parentNode.querySelector('.spark-button-notice');
  out.failed = { done: [...done], pressed: node.getAttribute('aria-pressed'), notice: notice.textContent,
    body: requests[requests.length - 1].body, url: requests[requests.length - 1].url };
  answers.push({ ok: true, data: { status: 'done', message: '', state: 'off' } });
  node.fire('click');
  await settle();
  out.doneClick = { done: [...done], pressed: node.getAttribute('aria-pressed') };
  const real = globalThis.fetch;
  globalThis.fetch = async () => { throw new Error('offline'); };
  node.fire('click');
  await settle();
  globalThis.fetch = real;
  out.offline = { done: [...done], notice: notice.textContent };
  // Without options a set still reads its own states (a message's buttons).
  const before = requests.length;
  B.draw(document.createElement('div'), { id: 'SetAbCdEfGhIjKlMnOpQr', buttons: [toggle] });
  await settle();
  out.ownRefresh = requests.slice(before).map(r => r.url);
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""


@pytest.fixture(scope="module")
def out(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    if NODE is None:
        pytest.skip("Node is not installed")
    folder = tmp_path_factory.mktemp("tables_buttons_js")
    script = folder / "run.js"
    script.write_text(_DOM + _SCRIPT, encoding="utf-8", newline="\n")
    ids = json.dumps({"toggle": TOGGLE, "open": OPEN})
    run = subprocess.run(
        [NODE, str(script), str(TABLES_JS), str(BUTTONS_JS), ids],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert run.returncode == 0, run.stderr
    found: dict[str, Any] = json.loads(run.stdout.strip().splitlines()[-1])
    return found


@needs_node
def test_rows_urls_and_groups(out: dict[str, Any]) -> None:
    assert out["rowsUrl"] == [
        "/tables/api/7/rows?rows=3,5&fresh=0",
        "/tables/api/7%2Fx/rows?rows=3&fresh=1",
    ]
    assert out["groups"] == [[10, 10, 3], [23]]
    assert out["bulkUrl"] == "/tables/api/7/bulk"


@needs_node
def test_what_a_table_button_sends(out: dict[str, Any]) -> None:
    assert out["bodies"] == [
        {"button": 0, "scope": "selected", "rows": [2, 5, 11]},
        {
            "button": 1,
            "scope": "view",
            "query": {"sort": "c0", "dir": "desc", "filters": {"c0": {"contains": "memo"}}},
        },
        {"button": 1, "scope": "view", "query": {}},
        {"button": 0, "scope": "all"},
    ]


@needs_node
def test_scopes_counts_and_disabled_reasons(out: dict[str, Any]) -> None:
    assert out["counts"] == {"selected": 2, "view": 12, "all": 40}
    assert out["labels"] == ["Ticked rows (1,234)", "Current view (1,234)", "All rows (1,234)"]
    assert out["scopes"] == [["view", "all"], []]
    assert out["states"] == [
        {"enabled": True, "reason": ""},
        {"enabled": False, "reason": "Tick the rows to act on first."},
        {"enabled": False, "reason": "This button does not act on all rows."},
        {"enabled": False, "reason": "Read-only members can use read buttons only."},
        {"enabled": False, "reason": "There are no rows to act on."},
    ]
    assert out["confirm"] == [
        "This changes 1 item. Confirm to go ahead.",
        "This changes 1,200 items. Confirm to go ahead.",
    ]


@needs_node
def test_cells_and_the_grid(out: dict[str, Any]) -> None:
    assert out["cell"] == {"id": "table-7-3-c3", "buttons": [{"id": TOGGLE}], "reply": None}
    assert out["emptyCell"]["buttons"] == []
    assert out["places"] == [1, 3]
    assert out["grid"] == [
        {"row": 0, "index": 1},
        None,
        None,
        {"row": 2, "index": 1},
        {"row": 3, "index": 1},
        {"row": 0, "index": 0},
        None,
        None,
        {"row": 3, "index": 2},
        {"row": 3, "index": 0},
        None,
    ]


@needs_node
def test_a_cell_draws_with_the_tables_states(out: dict[str, Any]) -> None:
    assert out["drawn"] == {"requests": 0, "pressed": "true", "labels": ["Open PDF", "Relevant"]}
    assert out["applied"] == "false"


@needs_node
def test_clicks_tell_the_table_and_a_failure_keeps_the_state(out: dict[str, Any]) -> None:
    failed = out["failed"]
    assert failed["done"] == [[TOGGLE, "failed"]]
    assert failed["pressed"] == "true"
    assert failed["notice"] == "Not changed: the server is down"
    assert failed["body"] == {} and failed["url"] == f"/buttons/api/{TOGGLE}/click"
    assert out["doneClick"] == {"done": [[TOGGLE, "failed"], [TOGGLE, "done"]], "pressed": "false"}
    assert out["offline"]["done"][-1] == [TOGGLE, "failed"]
    assert out["offline"]["notice"] == "The button could not be reached."
    assert out["ownRefresh"] == [f"/buttons/api/state?ids={TOGGLE}"]


def test_static_guarantees() -> None:
    tables = TABLES_JS.read_text(encoding="utf-8")
    buttons = BUTTONS_JS.read_text(encoding="utf-8")
    for source in (tables, buttons):
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write", source)
    urls = set(re.findall(r"`(/[a-z]+/api/)", tables))
    assert urls <= {"/tables/api/", "/buttons/api/"}, urls


def test_the_chat_page_loads_buttons_before_tables() -> None:
    chat = (Path(BUTTONS_JS).parents[2] / "templates" / "chat.html").read_text(encoding="utf-8")
    assert chat.index("/static/js/buttons.js") < chat.index("/static/js/tables.js")
