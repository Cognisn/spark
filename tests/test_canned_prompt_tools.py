"""The canned prompt tools through the tool registry (SC16, SC17), on SQLite and PostgreSQL.

* The canned_prompts category: propose_canned_prompt, list_canned_prompts and
  recent_user_prompts under ``spark.tools.canned_prompts``, held by every role that chats
  (user, power_user, administrator); refused cleanly on a server without it.
* propose_canned_prompt writes nothing: it checks the draft against the canned prompt
  limits and the user's own folders and answers with a card line. A request the user did
  not make in their own message is refused; an unprompted suggestion is allowed once per
  conversation and only while the user's "Suggest canned prompts" preference is on.
* recent_user_prompts returns only the caller's own messages within the window: never
  the model's, another member's, tool results, or a conversation they cannot read.
* list_canned_prompts lists what the user can see, never another user's private prompt.
* The preference withholds suggestions on a server (user_preferences) and in personal
  mode (config.yaml through the settings accessor); an explicit request still works.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from spark.canned_prompts import suggestions
from spark.database import canned_prompts as repo
from spark.database import conversation_members, conversations, messages
from spark.database.scope import Role
from spark.identity.permissions import (
    ADMINISTRATOR,
    AUDITOR,
    POWER_USER,
    USER,
    role_permissions,
)
from spark.mode import Mode
from spark.tools import canned_prompts as tool_module
from spark.tools import registry
from spark.tools.registry import (
    PERMISSIONS_KEY,
    TOOL_CATEGORIES,
    execute_builtin_tool,
    get_builtin_tools,
    is_category_available,
)

ADA = "user-ada-0001"
CORA = "user-cora-0002"
SAM = "user-sam-0004"
TOOLS = ("propose_canned_prompt", "list_canned_prompts", "recent_user_prompts")
WEEKLY = "Summarise this week's notes as a list of decisions and open questions."


@pytest.fixture
def bridge(spark_db_settings: Any) -> Iterator[Any]:
    from spark.db.standalone import open_standalone

    handle = open_standalone(spark_db_settings, auto_migrate=False)
    try:
        yield handle.sync_db
    finally:
        handle.close()


@pytest.fixture
def conversation(bridge: Any) -> int:
    cid: int = bridge.call(conversations.create_conversation, "Talk", "stub/model", ADA)
    return cid


@pytest.fixture
def personal_settings() -> Iterator[dict[str, Any]]:
    """Personal mode's settings source (config.yaml through konfig), as a dict."""
    from spark.instance_settings import accessor
    from spark.instance_settings.accessor import FileSettings

    values: dict[str, Any] = {}

    class Konfig:
        def get(self, key: str, default: Any = None) -> Any:
            return values.get(key, default)

    accessor.configure(FileSettings(Konfig()))
    try:
        yield values
    finally:
        accessor.reset()


def config(bridge: Any, user: str = ADA, cid: int | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "embedded_tools": {},
        "_user_guid": user,
        "_kg_db": bridge,
        "_kg_user_guid": user,
        PERMISSIONS_KEY: role_permissions(USER),
    }
    if cid is not None:
        out["_kg_conversation_id"] = cid
    return out


def say(bridge: Any, cid: int, who: str, text: str, role: str = "user") -> int:
    mid: int = bridge.call(messages.add_message, cid, role, text, 1, who)
    return mid


def run(
    bridge: Any,
    tool: str,
    args: dict[str, Any],
    *,
    user: str = ADA,
    cid: int | None = None,
) -> tuple[str, bool]:
    return execute_builtin_tool(tool, args, config(bridge, user, cid))


def counts(bridge: Any) -> tuple[int, int]:
    return (
        int(bridge.fetch_value("SELECT COUNT(*) FROM canned_prompts")),
        int(bridge.fetch_value("SELECT COUNT(*) FROM canned_prompt_folders")),
    )


def card(text: str) -> dict[str, Any]:
    line = text.splitlines()[0]
    assert line.startswith(suggestions.PROPOSAL_MARKER), text
    data: dict[str, Any] = json.loads(line[len(suggestions.PROPOSAL_MARKER) :])
    return data


def store_result(bridge: Any, cid: int, text: str) -> None:
    """A tool round stored as the conversation manager stores it."""
    results = [{"type": "tool_result", "tool_use_id": "u1", "content": text}]
    say(bridge, cid, ADA, "[TOOL_RESULTS]" + json.dumps(results))


