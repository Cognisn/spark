"""The skills page's three sections in a real browser (SC6 to SC9).

A headless Chromium opens a harness page holding the skills page's own markup and script
(read from ``templates/skills.html``) and a stand-in for ``/skills/api/list``, once with
a server's answer and once with personal mode's. The harness reports, per section, which
skills it shows and which controls each row offers. The browser is the one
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

TEMPLATE = (
    Path(__file__).resolve().parents[1] / "src" / "spark" / "web" / "templates" / "skills.html"
)
BROWSER = chromium()
RUN_BUDGET_S = 90
pytestmark = [
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(2 * RUN_BUDGET_S + 60),
]


def _skill(name: str, section: str, **extra: Any) -> dict[str, Any]:
    return {
        "name": name,
        "description": f"The {name} skill.",
        "source": "bundled" if section == "system" else "user",
        "valid": True,
        "error": None,
        "enabled": True,
        "instance_enabled": True,
        "section": section,
        "id": None,
        "role": None,
        "offered": True,
        "note": None,
        "can_edit": False,
    } | extra


SERVER = {
    "server": True,
    "sharing": True,
    "can_author": True,
    "can_switch_builtin": False,
    "setting": "skills.disabled_builtin",
    "switched_off": ["projects"],
    "skills": [
        _skill("charts", "system"),
        _skill("projects", "system", instance_enabled=False),
        _skill(
            "ada-notes",
            "mine",
            id=7,
            role="owner",
            can_edit=True,
            shared={"everyone": "reader", "people": 2},
        ),
        _skill("team-style", "shared", id=8, role="modifier", can_edit=True, owner="Rita"),
        _skill(
            "ada-notes",
            "shared",
            id=9,
            role="reader",
            owner="Sam",
            offered=False,
            note="Not offered: another skill you can see has this name",
        ),
    ],
}
PERSONAL = {
    "server": False,
    "sharing": False,
    "can_author": True,
    "can_switch_builtin": True,
    "setting": "skills.disabled_builtin",
    "switched_off": [],
    "skills": [
        _skill("charts", "system"),
        _skill("pdf-filler", "mine", id="pdf-filler", role="owner", can_edit=True),
    ],
}

STUBS = """<script>
window.AppToast = { success() {}, danger() {} };
window.bootstrap = { Modal: class { static getOrCreateInstance() { return new this(); } show() {} hide() {} } };
</script>"""

REPORT = """<script>
window.addEventListener('load', async () => {
  await loadSkills();
  const rows = id => [...document.querySelectorAll(`#${id} [data-skill]`)].map(el => ({
    key: el.dataset.skill,
    text: el.textContent.replace(/\\s+/g, ' ').trim(),
    labels: [...el.querySelectorAll('[aria-label]')].map(b => b.getAttribute('aria-label')),
    toggle_disabled: el.querySelector('input.form-check-input').disabled,
  }));
  const out = {
    headings: [...document.querySelectorAll('section h5')].map(h => h.textContent.trim()),
    shared_hidden: document.getElementById('skills-shared-section').classList.contains('d-none'),
    import_hidden: document.getElementById('skills-import').classList.contains('d-none'),
    system: rows('skills-system'), mine: rows('skills-mine'), shared: rows('skills-shared'),
  };
  await fetch('/report', { method: 'POST', body: JSON.stringify(out) });
});
</script>"""


def _page() -> bytes:
    source = TEMPLATE.read_text(encoding="utf-8")
    content = re.search(r"{% block content %}(.*?){% endblock %}", source, re.DOTALL)
    script = re.search(r"{% block scripts %}(.*?){% endblock %}", source, re.DOTALL)
    assert content and script
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>skills</title>'
        f"</head><body>{STUBS}{content.group(1)}{script.group(1)}{REPORT}</body></html>"
    ).encode()


class Harness:
    def __init__(self) -> None:
        self.answer: dict[str, Any] = {}
        self.reported = threading.Event()
        self.report: dict[str, Any] = {}
        page = _page()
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

            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0]
                if path == "/harness":
                    self._send(200, page, "text/html; charset=utf-8")
                elif path == "/skills/api/list":
                    self._send(200, json.dumps(harness.answer).encode(), "application/json")
                else:
                    self._send(404, b"", "text/plain")

        self.server = BrowserTestServer(("127.0.0.1", 0), Handler)
        self.port = int(self.server.server_address[1])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def run(self, answer: dict[str, Any]) -> dict[str, Any]:
        self.answer = answer
        self.reported.clear()
        with tempfile.TemporaryDirectory(prefix="spark-skills-", ignore_cleanup_errors=True) as p:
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
        return self.report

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


def _keys(rows: list[dict[str, Any]]) -> list[str]:
    return [r["key"] for r in rows]


class TestServer:
    def test_three_sections(self, runs: dict[str, dict[str, Any]]) -> None:
        page = runs["server"]
        assert page["headings"] == [
            "System Provided Skills",
            "My Skills",
            "Shared Skills",
        ]
        assert page["shared_hidden"] is False and page["import_hidden"] is False
        assert _keys(page["system"]) == ["name:charts", "name:projects"]
        assert _keys(page["mine"]) == ["id:7"]
        assert _keys(page["shared"]) == ["id:8", "id:9"]

    def test_system_skills_show_their_state_without_the_administrators_switch(
        self, runs: dict[str, dict[str, Any]]
    ) -> None:
        charts, projects = runs["server"]["system"]
        assert "Built in" in charts["text"]
        assert "Switched off for everyone" in projects["text"]
        assert not any(label.startswith("Offer ") for label in projects["labels"])
        assert not any(label.startswith(("Delete", "Edit", "Share")) for label in charts["labels"])

    def test_my_skills_offer_share_transfer_edit_and_delete(
        self, runs: dict[str, dict[str, Any]]
    ) -> None:
        (mine,) = runs["server"]["mine"]
        for verb in ("Use", "Download", "Edit", "Share", "Transfer", "Delete"):
            assert f"{verb} ada-notes" in mine["labels"], mine["labels"]
        assert "Shared with everyone (read-only) and 2 people" in mine["text"]

    def test_shared_skills_show_owner_role_and_edit_for_a_modifier_only(
        self, runs: dict[str, dict[str, Any]]
    ) -> None:
        modifier, shadowed = runs["server"]["shared"]
        assert "Modifier, from Rita" in modifier["text"]
        assert "Edit team-style" in modifier["labels"]
        assert not any(
            label.startswith(("Share", "Transfer", "Delete")) for label in modifier["labels"]
        )
        assert "Read-only, from Sam" in shadowed["text"]
        assert "Not offered" in shadowed["text"] and shadowed["toggle_disabled"] is True
        assert "Edit ada-notes" not in shadowed["labels"]


class TestPersonal:
    def test_no_shared_section_and_no_sharing(self, runs: dict[str, dict[str, Any]]) -> None:
        page = runs["personal"]
        assert page["shared_hidden"] is True
        (mine,) = page["mine"]
        assert "Share pdf-filler" not in mine["labels"]
        assert "Transfer pdf-filler" not in mine["labels"]
        assert {"Edit pdf-filler", "Delete pdf-filler"} <= set(mine["labels"])
        (charts,) = page["system"]
        assert "Offer charts on this instance" in charts["labels"]  # an administrator
