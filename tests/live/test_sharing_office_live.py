"""Skills sharing, canned prompts, Office documents and the chat page on the live stack, as
users meet them (wave 57, kick-off scope 1; SC1 to SC17).

Server mode, on the slot's live stack, with the administrator and three invited Users:
Alice (given a skill read-only, later unshared), Bob (given it as modifier, later its
owner) and Carol, to whom nothing is shared. The tests run in file order:

1. skills: the three page sections; a skill shared read-only and as modifier, used by
   each, edited by the modifier and refused to the reader, invisible and 404 to Carol;
   unshared; transferred (the former owner keeps modifier); the instance folder's skills
   of an earlier release moved to the earliest administrator and shared read-only with
   everyone;
2. canned prompts in folders, shared, transferred and refused likewise; in Chromium the
   chat drop-down fills the prompt box without sending and Return sends, the disclaimer
   is there and the box grows;
3. the model's canned prompt proposals (SC16, SC17): the approval prompt on the tool's
   first use, the card while the reply is still streaming and after a reload, saved
   only when the user presses Save; recent_user_prompts returning only the caller's own
   messages; suggestions withheld when the user's setting is off;
4. Word and PowerPoint documents with a rendered chart, a diagram and a formatted table,
   opened and checked; a report skill's synthetic template producing a document in that
   template; a refused document reported to the model as an error; rendering offline
   inside the image;
5. the plan top-up hint once a managed instance's plan is used up (wave 49's tooling,
   decision 421).

Every model turn is scripted for the stack's model stub through conduit's Ollama
adapter (decision 420); no live model call is made. People, organisations, templates
and addresses are synthetic.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.live import managed_plans as mp
from tests.live import sharing_office as so
from tests.live.client import named
from tests.live.conftest import Person, Stack, invite_and_accept, wait_for
from tests.live.live_helpers import (
    bundled_skills,
    call64,
    chats_since,
    instance,
    new_conversation,
    ok,
    preview_card,
    tool_records,
)
from tests.template_helpers import (
    BODY_STYLE,
    CLIENT_PLACEHOLDER,
    CONTENT_LAYOUT,
    COVER_LAYOUT,
    FOOTER,
    ORGANISATION,
    TABLE_STYLE,
    powerpoint_template,
    word_template,
)

pytestmark = [pytest.mark.integration, pytest.mark.timeout(1800)]

#: The Chromium debugging port, past the ones the other live modules use (N+60 to N+63).
CDP_OFFSET = 64

SALES = {
    "type": "bar",
    "data": {
        "columns": ["Quarter", "Seedlings"],
        "rows": [["Q1", 120], ["Q2", 180], ["Q3", 150], ["Q4", 210]],
    },
    "encoding": {"x": "Quarter", "y": "Seedlings"},
}
FLOW = 'flowchart LR\n  A["Sow"] --> B["Prick out"] --> C["Plant out"]'
TABLE_ROWS: list[list[Any]] = [
    ["Site", "Seedlings", "Share", "Cost"],
    ["Creek mouth", 1200, 41.5, 1234.5],
    ["Upper ridge", 950, 32.9, 980.25],
    [{"text": "Total", "bold": True}, 2150, 74.4, 2214.75],
]
TABLE_FORMATS = ["text", "integer", "percent", "currency"]


@dataclass
class Team:
    admin: Person
    alice: Person
    bob: Person
    carol: Person
    model_id: str
    run: str
    state: dict[str, Any] = field(default_factory=dict)


@pytest.fixture(scope="module")
def carol(stack: Stack, admin: Person, configured: None) -> Iterator[Person]:
    person = invite_and_accept(stack, admin, f"carol-{stack.run}@example.com", "user")
    yield person
    person.browser.close()


@pytest.fixture(scope="module")
def team(
    stack: Stack,
    admin: Person,
    alice: Person,
    bob: Person,
    carol: Person,
    model_id: str,
) -> Team:
    # Documents are made only when the instance lets the model write them (read_write).
    instance(admin, {"embedded_tools.documents.mode": "read_write"})
    return Team(admin, alice, bob, carol, model_id, stack.run.lower())


def _shots(stack: Stack) -> Path:
    return stack.sandbox / "browser" / stack.run / "sharing-office"


def _loads(stack: Stack, person: Person, model_id: str, name: str, heading: str) -> bool:
    """Whether use_skill loads ``name`` for the person (its heading reaches the prompt)."""
    conv = new_conversation(person, model_id, f"Use {name}")
    _e, _first, follow = tool_records(
        stack, person, conv, f"Load {name}.", "use_skill", {"skill_name": name}
    )
    return "is loaded" in follow["last"] and heading in follow["system"]


# -- 1. skills -----------------------------------------------------------------------------


def test_a_shared_skill_is_used_by_each_role_and_hidden_from_everyone_else(
    stack: Stack, team: Team
) -> None:
    """SC6 to SC8: a skill shared read-only with Alice and as modifier with Bob is in their
    Shared section with the owner and role, offered to and loaded by each; Bob edits it,
    Alice is refused (403); Carol neither lists it nor reaches it (404 on every route)."""
    name = f"team-brief-{team.run}"
    heading = f"Team brief {team.run}"
    skill_id = so.import_skill(team.admin, name, so.skill_md(name, heading))
    team.state["skill"] = (name, heading, skill_id)
    for person, role in ((team.alice, "reader"), (team.bob, "modifier")):
        body = {"id": skill_id, "user_id": person.warden_id, "role": role}
        assert ok(team.admin.browser.post("/skills/api/share", json=body))["outcome"] == "added"
    shares = ok(team.admin.browser.get(f"/skills/api/shares?id={skill_id}"))
    assert {p["user_guid"]: p["role"] for p in shares["people"]} == {
        team.alice.guid: "reader",
        team.bob.guid: "modifier",
    }, shares
    assert so.skill_entry(team.admin, name)["shared"] == {"everyone": None, "people": 2}

    for person, role, can_edit in (
        (team.alice, "reader", False),
        (team.bob, "modifier", True),
    ):
        entry = so.skill_entry(person, name)
        assert entry["section"] == "shared" and entry["role"] == role, entry
        assert entry["can_edit"] is can_edit and entry["owner"], entry
        assert entry["offered"] and entry["valid"], entry
        assert _loads(stack, person, team.model_id, name, heading), f"{role} could not load it"

    edited = so.skill_md(name, heading, f"Bob's edit {team.run}: four lines, not three.")
    refused = team.alice.browser.post(
        "/skills/api/update", json={"id": skill_id, "skill_md": edited}
    )
    assert refused.status_code == 403, refused.text
    ok(team.bob.browser.post("/skills/api/update", json={"id": skill_id, "skill_md": edited}))
    viewed = ok(team.admin.browser.get(f"/skills/api/view?id={skill_id}"))
    assert f"Bob's edit {team.run}" in viewed["body"], viewed["body"]
    assert (
        f"Bob's edit {team.run}"
        in ok(team.alice.browser.get(f"/skills/api/view?id={skill_id}"))["body"]
    )
    for path, body in (
        (
            "/skills/api/share",
            {"id": skill_id, "user_id": team.carol.warden_id, "role": "reader"},
        ),
        ("/skills/api/transfer", {"id": skill_id, "user_id": team.carol.warden_id}),
    ):
        assert team.bob.browser.post(path, json=body).status_code == 403, path

    assert not so.sees_skill(team.carol, name)
    carol = team.carol.browser
    assert carol.get(f"/skills/api/view?id={skill_id}").status_code == 404
    assert carol.get(f"/skills/api/download?id={skill_id}").status_code == 404
    assert carol.get(f"/skills/api/shares?id={skill_id}").status_code == 404
    for path, body in (
        ("/skills/api/update", {"id": skill_id, "skill_md": edited}),
        (
            "/skills/api/share",
            {"id": skill_id, "user_id": team.carol.warden_id, "role": "reader"},
        ),
        ("/skills/api/delete", {"id": skill_id}),
    ):
        assert carol.post(path, json=body).status_code == 404, path
    assert not _loads(stack, team.carol, team.model_id, name, heading), "Carol loaded it"


def test_an_unshared_skill_is_gone_and_a_transfer_keeps_the_former_owner_as_modifier(
    stack: Stack, team: Team
) -> None:
    """SC7, SC8: unshared, the skill is gone for Alice (404, not offered); transferred to
    Bob it is his in My Skills, and the administrator keeps it as modifier in Shared
    (edits, but neither shares nor deletes). The page's three sections hold the built-in
    skills, the administrator's own and the skill shared with them."""
    name, heading, skill_id = team.state["skill"]
    ok(
        team.admin.browser.post(
            "/skills/api/unshare", json={"id": skill_id, "user_guid": team.alice.guid}
        )
    )
    assert not so.sees_skill(team.alice, name)
    assert team.alice.browser.get(f"/skills/api/view?id={skill_id}").status_code == 404
    assert not _loads(stack, team.alice, team.model_id, name, heading), "unshared but loaded"

    desk = f"desk-notes-{team.run}"
    so.import_skill(team.admin, desk, so.skill_md(desk, f"Desk notes {team.run}"))
    ok(
        team.admin.browser.post(
            "/skills/api/transfer", json={"id": skill_id, "user_id": team.bob.warden_id}
        )
    )

    entry = so.skill_entry(team.bob, name)
    assert entry["section"] == "mine" and entry["role"] == "owner", entry
    assert entry["shared"]["people"] == 1, entry
    former = so.skill_entry(team.admin, name)
    assert former["section"] == "shared" and former["role"] == "modifier", former
    assert former["can_edit"] is True, former
    again = so.skill_md(name, heading, f"Edited by the former owner {team.run}.")
    ok(team.admin.browser.post("/skills/api/update", json={"id": skill_id, "skill_md": again}))
    body = {"id": skill_id, "user_id": team.alice.warden_id, "role": "reader"}
    assert team.admin.browser.post("/skills/api/share", json=body).status_code == 403
    assert team.admin.browser.post("/skills/api/delete", json={"id": skill_id}).status_code == 403
    shares = ok(team.bob.browser.get(f"/skills/api/shares?id={skill_id}"))
    assert shares["people"] == [
        {
            "user_guid": team.admin.guid,
            "name": shares["people"][0]["name"],
            "role": "modifier",
        }
    ], shares
    assert _loads(stack, team.bob, team.model_id, name, heading)

    sections: dict[str, set[str]] = {}
    for skill in so.skills(team.admin):
        sections.setdefault(skill["section"], set()).add(skill["name"])
    assert set(sections) == {"system", "mine", "shared"}, sections
    assert sections["system"] == set(bundled_skills()), sections["system"]
    assert desk in sections["mine"] and name in sections["shared"], sections


