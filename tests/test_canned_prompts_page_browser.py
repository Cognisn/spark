"""The canned prompts page in a real browser (SC13, SC14).

A headless Chromium opens a harness page holding the page's own markup (read from
``templates/canned_prompts.html``) and its script (``static/js/canned_prompts.js``), with
a stand-in for the API: once with a server's answer and once with personal mode's. The
harness reports, per section, the folder tree and prompts it shows and which controls
each row offers, then deletes a folder that holds a prompt: the server's 409 opens the
choice, and choosing to move sends ``contents=move``. The browser is the one
:func:`tests.test_preview_renderers.chromium` finds (``SPARK_TEST_CHROMIUM`` names one).
"""

from __future__ import annotations

import json
import re
import tempfile
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import pytest

from tests.browser_server import BrowserTestServer
from tests.test_budget_banner_browser import _debugger_socket
from tests.test_preview_renderers import chromium, start_browser, stop_browser

WEB = Path(__file__).resolve().parents[1] / "src" / "spark" / "web"
TEMPLATE = WEB / "templates" / "canned_prompts.html"
SCRIPT = WEB / "static" / "js" / "canned_prompts.js"
BROWSER = chromium()
RUN_BUDGET_S = 90
pytestmark = [
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(2 * RUN_BUDGET_S + 60),
]

HOSTILE = '"><img src=x onerror="window.__owned=1">'
LIMITS = {"title": 200, "instructions": 20000, "folder_name": 100, "folder_depth": 3}


def _prompt(ident: int, title: str, section: str, role: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": ident,
        "title": title,
        "instructions": f"The {title} instructions.",
        "folder_id": None,
        "section": section,
        "role": role,
        "can_edit": role in ("owner", "modifier"),
        "can_manage": role == "owner",
    } | extra


def _folder(ident: int, name: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": ident,
        "name": name,
        "parent_id": None,
        "folders": [],
        "prompts": [],
    } | extra


SERVER = {
    "server": True,
    "sharing": True,
    "can_manage_system": False,
    "limits": LIMITS,
    "system": {
        "folders": [_folder(1, "Examples", prompts=[_prompt(11, "Summarise", "system", "reader")])],
        "prompts": [],
    },
    "mine": {
        "folders": [
            _folder(
                2,
                "Reports",
                folders=[
                    _folder(
                        3,
                        "Weekly",
                        parent_id=2,
                        prompts=[_prompt(21, "Friday wrap", "mine", "owner", folder_id=3)],
                    )
                ],
            )
        ],
        "prompts": [
            _prompt(
                22,
                HOSTILE,
                "mine",
                "owner",
                shared={"everyone": "reader", "people": 2},
            )
        ],
    },
    "shared": {
        "owners": [
            {
                "owner_guid": "rita-guid",
                "owner": "Rita",
                "prompts": [
                    _prompt(31, "Team style", "shared", "modifier", owner="Rita"),
                    _prompt(32, "Read me", "shared", "reader", owner="Rita"),
                ],
            }
        ]
    },
}
PERSONAL = {
    "server": False,
    "sharing": False,
    "can_manage_system": True,
    "limits": LIMITS,
    "system": {
        "folders": [_folder(1, "Examples", prompts=[_prompt(11, "Summarise", "system", "owner")])],
        "prompts": [],
    },
    "mine": {"folders": [], "prompts": [_prompt(41, "Drafting", "mine", "owner")]},
    "shared": None,
}

STUBS = """<script>
window.AppToast = { success() {}, danger() {} };
window.__shown = [];
window.bootstrap = { Modal: class {
  static getOrCreateInstance(el) { const m = new this(); m.el = el; return m; }
  show() { window.__shown.push(this.el.id); } hide() {} } };
window.confirm = () => true;
</script>"""

