"""Network chart layouts in a real browser (CL1 to CL3).

A headless Chromium opens a harness page with the real chat scripts (as
test_charts_browser.py does: markdown.js, diagrams.js, main.js, preview.js, charts.js and
chat.js), the real preview pane and the real frame under its Content Security Policy.
The harness serves ``/charts/api/<id>`` from the real builder for a network chart, a bar
chart and a diagram, and keeps the one user's layouts in memory behind
``/charts/api/<id>/layout`` with the real checks (:mod:`spark.charts.layout`), so a
layout saved in one page load is there in the next. The page reports on the real clock.

* Only the network chart's toolbar has Lock nodes and Reset layout; the bar chart and
  the diagram have neither.
* Lock nodes stops the motion: every node stays at the pixel it was at, across frames;
  the toggle then reads Unlock nodes. A dragged node stays where it is dropped.
* Saving waits until a change is finished (a drag of many moves saves once).
* The preview pane draws the same arrangement, offers the toggle in its state, and a
  toggle in the pane is followed by the card (and saved).
* A saved image draws the arrangement the user sees.
* The layout survives a page reload (leaving and returning to the conversation) and the
  conversation's cards being drawn again within the page.
* Unlock nodes lets the force layout resume; Reset layout forgets the saved layout.
"""

from __future__ import annotations

import json
import mimetypes
import re
import tempfile
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from jinja2 import Environment, FileSystemLoader

from spark.charts.artefact import Chart, Diagram, payload
from spark.charts.layout import Layout, LayoutRefused, graph_nodes, parse_layout
from spark.charts.theme import theme_named
from spark.web.endpoints.preview import FRAME_POLICY
from tests.browser_server import BrowserTestServer
from tests.test_charts_definition import make
from tests.test_preview_renderers import BROWSER, start_browser, stop_browser

WEB = Path(__file__).resolve().parents[1] / "src" / "spark" / "web"
STATIC = WEB / "static"
TEMPLATES = WEB / "templates"
RUN_BUDGET_S = 240

pytestmark = [
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(2 * RUN_BUDGET_S + 60),
]

NETWORK, BAR, DIAGRAM = 1, 2, 3


def artefacts() -> dict[int, Chart | Diagram]:
    return {
        NETWORK: Chart("Who talks to whom", "A network.", make("graph")),
        BAR: Chart("Units sold by quarter", "Bars.", make("bar")),
        DIAGRAM: Diagram("Release flow", "A flow.", "flowchart TD\n  A --> B"),
    }


