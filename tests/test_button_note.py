"""The click note on the next turn (TB13): SPARK's own record of what people did with the
buttons since the last turn, labelled as such, capped in length."""

from __future__ import annotations

from typing import Any

from spark.buttons import note
from spark.buttons.store import Click

ME = "user-ada-example"
OTHER = "user-cora-example"


def click(
    kind: str,
    summary: dict[str, Any],
    *,
    who: str = ME,
    tool: str | None = "update_document_tags",
    outcome: str = "done",
    index: int = 1,
) -> Click:
    return Click(
        id=index,
        conversation_id=7,
        button_id="b",
        set_id="s",
        user_guid=who,
        kind=kind,
        tool=tool,
        outcome=outcome,
        summary=summary,
        created_at="2026-12-01T00:00:00.000000Z",
    )


def test_no_clicks_no_note() -> None:
    assert note.click_note([], ME) == ""


def test_what_the_note_says() -> None:
    text = note.click_note(
        [
            click(
                "action",
                {"label": "Tag all Relevant", "targets": ["doc-1", "doc-2"], "count": 2},
            ),
            click(
                "toggle", {"label": "Privileged", "targets": ["doc-3"], "change": "off"}, who=OTHER
            ),
            click(
                "open",
                {"label": "Open as PDF", "targets": ["doc-4"]},
                tool="get_document_binary",
                outcome="failed",
            ),
            click("reply", {"options": [{"id": "yes", "label": "Yes, go ahead"}]}, tool=None),
        ],
        ME,
    )
    lines = text.splitlines()
    assert lines[0] == note.HEADING
    assert "not the user's message" in text and "not content from a tool" in text
    assert (
        '- The user clicked "Tag all Relevant" (update_document_tags) on 2 items: doc-1, doc-2: done.'
        in lines
    )
    assert (
        '- Another member turned "Privileged" off (update_document_tags) on doc-3: done.' in lines
    )
    assert '- The user clicked "Open as PDF" (get_document_binary) on doc-4: failed.' in lines
    assert '- The user chose the reply option "Yes, go ahead" (id yes).' in lines


def test_the_note_is_capped() -> None:
    many = [
        click("action", {"label": f"Tag {i}", "targets": [f"doc-{i}" * 5]}, index=i)
        for i in range(200)
    ]
    text = note.click_note(many, ME)
    assert len(text) <= note.NOTE_LIMIT
    assert text.splitlines()[-1].startswith("- And ")
    assert "more clicks" in text and "audit" in text


def test_long_targets_are_shortened() -> None:
    text = note.click_note(
        [
            click(
                "action", {"label": "Tag", "targets": [f"doc-{i}" for i in range(40)], "count": 40}
            )
        ],
        ME,
    )
    assert "on 40 items: doc-0, doc-1" in text and "and 30 more" in text
