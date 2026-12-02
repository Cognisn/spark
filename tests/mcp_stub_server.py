"""A local stub MCP server for tests: HTTP (streamable) and SSE on 127.0.0.1.

Run in a thread by :func:`serving`; it offers two tools, ``echo`` and ``fail``,
and records the ``Authorization`` and ``X-Key`` headers it receives so tests can
check credentials reached it. It also records the text of every ``echo`` it ran
(:attr:`StubServer.calls`) and how many streamable HTTP sessions were opened
(:attr:`StubServer.opened`), and :meth:`StubServer.restart` replaces the server
process's state on the same port, so it forgets every session as a restarted
server would. Synthetic only: no network beyond loopback.

The port comes from ``SPARK_TEST_MCP_PORT`` when set (a workstation slot),
otherwise the system picks a free one.
"""

from __future__ import annotations

import contextlib
import os
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Mount

HOST = "127.0.0.1"


@dataclass
class StubServer:
    port: int
    headers: list[dict[str, str]] = field(default_factory=list)
    #: The text of every ``echo`` the server ran, across restarts.
    calls: list[str] = field(default_factory=list)
    #: Streamable HTTP POSTs without a session id: each opens a session.
    opened: int = 0
    _server: Any = field(default=None, repr=False)
    _thread: threading.Thread | None = field(default=None, repr=False)

    def restart(self) -> None:
        """Stop the server and start a new one on the same port, with no sessions."""
        _stop(self)
        _start(self)

    @property
    def http_url(self) -> str:
        return f"http://{HOST}:{self.port}/http/mcp"

    @property
    def sse_url(self) -> str:
        return f"http://{HOST}:{self.port}/sse/sse"


def _free_port() -> int:
    configured = os.environ.get("SPARK_TEST_MCP_PORT")
    if configured:
        return int(configured)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((HOST, 0))
        return int(s.getsockname()[1])


def _app(stub: StubServer) -> Starlette:
    from mcp.server.mcpserver import MCPServer

    def build(name: str) -> Any:
        server = MCPServer(name)

        @server.tool()
        def echo(text: str) -> str:
            """Return the text given."""
            stub.calls.append(text)
            return f"echo: {text}"

        @server.tool()
        def fail() -> str:
            """Always fail."""
            raise RuntimeError("stub failure")

        return server

    http = build("stub-http")
    sse = build("stub-sse")
    http_app = http.streamable_http_app(host=HOST)
    sse_app = sse.sse_app(host=HOST)

    class Record:
        """Plain ASGI, so streamed responses pass through untouched."""

        def __init__(self, app: Any) -> None:
            self.app = app

        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            if scope["type"] == "http":
                wanted = (b"authorization", b"x-key")
                stub.headers.append(
                    {k.decode(): v.decode() for k, v in scope["headers"] if k in wanted}
                )
                opens = scope["method"] == "POST" and scope["path"].startswith("/http")
                if opens and not any(k == b"mcp-session-id" for k, _ in scope["headers"]):
                    stub.opened += 1
            await self.app(scope, receive, send)

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette) -> Any:
        async with http.session_manager.run():
            yield

    return Starlette(
        routes=[Mount("/http", app=http_app), Mount("/sse", app=sse_app)],
        middleware=[Middleware(Record)],
        lifespan=lifespan,
    )


def _start(stub: StubServer) -> None:
    # A restart must not wait for a client's open stream, as a killed process would not.
    config = uvicorn.Config(
        _app(stub), host=HOST, port=stub.port, log_level="warning", timeout_graceful_shutdown=1
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="mcp-stub", daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError("the stub MCP server did not start")
        time.sleep(0.05)
    stub._server = server
    stub._thread = thread


def _stop(stub: StubServer) -> None:
    if stub._server is not None:
        stub._server.should_exit = True
    if stub._thread is not None:
        stub._thread.join(timeout=10)
    stub._server = None
    stub._thread = None


@contextlib.contextmanager
def serving() -> Iterator[StubServer]:
    """Serve the stub in a background thread for the duration of the block."""
    stub = StubServer(port=_free_port())
    _start(stub)
    try:
        yield stub
    finally:
        _stop(stub)
