"""Test helpers for buttons: a KVASIR-like MCP server and a scripted stub model.

:class:`Kvasir` holds synthetic documents with tags; :class:`KvasirClient` is the MCP
client the manager connects to it, offering ``get_document_tags`` (read),
``update_document_tags`` (replaces the whole tag set, as KVASIR's does),
``get_document_binary`` (a document link) and ``delete_document``. Like conduit 0.1.0,
the client passes no hints on, so every tool arrives unclassed (destructive) until an
administrator classes it; ``hinted`` adds ``annotations`` to show the path for when
hints arrive. :class:`Script` is the stub model: the next planned tool call once, then
plain text, keeping every request so a test can read what the turn sent.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from typing import Any

from conduit import ModelRequest
from conduit.providers.stub import StubToolCall, StubTurn

from spark.mcp_integration.manager import MCPManager, MCPServerConfig

__all__ = [
    "KVASIR_CLASSES",
    "Kvasir",
    "KvasirClient",
    "Script",
    "kvasir_manager",
    "system_text",
    "turn_context_text",
]

#: The classes an administrator gives KVASIR's tools for buttons.
KVASIR_CLASSES = {
    "get_document_tags": "read",
    "update_document_tags": "write",
    "get_document_binary": "read",
}

_SCHEMAS: dict[str, dict[str, Any]] = {
    "get_document_tags": {
        "type": "object",
        "properties": {"document_id": {"type": "string"}},
        "required": ["document_id"],
    },
    "update_document_tags": {
        "type": "object",
        "properties": {
            "document_id": {"type": "string"},
            "document_ids": {"type": "array", "items": {"type": "string"}},
            "tags": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["tags"],
    },
    "get_document_binary": {
        "type": "object",
        "properties": {"document_id": {"type": "string"}},
        "required": ["document_id"],
    },
    "delete_document": {
        "type": "object",
        "properties": {"document_id": {"type": "string"}},
        "required": ["document_id"],
    },
}


@dataclass
class Kvasir:
    """The documents behind the fake server, shared by every client of it."""

    tags: dict[str, list[str]] = field(
        default_factory=lambda: {"doc-1": ["draft"], "doc-2": ["draft", "relevant"]}
    )
    links: dict[str, str] = field(default_factory=dict)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    hinted: dict[str, dict[str, Any]] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)


class KvasirClient:
    """An MCP client connected to :class:`Kvasir`."""

    def __init__(self, config: MCPServerConfig, kvasir: Kvasir) -> None:
        self.config = config
        self.name = config.name
        self.connected = False
        self.kvasir = kvasir

    async def connect(self) -> bool:
        self.connected = True
        return True

    async def disconnect(self) -> None:
        self.connected = False

    async def list_tools(self) -> list[dict[str, Any]]:
        tools = []
        for name, schema in _SCHEMAS.items():
            tool: dict[str, Any] = {
                "name": name,
                "description": f"KVASIR {name}",
                "inputSchema": schema,
                "server": self.name,
            }
            if name in self.kvasir.hinted:
                tool["annotations"] = self.kvasir.hinted[name]
            tools.append(tool)
        return tools

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        k = self.kvasir
        with k.lock:
            k.calls.append((tool_name, dict(arguments)))
            if tool_name == "get_document_tags":
                text = json.dumps({"tags": k.tags.get(arguments["document_id"], [])})
            elif tool_name == "update_document_tags":
                for doc in arguments.get("document_ids") or [arguments.get("document_id")]:
                    k.tags[str(doc)] = list(arguments["tags"])
                text = "updated"
            elif tool_name == "get_document_binary":
                text = json.dumps({"url": k.links.get(arguments["document_id"], "")})
            elif tool_name == "delete_document":
                k.tags.pop(arguments["document_id"], None)
                text = "deleted"
            else:
                return {"content": [{"type": "text", "text": "unknown"}], "isError": True}
        return {"content": [{"type": "text", "text": text}], "isError": False}


def kvasir_manager(kvasir: Kvasir, url: str = "https://kvasir.example.com/mcp") -> MCPManager:
    """A manager with one server, ``kvasir``, at ``url``."""
    manager = MCPManager(client_factory=lambda config: KvasirClient(config, kvasir))
    manager.add_server(MCPServerConfig(name="kvasir", transport="http", url=url))
    return manager


def system_text(request: ModelRequest) -> str:
    return "\n".join(str(getattr(block, "text", block)) for block in request.system)


def turn_context_text(request: ModelRequest) -> str:
    """The turn context the request's last user message ends with ("" when none)."""
    from spark.core.conversation_manager import TURN_CONTEXT_TAG

    text = str(getattr(request.messages[-1].content[-1], "text", ""))
    return text if text.startswith(f"<{TURN_CONTEXT_TAG}") else ""


class Script:
    """The stub's answers: the next planned tool call (once), then plain text."""

    def __init__(self) -> None:
        self.planned: list[tuple[str, dict[str, Any]]] = []
        self.requests: list[ModelRequest] = []
        self.lock = threading.Lock()
        self.count = 0

    def __call__(self, request: ModelRequest, index: int) -> StubTurn:
        with self.lock:
            self.requests.append(request)
            if self.planned:
                name, args = self.planned.pop(0)
                self.count += 1
                return StubTurn(
                    tool_calls=(StubToolCall(name=name, input=args, id=f"call-{self.count}"),)
                )
        return StubTurn(text="Done.")
