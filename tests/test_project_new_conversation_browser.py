"""New conversation on a project page, in a real browser on the real clock.

A headless Chromium opens the real project page as the application renders it (personal
mode, SQLite). A thin server stands between the browser and the application's test client:
every page, script and style is the application's own, and only the model list
(``GET /conversations/api/models``) is scripted and the conversation the page creates
(``POST /conversations/api/create``) is recorded, so each outcome can be seen without a
live model.

* The button opens a dialogue with the name and the model list the Conversations page
  uses, the default model chosen and the focus on the model; nothing is created yet.
* Creating posts the model that was chosen (not the default), the name and the project.
* Cancel (the button or Escape) creates nothing and returns the focus to the button.
* An empty list, and a list that could not be loaded, are said so in the dialogue and
  nothing can be created.
* At phone width (390 px) the dialogue fits and nothing scrolls sideways, in light and dark.

The page reports on the real clock, so a loaded machine only waits longer. Without a
Chromium the tests are skipped, as the other browser tests are.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.browser_server import BrowserTestServer
from tests.test_preview_renderers import BROWSER, stop_browser
from tests.test_projects_personal import personal  # noqa: F401  (a fixture)

RUN_BUDGET_S = 240

pytestmark = [
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(RUN_BUDGET_S + 60),
]

MODELS = {
    "models": [
        {
            "id": "stub/model-a",
            "name": "Model A",
            "connection_id": "stub",
            "connection_name": "Stub",
        },
        {
            "id": "stub/model-b",
            "name": "Model B",
            "connection_id": "stub",
            "connection_name": "Stub",
        },
    ],
    "default_model": "stub/model-a",
    "mandatory": False,
}
EMPTY = {"models": [], "default_model": None, "mandatory": False}

PROBE = r"""
<script>
(function () {
  const SCENARIO = '__SCENARIO__';
  const out = { errors: [], scenario: SCENARIO };
  window.addEventListener('error', e => {
    if (!String(e.message).startsWith('ResizeObserver loop')) out.errors.push(String(e.message));
  });
  window.addEventListener('unhandledrejection', e => out.errors.push(String(e.reason)));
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
  const send = (path, body) => fetch(path, { method: 'POST', body: JSON.stringify(body) });
  const visible = el => !!el && el.offsetWidth > 0 && el.offsetHeight > 0;
  async function run() {
    try {
      const button = await wait(() => {
        const b = document.getElementById('conversation-new');
        return b && !b.hidden ? b : null;
      }, 60000);
      out.buttonShown = !!button;
      button.focus();
      button.click();
      const modal = document.getElementById('newConversationModal');
      const select = document.getElementById('new-conv-model');
      const create = document.getElementById('new-conv-create');
      const error = document.getElementById('new-conv-error');
      const name = document.getElementById('new-conv-name');
      // Open, and the model list answered (a list, or the dialogue's own message).
      await wait(() => modal.classList.contains('show') && (!create.disabled || !error.hidden), 30000);
      if (!select.disabled) {
        await wait(() => document.activeElement === select, 5000);
      } else {
        await new Promise(r => setTimeout(r, 800));
      }
      out.dialogShown = visible(modal.querySelector('.modal-content'));
      out.theme = document.documentElement.getAttribute('data-bs-theme');
      out.focusId = document.activeElement && document.activeElement.id;
      out.selected = select.value;
      out.options = [...select.options].map(o => o.value);
      out.groups = select.querySelectorAll('optgroup').length;
      out.createDisabled = create.disabled;
      out.errorText = error.hidden ? '' : error.textContent;
      out.hasName = !!name;
      out.viewport = { width: window.innerWidth };
      out.page = {
        scroll: document.documentElement.scrollWidth,
        client: document.documentElement.clientWidth,
      };
      const content = modal.querySelector('.modal-content').getBoundingClientRect();
      out.dialogBox = { left: content.left, right: content.right };
      if (SCENARIO === 'choose') {
        select.value = 'stub/model-b';
        name.value = 'Weekly review';
        await send('/__state', out);
        create.click();
        return;
      }
      if (SCENARIO === 'cancel') {
        modal.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
      } else {
        modal.querySelector('.modal-footer [data-bs-dismiss="modal"]').click();
      }
      await wait(() => !modal.classList.contains('show') && !visible(modal), 10000);
      await wait(() => document.activeElement === button, 5000);
      out.focusReturned = document.activeElement === button;
      out.closed = !modal.classList.contains('show');
      // Submitting a refused dialogue (Enter in the name) must still create nothing.
      if (create.disabled) document.getElementById('new-conv-form').requestSubmit();
      await new Promise(r => setTimeout(r, 500));
    } catch (err) {
      out.errors.push(String(err && err.stack || err));
    }
    await send('/__report', out);
  }
  window.addEventListener('load', () => setTimeout(run, 0));
})();
</script>
"""


class Served:
    """The real application, signed in, behind a small server a browser can open."""

    def __init__(self, client: TestClient, url: str, scenario: str, theme: str) -> None:
        self.reported = threading.Event()
        self.report: dict[str, Any] = {}
        self.state: dict[str, Any] = {}
        self.created: list[dict[str, Any]] = []
        self.created_event = threading.Event()
        self.project_id = 0
        self.url = url
        lock = threading.Lock()
        served = self
        listing: tuple[int, Any] = {
            "failed": (500, "not json"),
            "empty": (200, EMPTY),
        }.get(scenario, (200, MODELS))
        probe = PROBE.replace("__SCENARIO__", scenario)
        head = f"<script>try{{localStorage.setItem('app-theme','{theme}')}}catch(e){{}}</script>"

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
                if self.path == "/__report":
                    served.report = json.loads(body)
                    served.reported.set()
                    self._send(204, b"", "text/plain")
                elif self.path == "/__state":
                    served.state = json.loads(body)
                    self._send(204, b"", "text/plain")
                elif self.path == "/conversations/api/create":
                    served.created.append(json.loads(body))
                    served.created_event.set()
                    self._send(200, json.dumps({"id": 4242}).encode(), "application/json")
                else:
                    self._send(404, b"{}", "application/json")

            def do_GET(self) -> None:  # noqa: N802
                path = self.path.split("?")[0]
                if path == "/conversations/api/models":
                    status, payload = listing
                    text = payload if isinstance(payload, str) else json.dumps(payload)
                    self._send(status, text.encode(), "application/json")
                    return
                if path == "/api/theme":
                    self._send(200, json.dumps({"theme": theme}).encode(), "application/json")
                    return
                if path == "/api/usage/me":
                    self._send(404, b"{}", "application/json")
                    return
                if path.startswith("/chat/"):
                    self._send(200, b"<html><body>chat</body></html>", "text/html")
                    return
                with lock:
                    answer = client.get(self.path, follow_redirects=False)
                kind = answer.headers.get("content-type", "application/octet-stream")
                body = answer.content
                if path == served.url and kind.startswith("text/html"):
                    text = body.decode("utf-8")
                    text = text.replace("<head>", "<head>" + head, 1)
                    text = text.replace("</body>", probe + "</body>", 1)
                    body = text.encode("utf-8")
                self._send(answer.status_code, body, kind)

        self.server = BrowserTestServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = int(self.server.server_address[1])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def run_page(
    client: TestClient, scenario: str, theme: str = "light", size: str = "1400,1000"
) -> Served:
    """Open a project page in a browser; return once the page has reported or created."""
    assert BROWSER is not None
    made = client.post("/projects/api", json={"name": "Garden notes", "description": "Plants."})
    assert made.status_code == 201, made.text
    pid = made.json()["project"]["id"]
    served = Served(client, f"/projects/{pid}", scenario, theme)
    served.project_id = pid
    try:
        with tempfile.TemporaryDirectory(
            prefix="spark-newconv-", ignore_cleanup_errors=True
        ) as profile:
            browser = subprocess.Popen(
                [
                    BROWSER,
                    "--headless",
                    "--disable-gpu",
                    "--no-first-run",
                    "--no-default-browser-check",
                    f"--window-size={size}",
                    f"--user-data-dir={profile}",
                    f"http://127.0.0.1:{served.port}{served.url}",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                if scenario == "choose":
                    finished = served.created_event.wait(RUN_BUDGET_S)
                else:
                    finished = served.reported.wait(RUN_BUDGET_S)
            finally:
                stop_browser(browser)
        assert finished, f"the page did not finish in {RUN_BUDGET_S} s"
        return served
    finally:
        served.close()


def test_the_dialogue_offers_the_models_and_creates_with_the_chosen_one(
    personal: TestClient,  # noqa: F811
) -> None:
    served = run_page(personal, "choose", theme="dark")
    state = served.state
    assert state["errors"] == [] and state["buttonShown"] is True
    assert state["dialogShown"] is True and state["hasName"] is True
    assert state["theme"] == "dark"
    # The Conversations page's list: grouped by connection, the default chosen, focus on it.
    assert state["options"] == ["stub/model-a", "stub/model-b"] and state["groups"] == 1
    assert state["selected"] == "stub/model-a" and state["focusId"] == "new-conv-model"
    assert state["createDisabled"] is False
    assert served.created == [
        {"name": "Weekly review", "model_id": "stub/model-b", "project_id": served.project_id}
    ]


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_cancel_creates_nothing_and_returns_the_focus_at_phone_width(
    personal: TestClient, theme: str  # noqa: F811
) -> None:
    served = run_page(personal, "cancel", theme=theme, size="390,844")
    report = served.report
    assert report["errors"] == [] and report["theme"] == theme
    assert report["dialogShown"] is True and report["focusId"] == "new-conv-model"
    assert report["closed"] is True and report["focusReturned"] is True
    assert served.created == []
    # Nothing scrolls sideways, and the dialogue lies inside the window.
    assert report["page"]["scroll"] <= report["page"]["client"]
    assert report["dialogBox"]["left"] >= 0
    assert report["dialogBox"]["right"] <= report["viewport"]["width"]


def test_an_empty_model_list_is_reported_and_nothing_can_be_created(
    personal: TestClient,  # noqa: F811
) -> None:
    served = run_page(personal, "empty")
    report = served.report
    assert report["errors"] == [] and report["dialogShown"] is True
    assert "No models are available" in report["errorText"]
    assert report["createDisabled"] is True and report["selected"] == ""
    assert report["closed"] is True and report["focusReturned"] is True
    assert served.created == []


def test_a_model_list_that_fails_is_reported_and_nothing_can_be_created(
    personal: TestClient,  # noqa: F811
) -> None:
    served = run_page(personal, "failed")
    report = served.report
    assert report["errors"] == [] and report["dialogShown"] is True
    assert "could not be loaded" in report["errorText"]
    assert report["createDisabled"] is True
    assert served.created == []
