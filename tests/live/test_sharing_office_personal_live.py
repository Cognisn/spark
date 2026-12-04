"""Skills, canned prompts and Office documents in personal mode (wave 57, kick-off scope 2).

A personal-mode SPARK on this host (:mod:`tests.live.personal_app`), its one Ollama
connection pointing at the stack's model stub, with document writing turned on and
one allowed folder in its sandbox home. Personal mode has System and My Skills only and
canned prompts without sharing: every sharing route answers 404. The model's canned
prompt proposals and recent_user_prompts work as on a server, with the preference kept
in config.yaml; a Word document with a chart and a diagram is drawn by the browser this
host has installed. Every model turn is scripted for the stub (decision 420).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from tests.live import sharing_office as so
from tests.live.conftest import Person, Stack, wait_for
from tests.live.live_helpers import bundled_skills, new_conversation, ok, preview_card
from tests.live.personal_app import PersonalApp, config_path, personal_env
from tests.test_preview_renderers import chromium

pytestmark = [pytest.mark.integration, pytest.mark.timeout(1800)]

MODEL = "ollama/llama3-stub"
#: Beside the other personal-mode checks (N+50), so the two never share a port.
PORT_OFFSET = 52
FLOW = 'flowchart LR\n  A["Sow"] --> B["Plant out"]'
SALES = {
    "type": "bar",
    "data": {"columns": ["Month", "Loaves"], "rows": [["Jan", 40], ["Feb", 55]]},
    "encoding": {"x": "Month", "y": "Loaves"},
}


@dataclass
class Personal:
    app: PersonalApp
    me: Person
    documents: Path
    run: str


@pytest.fixture(scope="module")
def personal(stack: Stack) -> Iterator[Personal]:
    home = stack.sandbox / "personal" / f"sharing-{stack.run}"
    documents = home / "documents"
    documents.mkdir(parents=True, exist_ok=True)
    config = config_path(personal_env(home))
    config.parent.mkdir(parents=True, exist_ok=True)
    settings = {
        "providers": {
            "ollama": {
                "enabled": True,
                "base_url": f"http://127.0.0.1:{int(stack.state['ports']['stub'])}",
            }
        },
        "interface": {"open_browser": False},
        "tool_permissions": {"auto_approve": True},
        "embedded_tools": {
            "filesystem": {"allowed_paths": [str(documents)]},
            "documents": {"enabled": True, "mode": "read_write"},
        },
    }
    config.write_text(yaml.safe_dump(settings), encoding="utf-8", newline="\n")
    app = PersonalApp(
        home,
        int(stack.state["ports"]["web"]) + PORT_OFFSET,
        int(stack.state["ports"]["stub"]),
    )
    browser = app.start()
    try:
        ok(
            browser.post(
                "/api/connections/ollama/overlays",
                json={
                    "model_id": "llama3-stub",
                    "kind": "chat",
                    "context_window": 131072,
                    "output_limit": 8192,
                    "tools": True,
                    "residency_scope": "local",
                },
            )
        )
        wait_for(
            lambda: any(
                m["id"] == MODEL for m in browser.get("/conversations/api/models").json()["models"]
            ),
            60,
            f"{MODEL} offered in personal mode",
        )
        yield Personal(app, Person("local", "", browser, None), documents, stack.run.lower())
    finally:
        app.stop()


def test_personal_skills_have_system_and_my_skills_only_and_no_sharing(
    stack: Stack, personal: Personal
) -> None:
    """SC6, SC9: personal mode lists the bundled skills in System and an imported skill in
    My Skills (its owner, editable), no Shared section, and every sharing route is 404;
    the imported skill loads."""
    me = personal.me
    name = f"bakery-notes-{personal.run}"
    heading = f"Bakery notes {personal.run}"
    so.import_skill(me, name, so.skill_md(name, heading))
    found = ok(me.browser.get("/skills/api/list"))
    assert found["sharing"] is False and found["server"] is False, found
    sections = {s["section"] for s in found["skills"]}
    assert sections == {"system", "mine"}, sections
    system = sorted(s["name"] for s in found["skills"] if s["section"] == "system")
    assert system == list(bundled_skills()), system
    entry = so.skill_entry(me, name)
    assert entry["section"] == "mine" and entry["role"] == "owner" and entry["can_edit"], entry
    for path, body in (
        ("/skills/api/share", {"id": name, "user_id": "someone", "role": "reader"}),
        ("/skills/api/unshare", {"id": name, "everyone": True}),
        ("/skills/api/transfer", {"id": name, "user_id": "someone"}),
    ):
        assert me.browser.post(path, json=body).status_code == 404, path
    assert me.browser.get(f"/skills/api/shares?id={name}").status_code == 404
    conv = new_conversation(me, MODEL, f"Skill {personal.run}")
    _e, result = so.scripted(stack, me, conv, "Load it.", "use_skill", {"skill_name": name})
    assert "is loaded" in result, result


def test_personal_canned_prompts_have_folders_and_no_sharing(
    personal: Personal,
) -> None:
    """SC13, SC14: personal mode keeps canned prompts in folders, with no Shared section,
    and every sharing route answers 404."""
    me = personal.me
    outer = so.folder(me, f"Bakery {personal.run}")
    pid = so.prompt(me, f"Daily bake {personal.run}", "Plan today's bake.", outer)
    listing = so.canned(me)
    assert listing["sharing"] is False and listing["shared"] is None, listing
    holder = next(f for f in listing["mine"]["folders"] if f["id"] == outer)
    assert [p["id"] for p in holder["prompts"]] == [pid], holder
    assert listing["system"]["folders"] or listing["system"]["prompts"], listing["system"]
    for path, body in (
        (f"/api/canned-prompts/{pid}/share", {"user_id": "someone", "role": "reader"}),
        (f"/api/canned-prompts/{pid}/unshare", {"everyone": True}),
        (f"/api/canned-prompts/{pid}/transfer", {"user_id": "someone"}),
    ):
        assert me.browser.post(path, json=body).status_code == 404, path
    assert me.browser.get(f"/api/canned-prompts/{pid}/shares").status_code == 404


def test_personal_suggestions_propose_without_saving_and_follow_the_preference(
    stack: Stack, personal: Personal
) -> None:
    """SC16, SC17: in personal mode a proposal the user asks for gives the card and saves
    nothing; recent_user_prompts gives the user's own words; with the preference off
    (kept in config.yaml) both unprompted proposals and recent_user_prompts are refused."""
    me = personal.me
    conv = new_conversation(me, MODEL, f"Suggestions {personal.run}")
    marker = f"personal-own-{personal.run}"
    me.browser.chat(conv, f"Plan the sourdough schedule {marker} [[tokens 2]]")
    title = f"Sourdough schedule {personal.run}"
    events, result = so.scripted(
        stack,
        me,
        conv,
        "Please make this a canned prompt.",
        "propose_canned_prompt",
        {
            "title": title,
            "instructions": "Plan the sourdough schedule.",
            "requested_by_user": True,
        },
    )
    assert so.tool_status(events, "propose_canned_prompt") == "success"
    assert "[spark-canned-prompt]" in result, result
    assert title not in {p["title"] for p in so.mine(me)}
    events, result = so.scripted(stack, me, conv, "What do I ask?", "recent_user_prompts", {})
    assert so.tool_status(events, "recent_user_prompts") == "success"
    assert marker in result and "abcd" not in result, result[:2000]

    ok(me.browser.post("/api/canned-prompts/preferences", json={"suggest": False}))
    try:
        stored = yaml.safe_load(config_path(personal.app.env).read_text("utf-8"))
        assert stored["canned_prompts"]["suggest"] is False, stored.get("canned_prompts")
        other = new_conversation(me, MODEL, f"Suggestions off {personal.run}")
        events, result = so.scripted(
            stack,
            me,
            other,
            "Plan it again.",
            "propose_canned_prompt",
            {
                "title": f"Unasked {personal.run}",
                "instructions": "x",
                "requested_by_user": False,
            },
        )
        assert so.tool_status(events, "propose_canned_prompt") == "error"
        assert "Suggestions are off" in result, result
        events, result = so.scripted(stack, me, other, "What?", "recent_user_prompts", {})
        assert so.tool_status(events, "recent_user_prompts") == "error"
    finally:
        ok(me.browser.post("/api/canned-prompts/preferences", json={"suggest": True}))


@pytest.mark.skipif(chromium() is None, reason="no browser is installed on this host")
def test_personal_word_document_carries_a_rendered_chart_and_diagram(
    stack: Stack, personal: Personal
) -> None:
    """SC10, SC12: in personal mode, with a browser installed, the model's Word document
    places a chart it made and an inline diagram as rendered pictures with a formatted
    table; it is written to the allowed folder and kept in the user's files."""
    me = personal.me
    conv = new_conversation(me, MODEL, f"Documents {personal.run}")
    _e, result = so.scripted(
        stack,
        me,
        conv,
        "Chart the loaves.",
        "create_chart",
        {"title": f"Loaves {personal.run}", "definition": SALES},
    )
    chart_id = int(preview_card(result)["file_id"])
    target = personal.documents / f"bakery-{personal.run}.docx"
    word = {
        "path": str(target),
        "title": f"Bakery report {personal.run}",
        "content": [
            {"type": "chart", "artefact": chart_id},
            {"type": "diagram", "source": FLOW},
            {
                "type": "table",
                "rows": [["Month", "Takings"], ["Jan", 1234.5]],
                "column_formats": ["text", "currency"],
            },
        ],
    }
    events, result = so.scripted(stack, me, conv, "Write it.", "create_word", word)
    assert so.tool_status(events, "create_word") == "success", result
    _id, data = so.document(me.browser, result)
    assert target.is_file() and target.read_bytes() == data
    parts = so.word_parts(data)
    assert parts["pictures"] == 2, parts["pictures"]
    assert [c.text for c in parts["tables"][0].rows[1].cells] == ["Jan", "$1,234.50"]
    assert len(so.png_sizes(data)) == 2
