"""The chat page sends its message in a POST body and reads the event stream itself.

Under Node, the real ``static/js/sse-client.js`` is driven through a fake ``fetch``
(:mod:`tests.frontend_stream_js`), with every page function it calls replaced by a
recorder, so each test sees exactly which handlers an event reached:

* the message goes to ``POST /stream/chat`` as JSON, with its attachments, and no request
  URL ever carries it;
* the stream parser takes events split mid-line and mid-CRLF, two events in one chunk,
  multi-line data, comments and a final event without a blank line, and the page makes
  the same calls as when every event arrives whole;
* every event the page handles reaches the handler it always reached;
* an answer that is not a stream says why: Spark's own JSON error text for 400, 403,
  409 and 413 (a message over the size limit), the status for a refusal from something in front of Spark, and "Connection lost."
  only when a stream that started breaks;
* Stop posts ``/stream/cancel`` and aborts the request, and nothing is read after it, nor
  after the turn ends or the page is left (which does not stop the turn).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.frontend_stream_js import FAKE_FETCH

SSE_JS = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "spark"
    / "web"
    / "static"
    / "js"
    / "sse-client.js"
)

MARKER = "QX7-frontend-marker-5d2a"
MESSAGE = f'{MARKER} "quotes" it\'s & ? # = + 100% \nnaïve 東京 \U0001f600'

_HARNESS = (
    r"""
const fs = require('fs');
const vm = require('vm');

globalThis.window = globalThis;
const listeners = {};
globalThis.addEventListener = (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); };
"""
    + FAKE_FETCH
    + r"""
const calls = [];
const record = (name) => (...args) => { calls.push([name, ...args]); };
const els = {};
globalThis.document = {
  getElementById: (id) => (els[id] = els[id] || {
    id: id, innerHTML: '', title: '', textContent: '', attrs: {},
    setAttribute(k, v) { this.attrs[k] = v; },
  }),
};
globalThis.streamingMessageDiv = null;
globalThis.startStreamingMessage = () => { calls.push(['startStreamingMessage']); streamingMessageDiv = {}; };
globalThis.removeStreamingMessage = () => { calls.push(['removeStreamingMessage']); streamingMessageDiv = null; };
globalThis.finaliseStreamingMessage = (text) => { calls.push(['finaliseStreamingMessage', text]); streamingMessageDiv = null; };
for (const name of ['updateStreamingMessage', 'addStreamingReasoning', 'appendStreamingToolStart',
                    'updateStreamingToolComplete', 'sparkShowDialog', 'appendSystemMessage',
                    'showAgentModelApproval', 'appendStreamingAgentStart', 'updateStreamingAgentToolCall',
                    'updateStreamingAgentToolResult', 'updateStreamingAgentComplete', 'appendTextMessage',
                    'finaliseStreamingToolGroup', 'updateTokenDisplay']) {
  globalThis[name] = record(name);
}
const working = { begin: record('working.begin'), end: record('working.end'), compaction: record('working.compaction') };
globalThis.chatWorking = () => working;
globalThis.SparkSharing = { refresh: record('sharing.refresh'), reattach: record('sharing.reattach'),
                            _onEvent: record('sharing.event') };
globalThis.SparkBudget = { show: record('budget.show') };
globalThis.conversationId = 7;

vm.runInThisContext(fs.readFileSync(process.argv[2], 'utf8'), { filename: process.argv[2] });
const MESSAGE = JSON.parse(process.argv[3]);
const g = (name) => vm.runInThisContext(name);

function reset() {
  calls.length = 0; requests.length = 0; sources.length = 0; answers.length = 0;
  delete globalThis.SparkSession;
}
async function begin(message, ids) {
  reset();
  sendMessageWithSSE(7, message === undefined ? 'hi' : message, ids);
  await settle();
  calls.length = 0;
  return sources[0];
}
const ev = (name, data) => 'event: ' + name + '\ndata: ' + JSON.stringify(data) + '\n\n';