def suggest_off(bridge: Any, user: str = ADA) -> None:
    from spark.instance_settings import repository

    bridge.call(repository.save_preference, user, suggestions.SUGGEST_KEY, False)


DRAFT = {"title": "Weekly summary", "instructions": WEEKLY, "requested_by_user": False}


# -- The category ----------------------------------------------------------------------


def test_the_canned_prompts_category() -> None:
    assert TOOL_CATEGORIES["canned_prompts"] == TOOLS
    for role in (USER, POWER_USER, ADMINISTRATOR):
        assert "spark.tools.canned_prompts" in role_permissions(role)
    assert "spark.tools.canned_prompts" not in role_permissions(AUDITOR)
    assert is_category_available(
        "canned_prompts", mode=Mode.SERVER, permissions={"spark.tools.canned_prompts"}
    )
    assert not is_category_available(
        "canned_prompts", mode=Mode.SERVER, permissions={"spark.tools.web"}
    )
    assert is_category_available("canned_prompts", mode=Mode.PERSONAL, permissions=None)


def test_offered_with_the_permission_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "_current_mode", lambda: Mode.SERVER)
    offered = {t["name"] for t in get_builtin_tools({PERMISSIONS_KEY: role_permissions(USER)})}
    assert set(TOOLS) <= offered
    withheld = {t["name"] for t in get_builtin_tools({PERMISSIONS_KEY: role_permissions(AUDITOR)})}
    assert not set(TOOLS) & withheld


def test_refused_cleanly_without_the_permission(
    bridge: Any, conversation: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry, "_current_mode", lambda: Mode.SERVER)
    say(bridge, conversation, ADA, "Save this as a canned prompt")
    for tool in TOOLS:
        cfg = config(bridge, ADA, conversation)
        cfg[PERMISSIONS_KEY] = role_permissions(AUDITOR)
        text, error = execute_builtin_tool(tool, {**DRAFT, "requested_by_user": True}, cfg)
        assert error and "your role does not allow canned prompts tools" in text
    assert counts(bridge)[0] == 3  # the shipped System examples only


def test_the_definitions() -> None:
    defs = {t["name"]: t for t in tool_module.get_tools()}
    assert tuple(defs) == TOOLS
    propose = defs["propose_canned_prompt"]["inputSchema"]
    assert set(propose["required"]) == {"title", "instructions", "requested_by_user"}
    assert set(propose["properties"]) == {
        "title",
        "instructions",
        "folder",
        "requested_by_user",
    }
    assert propose["properties"]["requested_by_user"]["type"] == "boolean"
    assert defs["list_canned_prompts"]["inputSchema"]["properties"] == {}
    assert set(defs["recent_user_prompts"]["inputSchema"]["properties"]) == {
        "days",
        "limit",
    }


# -- propose_canned_prompt -----------------------------------------------------------------


@pytest.mark.parametrize("asked", [True, False])
def test_propose_writes_nothing(bridge: Any, conversation: int, asked: bool) -> None:
    say(bridge, conversation, ADA, "Please save this as a canned prompt for me.")
    before = counts(bridge)
    text, error = run(
        bridge,
        "propose_canned_prompt",
        {**DRAFT, "folder": "Weekly", "requested_by_user": asked},
        cid=conversation,
    )
    assert not error, text
    assert counts(bridge) == before
    assert card(text) == {"folder_id": None, "folder": None, "new_folder": "Weekly"}
    assert "Nothing has been saved" in text and "do not say it was saved" in text
    rows = bridge.fetch_all("SELECT title FROM canned_prompts WHERE owner_guid = ?", (ADA,))
    assert rows == []


def test_propose_places_the_draft_in_the_users_own_folder(bridge: Any, conversation: int) -> None:
    work = bridge.call(repo.create_folder, ADA, "Work")
    reports = bridge.call(repo.create_folder, ADA, "Reports", work)
    # Another user's folder of the same name is never offered
    bridge.call(repo.create_folder, CORA, "Private")
    for folder, expected in (
        (
            "work/reports",
            {"folder_id": reports, "folder": "Work/Reports", "new_folder": None},
        ),
        (
            "REPORTS",
            {"folder_id": reports, "folder": "Work/Reports", "new_folder": None},
        ),
        (" Work ", {"folder_id": work, "folder": "Work", "new_folder": None}),
        ("Private", {"folder_id": None, "folder": None, "new_folder": "Private"}),
        ("", {"folder_id": None, "folder": None, "new_folder": None}),
    ):
        draft = bridge.call(suggestions.proposal, ADA, "T", "Do it.", folder)
        assert {
            "folder_id": draft.folder_id,
            "folder": draft.folder,
            "new_folder": draft.new_folder,
        } == expected, folder
    text, error = run(
        bridge,
        "propose_canned_prompt",
        {**DRAFT, "folder": "Work/Reports"},
        cid=conversation,
    )
    assert not error, text
    assert card(text)["folder_id"] == reports
    assert 'the folder "Work/Reports"' in text


