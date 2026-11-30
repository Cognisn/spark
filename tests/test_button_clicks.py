"""Running buttons for the person who clicks (TB6 to TB12), with a recording runner in
place of the tools, on SQLite and (marked postgres) PostgreSQL.

* Each guard refuses before anything runs: a tool the clicker lacks, a tool switched
  off, a tool now classed destructive, a Read-only member on a write button, a tool the
  clicker set to never allow.
* A bulk write confirms first, with a single-use token for that button and person.
* A toggle reads its state just before writing; a list toggle writes the whole list it
  read, with the one value added or removed, then reads again.
* An open button follows its link (or waits for a rendition job) into the preview pane,
  and reuses the kept document while the link is unchanged.
* Every click that runs is logged for the next turn's note.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

import pytest

from spark.buttons import classes, clicks, definition, store
from spark.buttons.clicks import Clicker
from spark.database import conversation_members, conversations, tool_permissions
from spark.database.scope import Role
from spark.db import Database

ADA = "user-ada-example"
VIC = "user-vic-example"

SCHEMAS: dict[str, dict[str, Any]] = {
    "web_search": {"type": "object", "properties": {"query": {"type": "string"}}},
    "get_document_tags": {"type": "object", "properties": {"document_id": {"type": "string"}}},
    "update_document_tags": {
        "type": "object",
        "properties": {
            "document_id": {"type": "string"},
            "document_ids": {"type": "array"},
            "tags": {"type": "array", "items": {"type": "string"}},
        },
    },
    "get_document_binary": {
        "type": "object",
        "properties": {"document_id": {"type": "string"}, "job_id": {"type": "string"}},
    },
}
TOOLS = {name: {"name": name, "inputSchema": schema} for name, schema in SCHEMAS.items()}
OVERRIDES = {
    "get_document_tags": "read",
    "update_document_tags": "write",
    "get_document_binary": "read",
}
POLICY = classes.policy(OVERRIDES, [])


class Kvasir:
    """A recording stand-in for the clicker's tools: document tags and renditions."""

    def __init__(self) -> None:
        self.tags: dict[str, list[str]] = {"doc-1": ["a", "relevant"], "doc-2": ["a"]}
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.tools_for: dict[str, Mapping[str, Mapping[str, Any]]] = {}
        self.jobs: dict[str, int] = {}
        self.links = {"doc-1": "https://k.example.com/docs/doc-1.pdf"}
        self.shown: list[str] = []
        self.fail: set[str] = set()

    def tools(self, clicker: Clicker, conversation_id: int) -> Mapping[str, Mapping[str, Any]]:
        return self.tools_for.get(clicker.user_guid, TOOLS)

    def run(
        self, clicker: Clicker, conversation_id: int, tool: str, arguments: dict[str, Any]
    ) -> tuple[str, bool]:
        self.calls.append((clicker.user_guid, tool, dict(arguments)))
        if tool in self.fail:
            return "server unavailable", True
        if tool == "get_document_tags":
            return json.dumps({"tags": self.tags[arguments["document_id"]]}), False
        if tool == "update_document_tags":
            for doc in arguments.get("document_ids") or [arguments.get("document_id")]:
                self.tags[doc] = list(arguments["tags"])
            return "updated", False
        if tool == "get_document_binary":
            if "job_id" in arguments:
                left = self.jobs[arguments["job_id"]]
                self.jobs[arguments["job_id"]] = left - 1
                if left > 0:
                    return json.dumps({"status": "running"}), False
                return json.dumps({"status": "done", "url": self.links["doc-1"]}), False
            if self.jobs:
                return json.dumps({"job_id": next(iter(self.jobs))}), False
            return json.dumps({"url": self.links[arguments["document_id"]]}), False
        return f"results for {arguments}", False

    def show(
        self, clicker: Clicker, conversation_id: int, link: str, title: str
    ) -> tuple[dict[str, Any] | None, str]:
        self.shown.append(link)
        if "refused" in link:
            return None, "The document was not shown: that address is not allowed."
        n = len(self.shown)
        return {"file_id": n, "conversation_id": conversation_id, "title": title}, ""


def _spec(data: dict[str, Any]) -> definition.ButtonSetSpec:
    return definition.validate({"buttons": [data]}, TOOLS, POLICY)