def test_the_instance_skills_of_an_earlier_release_are_moved_and_shared_with_everyone(
    stack: Stack, team: Team
) -> None:
    """Decision 398: a skill left in web's instance folder by an earlier release is moved
    to the earliest administrator's My Skills on the next skills request, shared
    read-only with everyone, its folder set aside; every user then sees it in Shared as
    a reader, may load it and may not change it."""
    name = f"legacy-guide-{team.run}"
    heading = f"Legacy guide {team.run}"
    so.write_instance_skill(stack, name, so.skill_md(name, heading))
    ok(team.admin.browser.post("/skills/api/reload"))
    wait_for(lambda: so.sees_skill(team.admin, name), 60, "the instance skill moved")

    entry = so.skill_entry(team.admin, name)
    assert entry["section"] == "mine" and entry["role"] == "owner", entry
    assert entry["shared"] == {"everyone": "reader", "people": 0}, entry
    assert name not in so.instance_folder(stack), so.instance_folder(stack)
    assert so.adopted(stack, name), "the moved folder was not set aside"
    for person in (team.alice, team.carol):
        found = so.skill_entry(person, name)
        assert found["section"] == "shared" and found["role"] == "reader", found
        assert found["can_edit"] is False, found
        refused = person.browser.post(
            "/skills/api/update",
            json={"id": found["id"], "skill_md": so.skill_md(name, "x")},
        )
        assert refused.status_code == 403, refused.text
    assert _loads(stack, team.carol, team.model_id, name, heading)


