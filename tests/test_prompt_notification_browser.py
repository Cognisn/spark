"""An opt-in browser notification for a permission prompt that arrives on a hidden page.

The page offers a control that, on a click and never before, asks the browser for
notification permission. Opted in and granted, a permission prompt raised while the page
is hidden shows one notification carrying the tool's name and nothing else; it closes when
the prompt is answered, ends or the page is seen again. A visible page never notifies.
Denied or unsupported, the control says so and nothing else changes. The tests run the
real chat page in a headless Chromium (through ``start_browser``), with the permission
granted or denied over the DevTools protocol; the page's ``Notification`` is wrapped only
to record what it was asked to show.
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
from fastapi.testclient import TestClient

from tests.browser_server import BrowserTestServer
from tests.test_chat_page_browser import chat_client  # noqa: F401  (a module fixture)
from tests.test_preview_renderers import BROWSER, start_browser, stop_browser

RUN_BUDGET_S = 90
SECRET = "SECRET-ARGUMENT-VALUE"

PROBE = r"""
<script>
(function () {
  const out = { errors: [], steps: {} };
  window.addEventListener('error', e => {
    if (!String(e.message).startsWith('ResizeObserver loop')) out.errors.push(String(e.message));
  });
  let hidden = false;
  Object.defineProperty(document, 'visibilityState', {
    configurable: true, get: () => (hidden ? 'hidden' : 'visible') });
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
  const tick = ms => new Promise(r => setTimeout(r, ms));
  const MODE = '__MODE__';
  const rec = { created: [], closed: 0, requests: 0, focused: 0, instances: [] };
  const Real = window.Notification;
  if (MODE === 'unsupported') {
    delete window.Notification;
  } else {
    class Rec extends Real {
      constructor(title, options) {
        super(title, options);
        rec.created.push({ title, options: options || {} });
        rec.instances.push(this);
        this.addEventListener('close', () => { rec.closed += 1; });
      }
      static requestPermission(...args) {
        rec.requests += 1;
        return Real.requestPermission(...args);
      }
    }
    window.Notification = Rec;
  }
  const realFocus = window.focus.bind(window);
  window.focus = () => { rec.focused += 1; realFocus(); };
  const snap = () => ({ created: rec.created.length, closed: rec.closed, requests: rec.requests });
  const prompt = (id, tool) => showPermissionPrompt({
    request_id: id, stream_id: 's1', tool_name: tool,
    params: { query: '__SECRET__' } });
  const button = () => document.getElementById('btn-prompt-notify');
  const status = () => (document.getElementById('prompt-notify-status') || {}).textContent || '';

  async function run() {
    try {
      // Nothing is asked on load or by a prompt, and a prompt before the opt-in is silent.
      await tick(300);
      out.steps.onLoad = snap();
      hidden = true;
      document.dispatchEvent(new Event('visibilitychange'));
      prompt('r0', 'web_search');
      await tick(300);
      out.steps.beforeOptIn = snap();
      closePrompt('r0');
      hidden = false;
      document.dispatchEvent(new Event('visibilitychange'));
      await tick(200);

      out.steps.controlShown = !!button();
      out.steps.statusBefore = status();
      if (button()) button().click();
      await tick(800);
      out.steps.afterClick = snap();
      out.steps.statusAfter = status();
      out.steps.permission = window.Notification.permission;
      out.steps.stored = Object.keys(localStorage).filter(k => /notif/i.test(k))
        .map(k => [k, localStorage.getItem(k)]);

      // A visible page never notifies.
      prompt('r1', 'web_search');
      await tick(300);
      out.steps.visible = snap();
      closePrompt('r1');

      // A hidden page notifies once; a queued prompt adds none.
      hidden = true;
      document.dispatchEvent(new Event('visibilitychange'));
      prompt('r2', 'web_search');
      await tick(300);
      out.steps.hiddenOne = snap();
      prompt('r3', 'read_file');
      await tick(300);
      out.steps.queued = snap();
      out.notice = rec.created.map(c => ({ title: c.title, options: c.options }));
      // A click on the notification brings the page forward.
      if (rec.instances[0]) rec.instances[0].dispatchEvent(new Event('click'));
      await tick(100);
      out.steps.focused = rec.focused;
      // Answering closes it; the queued prompt, hidden still, notifies for itself.
      closePrompt('r2');
      await tick(300);
      out.steps.answered = snap();
      closePrompt('r3');
      await tick(300);
      out.steps.answeredAll = snap();

      // The page being seen closes it.
      prompt('r4', 'web_search');
      await tick(300);
      out.steps.hiddenAgain = snap();
      hidden = false;
      document.dispatchEvent(new Event('visibilitychange'));
      await tick(300);
      out.steps.seen = snap();
      closePrompt('r4');
      await tick(200);

      // A prompt that ends (closePrompt from another page's answer) closes it too.
      hidden = true;
      document.dispatchEvent(new Event('visibilitychange'));
      prompt('r5', 'web_search');
      await tick(300);
      out.steps.thirdHidden = snap();
      closePrompt('r5');
      await tick(300);
      out.steps.ended = snap();

      // Switching it off stops it.
      if (button()) button().click();
      await tick(300);
      out.steps.statusOff = status();
      prompt('r6', 'web_search');
      await tick(300);
      out.steps.afterOff = snap();
      closePrompt('r6');
      out.all = rec.created.map(c => ({ title: c.title, options: c.options }));
    } catch (err) {
      out.errors.push(String(err && err.stack || err));
    }
    await fetch('/__report', { method: 'POST', body: JSON.stringify(out) });
  }

  async function runUnsupported() {
    try {
      await tick(300);
      if (window.SparkPromptNotification) SparkPromptNotification.refresh();
      out.steps.controlShown = !!button();
      if (button()) button().click();
      await tick(300);
      out.steps.statusAfter = status();
      out.steps.stored = Object.keys(localStorage).filter(k => /notif/i.test(k));
      hidden = true;
      document.dispatchEvent(new Event('visibilitychange'));
      prompt('r1', 'web_search');
      await tick(300);
      out.steps.dialog = document.getElementById('permission-message').textContent;
      out.steps.title = document.title;
    } catch (err) {
      out.errors.push(String(err && err.stack || err));
    }
    await fetch('/__report', { method: 'POST', body: JSON.stringify(out) });
  }

  async function go() {
    for (let i = 0; i < 300; i += 1) {
      const answer = await fetch('/__go');
      if (answer.status === 200) break;
      await tick(100);
    }
    await (MODE === 'unsupported' ? runUnsupported() : run());
  }
  window.addEventListener('load', () => setTimeout(go, 300));
})();
</script>
"""


class Served:
    """The real chat page with the probe injected, and a signal the probe waits for."""

    def __init__(self, client: TestClient, conversation: int, mode: str) -> None:
        self.reported = threading.Event()
        self.go = threading.Event()
        self.report: dict[str, Any] = {}
        lock = threading.Lock()
        served = self
        self.url = f"/chat/{conversation}"
        probe = PROBE.replace("__MODE__", mode).replace("__SECRET__", SECRET)

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return None

            def _send(self, status: int, body: bytes, kind: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path = urlparse(self.path).path
                if path == "/__report":
                    served.report = json.loads(body)
                    served.reported.set()
                    self._send(204, b"", "text/plain")
                elif path == "/stream/presence":
                    self._send(204, b"", "text/plain")
                else:
                    self._send(404, b"{}", "application/json")

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                if parsed.path == "/__go":
                    self._send(200 if served.go.is_set() else 204, b"", "text/plain")
                    return
                if parsed.path.startswith("/stream/"):
                    self._send(404, b"{}", "application/json")
                    return
                with lock:
                    answer = client.get(self.path, follow_redirects=False)
                kind = answer.headers.get("content-type", "application/octet-stream")
                body = answer.content
                if parsed.path == served.url and kind.startswith("text/html"):
                    text = body.decode("utf-8").replace("</body>", probe + "</body>", 1)
                    body = text.encode("utf-8")
                self._send(answer.status_code, body, kind)

        self.server = BrowserTestServer(("127.0.0.1", 0), Handler)
        self.port = int(self.server.server_address[1])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@contextmanager
def _permission(profile: Path, origin: str, setting: str) -> Iterator[None]:
    """Grant or deny notifications for ``origin`` through the browser's own DevTools
    endpoint (a second connection beside the one ``start_browser`` keeps). The page's
    browser context is named: without it the setting does not reach the page. The setting
    lasts only while this connection stays open."""
    from websockets.sync.client import connect

    lines = (profile / "DevToolsActivePort").read_text(encoding="utf-8").splitlines()
    numbers = iter(range(1, 100))

    def call(sock: Any, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        number = next(numbers)
        sock.send(json.dumps({"id": number, "method": method, "params": params or {}}))
        while True:
            reply = json.loads(sock.recv(timeout=30))
            if reply.get("id") == number:
                assert "error" not in reply, reply
                return reply["result"]

    with connect(f"ws://127.0.0.1:{lines[0]}{lines[1]}", max_size=None, open_timeout=30) as sock:
        deadline = time.monotonic() + 30
        while True:
            targets = call(sock, "Target.getTargets")["targetInfos"]
            page = next(t for t in targets if t["type"] == "page")
            if page["url"].startswith(origin) or time.monotonic() > deadline:
                break
            time.sleep(0.1)
        context = page["browserContextId"]
        call(
            sock,
            "Browser.setPermission",
            {
                "permission": {"name": "notifications"},
                "setting": setting,
                "origin": origin,
                "browserContextId": context,
            },
        )
        yield


def run_page(client: TestClient, cid: int, mode: str, permission: str | None) -> dict[str, Any]:
    served = Served(client, cid, mode)
    try:
        with tempfile.TemporaryDirectory(
            prefix="spark-notify-", ignore_cleanup_errors=True
        ) as profile:
            browser = start_browser(
                ["--window-size=1280,800"],
                f"http://127.0.0.1:{served.port}{served.url}",
                profile=profile,
            )
            try:
                with ExitStack() as held:
                    if permission is not None:
                        held.enter_context(
                            _permission(
                                Path(profile), f"http://127.0.0.1:{served.port}", permission
                            )
                        )
                    served.go.set()
                    finished = served.reported.wait(RUN_BUDGET_S)
            finally:
                stop_browser(browser)
        assert finished, f"the page did not report in {RUN_BUDGET_S} s"
    finally:
        served.close()
    assert served.report["errors"] == []
    return served.report


pytestmark = [
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(RUN_BUDGET_S + 60),
]


def test_a_hidden_page_notifies_once_and_closes_when_the_prompt_ends(
    chat_client: tuple[TestClient, int],  # noqa: F811
) -> None:
    client, cid = chat_client
    steps = run_page(client, cid, "granted", "granted")["steps"]
    none = {"created": 0, "closed": 0, "requests": 0}
    # Nothing is asked on load, and a prompt before the opt-in shows nothing.
    assert steps["onLoad"] == none
    assert steps["beforeOptIn"] == none
    # The control is on the page; the browser has already granted, so it has nothing to ask.
    assert steps["controlShown"] is True
    assert steps["afterClick"] == {"created": 0, "closed": 0, "requests": 0}
    # A visible page never notifies.
    assert steps["visible"] == steps["afterClick"]
    # A hidden page notifies once; a queued prompt adds none; a click focuses the page.
    assert steps["hiddenOne"] == {"created": 1, "closed": 0, "requests": 0}
    assert steps["queued"] == steps["hiddenOne"]
    assert steps["focused"] >= 1
    # Answering closes it; the queued prompt, still hidden, gets its own.
    assert steps["answered"] == {"created": 2, "closed": 1, "requests": 0}
    assert steps["answeredAll"] == {"created": 2, "closed": 2, "requests": 0}
    # Seeing the page closes it; so does a prompt ended elsewhere.
    assert steps["hiddenAgain"]["created"] == 3 and steps["hiddenAgain"]["closed"] == 2
    assert steps["seen"]["closed"] == 3
    assert steps["thirdHidden"]["created"] == 4
    assert steps["ended"]["closed"] == 4
    # Switched off, it stops.
    assert steps["afterOff"] == steps["ended"]


def test_the_choice_is_kept_in_the_browser_and_a_notification_shows_only_the_tool(
    chat_client: tuple[TestClient, int],  # noqa: F811
) -> None:
    client, cid = chat_client
    report = run_page(client, cid, "granted", "granted")
    assert report["steps"]["stored"] and all(v == "1" for _, v in report["steps"]["stored"])
    first = report["notice"][0]
    assert first["title"] == "Permission needed"
    assert set(first["options"]) <= {"body", "tag", "requireInteraction"}
    assert first["options"]["body"] == "web_search"
    text = json.dumps(report["all"])
    assert SECRET not in text and "query" not in text
    assert [c["options"]["body"] for c in report["all"]][:2] == ["web_search", "read_file"]


def test_a_denied_permission_is_said_plainly_and_nothing_else_changes(
    chat_client: tuple[TestClient, int],  # noqa: F811
) -> None:
    client, cid = chat_client
    steps = run_page(client, cid, "denied", "denied")["steps"]
    assert steps["controlShown"] is True
    assert "blocked" in steps["statusAfter"].lower()
    assert steps["stored"] == []
    assert steps["hiddenOne"]["created"] == 0 and steps["afterOff"]["created"] == 0


def test_a_browser_without_notifications_is_told_so(
    chat_client: tuple[TestClient, int],  # noqa: F811
) -> None:
    client, cid = chat_client
    steps = run_page(client, cid, "unsupported", None)["steps"]
    assert steps["controlShown"] is True
    assert "not available" in steps["statusAfter"].lower()
    assert steps["stored"] == []
    # The prompt itself and the tab's cue are as before.
    assert "is requesting permission" in steps["dialog"]
    assert steps["title"].startswith("(Permission needed)")


def test_the_page_asks_for_nothing_without_a_click(
    chat_client: tuple[TestClient, int],  # noqa: F811
) -> None:
    client, cid = chat_client
    steps = run_page(client, cid, "granted", None)["steps"]
    assert steps["onLoad"]["requests"] == 0 and steps["beforeOptIn"]["requests"] == 0
    # Only the click asks, once, and a browser that does not allow it opts nothing in.
    assert steps["afterClick"]["requests"] == 1
    assert steps["stored"] == [] and steps["hiddenOne"]["created"] == 0