PAGE = """<!DOCTYPE html>
<html lang="en" data-bs-theme="light"><head><meta charset="utf-8"><title>layouts</title>
<link href="/static/css/cognisn.css" rel="stylesheet">
<link href="/static/css/base.css" rel="stylesheet">
<link href="/static/css/spark.css" rel="stylesheet">
<link rel="stylesheet" href="/static/css/preview.css">
<link rel="stylesheet" href="/static/css/charts.css">
<script src="/static/vendor/mermaid/mermaid.min.js"></script>
</head><body style="margin:0">
<div style="display:flex;min-height:100vh"><div style="flex:1;min-width:0;padding:8px">
<div id="chat-messages"></div></div>{pane}</div>
<div id="tool-panel" style="display:flex"></div>
<pre id="results">pending</pre>
<script src="/static/vendor/marked/marked.umd.js"></script>
<script src="/static/vendor/dompurify/purify.min.js"></script>
<script src="/static/js/markdown.js"></script>
<script src="/static/js/diagrams.js"></script>
<script src="/static/js/main.js"></script>
<script src="/static/js/preview.js"></script>
<script src="/static/js/charts.js"></script>
<script src="/static/js/chat.js"></script>
<script>
const CARDS = {cards};
const PHASE = {phase};
const sleep = ms => new Promise(r => setTimeout(r, ms));
function wait(check, ms) {{
  return new Promise(resolve => {{
    const start = Date.now();
    (function poll() {{
      let value = null;
      try {{ value = check(); }} catch (err) {{ value = null; }}
      if (value || Date.now() - start > ms) return resolve(value);
      setTimeout(poll, 50);
    }})();
  }});
}}
async function waitAsync(check, ms) {{
  const start = Date.now();
  while (Date.now() - start < ms) {{
    let value = null;
    try {{ value = await check(); }} catch (err) {{ value = null; }}
    if (value) return value;
    await sleep(100);
  }}
  return null;
}}
function line(card) {{ return 'Made.\\n[spark-preview] ' + JSON.stringify(card); }}
function history(card, index) {{
  const tool = card.kind === 'chart' ? 'create_chart' : 'create_diagram';
  appendMessage({{ role: 'assistant', content: JSON.stringify([
    {{ type: 'text', text: 'Here it is.' }},
    {{ type: 'tool_use', id: 'u' + index, name: tool, input: {{}} }}]) }});
  appendMessage({{ role: 'user', content: '[TOOL_RESULTS]' + JSON.stringify([
    {{ type: 'tool_result', tool_use_id: 'u' + index, content: line(card) }}]) }});
}}
const figures = () => [...document.querySelectorAll('.chart-card')];
const figure = id => figures().find(f => Number(f.dataset.fileId) === id);
const chartOf = id => echarts.getInstanceByDom(figure(id).querySelector('.chart-card-canvas'));
const entryOf = id => [...SparkCharts._drawn].find(e => e.card.file_id === id && document.contains(e.canvas));
function pixels(id) {{
  const chart = chartOf(id);
  const series = chart.getModel().getSeriesByIndex(0);
  const data = series.getData();
  const out = {{}};
  data.each(i => {{
    const p = chart.convertToPixel({{ seriesIndex: 0 }}, data.getItemLayout(i));
    out[data.getName(i)] = [p[0], p[1]];
  }});
  return out;
}}
function farthest(a, b) {{
  return Math.max(0, ...Object.keys(a).map(n => Math.hypot(a[n][0] - b[n][0], a[n][1] - b[n][1])));
}}
function apart(a, b) {{
  const names = Object.keys(a);
  if (names.length !== Object.keys(b).length) return 99;
  return Math.max(0, ...names.map(n => b[n] ? Math.hypot(a[n][0] - b[n][0], a[n][1] - b[n][1]) : 99));
}}
function layoutControls(id) {{
  return [...figure(id).querySelectorAll('.chart-layout-action')].map(b => ({{
    action: b.dataset.action, text: b.textContent.trim(), label: b.getAttribute('aria-label') }}));
}}
function toggle(id) {{ figure(id).querySelector('.chart-layout-action[data-action="lock"]').click(); }}
async function saved() {{
  const resp = await fetch('/charts/api/{network}/layout');
  return (await resp.json()).layout;
}}
async function counts() {{ return (await fetch('/counts')).json(); }}
async function drag(id, name, dx, dy, steps) {{
  const holder = figure(id).querySelector('.chart-card-canvas');
  const target = holder.querySelector('canvas').parentNode;
  const rect = holder.getBoundingClientRect();
  const start = pixels(id)[name];
  const send = (kind, x, y) => {{
    const at = {{ bubbles: true, clientX: rect.left + x, clientY: rect.top + y, button: 0,
      buttons: kind.endsWith('up') ? 0 : 1 }};
    target.dispatchEvent(new PointerEvent('pointer' + kind, {{ ...at, pointerId: 1,
      pointerType: 'mouse', isPrimary: true }}));
    target.dispatchEvent(new MouseEvent('mouse' + kind, at));
  }};
  send('down', start[0], start[1]);
  for (let k = 1; k <= steps; k++) {{
    send('move', start[0] + dx * k / steps, start[1] + dy * k / steps);
    await sleep(20);
  }}
  send('up', start[0] + dx, start[1] + dy);
  return [start[0] + dx, start[1] + dy];
}}
function report(out) {{
  document.getElementById('results').textContent = JSON.stringify(out);
  return fetch('/report?phase=' + PHASE, {{ method: 'POST', body: JSON.stringify(out) }});
}}
async function drawAll() {{
  CARDS.forEach(history);
  await wait(() => figures().length === CARDS.length &&
    figures().every(f => f.querySelector('.chart-card-canvas').dataset.drawn), 120000);
  await wait(() => entryOf({network}) && entryOf({network}).controller, 30000);
}}
(async () => {{
  const out = {{ errors: [] }};
  let step = 'start';
  window.addEventListener('error', e => out.errors.push(step + ': ' + String((e.error && e.error.stack) || e.message)));
  try {{
    await drawAll();
    if (PHASE === 1) {{
      out.controls = {{ network: layoutControls({network}), bar: layoutControls({bar}),
        diagram: layoutControls({diagram}) }};
      await sleep(1500);
      // Unlocked: the force layout as today. Lock: every node stays where it is.
      const beforeLock = pixels({network});
      toggle({network});
      const atLock = pixels({network});
      await sleep(800);
      const later = pixels({network});
      out.lock = {{ jump: farthest(beforeLock, atLock), drift: farthest(atLock, later),
        controls: layoutControls({network}) }};
      // Drag a node: it stays where it is dropped; the drag saves once, after the drop.
      const putsBefore = (await counts()).puts;
      const name = 'Buy';
      const chart = chartOf({network});
      const centre = [chart.getWidth() / 2, chart.getHeight() / 2];
      const here = pixels({network})[name];
      const dx = here[0] < centre[0] ? 70 : -70;
      const dy = here[1] < centre[1] ? 35 : -35;
      const dropped = await drag({network}, name, dx, dy, 20);
      const putsDuringDrag = (await counts()).puts - putsBefore;
      await sleep(800);
      const afterDrop = pixels({network});
      out.drag = {{ off: Math.hypot(afterDrop[name][0] - dropped[0], afterDrop[name][1] - dropped[1]),
        others: farthest(Object.fromEntries(Object.entries(later).filter(([n]) => n !== name)),
          Object.fromEntries(Object.entries(afterDrop).filter(([n]) => n !== name))),
        putsDuringDrag }};
      const shown = entryOf({network}).controller.arrangement().positions;
      const stored = await waitAsync(async () => {{
        const layout = await saved();
        return layout && layout.locked && apart(layout.positions, shown) < 0.002 ? layout : null;
      }}, 15000);
      out.saved = {{ stored: !!stored, puts: (await counts()).puts - putsBefore }};
      // A saved image draws what is seen.
      const options = [];
      const init = echarts.init;
      echarts.init = function (...args) {{
        const made = init.apply(this, args);
        const set = made.setOption.bind(made);
        made.setOption = (option, ...rest) => {{ options.push(JSON.parse(JSON.stringify(option))); return set(option, ...rest); }};
        return made;
      }};
      figure({network}).querySelector('.chart-action[data-action="svg"]').click();
      await wait(() => options.length, 30000);
      echarts.init = init;
      const series = options[0].series[0];
      const exported = {{}};
      series.data.forEach(n => {{ exported[n.name] = [n.x, n.y]; }});
      out.export = {{ layout: series.layout, apart: apart(SparkCharts.normalise(exported), shown),
        title: options[0].title && options[0].title.text }};
      // The pane: the same arrangement, the toggle in its state.
      figure({network}).querySelector('.chart-action[data-action="open"]').click();
      const panel = await wait(() => document.querySelector('.preview-panel[data-rendered]'), 60000);
      const paneBar = panel.querySelector('.chart-toolbar');
      const paneShown = await SparkCharts.paneArrangement({network});
      out.pane = {{ detail: JSON.parse(panel.dataset.detail || '{{}}'),
        controls: [...paneBar.querySelectorAll('.chart-layout-action')].map(b => b.textContent.trim()),
        apart: paneShown ? apart(paneShown.positions, shown) : 99 }};
      // Unlock in the pane: the card follows; lock in the pane: the card shows the pane's arrangement.
      paneBar.querySelector('.chart-layout-action[data-action="lock"]').click();
      await wait(() => !entryOf({network}).controller.locked, 10000);
      out.paneUnlock = {{ card: entryOf({network}).controller.locked,
        cardControls: layoutControls({network}).map(c => c.text),
        paneControls: [...paneBar.querySelectorAll('.chart-layout-action')].map(b => b.textContent.trim()) }};
      await sleep(1000);
      paneBar.querySelector('.chart-layout-action[data-action="lock"]').click();
      await wait(() => entryOf({network}).controller.locked, 10000);
      const paneLocked = await SparkCharts.paneArrangement({network});
      const cardLocked = entryOf({network}).controller.arrangement().positions;
      out.paneLock = {{ apart: paneLocked ? apart(paneLocked.positions, cardLocked) : 99 }};
      await SparkCharts.flushLayouts();
      const final = await waitAsync(async () => {{
        const layout = await saved();
        return layout && layout.locked && apart(layout.positions, cardLocked) < 0.002 ? layout : null;
      }}, 15000);
      out.final = final;
      out.cardPixels = pixels({network});
    }} else {{
      step = 'Back in the conve';
      // Back in the conversation: drawn locked, at the saved positions, holding still.
      const layout = await saved();
      const controller = entryOf({network}).controller;
      const first = pixels({network});
      await sleep(800);
      out.returned = {{ locked: controller.locked, controls: layoutControls({network}).map(c => c.text),
        apart: apart(controller.arrangement().positions, layout.positions),
        drift: farthest(first, pixels({network})) }};
      step = "The conversation'";
      // The conversation's cards drawn again in the same page.
      document.getElementById('chat-messages').innerHTML = '';
      await drawAll();
      out.redrawn = {{ locked: entryOf({network}).controller.locked,
        apart: apart(entryOf({network}).controller.arrangement().positions, layout.positions) }};
      step = 'Unlock: the force';
      // Unlock: the force layout resumes from where the nodes are.
      const atUnlock = pixels({network});
      toggle({network});
      const justAfter = pixels({network});
      await sleep(1200);
      out.unlock = {{ jump: farthest(atUnlock, justAfter), moved: farthest(atUnlock, pixels({network})),
        controls: layoutControls({network}).map(c => c.text) }};
      await SparkCharts.flushLayouts();
      out.unlockSaved = await waitAsync(async () => {{
        const l = await saved(); return l && l.locked === false ? l : null; }}, 15000);
      step = 'Lock again, then ';
      // Lock again, then Reset layout: the saved layout is gone, the chart is drawn as made.
      toggle({network});
      await SparkCharts.flushLayouts();
      figure({network}).querySelector('.chart-layout-action[data-action="reset"]').click();
      const gone = await waitAsync(async () => ((await saved()) === null ? 'gone' : null), 15000);
      const resetAt = pixels({network});
      await sleep(1000);
      out.reset = {{ gone, locked: entryOf({network}).controller.locked,
        controls: layoutControls({network}).map(c => c.text),
        moving: farthest(resetAt, pixels({network})) }};
    }}
  }} catch (err) {{
    out.errors.push(String(err && err.stack || err));
  }}
  await report(out);
}})();
</script></body></html>"""


