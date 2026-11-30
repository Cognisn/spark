"""Server mode: two members of a shared conversation, each in a real browser on the real page.

Ada owns a conversation and shares it with Cora (contributor). Each opens the real
``chat.html`` in a headless Chromium of their own (``tests/shared_page_helpers.py``: every
page, script and API answer is the application's, on PostgreSQL with warden; the live view
forwards the application's own live bus).

* Each user message names its sender, "<name> (you)" on the sender's own page, never "You".
* A prompt and every Spark message it produced form one turn block, edged in the sender's
  colour, and only the first Spark message of the turn says "Replying to <name>".
* While Cora types, Ada's page shows typing dots with Cora's name, and they go when Cora
  clears the box; Cora's own page never shows her dots, and the signal carries no text.

The pages report on the real clock, so a loaded machine only waits longer. Without a
Chromium the tests are skipped, as the other browser tests are.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from spark.database import messages as msgdb
from tests.shared_page_helpers import Flags, MemberPage, run_pages
from tests.test_conversation_sharing_web import (  # noqa: F401  (fixtures)
    MODEL,
    Person,
    new_conversation,
    people,
    script,
    share,
)
from tests.test_preview_renderers import BROWSER
from tests.test_user_scoping_web import _call, client, host, server_db  # noqa: F401

RUN_BUDGET_S = 180

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(2 * RUN_BUDGET_S + 120),
]


def _name(client: TestClient, who: Person) -> str:
    info = who.browser.get("/auth/session", headers={"Accept": "application/json"}).json()
    return str(info.get("display_name") or info.get("email") or "")


@pytest.fixture
def conversation(people: dict[str, Person]) -> int:
    """Ada's conversation, shared with Cora, where each of them has sent a message."""
    ada, cora = people["ada"], people["cora"]
    cid = new_conversation(ada)
    assert share(ada, cid, cora, "contributor").json()["status"] == "added"
    for who, text in ((ada, "First from Ada"), (cora, "Then from Cora")):
        sent = who.browser.post(f"/chat/{cid}/api/send", json={"message": text})
        assert sent.status_code == 200, sent.text
    return cid


HISTORY_PROBE = r"""
(async () => {
  const p = window.__probe;
  const out = {};
  out.drawn = !!(await p.wait(() =>
    document.getElementById('chat-messages').textContent.includes('Then from Cora'), 60000));
  await p.sleep(300);
  out.users = p.headers('#chat-messages .chat-message.user');
  out.assistants = p.headers('#chat-messages .chat-message.assistant');
  out.turns = [...document.querySelectorAll('#chat-messages .chat-turn')].map(t => ({
    sender: t.dataset.sender || '',
    edged: [...t.classList].some(c => /^participant-\d$/.test(c)),
    users: t.querySelectorAll('.chat-message.user').length,
    assistants: t.querySelectorAll('.chat-message.assistant').length,
    replying: [...t.querySelectorAll('.chat-message.assistant')].map(
      b => (b.querySelector('.replying-to:not([hidden])') || { textContent: '' }).textContent.replace(/\s+/g, ' ').trim()),
  }));
  await p.report(out);
})();
"""


def _members(people: dict[str, Person]) -> tuple[Person, Person]:
    return people["ada"], people["cora"]


def test_each_member_sees_every_message_named_by_its_sender(
    client: TestClient, people: dict[str, Person], conversation: int
) -> None:
    ada, cora = _members(people)
    names = {who.guid: _name(client, who) for who in (ada, cora)}
    flags = Flags()
    reports = run_pages(
        [
            MemberPage(who.browser, who.guid, conversation, HISTORY_PROBE, flags)
            for who in (ada, cora)
        ],
        RUN_BUDGET_S,
    )
    ada_page, cora_page = reports
    for page in reports:
        assert page["drawn"], page
        assert page["errors"] == [], page["errors"]
    ada_name, cora_name = names[ada.guid], names[cora.guid]
    assert ada_page["users"] == [f"{ada_name} (you)", cora_name], ada_page
    assert cora_page["users"] == [ada_name, f"{cora_name} (you)"], cora_page
    for page in reports:
        assert "You" not in page["users"]


def test_a_conversation_shared_through_its_project_names_each_sender(
    client: TestClient, people: dict[str, Person]
) -> None:
    """Cora reaches Ada's conversation as a member of its project (all conversations),
    not as a member of the conversation."""
    ada, cora = _members(people)
    made = ada.browser.post("/projects/api", json={"name": "Plan"})
    assert made.status_code == 201, made.text
    pid = int(made.json()["project"]["id"])
    added = ada.browser.post(
        f"/projects/api/{pid}/members",
        json={"user_id": cora.warden_id, "role": "contributor", "scope": "all_conversations"},
    )
    assert added.status_code == 200, added.text
    started = ada.browser.post(
        "/conversations/api/create",
        json={"name": "In the plan", "model_id": MODEL, "project_id": pid},
    )
    assert started.status_code == 200, started.text
    cid = int(started.json()["id"])
    assert (
        ada.browser.post(
            f"/chat/{cid}/api/settings", json={"memory_enabled": False, "rag_enabled": False}
        ).status_code
        == 200
    )
    for who, text in ((ada, "First from Ada"), (cora, "Then from Cora")):
        sent = who.browser.post(f"/chat/{cid}/api/send", json={"message": text})
        assert sent.status_code == 200, sent.text
    names = {who.guid: _name(client, who) for who in (ada, cora)}
    flags = Flags()
    reports = run_pages(
        [MemberPage(who.browser, who.guid, cid, HISTORY_PROBE, flags) for who in (ada, cora)],
        RUN_BUDGET_S,
    )
    ada_page, cora_page = reports
    for page in reports:
        assert page["drawn"] and page["errors"] == [], page
    ada_name, cora_name = names[ada.guid], names[cora.guid]
    assert ada_page["users"] == [f"{ada_name} (you)", cora_name], ada_page
    assert cora_page["users"] == [ada_name, f"{cora_name} (you)"], cora_page