# -- 2. canned prompts -----------------------------------------------------------------------


def test_canned_prompts_in_folders_are_shared_transferred_and_hidden_like_skills(
    team: Team,
) -> None:
    """SC13, SC14: a prompt in a nested folder, shared read-only with Alice and as modifier
    with Bob, is in their Shared section grouped by owner without the owner's folders;
    Bob edits, Alice is refused; Carol gets 404; unshared it is gone for Alice; transferred
    to Bob it is at his top level and the administrator keeps modifier."""
    admin = team.admin.browser
    outer = so.folder(team.admin, f"Field reports {team.run}")
    inner = so.folder(team.admin, "Weekly", outer)
    text = f"Summarise this week's field notes for the site team ({team.run})."
    pid = so.prompt(team.admin, f"Weekly field summary {team.run}", text, inner)
    team.state["prompt"] = (pid, text)
    listing = so.canned(team.admin)
    outer_entry = next(f for f in listing["mine"]["folders"] if f["id"] == outer)
    assert [f["id"] for f in outer_entry["folders"]] == [inner], outer_entry
    assert [p["id"] for p in outer_entry["folders"][0]["prompts"]] == [pid], outer_entry
    for person, role in ((team.alice, "reader"), (team.bob, "modifier")):
        body = {"user_id": person.warden_id, "role": role}
        ok(admin.post(f"/api/canned-prompts/{pid}/share", json=body))
    for person, role, can_edit in (
        (team.alice, "reader", False),
        (team.bob, "modifier", True),
    ):
        listing = so.canned(person)
        owners = listing["shared"]["owners"]
        owner = next(o for o in owners if o["owner_guid"] == team.admin.guid)
        found = next(p for p in owner["prompts"] if p["id"] == pid)
        assert found["role"] == role and found["can_edit"] is can_edit, found
        assert found["instructions"] == text, found
        assert "folders" not in owner, owner
        assert pid not in {p["id"] for p in so.mine(person)}
    patch = {"instructions": text + " Keep it to five lines."}
    assert (
        team.alice.browser.request("PATCH", f"/api/canned-prompts/{pid}", json=patch).status_code
        == 403
    )
    ok(team.bob.browser.request("PATCH", f"/api/canned-prompts/{pid}", json=patch))
    assert ok(admin.get(f"/api/canned-prompts/{pid}"))["instructions"].endswith("five lines.")
    carol = team.carol.browser
    assert pid not in {p["id"] for p in so.shared_prompts(team.carol)}
    assert carol.get(f"/api/canned-prompts/{pid}").status_code == 404
    assert carol.request("PATCH", f"/api/canned-prompts/{pid}", json=patch).status_code == 404
    assert carol.get(f"/api/canned-prompts/{pid}/shares").status_code == 404
    assert carol.delete(f"/api/canned-prompts/{pid}").status_code == 404

    ok(admin.post(f"/api/canned-prompts/{pid}/unshare", json={"user_guid": team.alice.guid}))
    assert team.alice.browser.get(f"/api/canned-prompts/{pid}").status_code == 404
    ok(admin.post(f"/api/canned-prompts/{pid}/transfer", json={"user_id": team.bob.warden_id}))
    bobs = {p["id"]: p for p in so.canned(team.bob)["mine"]["prompts"]}
    assert pid in bobs and bobs[pid]["folder_id"] is None and bobs[pid]["role"] == "owner", bobs
    former = next(p for p in so.shared_prompts(team.admin) if p["id"] == pid)
    assert former["role"] == "modifier" and former["can_edit"] is True, former
    body = {"user_id": team.alice.warden_id, "role": "reader"}
    assert admin.post(f"/api/canned-prompts/{pid}/share", json=body).status_code == 403
    assert admin.delete(f"/api/canned-prompts/{pid}").status_code == 403


def _type(page: Any, text: str) -> None:
    page.send("Input.insertText", {"text": text})


def _press_return(page: Any) -> None:
    for kind in ("keyDown", "keyUp"):
        page.send(
            "Input.dispatchKeyEvent",
            {
                "type": kind,
                "key": "Enter",
                "code": "Enter",
                "windowsVirtualKeyCode": 13,
                "nativeVirtualKeyCode": 13,
                **({"text": "\r"} if kind == "keyDown" else {}),
            },
        )


