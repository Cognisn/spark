"""A real browser on the real chat page of a shared conversation, one page per member.

Each member's page is served by a thin server of its own that forwards every request to
that member's signed-in test client (server mode, PostgreSQL), so every page, script,
style and API answer is the application's own. The conversation's live view
(``GET /stream/conversation``) is the one thing the server answers itself, because the test
client waits for a whole answer and an event stream never ends: it subscribes the member to
the application's own live bus and forwards what arrives, after the ``ready`` the real route
sends.

The page is given a script (``probe``) that runs once the page has loaded and reports what
it found to ``POST /__report``. Pages coordinate through flags any of them may set
(``POST /__flag/<name>``) and wait for (``GET /__flag/<name>`` answers 200 once set).
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from fastapi.testclient import TestClient

from spark.web.live import Subscription, bus_for
from tests.test_preview_renderers import BROWSER, stop_browser

# Helpers every probe can use: wait(check, ms), flag(name), waitFlag(name, ms), report(out).
PROBE_HEAD = r"""
<script>
window.__probe = (function () {
  const errors = [];
  window.addEventListener('error', e => {
    if (!String(e.message).startsWith('ResizeObserver loop')) errors.push(String(e.message));
  });
  window.addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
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
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  async function flag(name) { await fetch('/__flag/' + name, { method: 'POST', body: '' }); }
  async function waitFlag(name, ms) {
    const start = Date.now();
    while (Date.now() - start < ms) {
      const resp = await fetch('/__flag/' + name);
      if (resp.status === 200) return true;
      await sleep(100);
    }
    return false;
  }
  async function report(out) {
    out.errors = (out.errors || []).concat(errors);
    await fetch('/__report', { method: 'POST', body: JSON.stringify(out) });
  }
  function headers(selector) {
    return [...document.querySelectorAll(selector)].map(el => {
      const header = el.querySelector('.message-header');
      if (!header) return null;
      const name = el.classList.contains('user') && header.querySelector('.participant-name');
      return (name || header).textContent.replace(/\s+/g, ' ').trim();
    });
  }
  return { wait, sleep, flag, waitFlag, report, headers };
})();
</script>
"""


class Flags:
    """Flags shared by the pages of one test."""

    def __init__(self) -> None:
        self._set: set[str] = set()
        self._lock = threading.Lock()

    def set(self, name: str) -> None:
        with self._lock:
            self._set.add(name)

    def has(self, name: str) -> bool:
        with self._lock:
            return name in self._set


class _Server(ThreadingHTTPServer):
    # A browser opens a burst of connections as the page starts (see test_chat_page_browser).
    request_queue_size = 128


def _live_view(
    handler: BaseHTTPRequestHandler,
    client: TestClient,
    conversation_id: int,
    guid: str,
    closing: threading.Event,
) -> None:
    """The member's live view: ``ready``, then what the app's live bus brings them."""
    portal: Any = client.portal  # type: ignore[attr-defined]
    bus = bus_for(client.app)

    async def subscribe() -> Subscription:
        sub = bus.subscribe(conversation_id, guid)
        # The page is told it is ready only once the replica listens, so it misses nothing.
        for _ in range(300):
            if bus.connection() is not None:
                break
            await asyncio.sleep(0.05)
        return sub

    sub: Subscription = portal.call(subscribe)

    async def take() -> dict[str, Any] | None:
        try:
            return await asyncio.wait_for(sub.queue.get(), 0.4)
        except TimeoutError:
            return None

    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Cache-Control", "no-cache")
    handler.end_headers()
    try:
        ready = json.dumps({"turn": None, "me": guid})
        handler.wfile.write(f"retry: 600000\n\nevent: ready\ndata: {ready}\n\n".encode())
        handler.wfile.flush()
        while not closing.is_set():
            item = portal.call(take)
            if item is None:
                handler.wfile.write(b": quiet\n\n")
            elif Subscription.is_listening(item) is None:
                data = json.dumps(item["data"])
                handler.wfile.write(f"event: {item['event']}\ndata: {data}\n\n".encode())
            handler.wfile.flush()
    except OSError:
        pass
    finally:

        async def leave() -> None:
            bus.unsubscribe(sub)

        try:
            portal.call(leave)
        except Exception:  # noqa: BLE001 - the app may already be closing
            pass


class MemberPage:
    """One member's chat page, served from the member's own signed-in client."""

    def __init__(
        self,
        client: TestClient,
        guid: str,
        conversation_id: int,
        probe: str,
        flags: Flags,
        *,
        live: bool = True,
    ) -> None:
        self.reported = threading.Event()
        self.report: dict[str, Any] = {}
        self.posts: list[tuple[str, dict[str, Any]]] = []
        self.closing = threading.Event()
        self.url = f"/chat/{conversation_id}"
        served = self
        lock = threading.Lock()
        script = PROBE_HEAD + "<script>\n" + probe + "\n</script>\n"

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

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
                path = self.path.split("?")[0]
                if path == "/__report":
                    served.report = json.loads(body)
                    served.reported.set()
                    self._send(204, b"", "text/plain")
                    return
                if path.startswith("/__flag/"):
                    flags.set(path.removeprefix("/__flag/"))
                    self._send(204, b"", "text/plain")
                    return
                headers = {
                    k: v
                    for k, v in self.headers.items()
                    if k.lower() in ("content-type", "accept", "x-csrf-token")
                }
                try:
                    sent = json.loads(body) if body else {}
                except ValueError:
                    sent = {}
                served.posts.append((path, sent))
                with lock:
                    answer = client.post(self.path, content=body, headers=headers)
                self._send(
                    answer.status_code,
                    answer.content,
                    answer.headers.get("content-type", "application/json"),
                )

            def do_GET(self) -> None:  # noqa: N802
                path = self.path.split("?")[0]
                if path.startswith("/__flag/"):
                    found = flags.has(path.removeprefix("/__flag/"))
                    self._send(200 if found else 404, b"", "text/plain")
                    return
                if path == "/stream/conversation":
                    if live:
                        _live_view(self, client, conversation_id, guid, served.closing)
                    else:
                        self._send(404, b"{}", "application/json")
                    return
                with lock:
                    answer = client.get(self.path, follow_redirects=False)
                kind = answer.headers.get("content-type", "application/octet-stream")
                body = answer.content
                if path == served.url and kind.startswith("text/html"):
                    text = body.decode("utf-8").replace("</body>", script + "</body>", 1)
                    body = text.encode("utf-8")
                self._send(answer.status_code, body, kind)

        self.server = _Server(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = int(self.server.server_address[1])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.closing.set()
        self.server.shutdown()
        self.server.server_close()


def run_pages(pages: list[MemberPage], budget_s: float) -> list[dict[str, Any]]:
    """Open every page in a headless Chromium of its own, together, and return each
    page's report (in the order given) once all have reported."""
    assert BROWSER is not None
    browsers: list[subprocess.Popen[bytes]] = []
    profiles: list[tempfile.TemporaryDirectory[str]] = []
    try:
        for page in pages:
            profile = tempfile.TemporaryDirectory(
                prefix="spark-shared-", ignore_cleanup_errors=True
            )
            profiles.append(profile)
            browsers.append(
                subprocess.Popen(
                    [
                        BROWSER,
                        "--headless",
                        "--disable-gpu",
                        "--no-first-run",
                        "--no-default-browser-check",
                        "--window-size=1280,900",
                        f"--user-data-dir={profile.name}",
                        f"http://127.0.0.1:{page.port}{page.url}",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            )
        for page in pages:
            assert page.reported.wait(budget_s), f"a page did not report in {budget_s} s"
        return [page.report for page in pages]
    finally:
        for browser in browsers:
            stop_browser(browser)
        for page in pages:
            page.close()
        for profile in profiles:
            profile.cleanup()