LIVE_SENDER_PROBE = r"""
(async () => {
  const p = window.__probe;
  const out = {};
  out.drawn = !!(await p.wait(() =>
    document.getElementById('chat-messages').textContent.includes('Then from Cora'), 60000));
  await p.waitFlag('watching', 60000);
  const input = document.getElementById('chat-input');
  input.value = 'Live from Cora';
  document.getElementById('chat-form').dispatchEvent(new Event('submit', { cancelable: true }));
  out.answered = !!(await p.wait(() => {
    const bubbles = document.querySelectorAll('#chat-messages .chat-message.assistant');
    return bubbles.length >= 3 && !isRequestInProgress();
  }, 60000));
  await p.sleep(500);
  out.users = p.headers('#chat-messages .chat-message.user');
  out.turns = document.querySelectorAll('#chat-messages .chat-turn').length;
  await p.flag('sent');
  await p.report(out);
})();
"""

LIVE_WATCHER_PROBE = r"""
(async () => {
  const p = window.__probe;
  const out = {};
  out.drawn = !!(await p.wait(() =>
    document.getElementById('chat-messages').textContent.includes('Then from Cora'), 60000));
  await p.flag('watching');
  out.reloaded = !!(await p.wait(() =>
    document.getElementById('chat-messages').textContent.includes('Live from Cora') &&
    document.querySelectorAll('#chat-messages .chat-message.assistant').length >= 3 &&
    !document.getElementById('live-turn'), 60000));
  await p.sleep(500);
  out.users = p.headers('#chat-messages .chat-message.user');
  out.turns = document.querySelectorAll('#chat-messages .chat-turn').length;
  await p.report(out);
})();
"""


def test_a_turn_sent_live_names_its_sender_on_both_pages(
    client: TestClient, people: dict[str, Person], conversation: int
) -> None:
    ada, cora = _members(people)
    names = {who.guid: _name(client, who) for who in (ada, cora)}
    flags = Flags()
    ada_page, cora_page = run_pages(
        [
            MemberPage(ada.browser, ada.guid, conversation, LIVE_WATCHER_PROBE, flags),
            MemberPage(cora.browser, cora.guid, conversation, LIVE_SENDER_PROBE, flags),
        ],
        RUN_BUDGET_S,
    )
    assert cora_page["drawn"] and cora_page["answered"] and cora_page["errors"] == [], cora_page
    assert ada_page["drawn"] and ada_page["reloaded"] and ada_page["errors"] == [], ada_page
    ada_name, cora_name = names[ada.guid], names[cora.guid]
    assert cora_page["users"] == [ada_name, f"{cora_name} (you)", f"{cora_name} (you)"]
    assert ada_page["users"] == [f"{ada_name} (you)", cora_name, cora_name]
    assert cora_page["turns"] == 3 and ada_page["turns"] == 3


def test_a_turn_and_every_spark_message_it_made_are_one_block(
    client: TestClient, people: dict[str, Person]
) -> None:
    ada, cora = _members(people)
    cid = new_conversation(ada)
    assert share(ada, cid, cora, "contributor").json()["status"] == "added"
    # Ada's turn used a tool, so Spark answered her in two messages; Cora's turn in one.
    blocks = [
        {"type": "text", "text": "Let me look that up."},
        {"type": "tool_use", "id": "u1", "name": "get_current_datetime", "input": {}},
    ]
    results = [{"type": "tool_result", "tool_use_id": "u1", "content": "Monday"}]
    rows = [
        ("user", "What day is it?", ada),
        ("assistant", json.dumps(blocks), ada),
        ("user", "[TOOL_RESULTS]" + json.dumps(results), ada),
        ("assistant", "It is Monday.", ada),
        ("user", "And tomorrow?", cora),
        ("assistant", "Tuesday.", cora),
    ]
    for role, content, who in rows:
        _call(client, msgdb.add_message, cid, role, content, 1, who.guid)
    names = {who.guid: _name(client, who) for who in (ada, cora)}
    probe = HISTORY_PROBE.replace("Then from Cora", "Tuesday.")
    flags = Flags()
    reports = run_pages(
        [MemberPage(who.browser, who.guid, cid, probe, flags) for who in (ada, cora)],
        RUN_BUDGET_S,
    )
    for page in reports:
        assert page["drawn"] and page["errors"] == [], page
        turns: list[dict[str, Any]] = page["turns"]
        assert [t["sender"] for t in turns] == [ada.guid, cora.guid], page
        assert all(t["edged"] for t in turns), page
        assert [(t["users"], t["assistants"]) for t in turns] == [(1, 2), (1, 1)], page
        ada_name, cora_name = names[ada.guid], names[cora.guid]
        assert turns[0]["replying"] == [f"Replying to {ada_name}", ""], page
        assert turns[1]["replying"] == [f"Replying to {cora_name}"], page