def test_the_chat_drop_down_fills_the_box_without_sending_and_return_sends(
    stack: Stack, team: Team
) -> None:
    """SC4, SC5, SC15: on the chat page in Chromium, choosing a canned prompt from the
    drop-down fills the prompt box and sends nothing; Return sends it. The disclaimer is
    under the box, and the box grows with its text and goes back after sending."""
    from tests.live.cdp import DESKTOP, chromium_session, sign_in

    marker = f"dropdown-{team.run}"
    text = f"List three checks for the nursery beds {marker} [[tokens 3]]"
    pid = so.prompt(team.alice, f"Nursery checks {team.run}", text)
    conv = new_conversation(team.alice, team.model_id, f"Drop-down {team.run}")
    shots = _shots(stack)
    port = int(stack.state["ports"]["web"]) + CDP_OFFSET
    with chromium_session(port, shots / "downloads") as chrome:
        page = chrome.page()
        page.size(*DESKTOP)
        sign_in(page, team.alice.browser, "light")
        page.navigate(f"{stack.base_url}/chat/{conv}")
        page.wait("document.querySelector('#chat-input') !== null", 60, "the prompt box")
        disclaimer = page.evaluate(
            "(() => { const d = document.querySelector('#chat-disclaimer');"
            " const f = document.querySelector('#chat-form');"
            " return d && {text: d.textContent.trim(), visible: d.offsetHeight > 0,"
            " below: d.getBoundingClientRect().top >= f.getBoundingClientRect().bottom}; })()"
        )
        assert disclaimer and disclaimer["visible"] and disclaimer["below"], disclaimer
        assert "can make mistakes" in disclaimer["text"], disclaimer
        start = page.evaluate("document.querySelector('#chat-input').offsetHeight")
        page.evaluate("document.querySelector('#chat-input').focus()")
        _type(page, "\n".join(f"line {n} of a long note" for n in range(1, 8)))
        grown = page.evaluate("document.querySelector('#chat-input').offsetHeight")
        assert grown > start * 2, (start, grown)
        page.screenshot(shots / "prompt-box-grown.png")
        page.evaluate(
            "(() => { const i = document.querySelector('#chat-input'); i.value = ''; })()"
        )
        assert page.evaluate("document.querySelector('#chat-input').offsetHeight") == start

        since = time.time()
        page.evaluate("document.querySelector('#canned-toggle').click()")
        item = f'[data-canned-prompt="{pid}"]'
        page.wait(
            f"document.querySelector('{item}') !== null",
            60,
            "the prompt in the drop-down",
        )
        page.screenshot(shots / "canned-drop-down.png")
        page.evaluate(f"document.querySelector('{item}').click()")
        page.wait(
            f"document.querySelector('#chat-input').value === {json.dumps(text)}",
            30,
            "the prompt box filled",
        )
        assert page.evaluate("document.activeElement && document.activeElement.id") == "chat-input"
        time.sleep(3)
        assert not [r for r in chats_since(stack, since) if marker in r["user"]], "it was sent"
        _press_return(page)
        wait_for(
            lambda: [r for r in chats_since(stack, since) if marker in r["user"]],
            60,
            "Return sending the prompt",
        )
        page.wait("document.querySelector('#chat-input').value === ''", 30, "the box cleared")
        page.wait(
            f"document.querySelector('#chat-input').offsetHeight === {start}",
            30,
            "the box back",
        )
        assert not page.errors(), page.errors()


# -- 3. the model's canned prompt proposals ------------------------------------------------


def _proposal(title: str, instructions: str, folder: str | None, requested: bool) -> dict[str, Any]:
    args: dict[str, Any] = {
        "title": title,
        "instructions": instructions,
        "requested_by_user": requested,
    }
    if folder:
        args["folder"] = folder
    return args


def _titles(person: Person) -> set[str]:
    return {str(p["title"]) for p in so.mine(person)}


def test_a_proposal_asks_for_approval_on_first_use_and_saves_nothing(
    stack: Stack, team: Team
) -> None:
    """SC16: with Auto-approve Tools off, the first propose_canned_prompt in a conversation
    asks the user first; approved, the model is told a card was shown and nothing was
    saved, and nothing is saved."""
    conv = new_conversation(team.alice, team.model_id, f"Approval {team.run}")
    title = f"Approval check {team.run}"
    instance(team.admin, {"tool_permissions.auto_approve": False})
    try:
        events, result = so.scripted(
            stack,
            team.alice,
            conv,
            "Please make this a canned prompt for me.",
            "propose_canned_prompt",
            _proposal(title, "Draft the approval note.", None, True),
            approve="once",
        )
    finally:
        instance(team.admin, {"tool_permissions.auto_approve": True})
    asked = [e.data for e in named(events, "permission_request")]
    assert [a["tool_name"] for a in asked] == ["propose_canned_prompt"], asked
    assert so.tool_status(events, "propose_canned_prompt") == "success"
    assert "[spark-canned-prompt]" in result and "Nothing has been saved" in result, result
    assert title not in _titles(team.alice)


def test_the_card_shows_while_streaming_and_after_a_reload_and_saves_only_on_save(
    stack: Stack, team: Team
) -> None:
    """SC16: in Chromium, the proposal card appears while the reply is still streaming and
    nothing is saved; after a reload the card is drawn again from the history, still
    unsaved; pressing Save saves the prompt (in the proposed new folder) and the card
    says so."""
    from tests.live.cdp import DESKTOP, chromium_session, sign_in

    title = f"Site visit checklist {team.run}"
    instructions = "Turn my site notes into a checklist of follow-up actions."
    new_folder = f"Proposals {team.run}"
    args = _proposal(title, instructions, new_folder, True)
    message = (
        f"Save this as a canned prompt please. [[sleep 10]] "
        f"{call64('propose_canned_prompt', args)}"
    )
    conv = new_conversation(team.alice, team.model_id, f"Card {team.run}")
    shots = _shots(stack)
    port = int(stack.state["ports"]["web"]) + CDP_OFFSET
    with chromium_session(port, shots / "downloads") as chrome:
        page = chrome.page()
        page.size(*DESKTOP)
        sign_in(page, team.alice.browser, "dark")
        page.navigate(f"{stack.base_url}/chat/{conv}")
        page.wait("document.querySelector('#chat-input') !== null", 60, "the prompt box")
        page.evaluate(
            f"(() => {{ const i = document.querySelector('#chat-input');"
            f" i.value = {json.dumps(message)}; i.focus(); }})()"
        )
        _press_return(page)
        page.wait(
            "document.querySelector('.canned-card [data-action=\"save\"]') !== null",
            60,
            "the card while streaming",
        )
        streaming = page.evaluate("!document.body.innerText.includes('TOOL RESULT SEEN')")
        assert streaming, "the card came only after the reply"
        page.screenshot(shots / "proposal-card-streaming.png")
        assert title not in _titles(team.alice), "saved before Save"
        page.wait("document.body.innerText.includes('TOOL RESULT SEEN')", 60, "the reply")
        assert title not in _titles(team.alice), "saved without Save"

        page.navigate(f"{stack.base_url}/chat/{conv}")
        card = '.canned-card[data-state="pending"]'
        page.wait(
            f"document.querySelector('{card} [data-action=\"save\"]') !== null",
            60,
            "the card after a reload",
        )
        drawn = page.evaluate(
            f"(() => {{ const c = document.querySelector('{card}');"
            " return {title: c.querySelector('input[name=\"title\"]').value,"
            " folder: c.querySelector('input[name=\"new_folder\"]').value,"
            " text: c.querySelector('textarea[name=\"instructions\"]').value}; })()"
        )
        assert drawn == {"title": title, "folder": new_folder, "text": instructions}, drawn
        assert title not in _titles(team.alice), "saved by a reload"
        page.screenshot(shots / "proposal-card-reloaded.png")
        page.evaluate(f"document.querySelector('{card} [data-action=\"save\"]').click()")
        page.wait(
            "document.querySelector('.canned-card[data-state=\"saved\"]') !== null",
            60,
            "the card saved",
        )
        page.screenshot(shots / "proposal-card-saved.png")
        assert not page.errors(), page.errors()
    listing = so.canned(team.alice)
    holder = next(f for f in listing["mine"]["folders"] if f["name"] == new_folder)
    assert [(p["title"], p["instructions"]) for p in holder["prompts"]] == [
        (title, instructions)
    ], holder


