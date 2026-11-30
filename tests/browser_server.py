"""The HTTP server the browser tests serve their pages from.

A page answers each request on a new connection (HTTP/1.0) and Chromium opens a burst of
them as the page starts. The standard library's listen backlog is 5; when the accept
thread is starved (a loaded machine, the wave gate with other suites beside it) the
surplus connections are refused, and a page that fetches something once (the chat
history, a script) never gets it. A deep backlog queues the connections instead.

Every browser test harness builds its server from :class:`BrowserTestServer`.
"""

from __future__ import annotations

from http.server import ThreadingHTTPServer


class BrowserTestServer(ThreadingHTTPServer):
    """A threading HTTP server with room for a browser's burst of connections."""

    request_queue_size = 128
    daemon_threads = True
