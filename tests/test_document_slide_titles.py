"""PowerPoint table and image slides carry their title in the layout's title placeholder.

A table or image slide takes the Title Only layout. Its title goes in that layout's title
placeholder, with or without a template, so PowerPoint's outline, slide sorter,
accessibility checker and screen readers see a titled slide, and edit view shows no empty
"Click to add title" box. A layout with no title placeholder keeps a text box.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pptx import Presentation
from pptx.util import Inches

from spark.files.scope import ToolScope
from spark.tools import document_creation
from tests import template_helpers as th

TABLE = {"layout": "table", "title": "By site", "rows": [["Site", "Count"], ["A", 2]]}
IMAGE = {"layout": "image", "title": "The plot", "image_path": "pics/dot.png"}


def make(tmp_path: Path, slide: dict[str, Any]) -> Any:
    root = tmp_path / "allowed"
    (root / "pics").mkdir(parents=True, exist_ok=True)
    (root / "pics" / "dot.png").write_bytes(th.png())
    scope = ToolScope.personal([root])
    target = root / "t.pptx"
    out = document_creation.execute(
        "create_powerpoint",
        {"path": str(target), "title": "Deck", "slides": [{**slide}]},
        scope=scope,
    )
    assert target.is_file(), out
    return Presentation(str(target)).slides[0]


def assert_titled(slide: Any, title: str) -> None:
    assert slide.shapes.title is not None
    assert slide.shapes.title.text == title
    placeholders = [p for p in slide.placeholders if p.placeholder_format.type is not None]
    assert [p.text_frame.text for p in placeholders if p.has_text_frame] == [title]
    boxes = [s for s in slide.shapes if not s.is_placeholder and s.has_text_frame]
    assert [b.text_frame.text for b in boxes if b.text_frame.text == title] == []


@pytest.mark.parametrize("definition", [TABLE, IMAGE], ids=["table", "image"])
class TestUntemplated:
    def test_the_title_is_the_layouts_title_placeholder(
        self, tmp_path: Path, definition: dict[str, Any]
    ) -> None:
        slide = make(tmp_path, definition)
        assert_titled(slide, definition["title"])

    def test_the_content_sits_below_the_title_in_the_working_area(
        self, tmp_path: Path, definition: dict[str, Any]
    ) -> None:
        slide = make(tmp_path, definition)
        title = slide.shapes.title
        content = [s for s in slide.shapes if s.has_table or s.shape_type == 13]
        assert content
        for shape in content:
            assert shape.top >= title.top + title.height - Inches(0.01)
            assert shape.left + shape.width <= Inches(10) + Inches(0.01)


def test_a_slide_without_a_title_has_no_empty_title_placeholder(tmp_path: Path) -> None:
    slide = make(tmp_path, {"layout": "table", "rows": [["Site"], ["A"]]})
    assert slide.shapes.title is None


def test_a_layout_without_a_title_placeholder_keeps_a_text_box(tmp_path: Path) -> None:
    slide = make(tmp_path, {**TABLE, "layout_name": "Blank"})
    assert slide.shapes.title is None
    assert [s.text_frame.text for s in slide.shapes if s.has_text_frame] == ["By site"]
