"""The page reports how drawing each diagram card went, in a real browser.

A headless Chromium loads the real chart scripts (the vendored Mermaid, diagrams.js and
charts.js) and draws two diagram cards from a harness chart API: one Mermaid draws and
one it cannot. The page posts one report per file: ``drawn`` for the first, ``failed``
with Mermaid's message (at most 300 characters, never the source) for the second. A
theme change draws both again and sends no second report.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import pytest

from spark.charts.artefact import Diagram, payload
from spark.charts.theme import theme_named
from tests.browser_server import BrowserTestServer
from tests.test_preview_renderers import BROWSER, stop_browser

STATIC = Path(__file__).resolve().parents[1] / "src" / "spark" / "web" / "static"
RUN_BUDGET_S = 240

pytestmark = [
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(RUN_BUDGET_S + 60),
]

GOOD = "flowchart TD\n  A[Start] --> B{Ready?}"
# Passes SPARK's check, but Mermaid cannot draw it (an unclosed subgraph).
BAD = "flowchart TD\n  subgraph S\n  A --> B"
DIAGRAMS = {1: Diagram("Good flow", "", GOOD), 2: Diagram("Bad flow", "", BAD)}

PAGE = """<!DOCTYPE html>
<html lang="en" data-bs-theme="light"><head><meta charset="utf-8"><title>reports</title>
<script src="/static/vendor/mermaid/mermaid.min.js"></script>
</head><body>
<div id="preview-pane" data-conversation-id="7"></div>
<div id="chat-messages"></div>
<script src="/static/js/diagrams.js"></script>
<script src="/static/js/charts.js"></script>
<script>
function wait(check, ms) {
  return new Promise(resolve => {
    const start = Date.now();
    (function poll() {
      let value = null;
      try { value = check(); } catch (err) { value = null; }
      if (value || Date.now() - start > ms) return resolve(value);
      setTimeout(poll, 50);
    })();
  });
}
(async () => {
  const out = { errors: [] };
  try {
    [1, 2].forEach(id => SparkCharts.appendCard({
      file_id: id, conversation_id: 7, kind: 'diagram', title: 'Flow ' + id,
      name: 'd.json', type: 'application/json', size: 1 }));
    const drawnAll = () => [...document.querySelectorAll('.chart-card-canvas')]
      .every(c => c.dataset.drawn);
    await wait(drawnAll, 60000);
    out.first = [...document.querySelectorAll('.chart-card-canvas')].map(c => c.dataset.drawn);
    document.querySelectorAll('.chart-card-canvas').forEach(c => { delete c.dataset.drawn; });
    document.documentElement.setAttribute('data-bs-theme', 'dark');
    document.dispatchEvent(new Event('app-theme-changed'));
    await wait(drawnAll, 60000);
    await new Promise(r => setTimeout(r, 500));
  } catch (err) {
    out.errors.push(String(err && err.stack || err));
  }
  await fetch('/report', { method: 'POST', body: JSON.stringify(out) });
})();
</script></body></html>"""


def run_page() -> dict[str, Any]:
    assert BROWSER is not None
    reported = threading.Event()
    report: dict[str, Any] = {"posts": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return None

        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path == "/report":
                report.update(json.loads(body))
                reported.set()
            else:
                report["posts"].append((self.path, json.loads(body)))
            self._send(204, b"", "text/plain")

        def do_GET(self) -> None:
            if self.path == "/harness":
                self._send(200, PAGE.encode(), "text/html; charset=utf-8")
                return
            match = re.fullmatch(r"/charts/api/(\d+)\?theme=(\w+)", self.path)
            if match:
                item = DIAGRAMS[int(match.group(1))]
                body = payload(item, theme_named(match.group(2)))
                body["file_id"] = int(match.group(1))
                self._send(200, json.dumps(body).encode(), "application/json")
                return
            if self.path.startswith("/static/"):
                target = (STATIC / self.path[len("/static/") :]).resolve()
                if target.is_file() and STATIC.resolve() in target.parents:
                    self._send(200, target.read_bytes(), "text/javascript")
                    return
            self._send(404, b"", "text/plain")

    server = BrowserTestServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory(
            prefix="spark-draw-reports-", ignore_cleanup_errors=True
        ) as profile:
            browser = subprocess.Popen(
                [
                    BROWSER,
                    "--headless",
                    "--disable-gpu",
                    "--no-first-run",
                    "--no-default-browser-check",
                    f"--user-data-dir={profile}",
                    f"http://127.0.0.1:{server.server_address[1]}/harness",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                finished = reported.wait(RUN_BUDGET_S)
            finally:
                stop_browser(browser)
        assert finished, f"the report harness did not report in {RUN_BUDGET_S} s"
        return report
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="module")
def page() -> Iterator[dict[str, Any]]:
    yield run_page()


def test_no_page_errors(page: dict[str, Any]) -> None:
    assert page["errors"] == []
    assert page["first"] == ["diagram", "error"]


def test_one_report_per_file_however_often_it_is_drawn(page: dict[str, Any]) -> None:
    paths = [path for path, _ in page["posts"]]
    assert sorted(paths) == ["/charts/api/1/drawn", "/charts/api/2/drawn"]


def test_what_each_report_says(page: dict[str, Any]) -> None:
    bodies = dict(page["posts"])
    assert bodies["/charts/api/1/drawn"] == {
        "conversation_id": 7,
        "status": "drawn",
        "error": "",
    }
    failed = bodies["/charts/api/2/drawn"]
    assert failed["conversation_id"] == 7 and failed["status"] == "failed"
    assert 0 < len(failed["error"]) <= 300
    assert BAD not in failed["error"]  # Mermaid's message, never the source itself
    assert "source" not in failed
