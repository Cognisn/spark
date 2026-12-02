"""The flowchart check against Mermaid itself, in a real browser.

A headless Chromium loads the vendored Mermaid with SPARK's configuration
(:mod:`static/js/diagrams.js`) and parses every diagram of the corpus
(``tests/flowchart_corpus.py``): Mermaid must parse every valid diagram (so the check
in :mod:`spark.charts.flowchart_lint`, which passes all of them, never refuses a
diagram Mermaid draws) and must refuse every listed mistake (so the check refuses
only real mistakes).
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import pytest

from spark.charts.flowchart_lint import diagram_mistakes
from tests.browser_server import BrowserTestServer
from tests.flowchart_corpus import MISTAKES, VALID
from tests.test_preview_renderers import BROWSER, stop_browser

STATIC = Path(__file__).resolve().parents[1] / "src" / "spark" / "web" / "static"
RUN_BUDGET_S = 240

pytestmark = [
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(RUN_BUDGET_S + 60),
]

PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>flowcharts</title>
<script src="/static/vendor/mermaid/mermaid.min.js"></script>
<script src="/static/js/diagrams.js"></script>
</head><body><script>
const SOURCES = %s;
(async () => {
  const out = { errors: [], results: {} };
  try {
    mermaid.initialize(SparkDiagrams.config('light'));
    for (const [name, source] of Object.entries(SOURCES)) {
      try { await mermaid.parse(source); out.results[name] = null; }
      catch (err) { out.results[name] = String(err && err.message || err).slice(0, 300); }
    }
  } catch (err) {
    out.errors.push(String(err && err.stack || err));
  }
  await fetch('/report', { method: 'POST', body: JSON.stringify(out) });
})();
</script></body></html>"""


def run_page(sources: dict[str, str]) -> dict[str, Any]:
    assert BROWSER is not None
    page = (PAGE % json.dumps(sources)).encode()
    reported = threading.Event()
    report: dict[str, Any] = {}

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
            self._send(204, b"", "text/plain")

        def do_GET(self) -> None:
            if self.path == "/harness":
                self._send(200, page, "text/html; charset=utf-8")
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
            prefix="spark-flowcharts-", ignore_cleanup_errors=True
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
        assert finished, f"the flowchart harness did not report in {RUN_BUDGET_S} s"
        return report
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="module")
def parsed() -> Iterator[dict[str, Any]]:
    sources = {f"valid:{k}": v for k, v in VALID.items()}
    sources.update({f"mistake:{k}": v[0] for k, v in MISTAKES.items()})
    yield run_page(sources)


def test_no_page_errors(parsed: dict[str, Any]) -> None:
    assert parsed["errors"] == []


def test_mermaid_draws_every_valid_diagram_and_the_check_passes_it(
    parsed: dict[str, Any],
) -> None:
    refused = {
        name: error
        for name, error in parsed["results"].items()
        if name.startswith("valid:") and error is not None
    }
    assert refused == {}
    assert len([n for n in parsed["results"] if n.startswith("valid:")]) == len(VALID)
    assert all(diagram_mistakes(source) == [] for source in VALID.values())


def test_mermaid_refuses_every_mistake_the_check_refuses(
    parsed: dict[str, Any],
) -> None:
    drawn = [
        name
        for name, error in parsed["results"].items()
        if name.startswith("mistake:") and error is None
    ]
    assert drawn == []
    assert len([n for n in parsed["results"] if n.startswith("mistake:")]) == len(MISTAKES)
    assert all(diagram_mistakes(source) for source, _, _ in MISTAKES.values())