// The events of one turn, the text that carries them, and the same text in awkward pieces.
const TURN = [
  ['status', { status: 'processing', stream_id: 's1' }],
  ['reasoning', { text: 'Weighing it.' }],
  ['response', { content: 'Hel', final: false }],
  ['response', { content: 'lo', final: false }],
  ['tool_start', { tool_name: 'web_search', params: { q: 'x' }, tool_use_id: 't1' }],
  ['tool_complete', { tool_use_id: 't1', tool_name: 'web_search', result: 'r', status: 'success' }],
  ['response', { content: 'Line one\nline two & more', final: true, usage: { input_tokens: 3, output_tokens: 4 } }],
];
const AWKWARD = [
  'event: status\r\ndata: {"status": "processing", "str',              // split mid-line
  'eam_id": "s1"}\r',                                                     // split mid-CRLF
  '\n\r\n: a comment line\n\nevent: reason',
  'ing\r',                                                                // CRLF split inside an event
  '\ndata: {"text": "Weighing it."}\n\nevent: response\ndata: {"content": "Hel", "final": false}\n\n'
    + 'event: response\ndata: {"content": "lo", "final": false}\n\n',     // two events in one chunk
  'event: tool_start\ndata: {"tool_name": "web_search",\ndata: "params": {"q": "x"}, "tool_use_id": "t1"}\n\n',
  'id: 4\nretry: 1000\nevent: tool_complete\ndata: ' + JSON.stringify(TURN[5][1]) + '\n',
  '\n',
  'event: response\ndata: ' + JSON.stringify(TURN[6][1]) + '\n\nevent: complete\ndata: {"status": "ok"}',  // no blank line
];