REPORT = """<script>
window.addEventListener('load', async () => {
  await loadPrompts();
  const prompts = root => [...root.querySelectorAll('[data-prompt]')].map(el => ({
    id: Number(el.dataset.prompt),
    folder: el.parentElement.closest('[data-folder]')
      ? Number(el.parentElement.closest('[data-folder]').dataset.folder) : null,
    text: el.textContent.replace(/\\s+/g, ' ').trim(),
    labels: [...el.querySelectorAll('[aria-label]')].map(b => b.getAttribute('aria-label')),
  }));
  const folders = root => [...root.querySelectorAll('[data-folder]')].map(el => ({
    id: Number(el.dataset.folder),
    parent: el.parentElement.closest('[data-folder]')
      ? Number(el.parentElement.closest('[data-folder]').dataset.folder) : null,
    labels: [...el.querySelector('summary').querySelectorAll('[aria-label]')]
      .map(b => b.getAttribute('aria-label')),
  }));
  const section = id => {
    const root = document.getElementById(id);
    return { prompts: prompts(root), folders: folders(root) };
  };
  const out = {
    headings: [...document.querySelectorAll('section h5')].map(h => h.textContent.trim()),
    shared_hidden: document.getElementById('cp-shared-section').classList.contains('d-none'),
    system_actions_hidden: document.getElementById('cp-system-actions').classList.contains('d-none'),
    limits: document.getElementById('cp-limits').textContent,
    owned: !!window.__owned || !!document.querySelector('#cp-mine img'),
    system: section('cp-system'), mine: section('cp-mine'), shared: section('cp-shared'),
    shared_text: document.getElementById('cp-shared').textContent.replace(/\\s+/g, ' ').trim(),
  };
  if (document.querySelector('[data-folder="2"]')) {
    await deleteFolder(2);
    out.delete_dialog = window.__shown.slice();
    out.delete_holds = document.getElementById('cp-folder-delete-holds').textContent;
    await confirmFolderDelete('move');
  }
  await fetch('/report', { method: 'POST', body: JSON.stringify(out) });
});
</script>"""


def _page() -> bytes:
    source = TEMPLATE.read_text(encoding="utf-8")
    content = re.search(r"{% block content %}(.*?){% endblock %}", source, re.DOTALL)
    scripts = re.search(r"{% block scripts %}(.*?){% endblock %}", source, re.DOTALL)
    assert content and scripts
    assert '<script src="/static/js/canned_prompts.js"></script>' in scripts.group(1)
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>prompts</title>'
        f"</head><body>{STUBS}{content.group(1)}{scripts.group(1)}{REPORT}</body></html>"
    ).encode()


class Harness:
    def __init__(self) -> None:
        self.answer: dict[str, Any] = {}
        self.reported = threading.Event()
        self.report: dict[str, Any] = {}
        self.deletes: list[str] = []
        page = _page()
        script = SCRIPT.read_bytes()
        harness = self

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
                    harness.report = json.loads(body)
                    harness.reported.set()
                self._send(204, b"", "text/plain")

            def do_DELETE(self) -> None:
                harness.deletes.append(self.path)
                if "contents=" not in self.path:
                    answer = {"error": "not empty", "prompts": 1, "folders": 1}
                    answer["choices"] = ["move", "delete"]
                    self._send(409, json.dumps(answer).encode(), "application/json")
                    return
                ok = {"status": "ok", "deleted_prompts": []}
                self._send(200, json.dumps(ok).encode(), "application/json")

            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0]
                if path == "/harness":
                    self._send(200, page, "text/html; charset=utf-8")
                elif path == "/static/js/canned_prompts.js":
                    self._send(200, script, "text/javascript")
                elif path == "/api/canned-prompts":
                    self._send(200, json.dumps(harness.answer).encode(), "application/json")
                else:
                    self._send(404, b"", "text/plain")

        self.server = BrowserTestServer(("127.0.0.1", 0), Handler)
        self.port = int(self.server.server_address[1])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def run(self, answer: dict[str, Any]) -> dict[str, Any]:
        self.answer = answer
        self.reported.clear()
        self.deletes = []
        with tempfile.TemporaryDirectory(prefix="spark-prompts-", ignore_cleanup_errors=True) as p:
            profile = Path(p)
            browser = start_browser(["--window-size=1200,900"], "about:blank", profile=profile)
            try:
                with _debugger_socket(profile) as socket:
                    url = f"http://127.0.0.1:{self.port}/harness"
                    socket.send(
                        json.dumps({"id": 1, "method": "Page.navigate", "params": {"url": url}})
                    )
                    finished = self.reported.wait(RUN_BUDGET_S)
            finally:
                stop_browser(browser)
        assert finished, f"the harness did not report in {RUN_BUDGET_S} s"
        return {**self.report, "deletes": list(self.deletes)}

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="module")
def runs() -> Iterator[dict[str, dict[str, Any]]]:
    harness = Harness()
    try:
        yield {"server": harness.run(SERVER), "personal": harness.run(PERSONAL)}
    finally:
        harness.close()


