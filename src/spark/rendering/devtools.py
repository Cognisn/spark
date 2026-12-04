"""A small client for the browser's DevTools protocol, over aiohttp's WebSocket.

aiohttp is already one of SPARK's dependencies; nothing else is needed to drive the
browser. One connection is to one page target. :meth:`DevTools.call` sends a command
and waits for its answer; events go to the handlers registered with :meth:`on`. A
handler runs as its own task, so it may itself call commands.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from collections.abc import Callable, Coroutine
from typing import Any, Final

import aiohttp

__all__ = ["MAX_MESSAGE", "DevTools", "DevToolsError"]

# The largest message the browser may send (a screenshot within the size limit fits).
MAX_MESSAGE: Final = 64 * 1024 * 1024

Handler = Callable[[dict[str, Any]], Coroutine[Any, Any, None]]


class DevToolsError(RuntimeError):
    """The browser answered a command with an error, or the connection closed."""


class DevTools:
    """A connection to one page target."""

    def __init__(self, session: aiohttp.ClientSession, socket: aiohttp.ClientWebSocketResponse):
        self._session = session
        self._socket = socket
        self._numbers = itertools.count(1)
        self._waiting: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._handlers: dict[str, Handler] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._reader = asyncio.create_task(self._read())

    @classmethod
    async def connect(cls, port: int) -> DevTools:
        """Connect to the first page of the browser listening on loopback ``port``."""
        session = aiohttp.ClientSession()
        try:
            target: dict[str, Any] | None = None
            while target is None:
                async with session.get(f"http://127.0.0.1:{port}/json/list") as answer:
                    pages = [t for t in await answer.json() if t.get("type") == "page"]
                target = pages[0] if pages else None
                if target is None:
                    await asyncio.sleep(0.05)
            socket = await session.ws_connect(
                target["webSocketDebuggerUrl"], max_msg_size=MAX_MESSAGE, autoping=True
            )
        except BaseException:
            await session.close()
            raise
        return cls(session, socket)

    def on(self, event: str, handler: Handler) -> None:
        """Run ``handler`` with each ``event``'s parameters."""
        self._handlers[event] = handler

    async def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send a command and return its result; raises :class:`DevToolsError`."""
        number = next(self._numbers)
        waiter: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._waiting[number] = waiter
        try:
            await self._socket.send_str(
                json.dumps({"id": number, "method": method, "params": params or {}})
            )
            return await waiter
        finally:
            self._waiting.pop(number, None)

    async def _read(self) -> None:
        try:
            async for message in self._socket:
                if message.type != aiohttp.WSMsgType.TEXT:
                    break
                body = json.loads(message.data)
                number = body.get("id")
                if number is not None:
                    waiter = self._waiting.get(number)
                    if waiter is not None and not waiter.done():
                        if "error" in body:
                            error = body["error"].get("message", "unknown error")
                            waiter.set_exception(DevToolsError(f"{error}"))
                        else:
                            waiter.set_result(body.get("result", {}))
                    continue
                handler = self._handlers.get(body.get("method", ""))
                if handler is not None:
                    task = asyncio.create_task(handler(body.get("params", {})))
                    self._tasks.add(task)
                    task.add_done_callback(self._tasks.discard)
        finally:
            for waiter in self._waiting.values():
                if not waiter.done():
                    waiter.set_exception(DevToolsError("the browser closed the connection"))

    async def close(self) -> None:
        """Close the connection and stop the reader and every handler still running."""
        for task in [self._reader, *self._tasks]:
            task.cancel()
        try:
            await self._socket.close()
        finally:
            await self._session.close()
        await asyncio.gather(self._reader, *self._tasks, return_exceptions=True)