(async () => {
  const out = {};

  // The request: a POST with the message in its JSON body, never in a URL
  let s = await begin(MESSAGE, [3, 5]);
  const chat = requests.find((r) => r.url === '/stream/chat');
  out.request = { method: chat.method, contentType: chat.headers['content-type'],
                  accept: chat.headers['accept'], body: JSON.parse(chat.body) };
  s.end();
  await settle();
  out.urls = requests.map((r) => r.url);

  // Whole events, then the same turn in awkward chunks
  s = await begin();
  for (const [name, data] of TURN) s.push(ev(name, data));
  s.push(ev('complete', { status: 'ok' }));
  await settle();
  out.whole = calls.slice();
  out.wholeStreamIdSeen = calls.length > 0;
  s = await begin();
  for (const piece of AWKWARD) { s.push(piece); await settle(); }
  out.streamIdMidTurn = g('currentStreamId');
  s.end();
  await settle();
  out.awkward = calls.slice();
  out.awkwardAborted = s.aborted;
  out.inProgressAfter = isRequestInProgress();

  // Nothing is read once the turn has ended, even from the same chunk
  s = await begin();
  s.push(ev('complete', { status: 'ok' }) + ev('response', { content: 'late', final: false }));
  await settle();
  s.push(ev('response', { content: 'later', final: false }));
  await settle();
  out.afterComplete = calls.slice();

  // Every event the page handles reaches its handler
  s = await begin();
  const every = [
    ['permission_request', { request_id: 'p1', tool_name: 'run', params: { a: 1 } }],
    ['compaction_status', { status: 'start' }],
    ['compaction_status', { status: 'complete', original_tokens: 10, new_tokens: 5, messages_rolled_up: 2 }],
    ['progress', { iteration: 1 }],
    ['agent_model_approval', { request_id: 'm1', agent_name: 'Scout' }],
    ['agent_start', { agent_name: 'Scout', agent_id: 'a1', task: 'look', model_id: 'm' }],
    ['agent_tool_call', { agent_id: 'a1', tool_name: 'web_search', params: {} }],
    ['agent_tool_result', { agent_id: 'a1', tool_name: 'web_search', result: 'r', status: 'success' }],
    ['agent_complete', { agent_id: 'a1', agent_name: 'Scout', status: 'completed', result: 'done' }],
    ['response', { content: 'x', final: true, budget: { state: 'warning' } }],
    ['cancelled', { reason: 'user' }],
    ['unknown_kind', { a: 1 }],
  ];
  for (const [name, data] of every) await s.emit(name, data);
  out.every = calls.slice();
  out.permission = { request: g('pendingPermissionRequestId'),
                     message: els['permission-message'].textContent,
                     details: els['permission-details'].textContent };
  await s.emit('complete', { status: 'ok' });

  for (const [name, data] of [['removed', {}],
                              ['budget_exceeded', { message: 'Credits used.' }],
                              ['error', { message: 'The turn failed.' }],
                              ['error', { message: 'Spark has been updated. Reload the page.', reload: true }]]) {
    s = await begin();
    await s.emit('status', { status: 'processing', stream_id: 's2' });
    calls.length = 0;
    await s.emit(name, data);
    out['end_' + name + (data.reload ? '_reload' : '')] = { calls: calls.slice(), aborted: s.aborted,
                                                           inProgress: isRequestInProgress() };
  }

  // Answers that are not a stream
  const refusals = {
    bad: { status: 400, type: 'application/json', body: JSON.stringify({ error: 'conversation_id is missing.' }) },
    role: { status: 403, type: 'application/json', body: JSON.stringify({ error: 'You have read-only access.' }) },
    csrf: { status: 403, type: 'application/json', body: JSON.stringify({ detail: 'Request refused: the CSRF token is missing.' }) },
    busy: { status: 409, type: 'application/json', body: JSON.stringify({ error: "Waiting for Ada's turn to finish", holder: {} }) },
    missing: { status: 404, type: 'application/json', body: JSON.stringify({ error: 'Attached file not found' }) },
    tooLarge: { status: 413, type: 'application/json', body: JSON.stringify({ error: 'The message is too large. The limit is 1024 KB.' }) },
    firewall: { status: 403, type: 'text/html', body: '<html><body>403 Forbidden</body></html>' },
    tooLong: { status: 414, type: 'text/html', body: '<html>URI too long</html>' },
    gateway: { status: 502, type: 'text/plain', body: 'Bad gateway' },
    notStream: { status: 200, type: 'text/html', body: '<html>a sign-in page</html>' },
    offline: { throws: true },
  };
  for (const [key, answer] of Object.entries(refusals)) {
    reset();
    answers.push(answer);
    sendMessageWithSSE(7, 'hi');
    await settle();
    out['refused_' + key] = { calls: calls.filter((c) => c[0] !== 'startStreamingMessage' && c[0] !== 'working.begin'),
                              inProgress: isRequestInProgress() };
  }

  // A stream that breaks after it started, and one that ends before the turn did
  for (const how of ['fail', 'end']) {
    s = await begin();
    await s.emit('status', { status: 'processing', stream_id: 's3' });
    await s.emit('response', { content: 'Half', final: false });
    calls.length = 0;
    s[how]();
    await settle();
    out['broke_' + how] = calls.slice();
  }

  // Stop: the turn is cancelled on the server, the request aborted, nothing read after
  s = await begin();
  await s.emit('status', { status: 'processing', stream_id: 's4' });
  await s.emit('response', { content: 'Partial', final: false });
  calls.length = 0;
  cancelCurrentRequest();
  await settle();
  s.push(ev('response', { content: 'after stop', final: false }));
  await settle();
  const cancel = requests.find((r) => r.url === '/stream/cancel');
  out.stop = { calls: calls.slice(), aborted: s.aborted, inProgress: isRequestInProgress(),
               cancel: cancel ? { method: cancel.method, body: JSON.parse(cancel.body) } : null };

  // Stop before the session check answered: nothing is ever posted
  reset();
  let release;
  globalThis.SparkSession = { ensure: () => new Promise((r) => { release = r; }) };
  sendMessageWithSSE(7, MESSAGE);
  cancelCurrentRequest();
  release(true);
  await settle();
  out.stopBeforeReady = requests.map((r) => r.url);

  // A second send while one streams: the first is stopped and stops being read
  s = await begin();
  await s.emit('status', { status: 'processing', stream_id: 's5' });
  sendMessageWithSSE(7, 'again');
  await settle();
  calls.length = 0;
  s.push(ev('response', { content: 'old stream', final: false }));
  await settle();
  out.secondSend = { firstAborted: s.aborted, streams: sources.length, calls: calls.slice() };
  sources[1].end();
  await settle();

  // Leaving the page stops reading without stopping the turn
  s = await begin();
  await s.emit('status', { status: 'processing', stream_id: 's6' });
  calls.length = 0;
  requests.length = 0;
  (listeners.pagehide || []).forEach((fn) => fn({ persisted: false }));
  await settle();
  s.push(ev('response', { content: 'after leaving', final: false }));
  await settle();
  out.pagehide = { listeners: (listeners.pagehide || []).length, aborted: s.aborted,
                   urls: requests.map((r) => r.url), calls: calls.slice() };

  // The parser by itself: CR line ends, a BOM, a field without a colon, an empty event
  const parsed = [];
  const parser = createEventStreamParser((name, data) => parsed.push([name, data]));
  for (const piece of ['﻿data: plain\r\rev', 'ent: named\rdata\rdata: two\r\r', 'event: empty\n\n',
                       ':c\ndata:no space\n\ndata: last']) parser.feed(piece);
  parser.end();
  out.parsed = parsed;

  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
"""
)


@pytest.fixture(scope="module")
def seen(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    harness = tmp_path_factory.mktemp("sse") / "harness.js"
    harness.write_text(_HARNESS, encoding="utf-8", newline="\n")
    done = subprocess.run(
        ["node", str(harness), str(SSE_JS), json.dumps(MESSAGE)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    loaded: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
    return loaded


TURN_CALLS = [
    ["addStreamingReasoning", "Weighing it."],
    ["updateStreamingMessage", "Hel"],
    ["updateStreamingMessage", "Hello"],
    ["finaliseStreamingMessage", "Hello"],
    ["appendStreamingToolStart", "web_search", {"q": "x"}, "t1"],
    # The MCP state (signInRequired, mcpStatus) is handed on as a sixth argument; an
    # ordinary tool event has neither, so it arrives empty.
    ["updateStreamingToolComplete", "t1", "web_search", "r", "success", None, {}],
    ["finaliseStreamingMessage", "Line one\nline two & more"],
    ["updateTokenDisplay", 3, 4, None, None],
    ["finaliseStreamingToolGroup"],
    ["working.end"],
]


def _not_sent(text: str) -> list[list[Any]]:
    return [
        ["working.end"],
        ["removeStreamingMessage"],
        ["appendTextMessage", "error", text],
        ["appendSystemMessage", "Your message was not sent."],
        ["sharing.refresh"],
    ]


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
class TestUnderNode:
    def test_the_message_is_posted_as_json_with_its_attachments(self, seen: dict[str, Any]) -> None:
        assert seen["request"] == {
            "method": "POST",
            "contentType": "application/json",
            "accept": "text/event-stream",
            "body": {"conversation_id": 7, "message": MESSAGE, "attachments": [3, 5]},
        }

    def test_no_request_url_carries_the_message(self, seen: dict[str, Any]) -> None:
        assert seen["urls"] and all(url == "/stream/chat" for url in seen["urls"])
        assert all(MARKER not in url for url in seen["urls"] + seen["stopBeforeReady"])

    def test_whole_events_reach_the_same_handlers_as_always(self, seen: dict[str, Any]) -> None:
        # null fields: JSON.stringify writes undefined arguments as null
        assert seen["whole"] == TURN_CALLS

    def test_awkward_chunks_make_exactly_the_same_calls(self, seen: dict[str, Any]) -> None:
        assert seen["awkward"] == seen["whole"]
        assert seen["streamIdMidTurn"] == "s1"

    def test_the_stream_is_closed_and_not_read_after_the_turn_ends(
        self, seen: dict[str, Any]
    ) -> None:
        assert seen["awkwardAborted"] is True
        assert seen["inProgressAfter"] is False
        assert seen["afterComplete"] == [
            ["finaliseStreamingToolGroup"],
            ["removeStreamingMessage"],
            ["working.end"],
        ]

    def test_every_event_reaches_its_handler(self, seen: dict[str, Any]) -> None:
        names = [c[0] for c in seen["every"]]
        assert names == [
            "sparkShowDialog",
            "working.compaction",
            "appendSystemMessage",
            "working.compaction",
            "appendSystemMessage",
            "showAgentModelApproval",
            "appendStreamingAgentStart",
            "updateStreamingAgentToolCall",
            "updateStreamingAgentToolResult",
            "updateStreamingAgentComplete",
            "finaliseStreamingMessage",
            "budget.show",
            "appendSystemMessage",
        ]
        assert ["sparkShowDialog", "permissionModal"] in seen["every"]
        assert ["appendSystemMessage", "Context compaction in progress..."] in seen["every"]
        assert ["budget.show", {"state": "warning"}] in seen["every"]
        assert ["appendSystemMessage", "Turn cancelled by user."] in seen["every"]
        assert seen["permission"]["request"] == "p1"
        assert (
            seen["permission"]["message"] == 'The tool "run" is requesting permission to execute.'
        )
        assert json.loads(seen["permission"]["details"]) == {"a": 1}

    def test_the_ending_events_close_the_stream(self, seen: dict[str, Any]) -> None:
        removed = seen["end_removed"]
        assert removed["calls"] == [
            ["removeStreamingMessage"],
            ["working.end"],
            ["sharing.event", "removed", {}],
        ]
        budget = seen["end_budget_exceeded"]
        assert budget["calls"][:2] == [
            ["budget.show", {"message": "Credits used."}],
            ["appendTextMessage", "error", "Credits used."],
        ]
        error = seen["end_error"]
        assert error["calls"] == [
            ["appendTextMessage", "error", "The turn failed."],
            ["removeStreamingMessage"],
            ["working.end"],
        ]
        reload = seen["end_error_reload"]
        assert ["appendTextMessage", "error", "Spark has been updated. Reload the page."] in reload[
            "calls"
        ]
        for key in ("end_removed", "end_budget_exceeded", "end_error", "end_error_reload"):
            assert seen[key]["aborted"] is True and seen[key]["inProgress"] is False, key
        assert not any(
            "Connection lost." in json.dumps(seen[k]) for k in seen if k.startswith("end_")
        )

    @pytest.mark.parametrize(
        ("key", "text"),
        [
            ("bad", "conversation_id is missing."),
            ("role", "You have read-only access."),
            ("csrf", "Request refused: the CSRF token is missing."),
            ("busy", "Waiting for Ada's turn to finish"),
            ("missing", "Attached file not found"),
            ("tooLarge", "The message is too large. The limit is 1024 KB."),
        ],
    )
    def test_sparks_own_error_text_is_shown(
        self, seen: dict[str, Any], key: str, text: str
    ) -> None:
        assert seen[f"refused_{key}"] == {"calls": _not_sent(text), "inProgress": False}

    @pytest.mark.parametrize(
        ("key", "status"),
        [("firewall", 403), ("tooLong", 414), ("gateway", 502), ("notStream", 200)],
    )
    def test_a_refusal_from_in_front_of_spark_names_its_status(
        self, seen: dict[str, Any], key: str, status: int
    ) -> None:
        text = f"The request was refused before it reached Spark (HTTP {status})."
        assert seen[f"refused_{key}"] == {"calls": _not_sent(text), "inProgress": False}

    def test_a_send_that_never_reached_spark_says_so(self, seen: dict[str, Any]) -> None:
        text = "The message did not reach Spark. Check the connection and send it again."
        assert seen["refused_offline"] == {"calls": _not_sent(text), "inProgress": False}

    def test_connection_lost_only_for_a_stream_that_broke_after_it_started(
        self, seen: dict[str, Any]
    ) -> None:
        expected = [
            ["appendTextMessage", "error", "Connection lost."],
            ["finaliseStreamingMessage", "Half"],
            ["working.end"],
            ["sharing.reattach"],
        ]
        assert seen["broke_fail"] == expected
        assert seen["broke_end"] == expected
        refused = [seen[k] for k in seen if k.startswith("refused_")]
        assert "Connection lost." not in json.dumps(refused)

    def test_stop_cancels_the_turn_aborts_the_request_and_reads_nothing_more(
        self, seen: dict[str, Any]
    ) -> None:
        stop = seen["stop"]
        assert stop["cancel"] == {
            "method": "POST",
            "body": {"stream_id": "s4", "conversation_id": 7},
        }
        assert stop["aborted"] is True and stop["inProgress"] is False
        # As before: the stream is closed first, which forgets the text so far.
        assert stop["calls"] == [
            ["working.end"],
            ["finaliseStreamingToolGroup"],
            ["finaliseStreamingMessage", "_Request cancelled._"],
        ]

    def test_stop_before_the_session_check_posts_nothing(self, seen: dict[str, Any]) -> None:
        assert "/stream/chat" not in seen["stopBeforeReady"]

    def test_a_second_send_stops_reading_the_first(self, seen: dict[str, Any]) -> None:
        second = seen["secondSend"]
        assert second["firstAborted"] is True and second["streams"] == 2
        assert second["calls"] == []

    def test_leaving_the_page_stops_reading_but_not_the_turn(self, seen: dict[str, Any]) -> None:
        left = seen["pagehide"]
        assert left["listeners"] == 1
        assert left["aborted"] is True
        assert "/stream/cancel" not in left["urls"]
        assert left["calls"] == []

    def test_the_parser_follows_the_event_stream_format(self, seen: dict[str, Any]) -> None:
        assert seen["parsed"] == [
            ["message", "plain"],
            ["named", "\ntwo"],
            ["message", "no space"],
            ["message", "last"],
        ]


def test_the_page_never_opens_an_event_source_for_chat() -> None:
    source = SSE_JS.read_text(encoding="utf-8")
    assert "new EventSource" not in source
    assert "URLSearchParams" not in source
    assert "fetch(CHAT_STREAM_PATH" in source and "method: 'POST'" in source
