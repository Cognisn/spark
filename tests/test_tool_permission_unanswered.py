"""An unanswered permission prompt is not a deny; a stored deny explains itself.

C0003 (0.3.0rc82): a permission prompt for ``create_diagram`` ended unanswered (the user
never saw it), the callback turned that into "denied", the permission check stored it
as a lasting deny for the conversation, and every later call was refused without a
dialogue and without a log line. The model read "denied" with no context and told the
user the tool was blocked by the environment.

Now, on SQLite and PostgreSQL:

* a prompt that ends without an answer (the callback answers
  :data:`~spark.core.conversation_manager.PERMISSION_UNANSWERED`, or nothing) refuses
  that call only, stores nothing, and says plainly why; the next call prompts again;
* an explicit Deny is stored for the conversation as before, and the call it refuses
  says it is the user's choice and not an environment restriction;
* a later call refused by that stored deny gets its own text (denied earlier in this
  conversation, not a restriction on the tool, its input or the instance, allowed again
  from the tools panel) and one WARNING line naming the tool and the conversation,
  never the input;
* the forced prompts and auto-approve behave exactly as before;
* the web turn's callback answers "unanswered" (not "denied") when its prompt ends
  without an answer, and its WARNING line names the conversation, never the input.

Guards under test (mutation-checked): the not-stored branch for an unanswered prompt
and the stored-deny branch.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from spark import mode
from spark.core.conversation_manager import (
    PERMISSION_UNANSWERED,
    ConversationManager,
    TurnCallbacks,
)
from spark.database import tool_permissions
from spark.instance_settings import access, accessor, registry
from spark.mode import Mode, RuntimeSettings
from spark.web import interactions
from tests.model_helpers import FakeModels
from tests.test_background_turns_web import (  # noqa: F401 - fixtures used by name
    World,
    leave_mid_turn,
    personal_world,
    server_world,
    wait_for,
    world,
)
from tests.test_conversation_manager import StubLLMService
from tests.test_user_scoping_web import client, host, server_db  # noqa: F401

USER = "user-unanswered-example"
SECRET_INPUT = "synthetic-input-that-must-never-be-logged-0193"
AUTO = "tool_permissions.auto_approve"
FIRST_DENY = (
    "The user denied permission for this tool call. Do not retry this exact call. "
    "Consider whether the task can be completed without it, or ask the user how "
    "they would like to proceed."
)


class Source:
    """A settings source whose auto-approve value a test sets."""

    def __init__(self, on: bool) -> None:
        self.on = on

    def get(self, key: str) -> Any:
        return self.on if key == AUTO else registry.spec(key).default


class Harness:
    """One conversation whose tools only record that they ran."""

    def __init__(
        self,
        db: Any,
        config: dict[str, Any] | None = None,
        *,
        user: str = USER,
        cid: int | None = None,
    ) -> None:
        self.db = db
        self.user = user
        self.manager = ConversationManager(
            db, FakeModels(StubLLMService()), embedded_tools_config=config or {}
        )
        self.cid = cid or self.manager.create_conversation("Unanswered", "stub-model", user)
        self.asked: list[str] = []
        self.ran: list[str] = []
        self.answer: str | None = PERMISSION_UNANSWERED

        def call_tool(name: str, tool_input: dict, **_: Any) -> tuple[str, bool]:
            self.ran.append(name)
            return f"{name} ran", False

        self.manager._call_tool = call_tool  # type: ignore[method-assign]

    def ask(self, name: str, tool_input: dict) -> str | None:
        self.asked.append(name)
        return self.answer

    def use(self, name: str, ask: Callable | None = None) -> dict:
        callbacks = TurnCallbacks(tool_permission=ask or self.ask)
        return self.manager._execute_single_tool(
            {
                "id": f"call-{len(self.asked)}",
                "name": name,
                "input": {"q": SECRET_INPUT},
            },
            self.cid,
            self.user,
            callbacks=callbacks,
        )

    def state(self, name: str) -> str | None:
        return self.db.call(tool_permissions.check_tool_permission, self.user, self.cid, name)


@pytest.fixture(autouse=True)
def _reset_settings() -> Iterator[None]:
    yield
    accessor.reset()
    access.reset()
    mode.reset()


@pytest.fixture
def store(spark_db_settings: Any) -> Iterator[Any]:
    """The bridge to a fresh database at head: SQLite, and (marked postgres) PostgreSQL."""
    from spark.db.standalone import open_standalone

    mode.configure(RuntimeSettings(Mode.PERSONAL, spark_db_settings))
    handle = open_standalone(spark_db_settings, auto_migrate=True)
    try:
        yield handle.sync_db
    finally:
        handle.close()


@pytest.fixture
def harness(store: Any) -> Harness:
    accessor.configure(Source(False))
    return Harness(store)


def _approval() -> dict[str, Any]:
    return {
        "embedded_tools": {
            "system_commands": {"enabled": True, "require_approval": True},
            "email": {"enabled": True, "require_approval": True},
        }
    }


def _no_input_logged(caplog: pytest.LogCaptureFixture) -> None:
    for record in caplog.records:
        assert SECRET_INPUT not in record.getMessage(), record.getMessage()


# -- An unanswered prompt ------------------------------------------------------------------


class TestUnanswered:
    @pytest.mark.parametrize("answer", [PERMISSION_UNANSWERED, None])
    def test_refuses_the_call_and_stores_nothing(self, harness: Harness, answer: Any) -> None:
        harness.answer = answer
        result = harness.use("create_diagram")
        assert harness.asked == ["create_diagram"] and harness.ran == []
        assert result["is_error"] is True
        assert harness.state("create_diagram") is None

    def test_the_next_call_prompts_again(self, harness: Harness) -> None:
        harness.use("create_diagram")
        harness.answer = "once"
        result = harness.use("create_diagram")
        assert harness.asked == ["create_diagram", "create_diagram"]
        assert harness.ran == ["create_diagram"]
        assert not result.get("is_error")

    def test_the_result_says_why_plainly(self, harness: Harness) -> None:
        text = harness.use("create_diagram")["content"]
        for words in (
            "was not answered",
            "may not have seen it",
            "Nothing was run",
            "not a restriction on the tool or its input",
            "approve it when the prompt next appears",
        ):
            assert words in text, words
        assert "denied" not in text.lower()

    def test_a_forced_prompt_unanswered_stores_nothing_and_asks_again(self, store: Any) -> None:
        accessor.configure(Source(True))
        harness = Harness(store, _approval())
        harness.use("run_command")
        harness.use("run_command")
        assert harness.asked == ["run_command", "run_command"] and harness.ran == []
        assert harness.state("run_command") is None

    def test_no_log_line_carries_the_input(
        self, harness: Harness, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.DEBUG)
        harness.use("create_diagram")
        _no_input_logged(caplog)


# -- An explicit deny, and the deny it stores --------------------------------------------------


class TestExplicitDeny:
    def test_is_stored_for_the_conversation(self, harness: Harness) -> None:
        harness.answer = "denied"
        result = harness.use("create_diagram")
        assert harness.ran == [] and result["is_error"] is True
        assert harness.state("create_diagram") == "denied"

    def test_the_first_deny_keeps_its_text_and_says_it_is_no_restriction(
        self, harness: Harness
    ) -> None:
        harness.answer = "denied"
        text = harness.use("create_diagram")["content"]
        assert text.startswith(FIRST_DENY)
        assert "not a restriction of the environment" in text

    def test_the_next_call_gets_the_stored_deny_text_without_a_dialogue(
        self, harness: Harness, caplog: pytest.LogCaptureFixture
    ) -> None:
        harness.answer = "denied"
        harness.use("create_diagram")
        caplog.set_level(logging.DEBUG)
        result = harness.use("create_diagram")
        assert harness.asked == ["create_diagram"] and harness.ran == []
        text = result["content"]
        assert result["is_error"] is True
        for words in (
            "denied create_diagram earlier in this conversation",
            "not a restriction on the tool, its input or this SPARK instance",
            "tools panel",
            "Tell the user",
        ):
            assert words in text, words
        warnings = [
            r.getMessage()
            for r in caplog.records
            if r.levelno == logging.WARNING and "stored deny" in r.getMessage()
        ]
        assert warnings == [
            f"Tool create_diagram refused by a stored deny in conversation {harness.cid}"
        ]
        _no_input_logged(caplog)

    def test_a_global_deny_says_so(self, harness: Harness) -> None:
        harness.db.call(
            tool_permissions.set_global_tool_permission,
            USER,
            "create_diagram",
            "denied",
        )
        result = harness.use("create_diagram")
        assert harness.asked == [] and harness.ran == []
        assert "for all their conversations" in result["content"]
        assert "not a restriction on the tool, its input or this SPARK instance" in (
            result["content"]
        )

    def test_clearing_the_stored_deny_makes_the_next_call_prompt(self, harness: Harness) -> None:
        harness.answer = "denied"
        harness.use("create_diagram")
        harness.db.call(
            tool_permissions.delete_tool_permission, USER, harness.cid, "create_diagram"
        )
        harness.answer = "once"
        harness.use("create_diagram")
        assert harness.asked == ["create_diagram", "create_diagram"]
        assert harness.ran == ["create_diagram"]


# -- What stays exactly as it was ------------------------------------------------------------


class TestUnchanged:
    @pytest.mark.parametrize("name", ["run_command", "send_email", "create_skill", "update_skill"])
    def test_forced_prompts_still_ask_after_an_allow(self, store: Any, name: str) -> None:
        accessor.configure(Source(True))
        harness = Harness(store, _approval())
        harness.db.call(tool_permissions.set_tool_permission, harness.cid, name, "allowed", USER)
        harness.answer = "once"
        harness.use(name)
        assert harness.asked == [name] and harness.ran == [name]

    def test_auto_approve_runs_a_first_use_and_stores_nothing(self, harness: Harness) -> None:
        accessor.configure(Source(True))
        harness.use("web_search")
        assert harness.asked == [] and harness.ran == ["web_search"]
        assert harness.state("web_search") is None

    def test_auto_approve_does_not_lift_a_stored_deny(self, harness: Harness) -> None:
        harness.answer = "denied"
        harness.use("web_search")
        accessor.configure(Source(True))
        result = harness.use("web_search")
        assert harness.ran == [] and result["is_error"] is True

    @pytest.mark.parametrize("answer", ["once", "allowed", "allowed_global"])
    def test_an_allow_runs_as_before(self, harness: Harness, answer: str) -> None:
        harness.answer = answer
        harness.use("web_search")
        assert harness.ran == ["web_search"]
        stored = harness.state("web_search")
        assert stored == ("allowed" if answer == "allowed" else None)


# -- The web turn's callback ---------------------------------------------------------------


class TestWebCallback:
    def test_a_prompt_that_ends_unanswered_answers_unanswered(
        self, world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setattr(interactions, "AWAY_LIMIT", 0.5)
        monkeypatch.setattr(interactions, "SEEN_LIMIT", 0.5)
        caplog.set_level(logging.INFO, logger="spark.web.endpoints.streaming")
        world.manager.prompts = ["permission"]
        leave_mid_turn(world.sender, world.cid)
        assert world.manager.started.wait(20)
        world.manager.ask.set()
        wait_for(lambda: "permission" in world.manager.answers, 30)
        assert world.manager.answers["permission"] == PERMISSION_UNANSWERED
        world.manager.release.set()
        lines = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        unanswered = [line for line in lines if "ended unanswered" in line]
        assert len(unanswered) == 1
        assert f"in conversation {world.cid}" in unanswered[0]
        assert "web_search" in unanswered[0] and '"q"' not in unanswered[0]
