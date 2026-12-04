"""A document the tools refuse reaches the model as a tool error (Q145).

Through the registry, as a turn calls the tools: when ``create_word``,
``create_powerpoint``, ``create_pdf`` or ``create_excel`` refuses a document (nothing
is written), the answer is ``is_error`` true with the refusal text unchanged; a document
that is made is not an error. Other tools' answers are classed as before.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from spark.identity.permissions import USER, role_permissions
from spark.tools import document_creation
from spark.tools.registry import PERMISSIONS_KEY, execute_builtin_tool

BAD_TABLE = {"type": "table", "rows": [["A"], ["1"]], "borders": "dotted"}

REFUSED: dict[str, dict[str, Any]] = {
    "create_word": {"content": [BAD_TABLE]},
    "create_pdf": {"content": [BAD_TABLE]},
    "create_powerpoint": {"slides": [{**BAD_TABLE, "layout": "table"}]},
    "create_excel": {"sheets": "not a list of sheets"},
}
MADE: dict[str, dict[str, Any]] = {
    "create_word": {"content": [{"type": "paragraph", "text": "Hello"}]},
    "create_pdf": {"content": [{"type": "paragraph", "text": "Hello"}]},
    "create_powerpoint": {"slides": [{"layout": "title", "title": "Hello"}]},
    "create_excel": {"sheets": [{"name": "One", "rows": [[1, 2]]}]},
}
SUFFIX = {
    "create_word": ".docx",
    "create_pdf": ".pdf",
    "create_powerpoint": ".pptx",
    "create_excel": ".xlsx",
}


def config(root: Path) -> dict[str, Any]:
    return {
        "embedded_tools": {"filesystem": {"allowed_paths": [str(root)]}},
        PERMISSIONS_KEY: role_permissions(USER),
    }


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "allowed"
    folder.mkdir()
    return folder


@pytest.mark.parametrize("tool", sorted(REFUSED))
def test_a_refused_document_is_an_error_with_its_text_unchanged(tool: str, root: Path) -> None:
    target = root / f"refused{SUFFIX[tool]}"
    args = {"path": str(target), "title": "Refused", **REFUSED[tool]}
    direct = document_creation.execute(tool, args, scope=document_creation_scope(root))
    text, error = execute_builtin_tool(tool, args, config(root))
    assert error is True, text
    assert text.startswith("The document was not made: "), text
    assert text == direct
    assert not target.exists()


@pytest.mark.parametrize("tool", sorted(MADE))
def test_a_made_document_is_not_an_error(tool: str, root: Path) -> None:
    target = root / f"made{SUFFIX[tool]}"
    text, error = execute_builtin_tool(
        tool, {"path": str(target), "title": "Made", **MADE[tool]}, config(root)
    )
    assert error is False, text
    assert target.is_file()


def test_a_refusal_is_a_string_marked_as_a_refusal(root: Path) -> None:
    out = document_creation.execute(
        "create_word",
        {"path": str(root / "r.docx"), "title": "R", **REFUSED["create_word"]},
        scope=document_creation_scope(root),
    )
    assert isinstance(out, str) and isinstance(out, document_creation.DocumentRefusal)
    made = document_creation.execute(
        "create_word",
        {"path": str(root / "m.docx"), "title": "M", **MADE["create_word"]},
        scope=document_creation_scope(root),
    )
    assert not isinstance(made, document_creation.DocumentRefusal)


def test_other_tools_are_classed_as_before(root: Path) -> None:
    # A read tool's answer about a missing file stays a plain (non-error) result.
    text, error = execute_builtin_tool(
        "read_word", {"path": str(root / "missing.docx")}, config(root)
    )
    assert error is False, text


def document_creation_scope(root: Path) -> Any:
    from spark.files.scope import ToolScope

    return ToolScope.personal([root])