# Ada watches; Cora types for a while, clears the box, types a little more and goes quiet.
# Each page records its typing indicator every 100 ms on the shared clock.
TRACE = r"""
  const trace = [];
  const box = document.getElementById('typing-indicator');
  const tick = setInterval(() => trace.push({
    t: Date.now(), shown: !!box && !box.hidden,
    text: box ? box.textContent.replace(/\s+/g, ' ').trim() : '' }), 100);
"""

TYPING_WATCHER_PROBE = (
    r"""
(async () => {
  const p = window.__probe;
  const out = {};
  out.drawn = !!(await p.wait(() =>
    document.getElementById('chat-messages').textContent.includes('Then from Cora'), 60000));
"""
    + TRACE
    + r"""
  await p.flag('watching');
  out.done = await p.waitFlag('quiet', 90000);
  await p.sleep(9000);
  clearInterval(tick);
  out.trace = trace;
  await p.report(out);
})();
"""
)

TYPING_SENDER_PROBE = (
    r"""
(async () => {
  const p = window.__probe;
  const out = { phases: {} };
  out.drawn = !!(await p.wait(() =>
    document.getElementById('chat-messages').textContent.includes('Then from Cora'), 60000));
"""
    + TRACE
    + r"""
  await p.waitFlag('watching', 60000);
  const input = document.getElementById('chat-input');
  const type = async (ms) => {
    const end = Date.now() + ms;
    while (Date.now() < end) {
      input.value += 'x';
      input.dispatchEvent(new Event('input', { bubbles: true }));
      await p.sleep(120);
    }
  };
  out.phases.typing = Date.now();
  await type(7000);
  out.phases.typed = Date.now();
  await p.sleep(1000);
  input.value = '';
  input.dispatchEvent(new Event('input', { bubbles: true }));
  out.phases.cleared = Date.now();
  await p.sleep(2500);
  out.phases.again = Date.now();
  await type(800);
  out.phases.quiet = Date.now();
  await p.flag('quiet');
  await p.sleep(9000);
  clearInterval(tick);
  out.trace = trace;
  await p.report(out);
})();
"""
)


def _shown_between(trace: list[dict[str, Any]], start: float, end: float) -> list[bool]:
    return [entry["shown"] for entry in trace if start <= entry["t"] <= end]


def test_typing_dots_show_the_typist_to_the_others_and_go_when_they_stop(
    client: TestClient, people: dict[str, Person], conversation: int
) -> None:
    ada, cora = _members(people)
    cora_name = _name(client, cora)
    flags = Flags()
    ada_served = MemberPage(ada.browser, ada.guid, conversation, TYPING_WATCHER_PROBE, flags)
    cora_served = MemberPage(cora.browser, cora.guid, conversation, TYPING_SENDER_PROBE, flags)
    ada_page, cora_page = run_pages([ada_served, cora_served], RUN_BUDGET_S)
    for page in (ada_page, cora_page):
        assert page["drawn"] and page["errors"] == [], page
    phases = cora_page["phases"]
    trace = ada_page["trace"]

    # Ada sees Cora's name with the dots while Cora types
    typing_seen = [e for e in trace if phases["typing"] <= e["t"] <= phases["typed"] and e["shown"]]
    assert typing_seen, trace
    assert all(e["text"] == f"{cora_name} is typing" for e in typing_seen)
    assert all(_shown_between(trace, phases["typing"] + 1500, phases["typed"])), trace
    # Clearing the box takes them away at once (well before the quiet expiry)
    assert not any(_shown_between(trace, phases["cleared"] + 1500, phases["again"])), trace
    # Typing again shows them; going quiet lets them go after a few seconds
    assert any(_shown_between(trace, phases["again"], phases["quiet"] + 1500)), trace
    assert not any(_shown_between(trace, phases["quiet"] + 8500, phases["quiet"] + 9000)), trace

    # Cora never sees her own dots
    assert not any(e["shown"] for e in cora_page["trace"]), cora_page["trace"]

    # Throttled: at most one signal every three seconds while she types, never the text
    signals = [body for path, body in cora_served.posts if path == "/stream/typing"]
    assert all(set(body) <= {"conversation_id", "typing"} for body in signals), signals
    on = [body for body in signals if body.get("typing")]
    assert 2 <= len(on) <= 5, signals  # 7 s, then 0.8 s: at most 3 + 1 (+1 of slack)
    assert {"conversation_id": conversation, "typing": False} in signals
    assert [path for path, _ in ada_served.posts if path == "/stream/typing"] == []