class Harness:
    def __init__(self) -> None:
        env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)
        frame = env.get_template("preview_frame.html").render().encode("utf-8")
        pane = env.get_template("_preview_pane.html").render(conversation={"id": 1})
        found = artefacts()
        cards = [
            {
                "file_id": fid,
                "conversation_id": 1,
                "name": f"a{fid}.json",
                "title": item.title,
                "type": "application/json",
                "kind": "chart" if isinstance(item, Chart) else "diagram",
                "size": 10,
            }
            for fid, item in found.items()
        ]
        pages = {
            phase: PAGE.format(
                pane=pane,
                cards=json.dumps(cards),
                phase=phase,
                network=NETWORK,
                bar=BAR,
                diagram=DIAGRAM,
            ).encode()
            for phase in (1, 2)
        }
        self.layouts: dict[int, Layout] = {}
        self.puts = 0
        self.deletes = 0
        self.reports: dict[int, dict[str, Any]] = {}
        self.done = {1: threading.Event(), 2: threading.Event()}
        harness = self

        def view(fid: int, theme: str, export: bool) -> dict[str, Any]:
            item = found[fid]
            body = payload(item, theme_named(theme), export=export)
            nodes = graph_nodes(body["option"]) if body["kind"] == "chart" else None
            if nodes is not None:
                saved = harness.layouts.get(fid)
                body["arrangeable"] = True
                body["layout"] = saved.keeping(nodes).as_json() if saved else None
            return body

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return None

            def _send(self, status: int, body: bytes, kind: str, **headers: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                for name, value in headers.items():
                    self.send_header(name.replace("_", "-"), value)
                self.end_headers()
                self.wfile.write(body)

            def _json(self, status: int, body: Any) -> None:
                self._send(status, json.dumps(body).encode(), "application/json")

            def _network(self) -> int | None:
                match = re.fullmatch(r"/charts/api/(\d+)/layout", urlparse(self.path).path)
                if not match:
                    return None
                fid = int(match.group(1))
                item = found.get(fid)
                if not isinstance(item, Chart):
                    return None
                return fid if graph_nodes(view(fid, "light", False)["option"]) else None

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                url = urlparse(self.path)
                if url.path == "/report":
                    phase = int(parse_qs(url.query)["phase"][0])
                    harness.reports[phase] = json.loads(body)
                    harness.done[phase].set()
                self._send(204, b"", "text/plain")

            def do_PUT(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fid = self._network()
                if fid is None:
                    self._json(404, {})
                    return
                harness.puts += 1
                try:
                    layout = parse_layout(json.loads(body))
                except (ValueError, LayoutRefused) as exc:
                    self._json(400, {"error": str(exc)})
                    return
                nodes = graph_nodes(view(fid, "light", False)["option"]) or []
                harness.layouts[fid] = layout.keeping(nodes)
                self._json(200, {"layout": harness.layouts[fid].as_json()})

            def do_DELETE(self) -> None:
                fid = self._network()
                if fid is None:
                    self._json(404, {})
                    return
                harness.deletes += 1
                harness.layouts.pop(fid, None)
                self._send(204, b"", "text/plain")

            def do_GET(self) -> None:
                url = urlparse(self.path)
                query = parse_qs(url.query)
                if url.path == "/harness":
                    self._send(200, pages[int(query["phase"][0])], "text/html; charset=utf-8")
                elif url.path == "/counts":
                    self._json(200, {"puts": harness.puts, "deletes": harness.deletes})
                elif url.path == "/preview/frame":
                    self._send(
                        200,
                        frame,
                        "text/html; charset=utf-8",
                        Content_Security_Policy=FRAME_POLICY,
                    )
                elif url.path.endswith("/layout"):
                    fid = self._network()
                    if fid is None:
                        self._json(404, {})
                        return
                    saved = harness.layouts.get(fid)
                    self._json(200, {"layout": saved.as_json() if saved else None})
                elif match := re.fullmatch(r"/charts/api/(\d+)", url.path):
                    fid = int(match.group(1))
                    if fid not in found:
                        self._json(404, {})
                        return
                    theme = query.get("theme", ["light"])[0]
                    self._json(200, view(fid, theme, query.get("export") == ["1"]))
                elif url.path.startswith("/static/"):
                    target = (STATIC / url.path[len("/static/") :]).resolve()
                    if not target.is_file() or STATIC.resolve() not in target.parents:
                        self._send(404, b"", "text/plain")
                        return
                    kind = (
                        "text/javascript"
                        if target.suffix in (".js", ".mjs")
                        else mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                    )
                    self._send(200, target.read_bytes(), kind)
                else:
                    self._send(404, b"", "text/plain")

        self.server = BrowserTestServer(("127.0.0.1", 0), Handler)
        self.port = int(self.server.server_address[1])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def run(self, phase: int) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(
            prefix="spark-layouts-", ignore_cleanup_errors=True
        ) as profile:
            browser = start_browser(
                ["--window-size=1400,1000"],
                f"http://127.0.0.1:{self.port}/harness?phase={phase}",
                profile=profile,
            )
            try:
                finished = self.done[phase].wait(RUN_BUDGET_S)
            finally:
                stop_browser(browser)
        assert finished, f"the layout harness (phase {phase}) did not report in {RUN_BUDGET_S} s"
        return self.reports[phase]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="module")
def harness() -> Iterator[dict[str, Any]]:
    run = Harness()
    try:
        first = run.run(1)
        stored = run.layouts.get(NETWORK)
        second = run.run(2)
        yield {"first": first, "second": second, "stored": stored, "puts": run.puts}
    finally:
        run.close()


def test_no_page_errors(harness: dict[str, Any]) -> None:
    assert harness["first"]["errors"] == []
    assert harness["second"]["errors"] == []


def test_only_the_network_chart_has_the_toggle(harness: dict[str, Any]) -> None:
    controls = harness["first"]["controls"]
    assert controls["bar"] == [] and controls["diagram"] == []
    assert [c["action"] for c in controls["network"]] == ["lock", "reset"]
    assert [c["text"] for c in controls["network"]] == ["Lock nodes", "Reset layout"]
    assert controls["network"][0]["label"] == "Lock nodes: Who talks to whom"


def test_lock_stops_the_motion(harness: dict[str, Any]) -> None:
    lock = harness["first"]["lock"]
    assert lock["jump"] < 1.0  # every node stays at the pixel it was at
    assert lock["drift"] < 0.5  # and holds still across frames
    assert lock["controls"][0]["text"] == "Unlock nodes"
    assert lock["controls"][0]["label"] == "Unlock nodes: Who talks to whom"


def test_a_dragged_node_stays_and_saves_once(harness: dict[str, Any]) -> None:
    drag = harness["first"]["drag"]
    assert drag["off"] < 2.0 and drag["others"] < 0.5
    assert drag["putsDuringDrag"] == 0
    saved = harness["first"]["saved"]
    assert saved["stored"] is True
    assert 1 <= saved["puts"] <= 2  # a drag of twenty moves, saved after the drop


def test_a_saved_image_draws_what_is_seen(harness: dict[str, Any]) -> None:
    export = harness["first"]["export"]
    assert export["layout"] == "none" and export["apart"] < 0.002
    assert export["title"] == "Who talks to whom"


def test_the_pane_shows_the_same_arrangement(harness: dict[str, Any]) -> None:
    pane = harness["first"]["pane"]
    assert pane["detail"]["arrangeable"] is True and pane["detail"]["locked"] is True
    assert pane["controls"] == ["Unlock nodes", "Reset layout"]
    assert pane["apart"] < 0.002


def test_a_toggle_in_the_pane_is_followed_by_the_card_and_saved(
    harness: dict[str, Any],
) -> None:
    unlock = harness["first"]["paneUnlock"]
    assert unlock["card"] is False
    assert unlock["cardControls"][0] == "Lock nodes" and unlock["paneControls"][0] == "Lock nodes"
    assert harness["first"]["paneLock"]["apart"] < 0.002
    assert harness["first"]["final"]["locked"] is True
    assert harness["stored"] is not None and harness["stored"].locked is True


def test_the_layout_survives_leaving_and_returning(harness: dict[str, Any]) -> None:
    returned = harness["second"]["returned"]
    assert returned["locked"] is True and returned["controls"][0] == "Unlock nodes"
    assert returned["apart"] < 0.002 and returned["drift"] < 0.5
    redrawn = harness["second"]["redrawn"]
    assert redrawn["locked"] is True and redrawn["apart"] < 0.002


def test_unlock_resumes_and_reset_clears(harness: dict[str, Any]) -> None:
    unlock = harness["second"]["unlock"]
    assert unlock["controls"][0] == "Lock nodes"
    assert unlock["moved"] > 1.0  # the force layout moves the nodes again
    assert harness["second"]["unlockSaved"] == {"locked": False, "positions": {}}
    reset = harness["second"]["reset"]
    assert reset["gone"] == "gone" and reset["locked"] is False
    assert reset["controls"][0] == "Lock nodes"
