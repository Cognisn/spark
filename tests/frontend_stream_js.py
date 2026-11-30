"""A fake ``fetch`` for Node harnesses that drive the chat page's ``sse-client.js``.

The chat page posts its message to ``/stream/chat`` and reads the answer's event stream
from the response body. :data:`FAKE_FETCH` stands in for the network, with Node's own
``Response`` and ``ReadableStream``:

* ``requests`` keeps every request: its URL, method, headers and body;
* each ``POST /stream/chat`` answered with a stream adds a source to ``sources``, whose
  ``push(text)`` sends raw bytes (in pieces as awkward as a test likes), ``emit(name,
  data)`` sends one whole event and lets the page take it, ``end()`` closes the body,
  ``fail()`` breaks it, and ``aborted`` says whether the page aborted the request;
* ``answers`` queues what the next ``POST /stream/chat`` is answered with instead of a
  stream: ``{status, type, body}``, or ``{throws: true}`` for a network failure;
* ``settle()`` waits until the page has taken everything sent so far.

Load it after ``globalThis.window = globalThis`` and before the page's scripts.
"""

from __future__ import annotations

FAKE_FETCH = r"""
const requests = [];
const sources = [];
const answers = [];
const encoder = new TextEncoder();
const settle = async () => { for (let i = 0; i < 6; i += 1) await new Promise((r) => setTimeout(r, 0)); };

function chatStream(init) {
  let controller = null;
  let closed = false;
  const body = new ReadableStream({
    start(c) { controller = c; },
    cancel() { closed = true; },
  });
  const source = {
    init: init,
    aborted: false,
    get closed() { return closed; },
    push(text) { if (!closed) controller.enqueue(encoder.encode(text)); },
    async emit(name, data) {
      this.push('event: ' + name + '\ndata: ' + JSON.stringify(data) + '\n\n');
      await settle();
    },
    end() { if (!closed) { closed = true; controller.close(); } },
    fail() { if (!closed) { closed = true; controller.error(new TypeError('network error')); } },
  };
  if (init.signal) {
    init.signal.addEventListener('abort', () => {
      source.aborted = true;
      if (!closed) {
        closed = true;
        try { controller.error(new DOMException('The operation was aborted.', 'AbortError')); } catch (e) {}
      }
    });
  }
  sources.push(source);
  return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream; charset=utf-8' } });
}

globalThis.fetch = (input, init) => {
  init = init || {};
  const headers = {};
  new Headers(init.headers || {}).forEach((value, key) => { headers[key] = value; });
  requests.push({
    url: String(input),
    method: String(init.method || 'GET').toUpperCase(),
    headers: headers,
    body: typeof init.body === 'string' ? init.body : null,
  });
  if (String(input) === '/stream/chat') {
    const next = answers.shift();
    if (next && next.throws) return Promise.reject(new TypeError('Failed to fetch'));
    if (next) {
      const extra = next.type ? { 'Content-Type': next.type } : {};
      return Promise.resolve(new Response(next.body, { status: next.status, headers: extra }));
    }
    return Promise.resolve(chatStream(init));
  }
  return Promise.resolve(new Response('[]', { status: 200, headers: { 'Content-Type': 'application/json' } }));
};
"""
