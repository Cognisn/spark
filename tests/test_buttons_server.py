"""Buttons in server mode (PostgreSQL, warden users, real turns on the stub model, a
KVASIR-like MCP server granted by role), TB6 to TB13.

Ada (power user) owns a conversation shared with Cora (Contributor) and Vic (Read-only);
Sam is a stranger. Every click and state check runs as the person clicking:

* a forged id, another conversation's button, a stranger and a removed member get 404;
* a Read-only member runs read buttons and sees write buttons disabled with the reason;
* a bulk write confirms first, with a token only its own person can use once, in time;
* a tool reclassified destructive or switched off after creation is refused at the click;
* a person without the MCP grant sees the button disabled and is refused;
* reply choices need the right to send, take one choice, and lock for everyone;
* the next turn carries SPARK's note of the clicks; every step is audited.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from spark import files as files_pkg
from spark.buttons import classes, clicks, note, store
from spark.buttons.tool import parse_line
from spark.identity import audit as spark_audit
from spark.mode import Mode
from tests.button_helpers import (
    KVASIR_CLASSES,
    Kvasir,
    Script,
    kvasir_manager,
    system_text,
    turn_context_text,
)
from tests.test_user_scoping_web import client, host, server_db  # noqa: F401

pytestmark = pytest.mark.postgres


class _Settings:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    def get(self, key: str, default: Any = None, **_: Any) -> Any:
        return self.values.get(key, default)


def _set_setting(client: TestClient, key: str, value: Any) -> None:
    source = client.app.state.instance_settings  # type: ignore[attr-defined]

    async def store_it() -> None:
        await source.set(key, value, actor="test")

    client.portal.call(store_it)  # type: ignore[attr-defined]


def _grant(client: TestClient, *roles: str) -> None:
    _set_setting(
        client,
        "mcp.servers",
        [
            {
                "name": "kvasir",
                "transport": "http",
                "url": "https://kvasir.example.com/mcp",
                "roles": list(roles),
            }
        ],
    )


@pytest.fixture
def team(client: TestClient, tmp_path: Path) -> Iterator[dict[str, Any]]:  # noqa: F811
    from spark.identity.permissions import POWER_USER, USER
    from tests.test_conversation_sharing_web import (
        install_runtime,
        new_conversation,
        person,
        share,
    )
    from tests.test_projects_web import ADA, CORA, SAM, VIC

    files_pkg.configure(
        _Settings({"files.root": str(tmp_path / "volume")}),
        data_dir=tmp_path,
        runtime_mode=Mode.SERVER,
    )
    clicks.forget_state()
    script = Script()
    install_runtime(client.app, script, ("user", "power_user", "auditor", "administrator"))  # type: ignore[arg-type]
    kvasir = Kvasir()
    manager = kvasir_manager(kvasir)

    async def connect() -> None:
        await manager.connect_all()
        await manager.list_all_tools()

    client.portal.call(connect)  # type: ignore[attr-defined]
    app: Any = client.app
    app.state.mcp_manager = manager
    app.state.conversation_manager._mcp_manager = manager
    _grant(client, POWER_USER, USER)
    _set_setting(client, classes.CLASSES_SETTING, dict(KVASIR_CLASSES))
    people = {
        "ada": person(client, ADA, POWER_USER),
        "cora": person(client, CORA, USER),
        "vic": person(client, VIC, USER),
        "sam": person(client, SAM, USER),
    }
    cid = new_conversation(people["ada"])
    assert share(people["ada"], cid, people["cora"], "contributor").json()["status"] == "added"
    assert share(people["ada"], cid, people["vic"], "viewer").json()["status"] == "added"
    try:
        yield {"client": client, "script": script, "kvasir": kvasir, "people": people, "cid": cid}
    finally:
        files_pkg.reset()


def _results(team: dict[str, Any], who: str, cid: int) -> list[str]:
    from tests.test_charts_sharing_web import _results as read

    return read(team["people"][who], cid)


def send(
    team: dict[str, Any],
    who: str,
    message: str,
    *planned: tuple[str, dict[str, Any]],
    cid: int | None = None,
) -> list[str]:
    target = cid or team["cid"]
    team["script"].planned.extend(planned)
    sent = team["people"][who].browser.post(f"/chat/{target}/api/send", json={"message": message})
    assert sent.status_code == 200, sent.text
    return _results(team, who, target)


def events(team: dict[str, Any], action: str) -> list[Any]:
    from tests.test_conversation_sharing_web import events as read

    return read(team["client"], action)


TAG_TOGGLE = {
    "kind": "toggle",
    "label": "Relevant",
    "list": {
        "read": {"tool": "get_document_tags", "arguments": {"document_id": "doc-1"}},
        "path": ["tags"],
        "value": "relevant",
        "write": {
            "tool": "update_document_tags",
            "arguments": {"document_id": "doc-1"},
            "list_argument": "tags",
        },
    },
}
READ_TAGS = {
    "kind": "action",
    "label": "Show tags",
    "call": {"tool": "get_document_tags", "arguments": {"document_id": "doc-2"}},
}
TAG_ALL = {
    "kind": "action",
    "label": "Tag both reviewed",
    "call": {
        "tool": "update_document_tags",
        "arguments": {"document_ids": ["doc-1", "doc-2"], "tags": ["reviewed"]},
    },
    "targets": "document_ids",
}
REPLY = {"options": [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}]}


def add(
    team: dict[str, Any], who: str = "ada", cid: int | None = None, **data: Any
) -> dict[str, Any]:
    found = send(team, who, "Show me the documents", ("add_buttons", data), cid=cid)
    ref = parse_line(found[-1])
    assert ref is not None, found
    got = team["people"][who].browser.get(f"/buttons/api/sets/{ref['set']}")
    assert got.status_code == 200, got.text
    view: dict[str, Any] = got.json()["set"]
    return view


def view_of(team: dict[str, Any], who: str, set_id: str) -> Any:
    return team["people"][who].browser.get(f"/buttons/api/sets/{set_id}")


def click(team: dict[str, Any], who: str, button_id: str, body: Any = None) -> Any:
    return team["people"][who].browser.post(f"/buttons/api/{button_id}/click", json=body or {})


def ids(view: dict[str, Any]) -> list[str]:
    return [b["id"] for b in view["buttons"]]


def test_each_person_sees_the_set_as_themselves(team: dict[str, Any]) -> None:
    view = add(team, buttons=[TAG_TOGGLE, READ_TAGS, TAG_ALL], reply=REPLY)
    cora = view_of(team, "cora", view["id"]).json()["set"]
    assert [b["enabled"] for b in cora["buttons"]] == [True, True, True]
    assert cora["reply"]["can_choose"]
    vic = view_of(team, "vic", view["id"]).json()["set"]
    assert [b["enabled"] for b in vic["buttons"]] == [False, True, False]
    assert vic["buttons"][0]["reason"] == "Read-only members can use read buttons only."
    assert not vic["reply"]["can_choose"]
    assert view_of(team, "sam", view["id"]).status_code == 404
    assert view_of(team, "sam", "forged-set-id").status_code == 404
    assert events(team, spark_audit.BUTTONS_ADDED)


def test_clicks_run_as_the_person_by_role(team: dict[str, Any]) -> None:
    view = add(team, buttons=[TAG_TOGGLE, READ_TAGS])
    toggle, read = ids(view)
    kvasir: Kvasir = team["kvasir"]
    refused = click(team, "vic", toggle)
    assert refused.status_code == 403 and "Read-only" in refused.json()["message"]
    assert kvasir.calls == []
    assert click(team, "vic", read).json()["status"] == "done"
    assert click(team, "sam", toggle).status_code == 404
    assert click(team, "sam", "forged-button-id").status_code == 404
    done = click(team, "cora", toggle)
    assert done.json()["state"] == "on" and "relevant" in kvasir.tags["doc-1"]
    # Vic sees the state of a write toggle through its read call.
    states = team["people"]["vic"].browser.get(f"/buttons/api/state?ids={toggle}").json()
    assert states["states"] == {toggle: "on"}
    assert (
        team["people"]["sam"].browser.get(f"/buttons/api/state?ids={toggle}").json()["states"] == {}
    )
    assert events(team, spark_audit.BUTTON_CLICKED)
    assert events(team, spark_audit.BUTTON_REFUSED)


def test_another_conversations_button_and_a_removed_member(team: dict[str, Any]) -> None:
    from tests.test_conversation_sharing_web import new_conversation

    people = team["people"]
    own = new_conversation(people["sam"], "Sam's own")
    sams = add(team, "sam", cid=own, buttons=[READ_TAGS])
    for who in ("ada", "cora", "vic"):
        assert click(team, who, ids(sams)[0]).status_code == 404, who
        assert view_of(team, who, sams["id"]).status_code == 404, who
    view = add(team, buttons=[READ_TAGS])
    assert click(team, "cora", ids(view)[0]).json()["status"] == "done"
    removed = people["ada"].browser.delete(
        f"/conversations/api/{team['cid']}/members/{people['cora'].guid}"
    )
    assert removed.status_code == 200, removed.text
    assert click(team, "cora", ids(view)[0]).status_code == 404
    assert view_of(team, "cora", view["id"]).status_code == 404


def test_a_bulk_confirmation_is_the_clickers_once_and_in_time(
    team: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    bulk = ids(add(team, buttons=[TAG_ALL]))[0]
    asked = click(team, "cora", bulk).json()
    assert asked["status"] == "confirm" and asked["confirmation"]["count"] == 2
    token = asked["confirmation"]["token"]
    assert click(team, "ada", bulk, {"confirmation": token}).status_code == 403
    assert click(team, "vic", bulk, {"confirmation": token}).status_code == 403
    assert team["kvasir"].calls == []
    assert click(team, "cora", bulk, {"confirmation": token}).json()["status"] == "done"
    assert team["kvasir"].tags["doc-2"] == ["reviewed"]
    assert click(team, "cora", bulk, {"confirmation": token}).status_code == 403
    late = click(team, "cora", bulk).json()["confirmation"]["token"]
    start = store.now()
    monkeypatch.setattr(
        store, "now", lambda: start + store.CONFIRMATION_LIFETIME + timedelta(seconds=1)
    )
    expired = click(team, "cora", bulk, {"confirmation": late})
    assert expired.status_code == 403 and "expired" in expired.json()["message"]


def test_reclassified_switched_off_and_ungranted(team: dict[str, Any]) -> None:
    from spark.identity.permissions import POWER_USER

    client = team["client"]
    toggle, read = ids(add(team, buttons=[TAG_TOGGLE, READ_TAGS]))
    _set_setting(
        client, classes.CLASSES_SETTING, {**KVASIR_CLASSES, "update_document_tags": "destructive"}
    )
    refused = click(team, "cora", toggle)
    assert refused.status_code == 403 and "destructive" in refused.json()["message"]
    _set_setting(client, classes.CLASSES_SETTING, dict(KVASIR_CLASSES))
    _set_setting(client, classes.DISABLED_SETTING, ["get_document_tags"])
    refused = click(team, "cora", read)
    assert refused.status_code == 403 and "switched off" in refused.json()["message"]
    _set_setting(client, classes.DISABLED_SETTING, [])
    # Cora's role loses the MCP grant: the button is disabled for her, with the reason.
    _grant(client, POWER_USER)
    fresh = add(team, buttons=[READ_TAGS])
    seen = view_of(team, "cora", fresh["id"]).json()["set"]
    assert not seen["buttons"][0]["enabled"]
    assert seen["buttons"][0]["reason"] == "You do not have the get_document_tags tool."
    refused = click(team, "cora", read)
    assert refused.status_code == 403 and "do not have" in refused.json()["message"]
    assert click(team, "ada", read).json()["status"] == "done"
    assert not [c for c in team["kvasir"].calls if c[0] == "update_document_tags"]


def test_reply_choices_and_the_note(team: dict[str, Any]) -> None:
    view = add(team, buttons=[TAG_TOGGLE], reply=REPLY)
    url = f"/buttons/api/{view['id']}/choose"
    people = team["people"]
    assert people["vic"].browser.post(url, json={"options": ["yes"]}).status_code == 403
    assert people["sam"].browser.post(url, json={"options": ["yes"]}).status_code == 404
    assert click(team, "cora", ids(view)[0]).json()["state"] == "on"
    chosen = people["cora"].browser.post(url, json={"options": ["no"]})
    assert chosen.status_code == 200 and chosen.json()["message"] == "No"
    assert people["ada"].browser.post(url, json={"options": ["yes"]}).status_code == 409
    seen = view_of(team, "ada", view["id"]).json()["set"]["reply"]
    assert seen["locked"] and seen["chosen"] == ["no"] and not seen["chosen_by_me"]
    assert events(team, spark_audit.BUTTON_REPLY_CHOSEN)
    send(team, "cora", "No")
    system = turn_context_text(team["script"].requests[-1])
    assert note.HEADING not in system_text(team["script"].requests[-1])
    assert note.HEADING in system
    assert '- The user turned "Relevant" on (update_document_tags) on doc-1: done.' in system
    assert '- The user chose the reply option "No" (id no).' in system


def test_another_members_click_is_named_as_such(team: dict[str, Any]) -> None:
    view = add(team, buttons=[READ_TAGS])
    assert click(team, "vic", ids(view)[0]).json()["status"] == "done"
    send(team, "ada", "What did they look at?")
    system = turn_context_text(team["script"].requests[-1])
    assert note.HEADING not in system_text(team["script"].requests[-1])
    assert '- Another member clicked "Show tags" (get_document_tags) on doc-2: done.' in system


def test_private_tools_cannot_be_bound_in_a_shared_conversation(team: dict[str, Any]) -> None:
    memory = {
        "kind": "action",
        "label": "My memories",
        "call": {"tool": "list_memories", "arguments": {}},
    }
    found = send(team, "ada", "Show my memories", ("add_buttons", {"buttons": [memory]}))
    assert "No buttons were added" in found[-1] and "list_memories" in found[-1]


def test_only_an_administrator_classes_tools(team: dict[str, Any]) -> None:
    from tests.test_conversation_sharing_web import person

    for who in ("ada", "cora"):
        assert team["people"][who].browser.get("/buttons/api/tools").status_code == 403, who
        assert team["people"][who].browser.get("/admin/button-tools").status_code == 404, who
    admin = person(team["client"], "root@example.com", "administrator")
    listing = admin.browser.get("/buttons/api/tools")
    assert listing.status_code == 200, listing.text
    rows = {t["name"]: t for t in listing.json()["tools"]}
    assert rows["update_document_tags"]["source"] == "mcp"
    assert rows["update_document_tags"]["class"] == "write"
    assert listing.json()["save_url"] == "/settings/api/instance"
    assert admin.browser.get("/admin/button-tools").status_code == 200


def test_a_private_tool_button_is_refused_once_the_conversation_is_shared(
    team: dict[str, Any],
) -> None:
    from tests.test_conversation_sharing_web import new_conversation, share

    people = team["people"]
    own = new_conversation(people["ada"], "Ada's own")
    memory = {
        "kind": "action",
        "label": "My memories",
        "call": {"tool": "list_memories", "arguments": {}},
    }
    view = add(team, "ada", cid=own, buttons=[memory])
    assert view["buttons"][0]["enabled"]
    assert share(people["ada"], own, people["cora"], "viewer").json()["status"] == "added"
    refused = click(team, "ada", ids(view)[0])
    assert refused.status_code == 403
    assert refused.json()["message"] == "You do not have the list_memories tool."