def test_recent_user_prompts_returns_only_the_callers_own_messages(
    stack: Stack, team: Team
) -> None:
    """SC17: recent_user_prompts gives the model the caller's own messages only: Bob's
    messages, sent the same minute, are never among Alice's, not even in a conversation
    Bob shares with her (which she can read), and the model's replies are not the user's
    words."""
    mine_marker = f"alice-own-{team.run}"
    other_marker = f"bob-own-{team.run}"
    alice_conv = new_conversation(team.alice, team.model_id, f"Recent {team.run}")
    bob_conv = new_conversation(team.bob, team.model_id, f"Recent {team.run}")
    team.bob.browser.chat(bob_conv, f"Draft the roster {other_marker} [[tokens 2]]")
    shared_marker = f"bob-shared-{team.run}"
    shared_conv = new_conversation(team.bob, team.model_id, f"Shared {team.run}")
    member = {"user_id": team.alice.warden_id, "role": "contributor"}
    ok(team.bob.browser.post(f"/conversations/api/{shared_conv}/members", json=member))
    team.bob.browser.chat(shared_conv, f"Draft the agenda {shared_marker} [[tokens 2]]")
    assert team.alice.browser.get(f"/conversations/api/{shared_conv}/members").status_code == 200
    team.alice.browser.chat(alice_conv, f"Draft the minutes {mine_marker} [[tokens 2]]")
    events, result = so.scripted(
        stack,
        team.alice,
        alice_conv,
        "Look at what I ask often.",
        "recent_user_prompts",
        {"days": 1},
    )
    assert so.tool_status(events, "recent_user_prompts") == "success"
    assert mine_marker in result, result[:3000]
    assert other_marker not in result, result[:3000]
    assert shared_marker not in result, result[:3000]
    assert "abcd" not in result, "the model's reply was given as the user's words"


def test_suggestions_are_withheld_when_the_users_setting_is_off(stack: Stack, team: Team) -> None:
    """SC17: with Bob's suggestions off, an unprompted proposal and recent_user_prompts are
    refused to the model as errors, and nothing is shown or saved; a proposal Bob asks for
    still shows its card. Switched on again, an unprompted proposal is shown once."""
    browser = team.bob.browser
    assert ok(browser.get("/api/canned-prompts/preferences"))["suggest"] is True
    ok(browser.post("/api/canned-prompts/preferences", json={"suggest": False}))
    try:
        assert ok(browser.get("/api/canned-prompts/preferences"))["suggest"] is False
        conv = new_conversation(team.bob, team.model_id, f"Suggestions off {team.run}")
        title = f"Unasked {team.run}"
        events, result = so.scripted(
            stack,
            team.bob,
            conv,
            "Draft the roster again.",
            "propose_canned_prompt",
            _proposal(title, "Draft the roster.", None, False),
        )
        assert so.tool_status(events, "propose_canned_prompt") == "error"
        assert "Suggestions are off" in result and "[spark-canned-prompt]" not in result, result
        events, result = so.scripted(
            stack, team.bob, conv, "What do I ask often?", "recent_user_prompts", {}
        )
        assert so.tool_status(events, "recent_user_prompts") == "error"
        assert "Suggestions are off" in result, result
        events, result = so.scripted(
            stack,
            team.bob,
            conv,
            "Please make a canned prompt of this.",
            "propose_canned_prompt",
            _proposal(f"Asked {team.run}", "Draft the roster.", None, True),
        )
        assert so.tool_status(events, "propose_canned_prompt") == "success"
        assert "[spark-canned-prompt]" in result, result
        assert title not in _titles(team.bob)
    finally:
        ok(browser.post("/api/canned-prompts/preferences", json={"suggest": True}))
    conv = new_conversation(team.bob, team.model_id, f"Suggestions on {team.run}")
    _e, result = so.scripted(
        stack,
        team.bob,
        conv,
        "Draft the roster once more.",
        "propose_canned_prompt",
        _proposal(f"Roster {team.run}", "Draft the roster.", None, False),
    )
    assert "[spark-canned-prompt]" in result, result
    events, result = so.scripted(
        stack,
        team.bob,
        conv,
        "And the roster again.",
        "propose_canned_prompt",
        _proposal(f"Roster again {team.run}", "Draft the roster.", None, False),
    )
    assert so.tool_status(events, "propose_canned_prompt") == "error"
    assert "already been proposed" in result, result