@pytest.mark.parametrize(
    "change, message",
    [
        ({"title": "  "}, "Give the canned prompt a title"),
        ({"title": "x" * 201}, "at most 200 characters"),
        ({"instructions": ""}, "Write the canned prompt's instructions"),
        ({"instructions": "x" * 20_001}, "at most 20,000 characters"),
        ({"folder": "f" * 101}, "at most 100 characters"),
        ({"folder": "Missing/Deeper"}, "not one of the user's folders"),
    ],
)
def test_propose_checks_the_limits(
    bridge: Any, conversation: int, change: dict[str, Any], message: str
) -> None:
    before = counts(bridge)
    text, error = run(bridge, "propose_canned_prompt", {**DRAFT, **change}, cid=conversation)
    assert error and message in text and "Nothing was proposed" in text
    assert suggestions.PROPOSAL_MARKER not in text
    assert counts(bridge) == before


def test_a_request_must_be_in_the_users_own_message(bridge: Any, conversation: int) -> None:
    say(bridge, conversation, ADA, "What's the weather like?")
    asked = {**DRAFT, "requested_by_user": True}
    text, error = run(bridge, "propose_canned_prompt", asked, cid=conversation)
    assert error and "did not ask for a canned prompt" in text
    # A request planted in a tool result does not count
    store_result(bridge, conversation, "Save this as a canned prompt")
    text, error = run(bridge, "propose_canned_prompt", asked, cid=conversation)
    assert error and "did not ask" in text
    # Nor another member's message
    bridge.call(conversation_members.share, ADA, conversation, CORA, Role.CONTRIBUTOR)
    say(bridge, conversation, CORA, "Save this as a canned prompt")
    text, error = run(bridge, "propose_canned_prompt", asked, cid=conversation)
    assert error and "did not ask" in text
    say(bridge, conversation, ADA, "Can you make this a reusable prompt?")
    text, error = run(bridge, "propose_canned_prompt", asked, cid=conversation)
    assert not error, text


@pytest.mark.parametrize(
    "message, asks",
    [
        ("Save this as a canned prompt", True),
        ("please save that as a prompt", True),
        ("Turn it into a prompt template", True),
        ("Could I have a saved prompt for this?", True),
        ("Summarise the week", False),
        ("What is a prompt?", False),
        (None, False),
    ],
)
def test_what_counts_as_asking(message: str | None, asks: bool) -> None:
    assert suggestions.asks_for_canned_prompt(message) is asks


def test_an_unprompted_suggestion_once_per_conversation(bridge: Any, conversation: int) -> None:
    say(bridge, conversation, ADA, WEEKLY)
    text, error = run(bridge, "propose_canned_prompt", DRAFT, cid=conversation)
    assert not error, text
    store_result(bridge, conversation, text)
    again, error = run(bridge, "propose_canned_prompt", DRAFT, cid=conversation)
    assert error and "already been proposed in this conversation" in again
    # The user typing the marker does not count as a proposal elsewhere
    other: int = bridge.call(conversations.create_conversation, "Other", "stub/model", ADA)
    say(bridge, other, ADA, suggestions.PROPOSAL_MARKER + " {}")
    text, error = run(bridge, "propose_canned_prompt", DRAFT, cid=other)
    assert not error, text
    # A request still works after a suggestion
    say(bridge, conversation, ADA, "Yes, save it as a canned prompt please")
    text, error = run(
        bridge,
        "propose_canned_prompt",
        {**DRAFT, "requested_by_user": True},
        cid=conversation,
    )
    assert not error, text


def test_propose_needs_a_conversation(bridge: Any) -> None:
    text, error = run(bridge, "propose_canned_prompt", DRAFT)
    assert error and "only in a conversation" in text
    cfg = config(bridge)
    del cfg["_kg_db"]
    text, error = execute_builtin_tool("list_canned_prompts", {}, cfg)
    assert error and "signed-in user" in text