def _labels(rows: list[dict[str, Any]], ident: int) -> list[str]:
    return next(r["labels"] for r in rows if r["id"] == ident)


class TestServer:
    def test_three_sections(self, runs: dict[str, dict[str, Any]]) -> None:
        page = runs["server"]
        assert page["headings"] == ["System", "My Canned Prompts", "Shared"]
        assert page["shared_hidden"] is False and page["system_actions_hidden"] is True
        assert "20,000" in page["limits"] and "3 levels" in page["limits"]

    def test_folders_are_a_tree(self, runs: dict[str, dict[str, Any]]) -> None:
        mine = runs["server"]["mine"]
        assert [(f["id"], f["parent"]) for f in mine["folders"]] == [(2, None), (3, 2)]
        assert {(p["id"], p["folder"]) for p in mine["prompts"]} == {
            (21, 3),
            (22, None),
        }

    def test_system_is_read_only_for_a_user(self, runs: dict[str, dict[str, Any]]) -> None:
        system = runs["server"]["system"]
        assert [(p["id"], p["folder"]) for p in system["prompts"]] == [(11, 1)]
        assert _labels(system["prompts"], 11) == []
        assert system["folders"][0]["labels"] == []

    def test_my_prompts_offer_every_control(self, runs: dict[str, dict[str, Any]]) -> None:
        labels = _labels(runs["server"]["mine"]["prompts"], 21)
        for verb in ("Edit", "Move", "Share", "Transfer", "Delete"):
            assert f"{verb} Friday wrap" in labels, labels
        hostile = next(p for p in runs["server"]["mine"]["prompts"] if p["id"] == 22)
        assert "Shared with everyone (read-only) and 2 people" in hostile["text"]
        assert runs["server"]["owned"] is False  # titles are escaped
        assert f"Edit {HOSTILE}" in hostile["labels"]
        folder = runs["server"]["mine"]["folders"][0]["labels"]
        for verb in ("New folder in", "New prompt in", "Rename", "Move", "Delete"):
            assert f"{verb} Reports" in folder, folder
        deepest = runs["server"]["mine"]["folders"][1]["labels"]
        assert "New folder in Weekly" in deepest  # level 2 of 3

    def test_shared_prompts_by_owner_with_their_role(self, runs: dict[str, dict[str, Any]]) -> None:
        shared = runs["server"]["shared"]["prompts"]
        assert "From Rita" in runs["server"]["shared_text"]
        assert _labels(shared, 31) == ["Edit Team style"]
        assert _labels(shared, 32) == []
        assert "Modifier" in shared[0]["text"] and "Read-only" in shared[1]["text"]

    def test_deleting_a_folder_that_holds_prompts_asks_first(
        self, runs: dict[str, dict[str, Any]]
    ) -> None:
        page = runs["server"]
        assert "cpFolderDeleteModal" in page["delete_dialog"]
        assert page["delete_holds"] == "This folder holds 1 prompt and 1 folder."
        assert page["deletes"] == [
            "/api/canned-prompts/folders/2",
            "/api/canned-prompts/folders/2?contents=move",
        ]


class TestPersonal:
    def test_no_shared_section_and_no_sharing(self, runs: dict[str, dict[str, Any]]) -> None:
        page = runs["personal"]
        assert page["shared_hidden"] is True
        labels = _labels(page["mine"]["prompts"], 41)
        assert "Share Drafting" not in labels and "Transfer Drafting" not in labels
        assert {"Edit Drafting", "Move Drafting", "Delete Drafting"} <= set(labels)

    def test_the_local_user_manages_system(self, runs: dict[str, dict[str, Any]]) -> None:
        page = runs["personal"]
        assert page["system_actions_hidden"] is False
        assert "Edit Summarise" in _labels(page["system"]["prompts"], 11)
        assert "Rename Examples" in page["system"]["folders"][0]["labels"]