# -- 4. Office documents ----------------------------------------------------------------------


def test_word_and_powerpoint_documents_carry_a_rendered_chart_a_diagram_and_a_table(
    stack: Stack, team: Team
) -> None:
    """SC10, SC12: the model makes a chart, then a Word document and a PowerPoint deck
    placing it, an inline diagram and a formatted table; opened, the Word document holds
    two rendered pictures, a captioned table with a shaded, repeating header and
    formatted numbers, and the deck a chart slide, a diagram slide and a table slide."""
    conv = new_conversation(team.alice, team.model_id, f"Documents {team.run}")
    chart_title = f"Seedlings by quarter {team.run}"
    _e, result = so.scripted(
        stack,
        team.alice,
        conv,
        "Chart the seedlings.",
        "create_chart",
        {
            "title": chart_title,
            "definition": SALES,
            "caption": "Raised at the nursery.",
        },
    )
    chart_id = int(preview_card(result)["file_id"])
    table = {
        "type": "table",
        "rows": TABLE_ROWS,
        "column_formats": TABLE_FORMATS,
        "caption": "Seedlings by site",
        "borders": "horizontal",
    }
    word = {
        "path": f"reports/nursery-{team.run}.docx",
        "title": f"Nursery report {team.run}",
        "content": [
            {"type": "heading", "text": "Nursery report", "level": 1},
            {"type": "chart", "artefact": chart_id, "width_inches": 5.5},
            {"type": "diagram", "source": FLOW, "caption": "From seed to bed."},
            table,
        ],
    }
    events, result = so.scripted(stack, team.alice, conv, "Write the report.", "create_word", word)
    assert so.tool_status(events, "create_word") == "success", result
    _id, data = so.document(team.alice.browser, result)
    parts = so.word_parts(data)
    assert parts["pictures"] == 2, parts["pictures"]
    sizes = so.png_sizes(data)
    assert len(sizes) == 2 and all(w >= 600 and h >= 100 for w, h in sizes), sizes
    assert "Raised at the nursery." in parts["text"] and "From seed to bed." in parts["text"]
    assert chart_title not in parts["text"], "the chart's title was printed into the page"
    assert len(parts["tables"]) == 1
    cells = [[c.text for c in row.cells] for row in parts["tables"][0].rows]
    assert cells[1] == ["Creek mouth", "1,200", "41.5%", "$1,234.50"], cells
    assert cells[3][0] == "Total" and cells[3][3] == "$2,214.75", cells
    assert parts["repeat_header"], "the header row does not repeat"
    assert "4472C4" in parts["shading"] and "F2F2F2" in parts["shading"], parts["shading"]
    assert "Seedlings by site" in parts["text"]

    deck = {
        "path": f"reports/nursery-{team.run}.pptx",
        "title": f"Nursery deck {team.run}",
        "slides": [
            {"layout": "title", "title": "Nursery", "subtitle": "Quarterly"},
            {"layout": "chart", "title": "Seedlings", "artefact": chart_title},
            {"layout": "diagram", "title": "Seed to bed", "source": FLOW},
            {
                "layout": "table",
                "title": "By site",
                **{k: v for k, v in table.items() if k != "type"},
            },
        ],
    }
    events, result = so.scripted(
        stack, team.alice, conv, "Make the deck.", "create_powerpoint", deck
    )
    assert so.tool_status(events, "create_powerpoint") == "success", result
    _id, data = so.document(team.alice.browser, result)
    shown = so.slides(data)
    assert [s["title"] for s in shown] == ["Nursery", "Seedlings", "Seed to bed", "By site"], shown
    # The table slide's title is in the layout's title placeholder, not a text box, so
    # no empty "Click to add title" box is left and the outline sees it.
    assert shown[3]["text"].count("By site") == 1, shown[3]
    assert [s["pictures"] for s in shown] == [0, 1, 1, 0], shown
    assert len(shown[3]["tables"]) == 1, shown[3]
    deck_cells = [[c.text for c in row.cells] for row in shown[3]["tables"][0].rows]
    assert deck_cells[1] == ["Creek mouth", "1,200", "41.5%", "$1,234.50"], deck_cells
    assert len(so.png_sizes(data)) == 2


