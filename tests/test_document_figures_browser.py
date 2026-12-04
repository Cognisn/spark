"""Charts and diagrams drawn by the real renderer into Word, PowerPoint and PDF documents.

The browser is the one :func:`tests.test_preview_renderers.chromium` finds
(``SPARK_TEST_CHROMIUM`` names one), given to the renderer through
:func:`spark.rendering.configure` as a deployment would.

* An inline chart and an inline diagram become pictures of the expected pixel size (three
  times their CSS size, 96 CSS pixels to the placed inch), drawn (not blank) on a white
  background.
* A diagram Mermaid cannot draw refuses the document with Mermaid's message, and no
  file is written.
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from docx import Document
from docx.shared import Inches
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from spark import rendering
from spark.files.scope import ToolScope
from spark.tools import document_creation
from tests.test_preview_renderers import BROWSER

pytestmark = [
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(240),
]

SALES = {
    "type": "line",
    "data": {
        "columns": ["Month", "Sign-ups"],
        "rows": [["Jan", 12], ["Feb", 18], ["Mar", 15], ["Apr", 24]],
    },
    "encoding": {"x": "Month", "y": "Sign-ups"},
}
FLOW = 'flowchart LR\n  A["Draft"] --> B{"Review"}\n  B -->|yes| C["Publish"]\n  B -->|no| A'


@pytest.fixture(autouse=True)
def browser() -> Iterator[None]:
    rendering.configure({"rendering": {"browser": BROWSER}})
    try:
        yield
    finally:
        rendering.reset()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    out = tmp_path / "allowed"
    out.mkdir()
    return out


def drawn(png: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(png)).convert("RGB")
    colours = image.getcolors(maxcolors=1 << 20)
    assert colours is not None and len(colours) > 20, "the picture is blank"
    assert image.getpixel((2, 2)) == (255, 255, 255)
    return image


def test_word_gets_drawn_pictures_at_three_times_their_size(root: Path) -> None:
    target = root / "r.docx"
    out = document_creation.execute(
        "create_word",
        {
            "path": str(target),
            "title": "Rendered",
            "content": [
                {"type": "chart", "definition": SALES, "caption": "Sign-ups by month"},
                {"type": "diagram", "source": FLOW, "width_inches": 5},
            ],
        },
        scope=ToolScope.personal([root]),
    )
    assert target.is_file(), out
    doc = Document(str(target))
    chart_shape, diagram_shape = doc.inline_shapes
    assert chart_shape.width == Inches(6)
    images = [
        rel.target_part.blob for rel in doc.part.rels.values() if rel.reltype.endswith("/image")
    ]
    assert len(images) == 2
    pictures = sorted((drawn(blob) for blob in images), key=lambda i: i.width)
    chart_image = pictures[-1]
    assert chart_image.size == (1728, 1038)  # 576 by 346 CSS pixels, at 3
    assert diagram_shape.width <= Inches(5)
    assert [p.text for p in doc.paragraphs if p.style.name == "Caption"] == ["Sign-ups by month"]


def test_a_slide_gets_the_drawn_chart(root: Path) -> None:
    target = root / "r.pptx"
    out = document_creation.execute(
        "create_powerpoint",
        {
            "path": str(target),
            "title": "Rendered",
            "slides": [{"layout": "chart", "title": "Sign-ups", "definition": SALES}],
        },
        scope=ToolScope.personal([root]),
    )
    assert target.is_file(), out
    (slide,) = Presentation(str(target)).slides
    (picture,) = [s for s in slide.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
    drawn(picture.image.blob)


@pytest.mark.parametrize("tool", ["create_word", "create_pdf"])
def test_a_diagram_mermaid_cannot_draw_leaves_no_file(root: Path, tool: str) -> None:
    suffix = ".docx" if tool == "create_word" else ".pdf"
    target = root / f"r{suffix}"
    broken = "sequenceDiagram\n  Alice->>+Bob: Hello\n  Bob-->>-Alice: Hi\n  loop\n"
    body: dict[str, Any] = {"content": [{"type": "diagram", "source": broken}]}
    out = document_creation.execute(
        tool,
        {"path": str(target), "title": "Broken", **body},
        scope=ToolScope.personal([root]),
    )
    assert out.startswith(
        "The document was not made: block 1 (diagram): it could not be drawn: "
    ), out
    assert not target.exists()