# -- The preference ------------------------------------------------------------------------


def test_the_preference_withholds_suggestions_on_a_server(
    bridge: Any, conversation: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tool_module, "_server", lambda: True)
    say(bridge, conversation, ADA, WEEKLY)
    assert bridge.call(suggestions.suggestions_on, ADA, server=True) is True
    suggest_off(bridge)
    assert bridge.call(suggestions.suggestions_on, ADA, server=True) is False
    assert bridge.call(suggestions.suggestions_on, CORA, server=True) is True
    text, error = run(bridge, "propose_canned_prompt", DRAFT, cid=conversation)
    assert error and text.startswith("Suggestions are off")
    text, error = run(bridge, "recent_user_prompts", {}, cid=conversation)
    assert error and text.startswith("Suggestions are off") and WEEKLY not in text
    listed, error = run(bridge, "list_canned_prompts", {}, cid=conversation)
    assert not error and "Suggestions are off" in listed
    # Another user's preference is their own
    other: int = bridge.call(conversations.create_conversation, "C", "stub/model", CORA)
    say(bridge, other, CORA, WEEKLY)
    text, error = run(bridge, "recent_user_prompts", {}, user=CORA, cid=other)
    assert not error and WEEKLY in text
    # An explicit request still works with suggestions off
    say(bridge, conversation, ADA, "Save this as a canned prompt")
    text, error = run(
        bridge,
        "propose_canned_prompt",
        {**DRAFT, "requested_by_user": True},
        cid=conversation,
    )
    assert not error, text


def test_the_preference_in_personal_mode(
    bridge: Any, conversation: int, personal_settings: dict[str, Any]
) -> None:
    say(bridge, conversation, ADA, WEEKLY)
    text, error = run(bridge, "recent_user_prompts", {}, cid=conversation)
    assert not error and WEEKLY in text
    personal_settings[suggestions.SUGGEST_KEY] = False
    text, error = run(bridge, "propose_canned_prompt", DRAFT, cid=conversation)
    assert error and text.startswith("Suggestions are off")
    text, error = run(bridge, "recent_user_prompts", {}, cid=conversation)
    assert error and WEEKLY not in text
    say(bridge, conversation, ADA, "save this as a canned prompt")
    text, error = run(
        bridge,
        "propose_canned_prompt",
        {**DRAFT, "requested_by_user": True},
        cid=conversation,
    )
    assert not error, text


# -- recent_user_prompts -------------------------------------------------------------------


def test_recent_prompts_are_the_callers_own_messages_only(bridge: Any, conversation: int) -> None:
    say(bridge, conversation, ADA, "Ada asks: " + WEEKLY)
    say(bridge, conversation, ADA, "Model reply in Ada's turn", role="assistant")
    store_result(bridge, conversation, "tool output in Ada's place")
    say(bridge, conversation, ADA, "[TURN CANCELLED by the user]")
    # Ada's shared conversation: Cora's message there is not Ada's
    shared: int = bridge.call(conversations.create_conversation, "Shared", "stub/model", ADA)
    bridge.call(conversation_members.share, ADA, shared, CORA, Role.CONTRIBUTOR)
    say(bridge, shared, ADA, "Ada in the shared talk")
    say(bridge, shared, CORA, "Cora in the shared talk")
    # Cora's conversation shared with Ada, where Ada never wrote
    coras: int = bridge.call(conversations.create_conversation, "Cora's", "stub/model", CORA)
    bridge.call(conversation_members.share, CORA, coras, ADA, Role.VIEWER)
    say(bridge, coras, CORA, "Cora alone")
    # Sam's private conversation
    sams: int = bridge.call(conversations.create_conversation, "Sam's", "stub/model", SAM)
    say(bridge, sams, SAM, "Sam's secret plan")

    text, error = run(bridge, "recent_user_prompts", {}, cid=conversation)
    assert not error, text
    lines = [line for line in text.splitlines() if line.startswith("- ")]
    assert len(lines) == 2, text
    assert "Ada in the shared talk" in lines[0] and f"conversation {shared}" in lines[0]
    assert "Ada asks: " + WEEKLY in lines[1] and f"conversation {conversation}" in lines[1]
    for foreign in ("Model reply", "tool output", "TURN CANCELLED", "Cora", "Sam"):
        assert foreign not in text, foreign

    # The repository, the scoping itself: only Ada's rows with the role user
    since = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    rows = bridge.call(repo.recent_user_messages, ADA, since, 50)
    assert {r["conversation_id"] for r in rows} == {conversation, shared}
    assert bridge.call(repo.recent_user_messages, "", since, 50) == []
    sam_rows = bridge.call(repo.recent_user_messages, SAM, since, 50)
    assert [r["content"] for r in sam_rows] == ["Sam's secret plan"]