def test_a_report_skills_template_shapes_the_word_and_powerpoint_documents(
    stack: Stack, team: Team
) -> None:
    """SC11, SC12: a report skill carrying a synthetic organisation's Word and PowerPoint
    templates, enabled for the user, gives a Word document with the template's header,
    footer, cover page, fields and styles, and a deck on the template's layouts with its
    placeholders filled and its sample slide left out. Another user, to whom the skill
    is not shared, is refused the template."""
    name = f"bellbird-report-{team.run}"
    body = (
        "Use the Word template templates/report.dotx (fields client, report_date and "
        f"reference; body style {BODY_STYLE}, table style {TABLE_STYLE}) and the deck "
        f"templates/deck.potx (layouts {COVER_LAYOUT} and {CONTENT_LAYOUT})."
    )
    so.import_skill(
        team.alice,
        name,
        so.skill_md(name, f"Bellbird report {team.run}", body),
        {
            "templates/report.dotx": word_template(),
            "templates/deck.potx": powerpoint_template(),
        },
    )
    conv = new_conversation(team.alice, team.model_id, f"Template {team.run}")
    client = "Wattle Creek Council"
    reference = f"BA-{team.run[-4:]}"
    word = {
        "path": f"reports/wattle-{team.run}.docx",
        "title": f"Wattle Creek findings {team.run}",
        "template": {"skill": name, "file": "templates/report.dotx"},
        "fields": {
            "client": client,
            "report_date": "5 December 2026",
            "reference": reference,
        },
        "content": [
            {"type": "heading", "text": "Summary", "level": 1},
            {
                "type": "paragraph",
                "text": "Water quality improved at four sites.",
                "style": BODY_STYLE,
            },
            {
                "type": "table",
                "style": TABLE_STYLE,
                "rows": [["Site", "NTU"], ["Creek mouth", 4.2]],
            },
        ],
    }
    events, result = so.scripted(stack, team.alice, conv, "Write it.", "create_word", word)
    assert so.tool_status(events, "create_word") == "success", result
    _id, data = so.document(team.alice.browser, result)
    parts = so.word_parts(data)
    assert ORGANISATION in parts["header"] and reference in parts["header_xml"], parts["header"]
    assert parts["footer"] == FOOTER, parts["footer"]
    assert f"Prepared for {client}" in parts["text"].replace("\n", " ") or client in parts["xml"]
    assert "5 December 2026" in parts["text"], parts["text"][:500]
    assert BODY_STYLE in parts["styles"], parts["styles"]
    assert parts["text"].index("Summary") > parts["text"].index("5 December 2026")

    deck = {
        "path": f"reports/wattle-{team.run}.pptx",
        "title": f"Wattle Creek deck {team.run}",
        "template": {"skill": name, "file": "templates/deck.potx"},
        "slides": [
            {
                "layout": "title",
                "layout_name": COVER_LAYOUT,
                "title": "Findings",
                "placeholders": {CLIENT_PLACEHOLDER: client},
            },
            {
                "layout": "content",
                "title": "Summary",
                "bullets": ["Four of five sites improved."],
            },
        ],
    }
    events, result = so.scripted(
        stack, team.alice, conv, "And the deck.", "create_powerpoint", deck
    )
    assert so.tool_status(events, "create_powerpoint") == "success", result
    _id, data = so.document(team.alice.browser, result)
    shown = so.slides(data)
    assert [s["layout"] for s in shown] == [COVER_LAYOUT, CONTENT_LAYOUT], shown
    assert shown[0]["placeholders"].get(CLIENT_PLACEHOLDER) == client, shown[0]
    assert all("Sample slide" not in " ".join(s["text"]) for s in shown), shown

    other = new_conversation(team.carol, team.model_id, f"Template {team.run}")
    events, result = so.scripted(stack, team.carol, other, "Write it.", "create_word", word)
    assert so.tool_status(events, "create_word") == "error", result
    assert f"no skill '{name}'" in result, result


def test_a_refused_document_is_reported_to_the_model_as_an_error(stack: Stack, team: Team) -> None:
    """Q145, decision 413: a document the tool refuses (a table that cannot be built, a
    chart it may not read) reaches the model as an error naming the block, is recorded
    as an error, and no file is written."""
    conv = new_conversation(team.carol, team.model_id, f"Refused {team.run}")
    before = {
        r[0]
        for r in stack.sql("SELECT id FROM user_files WHERE user_guid = %s", (team.carol.guid,))
    }
    for title, block, reason in (
        (
            f"Bad table {team.run}",
            {
                "type": "table",
                "rows": [["A", "B"], [1, 2]],
                "header_colour": "not-a-colour",
            },
            "block 1 (table)",
        ),
        (
            f"Another's chart {team.run}",
            {"type": "chart", "artefact": f"Seedlings by quarter {team.run}"},
            "block 1 (chart)",
        ),
    ):
        args = {
            "path": f"reports/refused-{time.time_ns()}.docx",
            "title": title,
            "content": [block],
        }
        events, result = so.scripted(stack, team.carol, conv, "Write it.", "create_word", args)
        assert so.tool_status(events, "create_word") == "error", result
        assert result.startswith("Error: The document was not made: "), result
        assert reason in result, result
    recorded = stack.sql(
        "SELECT is_error FROM mcp_transactions WHERE conversation_id = %s AND tool_name = %s",
        (conv, "create_word"),
    )
    assert [bool(r[0]) for r in recorded] == [True, True], recorded
    after = {
        r[0]
        for r in stack.sql("SELECT id FROM user_files WHERE user_guid = %s", (team.carol.guid,))
    }
    assert after == before, "a refused document left a file"


_OFFLINE_RENDER = r"""
import os
from spark.charts.artefact import Chart, Diagram
from spark.charts.validate import prepare, validate
from spark.rendering import RenderOptions, render_png, settings_from

class Env:
    def get(self, key, default=None):
        return os.environ.get("SPARK__" + key.upper().replace(".", "__"), default)

settings = settings_from(Env())
spec = validate(%s)
chart = render_png(Chart("Seedlings", "", prepare(spec, spec.data)), RenderOptions(), settings)
diagram = render_png(Diagram("Flow", "", %r), settings=settings)
print(chart.width, chart.height, diagram.width, diagram.height, os.getuid())
"""


def test_charts_and_diagrams_render_offline_inside_the_image(stack: Stack) -> None:
    """SC10, decision 402: the stack's own image renders a chart and a diagram with no
    network at all, as its unprivileged user, under the deploy files' controls."""
    script = _OFFLINE_RENDER % (json.dumps(SALES), FLOW)
    found = stack.docker(
        "run",
        "--rm",
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--init",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev,size=256m",
        "--entrypoint",
        "python",
        stack.state["image"],
        "-c",
        script,
    )
    numbers = [int(n) for n in found.split()[-5:]]
    assert numbers[:2] == [2400, 1440], found
    assert numbers[2] > 0 and numbers[3] > 0, found
    assert numbers[4] != 0, "rendered as root"


# -- 5. the plan top-up hint -------------------------------------------------------------------


@dataclass
class Plans:
    managed: mp.Managed
    admin: Person
    user: Person


