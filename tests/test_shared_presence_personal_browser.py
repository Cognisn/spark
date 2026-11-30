"""Personal mode keeps the chat page as it was: no turn blocks, no typing signal, no dots.

The real ``chat.html`` in a headless Chromium (personal mode, SQLite; the page of
``tests/test_chat_page_browser.py``), served through ``tests/shared_page_helpers.py`` so
every request the page makes is recorded. Typing in the composer sends nothing and shows
nothing, and the history is drawn without turn blocks or sender names.

Without a Chromium the test is skipped, as the other browser tests are.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.shared_page_helpers import Flags, MemberPage, run_pages
from tests.test_chat_page_browser import USER, chat_client  # noqa: F401  (a module fixture)
from tests.test_preview_renderers import BROWSER

RUN_BUDGET_S = 180

pytestmark = [
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(RUN_BUDGET_S + 60),
]

PROBE = r"""
(async () => {
  const p = window.__probe;
  const out = {};
  out.drawn = !!(await p.wait(() =>
    document.getElementById('chat-messages').textContent.includes('Here is your chart.'), 60000));
  const input = document.getElementById('chat-input');
  for (let i = 0; i < 10; i += 1) {
    input.value += 'x';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    await p.sleep(100);
  }
  input.value = '';
  input.dispatchEvent(new Event('input', { bubbles: true }));
  await p.sleep(500);
  const box = document.getElementById('typing-indicator');
  out.indicator = !!box;
  out.shown = !!box && !box.hidden;
  out.turns = document.querySelectorAll('#chat-messages .chat-turn').length;
  out.senders = document.querySelectorAll('#chat-messages [data-sender]').length;
  out.users = p.headers('#chat-messages .chat-message.user');
  await p.report(out);
})();
"""


def test_personal_mode_sends_and_shows_no_typing_and_draws_no_turns(
    chat_client: tuple[TestClient, int],
) -> None:
    client, cid = chat_client
    served = MemberPage(client, USER, cid, PROBE, Flags())
    (report,) = run_pages([served], RUN_BUDGET_S)
    assert report["drawn"] and report["errors"] == [], report
    assert report["indicator"] and not report["shown"], report
    assert report["turns"] == 0 and report["senders"] == 0, report
    assert report["users"] == ["You"], report
    assert [path for path, _ in served.posts if path == "/stream/typing"] == []