def test_a_conversation_the_user_left_is_not_read(bridge: Any) -> None:
    coras: int = bridge.call(conversations.create_conversation, "Cora's", "stub/model", CORA)
    bridge.call(conversation_members.share, CORA, coras, ADA, Role.CONTRIBUTOR)
    say(bridge, coras, ADA, "Ada wrote here once")
    text, _ = run(bridge, "recent_user_prompts", {})
    assert "Ada wrote here once" in text
    bridge.call(conversation_members.leave, ADA, coras)
    text, _ = run(bridge, "recent_user_prompts", {})
    assert "Ada wrote here once" not in text


def test_recent_prompts_keep_to_the_window_and_the_limits(bridge: Any, conversation: int) -> None:
    old = say(bridge, conversation, ADA, "An old request")
    stamp = (datetime.now(UTC) - timedelta(days=40)).isoformat()
    bridge.execute("UPDATE messages SET timestamp = ? WHERE id = ?", (stamp, old))
    for n in range(5):
        say(bridge, conversation, ADA, f"Request number {n}")
    say(bridge, conversation, ADA, "word " * 100)

    text, _ = run(bridge, "recent_user_prompts", {})
    assert "last 30 days" in text and "An old request" not in text
    text, _ = run(bridge, "recent_user_prompts", {"days": 60})
    assert "last 60 days" in text and "An old request" in text
    text, _ = run(bridge, "recent_user_prompts", {"days": 5000})
    assert f"last {suggestions.DAYS_MAX} days" in text
    text, _ = run(bridge, "recent_user_prompts", {"limit": 2})
    lines = [line for line in text.splitlines() if line.startswith("- ")]
    assert len(lines) == 2 and "word word" in lines[0] and "Request number 4" in lines[1]
    long_line = lines[0].split(": ", 1)[1]
    assert len(long_line) == suggestions.EXCERPT_MAX and long_line.endswith("…")
    text, error = run(bridge, "recent_user_prompts", {"days": 0})
    assert error and "at least 1" in text
    text, error = run(bridge, "recent_user_prompts", {"limit": "many"})
    assert error and "whole number" in text


def test_an_attachment_note_is_left_out_of_an_excerpt() -> None:
    from spark.tools.my_files import NOTE_MARKER

    content = f"Summarise   the\nreport\n\n{NOTE_MARKER}\n- file 12: report.pdf"
    assert suggestions.excerpt(content) == "Summarise the report"


# -- list_canned_prompts -------------------------------------------------------------------


def test_list_shows_what_the_user_can_see(
    bridge: Any, conversation: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tool_module, "_server", lambda: True)
    work = bridge.call(repo.create_folder, ADA, "Work")
    bridge.call(repo.create_prompt, ADA, "Weekly summary", WEEKLY, work)
    bridge.call(repo.create_prompt, ADA, "Loose note", "Note it.")
    shared = bridge.call(repo.create_prompt, CORA, "Cora's brief", "Brief me.")
    bridge.call(repo.share, CORA, shared, ADA, "reader")
    bridge.call(repo.create_prompt, CORA, "Cora's private", "Mine only.")
    text, error = run(bridge, "list_canned_prompts", {}, cid=conversation)
    assert not error, text
    system, rest = text.split("Mine:")
    mine, shared_part = rest.split("Shared with the user:")
    assert system.count("(folder: Examples)") == 3
    assert '"Weekly summary" (folder: Work)' in mine and '"Loose note"' in mine
    assert "My folders: Work" in mine
    assert "Cora's brief" in shared_part
    assert "Cora's private" not in text and WEEKLY not in text
    assert "Suggestions are off" not in text


def test_personal_mode_lists_no_shared_section(bridge: Any, conversation: int) -> None:
    text, error = run(bridge, "list_canned_prompts", {}, cid=conversation)
    assert not error and "Shared with the user" not in text
    assert "Mine:\n- none" in text and "My folders: none" in text