@pytest.fixture(scope="module")
def plans(stack: Stack) -> Iterator[Plans]:
    """A managed instance built from nothing beside the stack (wave 49's tooling), its
    connection's model declared and assigned, and a User invited through SES."""
    managed = mp.start(stack)
    try:
        admin = mp.accept(managed, mp.invitation_link(managed, mp.ADMIN_EMAIL))
        browser = admin.browser
        ok(browser.post(f"/api/connections/{mp.CONNECTION}/discover"))
        ok(
            browser.post(
                f"/api/connections/{mp.CONNECTION}/overlays",
                json={
                    "model_id": mp.MODEL_B,
                    "kind": "chat",
                    "context_window": 131072,
                    "output_limit": 8192,
                    "tools": True,
                    "residency_scope": "in_region",
                    "regions": ["ap-southeast-2"],
                },
            )
        )
        for role in ("administrator", "user"):
            ok(
                browser.put(
                    f"/api/connections/{mp.CONNECTION}/assignments",
                    json={"role": role, "user_guid": None, "no_limit": True},
                )
            )
        user = mp.invite(managed, admin, f"plans-user-{stack.run.lower()}@example.com", "user")
        yield Plans(managed, admin, user)
        admin.browser.close()
        user.browser.close()
    finally:
        mp.stop(managed)


_BANNER = (
    "(() => { const b = document.querySelector('#budget-banner');"
    " if (!b) return null; const a = b.querySelector('a');"
    " return {text: b.textContent, cls: b.className,"
    " link: a && {text: a.textContent, href: a.getAttribute('href')}}; })()"
)


def _use_up(plans: Plans, conversation_id: int) -> None:
    """One scripted Bedrock call that takes the one-dollar plan past 100%."""
    tokens = mp.output_tokens_for(mp.MODEL_B, Decimal("1.2"))
    spent = plans.user.browser.chat(conversation_id, f"Use the plan [[usage 10 {tokens}]]")
    assert named(spent, "complete"), [e.name for e in spent]
    view = ok(plans.admin.browser.get(f"/api/connections/{mp.CONNECTION}/plan"))
    assert view["state"] == "exceeded", view


def test_a_used_up_plan_shows_the_top_up_hint_to_each_reader(stack: Stack, plans: Plans) -> None:
    """Decision 395: once the managed plan is used up, a send from the chat page is
    refused and the banner tells a User to ask their administrator for a top-up, and
    shows an administrator a Request a top-up link to the connection's plan."""
    from tests.live.cdp import DESKTOP, chromium_session, sign_in

    model = f"{mp.CONNECTION}/{mp.MODEL_B}"
    convs = {
        who: person.browser.new_conversation(model, f"Plan {who}")
        for who, person in (("user", plans.user), ("admin", plans.admin))
    }
    _use_up(plans, convs["user"])
    shots = _shots(stack)
    port = int(stack.state["ports"]["web"]) + CDP_OFFSET
    seen: dict[str, Any] = {}
    for who, person in (("user", plans.user), ("admin", plans.admin)):
        since = time.time()
        with chromium_session(port, shots / "downloads") as chrome:
            page = chrome.page()
            page.size(*DESKTOP)
            sign_in(page, person.browser, "light")
            page.navigate(f"{plans.managed.base_url}/chat/{convs[who]}")
            page.wait("document.querySelector('#chat-input') !== null", 60, "the prompt box")
            page.evaluate(
                "(() => { const i = document.querySelector('#chat-input');"
                " i.value = 'Over the plan [[usage 10 5]]'; i.focus(); })()"
            )
            _press_return(page)
            wanted = (
                "document.querySelector('#budget-banner a')"
                if who == "admin"
                else "(document.querySelector('#budget-banner') || {}).textContent"
                " && document.querySelector('#budget-banner').textContent"
                ".includes('Ask your administrator')"
            )
            page.wait(f"!!({wanted})", 60, f"the banner for the {who}")
            time.sleep(2)  # the permission probe settles the wording
            seen[who] = page.evaluate(_BANNER)
            page.screenshot(shots / f"plan-banner-{who}.png")
            assert not page.errors(), page.errors()
        assert plans.managed.calls("ConverseStream", since) == [], f"the model ran for the {who}"
    assert "alert-danger" in seen["user"]["cls"], seen
    assert "used your monthly plan" in seen["user"]["text"], seen
    assert seen["user"]["text"].endswith("Ask your administrator to arrange a top-up."), seen
    assert seen["user"]["link"] is None, seen
    assert seen["admin"]["link"] == {
        "text": "Request a top-up",
        "href": f"/admin/connections#plan={mp.CONNECTION}",
    }, seen
    assert "Ask your administrator" not in seen["admin"]["text"], seen


@pytest.mark.xfail(
    strict=True,
    reason="Q147: the chat page's own refresh (/api/usage/me) reports credits, not the plan",
)
def test_a_used_up_plan_shows_its_banner_when_the_chat_page_opens(
    stack: Stack, plans: Plans
) -> None:
    """Q147: with the plan used up, opening the chat page on the managed connection shows
    the exhausted plan's banner and its hint before anything is sent."""
    from tests.live.cdp import DESKTOP, chromium_session, sign_in

    model = f"{mp.CONNECTION}/{mp.MODEL_B}"
    conv = plans.user.browser.new_conversation(model, "Plan on open")
    view = ok(plans.admin.browser.get(f"/api/connections/{mp.CONNECTION}/plan"))
    assert view["state"] == "exceeded", view
    port = int(stack.state["ports"]["web"]) + CDP_OFFSET
    with chromium_session(port, _shots(stack) / "downloads") as chrome:
        page = chrome.page()
        page.size(*DESKTOP)
        sign_in(page, plans.user.browser, "light")
        page.navigate(f"{plans.managed.base_url}/chat/{conv}")
        page.wait("document.querySelector('#chat-input') !== null", 60, "the prompt box")
        time.sleep(5)  # the page's own refresh has answered
        banner = page.evaluate(_BANNER)
    assert banner and "alert-danger" in banner["cls"], banner
    assert banner["text"].endswith("Ask your administrator to arrange a top-up."), banner
