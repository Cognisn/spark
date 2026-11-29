"""The Linked Conversations tab shows the project conversations included automatically
(question 106, part e): read only, each name escaped, no unlink button."""

from __future__ import annotations

import re
from pathlib import Path

import spark

CHAT = (Path(spark.__file__).parent / "web" / "templates" / "chat.html").read_text(encoding="utf-8")


def _links_script() -> str:
    found = re.search(r"async function loadLinksTab\(\) \{(.*?)\n\}\n", CHAT, re.S)
    assert found, "loadLinksTab not found"
    return found.group(1)


def test_the_tab_lists_the_project_conversations() -> None:
    script = _links_script()
    assert "data.project" in script
    assert "Included from the project" in script
    included = script[
        script.index("Included from the project") : script.index("data.linked.length")
    ]
    assert "escapeHtml(c.name" in included
    # Read only: nothing to unlink or link here.
    assert "unlinkConversation" not in included and "<button" not in included


def test_the_empty_message_keeps_the_included_list() -> None:
    script = _links_script()
    assert 'html += \'<p style="color:var(--app-text-muted);">No conversations available' in script