ACTION = {
    "kind": "action",
    "label": "Search",
    "call": {"tool": "web_search", "arguments": {"query": "q"}},
}
BULK = {
    "kind": "action",
    "label": "Tag both",
    "call": {
        "tool": "update_document_tags",
        "arguments": {"document_ids": ["doc-1", "doc-2"], "tags": ["reviewed"]},
    },
    "targets": "document_ids",
}
LIST_TOGGLE = {
    "kind": "toggle",
    "label": "Relevant",
    "list": {
        "read": {"tool": "get_document_tags", "arguments": {"document_id": "doc-2"}},
        "path": ["tags"],
        "value": "relevant",
        "write": {
            "tool": "update_document_tags",
            "arguments": {"document_id": "doc-2"},
            "list_argument": "tags",
        },
    },
}
TOGGLE = {
    "kind": "toggle",
    "label": "Only a",
    "on": {"tool": "update_document_tags", "arguments": {"document_id": "doc-1", "tags": ["a"]}},
    "off": {"tool": "update_document_tags", "arguments": {"document_id": "doc-1", "tags": []}},
    "state": {
        "call": {"tool": "get_document_tags", "arguments": {"document_id": "doc-1"}},
        "path": ["tags"],
        "value": "a",
    },
}
OPEN = {
    "kind": "open",
    "label": "Open PDF",
    "call": {"tool": "get_document_binary", "arguments": {"document_id": "doc-1"}},
    "link_path": ["url"],
    "job": {
        "id_path": ["job_id"],
        "status": {"tool": "get_document_binary", "arguments": {}, "id_argument": "job_id"},
        "state_path": ["status"],
        "ready": "done",
        "failed": "failed",
        "link_path": ["url"],
    },
}


@pytest.fixture(autouse=True)
def _fresh_states() -> None:
    clicks.forget_state()


async def made(db: Database, data: dict[str, Any]) -> tuple[int, store.StoredButton]:
    cid = await conversations.create_conversation(db, "Talk", "model-a", ADA)
    await conversation_members.share(db, ADA, cid, VIC, Role.VIEWER)
    button_set = await store.create_set(db, ADA, cid, _spec(data))
    return cid, button_set.buttons[0]


OWNER = Clicker(ADA, None, Role.OWNER)
VIEWER = Clicker(VIC, None, Role.VIEWER)


async def run(
    db: Database,
    runner: Kvasir,
    button: store.StoredButton,
    who: Clicker = OWNER,
    policy: classes.ButtonPolicy = POLICY,
    confirmation: str | None = None,
) -> clicks.Outcome:
    return await clicks.click(db, runner, button, who, policy=policy, confirmation=confirmation)


class TestGuards:
    async def test_an_action_runs_its_saved_call(self, spark_db: Database) -> None:
        cid, button = await made(spark_db, ACTION)
        runner = Kvasir()
        out = await run(spark_db, runner, button)
        assert out.status == "done" and "results for" in out.result
        assert runner.calls == [(ADA, "web_search", {"query": "q"})]

    async def test_a_tool_the_clicker_lacks(self, spark_db: Database) -> None:
        _, button = await made(spark_db, ACTION)
        runner = Kvasir()
        runner.tools_for[ADA] = {}
        out = await run(spark_db, runner, button)
        assert out.status == "refused" and "do not have the web_search tool" in out.message
        assert runner.calls == []

    async def test_a_tool_switched_off_after_creation(self, spark_db: Database) -> None:
        _, button = await made(spark_db, ACTION)
        runner = Kvasir()
        out = await run(spark_db, runner, button, policy=classes.policy(OVERRIDES, ["web_search"]))
        assert out.status == "refused" and "switched off" in out.message and runner.calls == []

    async def test_a_tool_reclassified_destructive(self, spark_db: Database) -> None:
        _, button = await made(spark_db, LIST_TOGGLE)
        runner = Kvasir()
        policy = classes.policy({**OVERRIDES, "update_document_tags": "destructive"}, [])
        out = await run(spark_db, runner, button, policy=policy)
        assert out.status == "refused" and "destructive" in out.message and runner.calls == []
        # Unhinted MCP tools fall back to destructive when the override is removed.
        out = await run(spark_db, runner, button, policy=classes.policy({}, []))
        assert out.status == "refused" and runner.calls == []

    async def test_read_only_members_run_read_buttons_only(self, spark_db: Database) -> None:
        cid, toggle = await made(spark_db, LIST_TOGGLE)
        runner = Kvasir()
        out = await run(spark_db, runner, toggle, VIEWER)
        assert out.status == "refused" and "Read-only" in out.message and runner.calls == []
        search = (await store.create_set(spark_db, ADA, cid, _spec(ACTION))).buttons[0]
        assert (await run(spark_db, runner, search, VIEWER)).status == "done"
        # A read button reclassified write is refused to them at the next click.
        policy = classes.policy({**OVERRIDES, "web_search": "write"}, [])
        assert (await run(spark_db, runner, search, VIEWER, policy)).status == "refused"

    async def test_a_tool_the_clicker_never_allows(self, spark_db: Database) -> None:
        cid, button = await made(spark_db, ACTION)
        runner = Kvasir()
        await tool_permissions.set_global_tool_permission(spark_db, ADA, "web_search", "denied")
        out = await run(spark_db, runner, button)
        assert out.status == "refused" and "not be allowed" in out.message and runner.calls == []
        await tool_permissions.set_global_tool_permission(spark_db, ADA, "web_search", "allowed")
        await tool_permissions.set_tool_permission(spark_db, cid, "web_search", "denied", ADA)
        assert (await run(spark_db, runner, button)).status == "refused"


class TestBulk:
    async def test_a_bulk_write_confirms_first(
        self, spark_db: Database, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, button = await made(spark_db, BULK)
        runner = Kvasir()
        asked = await run(spark_db, runner, button)
        assert asked.status == "confirm" and asked.confirmation is not None
        assert asked.confirmation["count"] == 2 and runner.calls == []
        token = str(asked.confirmation["token"])
        # Someone else cannot use it, nor a forged one.
        other = Clicker(VIC, None, Role.CONTRIBUTOR)
        assert (await run(spark_db, runner, button, other, confirmation=token)).status == "refused"
        assert (await run(spark_db, runner, button, confirmation="forged")).status == "refused"
        done = await run(spark_db, runner, button, confirmation=token)
        assert done.status == "done" and runner.tags["doc-2"] == ["reviewed"]
        # Single use.
        assert (await run(spark_db, runner, button, confirmation=token)).status == "refused"
        # Expired.
        again = await run(spark_db, runner, button)
        assert again.confirmation is not None
        start = store.now()
        monkeypatch.setattr(
            store, "now", lambda: start + store.CONFIRMATION_LIFETIME + timedelta(seconds=1)
        )
        late = await run(spark_db, runner, button, confirmation=str(again.confirmation["token"]))
        assert late.status == "refused" and "expired" in late.message

    async def test_a_bulk_read_does_not_ask(self, spark_db: Database) -> None:
        data = {
            "kind": "action",
            "label": "Look up",
            "call": {
                "tool": "update_document_tags",
                "arguments": {"document_ids": ["a", "b"], "tags": []},
            },
            "targets": "document_ids",
        }
        _, button = await made(spark_db, data)
        policy = classes.policy({**OVERRIDES, "update_document_tags": "read"}, [])
        assert (await run(spark_db, Kvasir(), button, policy=policy)).status == "done"


class TestToggles:
    async def test_a_list_toggle_writes_the_list_it_just_read(self, spark_db: Database) -> None:
        _, button = await made(spark_db, LIST_TOGGLE)
        runner = Kvasir()
        # Someone else changed the tags since the message was drawn.
        runner.tags["doc-2"] = ["a", "privileged"]
        out = await run(spark_db, runner, button)
        assert out.status == "done" and out.state is True
        assert runner.tags["doc-2"] == ["a", "privileged", "relevant"]
        names = [c[1] for c in runner.calls]
        assert names == ["get_document_tags", "update_document_tags", "get_document_tags"]
        assert runner.calls[1][2] == {
            "document_id": "doc-2",
            "tags": ["a", "privileged", "relevant"],
        }
        out = await run(spark_db, runner, button)
        assert out.state is False and runner.tags["doc-2"] == ["a", "privileged"]

    async def test_an_on_off_toggle(self, spark_db: Database) -> None:
        _, button = await made(spark_db, TOGGLE)
        runner = Kvasir()
        out = await run(spark_db, runner, button)
        assert out.status == "done" and out.state is False and runner.tags["doc-1"] == []
        out = await run(spark_db, runner, button)
        assert out.state is True and runner.tags["doc-1"] == ["a"]

    async def test_an_unreadable_state_changes_nothing(self, spark_db: Database) -> None:
        _, button = await made(spark_db, LIST_TOGGLE)
        runner = Kvasir()
        runner.fail.add("get_document_tags")
        out = await run(spark_db, runner, button)
        assert out.status == "failed" and [c[1] for c in runner.calls] == ["get_document_tags"]

    async def test_the_state_is_cached_briefly(self, spark_db: Database) -> None:
        _, button = await made(spark_db, LIST_TOGGLE)
        runner = Kvasir()
        assert await clicks.state(runner, OWNER, button) is False
        runner.tags["doc-2"] = ["relevant"]
        assert await clicks.state(runner, OWNER, button) is False
        assert await clicks.state(runner, OWNER, button, fresh=True) is True
        assert len(runner.calls) == 2


class TestOpen:
    async def test_open_and_reuse(self, spark_db: Database) -> None:
        _, button = await made(spark_db, OPEN)
        runner = Kvasir()
        first = await run(spark_db, runner, button)
        assert first.status == "done" and first.card is not None and not first.reused
        again = await run(spark_db, runner, button)
        assert again.reused and again.card == first.card
        assert runner.shown == ["https://k.example.com/docs/doc-1.pdf"]
        # Another person gets their own copy.
        other = await run(spark_db, runner, button, Clicker(VIC, None, Role.VIEWER))
        assert other.status == "done" and not other.reused
        # A changed document (a new link) is fetched again.
        runner.links["doc-1"] = "https://k.example.com/docs/doc-1-v2.pdf"
        changed = await run(spark_db, runner, button)
        assert not changed.reused and runner.shown[-1].endswith("v2.pdf")

    async def test_a_rendition_job_is_waited_for(
        self, spark_db: Database, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(clicks, "JOB_POLL_SECONDS", 0)
        _, button = await made(spark_db, OPEN)
        runner = Kvasir()
        runner.jobs["job-9"] = 2
        out = await run(spark_db, runner, button)
        assert out.status == "done" and runner.shown == ["https://k.example.com/docs/doc-1.pdf"]
        statuses = [c for c in runner.calls if "job_id" in c[2]]
        assert len(statuses) == 3

    async def test_a_refused_link(self, spark_db: Database) -> None:
        _, button = await made(spark_db, OPEN)
        runner = Kvasir()
        runner.links["doc-1"] = "https://refused.example.org/x"
        out = await run(spark_db, runner, button)
        assert out.status == "failed" and "not allowed" in out.message


async def test_clicks_are_logged_for_the_note(spark_db: Database) -> None:
    cid, button = await made(spark_db, BULK)
    runner = Kvasir()
    asked = await run(spark_db, runner, button)
    assert asked.confirmation is not None
    await run(spark_db, runner, button, confirmation=str(asked.confirmation["token"]))
    logged = await store.take_clicks(spark_db, cid, 1)
    assert len(logged) == 1
    entry = logged[0]
    assert (entry.kind, entry.tool, entry.outcome) == ("action", "update_document_tags", "done")
    assert entry.summary["targets"] == ["doc-1", "doc-2"] and entry.summary["count"] == 2


def test_hover_detail_comes_from_the_saved_call() -> None:
    bulk = _spec(BULK).buttons[0]
    assert clicks.detail(bulk) == {
        "tool": "update_document_tags",
        "target": "2 items: doc-1, doc-2",
        "change": 'tags: ["reviewed"]',
    }
    toggle = _spec(LIST_TOGGLE).buttons[0]
    assert clicks.detail(toggle) == {
        "tool": "update_document_tags",
        "target": "doc-2",
        "change": "adds or removes relevant in tags",
    }
    assert (
        clicks.detail(_spec(OPEN).buttons[0])["change"] == "opens the document in the preview pane"
    )
