"""Chart and diagram blocks in create_word, create_powerpoint and create_pdf (SC10, SC12).

On SQLite and PostgreSQL, with the renderer replaced by a stand-in that records what it
was asked and answers a real PNG of the asked size (the real browser is exercised in
tests/test_document_figures_browser.py):

* A block names a chart or diagram the sender may read, by file id or by title: one of
  this conversation's (any member's) or one of the sender's own. Another user's
  artefact outside a conversation the sender may read is refused exactly as a file that
  does not exist, and nothing is written.
* Or it carries a chart definition or Mermaid source inline, checked as create_chart and
  create_diagram check them.
* SPARK renders it (title and caption left out of the image) and places it with an
  optional caption, width and alignment; a slide gets a picture sized to fit under its
  title.
* A block that is refused or fails to render leaves no file, in server and personal
  mode alike.
* The deployment's rendering settings reach the renderer.
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.util import Inches as PptxInches

from spark import files as files_pkg
from spark import rendering
from spark.charts.artefact import Chart, Diagram
from spark.database import conversation_members, conversations
from spark.database import files as files_db
from spark.database.scope import Role
from spark.files.scope import Keeper, ToolScope, tool_scope
from spark.identity.permissions import USER, role_permissions
from spark.mode import Mode
from spark.preview.service import parse_card
from spark.rendering import Rendered, RenderFailed, RenderOptions, RenderSettings
from spark.tools import document_creation
from spark.tools.registry import PERMISSIONS_KEY, execute_builtin_tool

ADA = "user-ada-0001"
CORA = "user-cora-0002"
SAM = "user-sam-0004"

SALES = {
    "type": "bar",
    "data": {"columns": ["Quarter", "Sales"], "rows": [["Q1", 10], ["Q2", 14]]},
    "encoding": {"x": "Quarter", "y": "Sales"},
}
FLOW = 'flowchart TD\n  A["Start"] --> B["Finish"]'


class _Settings:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    def get(self, key: str, default: Any = None, **_: Any) -> Any:
        return self.values.get(key, default)


class FakeRenderer:
    """Stands in for spark.rendering.render_png: records calls, answers a real PNG."""

    def __init__(self) -> None:
        self.calls: list[tuple[Chart | Diagram, RenderOptions, RenderSettings | None]] = []
        self.fail: Exception | None = None
        self.diagram_width = 400.0

    def __call__(
        self,
        artefact: Chart | Diagram,
        options: RenderOptions | None = None,
        settings: RenderSettings | None = None,
    ) -> Rendered:
        assert options is not None
        self.calls.append((artefact, options, settings))
        if self.fail is not None:
            raise self.fail
        if isinstance(artefact, Diagram):
            css_w, css_h = min(self.diagram_width, options.width), 300.0
        else:
            css_w, css_h = float(options.width), float(options.chart_height)
        width, height = round(css_w * options.scale), round(css_h * options.scale)
        out = io.BytesIO()
        Image.new("RGB", (width, height), (255, 255, 255)).save(out, "PNG")
        return Rendered(out.getvalue(), width, height, css_w, css_h)


@pytest.fixture
def renderer(monkeypatch: pytest.MonkeyPatch) -> FakeRenderer:
    fake = FakeRenderer()
    monkeypatch.setattr(document_creation, "render_png", fake)
    return fake


@pytest.fixture
def bridge(spark_db_settings: Any) -> Iterator[Any]:
    from spark.db.standalone import open_standalone

    handle = open_standalone(spark_db_settings, auto_migrate=False)
    try:
        yield handle.sync_db
    finally:
        handle.close()


@pytest.fixture
def settings(tmp_path: Path) -> Iterator[_Settings]:
    values = _Settings({"files.root": str(tmp_path / "volume"), "files.quota_mb": 0})
    files_pkg.configure(values, data_dir=tmp_path, runtime_mode=Mode.PERSONAL)
    try:
        yield values
    finally:
        files_pkg.reset()


@pytest.fixture
def conversation(bridge: Any, settings: _Settings) -> int:
    cid: int = bridge.call(conversations.create_conversation, "Talk", "stub/model", ADA)
    bridge.call(conversation_members.share, ADA, cid, CORA, Role.CONTRIBUTOR)
    return cid


def config(bridge: Any, user: str = ADA, cid: int | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "embedded_tools": {},
        "_user_guid": user,
        "_files_db": bridge,
        PERMISSIONS_KEY: role_permissions(USER),
    }
    if cid is not None:
        out["_kg_conversation_id"] = cid
    return out


def make(tool: str, args: dict[str, Any], cfg: dict[str, Any]) -> int:
    text, error = execute_builtin_tool(tool, args, cfg)
    assert error is False, text
    card = parse_card(text)
    assert card is not None, text
    return card.file_id


def chart(bridge: Any, cid: int | None, user: str = ADA, title: str = "Sales by quarter") -> int:
    return make(
        "create_chart",
        {"title": title, "definition": SALES, "caption": "Q2 is up."},
        config(bridge, user, cid),
    )


def diagram(bridge: Any, cid: int | None, user: str = ADA, title: str = "Release flow") -> int:
    return make("create_diagram", {"title": title, "source": FLOW}, config(bridge, user, cid))


def server_scope(bridge: Any, user: str, cid: int | None) -> ToolScope:
    return ToolScope.server(files_pkg.file_area(bridge), user, conversation_id=cid, db=bridge)


def documents(bridge: Any, user: str) -> list[Any]:
    return [r for r in bridge.call(files_db.list_user_files, user) if r["kind"] == "document"]


def create(
    tool: str, body: dict[str, Any], scope: ToolScope, path: str = "out/report"
) -> tuple[str, Path]:
    suffix = {
        "create_word": ".docx",
        "create_powerpoint": ".pptx",
        "create_pdf": ".pdf",
    }[tool]
    target = scope.resolve(f"{path}{suffix}")
    out = document_creation.execute(
        tool, {"path": f"{path}{suffix}", "title": "Report", **body}, scope=scope
    )
    return out, target


def word(bridge: Any, user: str, cid: int | None, *blocks: dict[str, Any]) -> Any:
    out, target = create("create_word", {"content": list(blocks)}, server_scope(bridge, user, cid))
    assert target.is_file(), out
    return Document(str(target))


def captions(doc: Any) -> list[str]:
    return [p.text for p in doc.paragraphs if p.style.name == "Caption"]


class TestWordFigures:
    def test_a_chart_by_file_id_is_rendered_without_its_title_and_captioned(
        self, bridge: Any, conversation: int, renderer: FakeRenderer
    ) -> None:
        fid = chart(bridge, conversation)
        doc = word(bridge, ADA, conversation, {"type": "chart", "artefact": fid})
        (shape,) = doc.inline_shapes
        assert shape.width == Inches(6)
        (call,) = renderer.calls
        drawn, options, _ = call
        assert isinstance(drawn, Chart) and (drawn.title, drawn.caption) == ("", "")
        assert (options.width, options.scale, options.theme) == (576, 3.0, "light")
        # Its own caption is the default caption.
        assert captions(doc) == ["Q2 is up."]
        picture = next(p for p in doc.paragraphs if p._p.xpath(".//pic:pic"))
        assert picture.alignment == WD_ALIGN_PARAGRAPH.CENTER
        assert picture.paragraph_format.keep_with_next is True

    def test_a_diagram_by_title_and_its_title_as_the_default_caption(
        self, bridge: Any, conversation: int, renderer: FakeRenderer
    ) -> None:
        diagram(bridge, conversation)
        doc = word(bridge, ADA, conversation, {"type": "diagram", "artefact": "release FLOW"})
        (shape,) = doc.inline_shapes
        # Drawn at its natural 400 CSS pixels (96 to the inch), never enlarged past them.
        assert shape.width == Inches(400 / 96)
        assert captions(doc) == ["Release flow"]
        assert isinstance(renderer.calls[0][0], Diagram)

    def test_caption_width_and_alignment_given(
        self, bridge: Any, conversation: int, renderer: FakeRenderer
    ) -> None:
        fid = chart(bridge, conversation)
        doc = word(
            bridge,
            ADA,
            conversation,
            {
                "type": "chart",
                "artefact": str(fid),
                "caption": "Figure 1. Sales",
                "width_inches": 3,
                "alignment": "right",
            },
        )
        assert doc.inline_shapes[0].width == Inches(3)
        assert renderer.calls[0][1].width == 320  # 3 inches at 96, raised to the smallest render
        assert captions(doc) == ["Figure 1. Sales"]
        caption = next(p for p in doc.paragraphs if p.style.name == "Caption")
        assert caption.alignment == WD_ALIGN_PARAGRAPH.RIGHT

    def test_an_empty_caption_leaves_it_out_and_width_is_capped_at_the_page(
        self, bridge: Any, conversation: int, renderer: FakeRenderer
    ) -> None:
        fid = chart(bridge, conversation)
        doc = word(
            bridge,
            ADA,
            conversation,
            {"type": "chart", "artefact": fid, "caption": "", "width_inches": 40},
        )
        assert captions(doc) == []
        assert doc.inline_shapes[0].width == Inches(6.5)

    def test_inline_definition_and_inline_source(
        self, bridge: Any, conversation: int, renderer: FakeRenderer
    ) -> None:
        doc = word(
            bridge,
            ADA,
            conversation,
            {"type": "chart", "definition": SALES, "caption": "Inline chart"},
            {"type": "diagram", "source": FLOW},
        )
        assert len(doc.inline_shapes) == 2
        kinds = [type(c[0]) for c in renderer.calls]
        assert kinds == [Chart, Diagram]
        assert captions(doc) == ["Inline chart"]
        assert documents(bridge, ADA) and not [
            r for r in bridge.call(files_db.list_user_files, ADA) if r["kind"] == "chart"
        ]

    def test_inline_definition_reads_a_file_of_the_conversation(
        self, bridge: Any, conversation: int, renderer: FakeRenderer
    ) -> None:
        area = files_pkg.file_area(bridge)
        fid = area.save(
            CORA,
            "uploads/sales.csv",
            b"Quarter,Sales\nQ1,3\nQ2,4\n",
            filename="sales.csv",
            mime_type="text/csv",
            conversation_id=conversation,
        )
        definition = {
            "type": "pie",
            "data": {"file_id": fid},
            "encoding": {"x": "Quarter", "y": "Sales"},
        }
        word(bridge, ADA, conversation, {"type": "chart", "definition": definition})
        drawn = renderer.calls[0][0]
        assert isinstance(drawn, Chart) and drawn.prepared.table.rows == (
            ("Q1", "3"),
            ("Q2", "4"),
        )

    def test_another_members_chart_in_a_shared_conversation(
        self, bridge: Any, conversation: int, renderer: FakeRenderer
    ) -> None:
        fid = chart(bridge, conversation, user=ADA)
        doc = word(bridge, CORA, conversation, {"type": "chart", "artefact": fid})
        assert len(doc.inline_shapes) == 1


class TestScoping:
    @pytest.mark.parametrize("by", ["id", "title"])
    def test_another_users_chart_is_refused_and_nothing_written(
        self, bridge: Any, conversation: int, renderer: FakeRenderer, by: str
    ) -> None:
        fid = chart(bridge, conversation, user=ADA, title="Private sales")
        own: int = bridge.call(conversations.create_conversation, "Mine", "stub/model", SAM)
        ref: Any = fid if by == "id" else "Private sales"
        out, target = create(
            "create_word",
            {"content": [{"type": "chart", "artefact": ref}]},
            server_scope(bridge, SAM, own),
        )
        assert out.startswith("The document was not made: block 1 (chart): "), out
        if by == "id":
            assert f"File {fid} is not one of this conversation's files or yours." in out
        else:
            assert 'No chart or diagram titled "Private sales"' in out
        assert not target.exists()
        assert documents(bridge, SAM) == []
        assert renderer.calls == []

    def test_a_conversation_the_sender_may_not_read_is_not_read(
        self, bridge: Any, conversation: int, renderer: FakeRenderer
    ) -> None:
        fid = chart(bridge, conversation, user=ADA)
        # SAM's turn names ADA's conversation: the repositories refuse it.
        out, target = create(
            "create_word",
            {"content": [{"type": "chart", "artefact": fid}]},
            server_scope(bridge, SAM, conversation),
        )
        assert "is not one of this conversation's files or yours" in out
        assert not target.exists() and renderer.calls == []

    def test_a_file_that_is_not_a_chart_or_diagram_is_refused(
        self, bridge: Any, conversation: int, renderer: FakeRenderer
    ) -> None:
        area = files_pkg.file_area(bridge)
        fid = area.save(
            ADA,
            "uploads/n.txt",
            b"hello",
            filename="n.txt",
            conversation_id=conversation,
        )
        out, target = create(
            "create_word",
            {"content": [{"type": "chart", "artefact": fid}]},
            server_scope(bridge, ADA, conversation),
        )
        assert f"File {fid} is not a chart or a diagram" in out and not target.exists()

    def test_two_with_the_same_title_are_named_by_id(
        self, bridge: Any, conversation: int, renderer: FakeRenderer
    ) -> None:
        first = chart(bridge, conversation, title="Twins")
        second = chart(bridge, conversation, title="Twins")
        out, target = create(
            "create_word",
            {"content": [{"type": "chart", "artefact": "Twins"}]},
            server_scope(bridge, ADA, conversation),
        )
        assert f"file {first}" in out and f"file {second}" in out and not target.exists()


class TestRefusals:
    @pytest.mark.parametrize(
        ("block", "reason"),
        [
            ({"type": "chart"}, "give artefact, or definition"),
            (
                {"type": "chart", "artefact": 1, "definition": SALES},
                "give artefact, or definition",
            ),
            (
                {"type": "diagram", "source": FLOW, "definition": SALES},
                "source, not definition",
            ),
            (
                {"type": "chart", "definition": {**SALES, "type": "gauge"}},
                "type must be one of",
            ),
            (
                {"type": "diagram", "source": "%%{init: {}}%%\nflowchart TD\n A-->B"},
                "settings",
            ),
            (
                {"type": "diagram", "source": "flowchart TD\n  A[Sign in (SSO)] --> B"},
                "Mermaid",
            ),
            (
                {"type": "chart", "definition": SALES, "width_inches": "wide"},
                "width_inches",
            ),
            ({"type": "chart", "definition": SALES, "caption": 5}, "caption"),
            ({"type": "chart", "artefact": 999999}, "File 999999 is not one of"),
        ],
    )
    def test_refused_with_a_reason_and_nothing_written(
        self,
        bridge: Any,
        conversation: int,
        renderer: FakeRenderer,
        block: dict[str, Any],
        reason: str,
    ) -> None:
        out, target = create(
            "create_word",
            {"content": [{"type": "paragraph", "text": "x"}, block]},
            server_scope(bridge, ADA, conversation),
        )
        assert out.startswith(f"The document was not made: block 2 ({block['type']}): "), out
        assert reason in out
        assert not target.exists() and documents(bridge, ADA) == []

    @pytest.mark.parametrize("tool", ["create_word", "create_powerpoint", "create_pdf"])
    def test_a_render_failure_leaves_no_file(
        self, bridge: Any, conversation: int, renderer: FakeRenderer, tool: str
    ) -> None:
        renderer.fail = RenderFailed("Mermaid could not draw the diagram: Parse error on line 2")
        if tool == "create_powerpoint":
            body: dict[str, Any] = {"slides": [{"layout": "diagram", "source": FLOW}]}
            where = "slide 1 (diagram)"
        else:
            body = {"content": [{"type": "diagram", "source": FLOW}]}
            where = "block 1 (diagram)"
        out, target = create(tool, body, server_scope(bridge, ADA, conversation))
        assert out == (
            f"The document was not made: {where}: it could not be drawn: Mermaid could not "
            "draw the diagram: Parse error on line 2"
        )
        assert not target.exists() and documents(bridge, ADA) == []
        assert files_pkg.file_area(bridge).store.list(ADA, "out") == []

    def test_a_render_failure_in_personal_mode_leaves_no_file(
        self, bridge: Any, conversation: int, renderer: FakeRenderer, tmp_path: Path
    ) -> None:
        renderer.fail = RenderFailed("no")
        root = tmp_path / "allowed"
        root.mkdir()
        area = files_pkg.file_area(bridge)
        scope = ToolScope([root], keeper=Keeper(area, ADA, conversation), db=bridge)
        out = document_creation.execute(
            "create_word",
            {
                "path": str(root / "r.docx"),
                "title": "R",
                "content": [{"type": "chart", "definition": SALES}],
            },
            scope=scope,
        )
        assert out.startswith("The document was not made"), out
        assert not (root / "r.docx").exists() and documents(bridge, ADA) == []


class TestPersonalMode:
    def test_the_personal_scope_carries_the_bridge(
        self, bridge: Any, conversation: int, tmp_path: Path
    ) -> None:
        root = tmp_path / "allowed"
        root.mkdir()
        cfg = {
            **config(bridge, ADA, conversation),
            "embedded_tools": {"filesystem": {"allowed_paths": [str(root)]}},
        }
        scope = tool_scope(cfg, server=False)
        assert scope.db is bridge
        assert scope.keeper is not None and scope.keeper.conversation_id == conversation

    def test_a_chart_by_title_in_personal_mode(
        self, bridge: Any, conversation: int, renderer: FakeRenderer, tmp_path: Path
    ) -> None:
        chart(bridge, conversation)
        root = tmp_path / "allowed"
        root.mkdir()
        cfg = {
            **config(bridge, ADA, conversation),
            "embedded_tools": {"filesystem": {"allowed_paths": [str(root)]}},
        }
        out = document_creation.execute(
            "create_word",
            {
                "path": str(root / "r.docx"),
                "title": "R",
                "content": [{"type": "chart", "artefact": "Sales by quarter"}],
            },
            scope=tool_scope(cfg, server=False),
        )
        assert (root / "r.docx").is_file(), out
        assert len(Document(str(root / "r.docx")).inline_shapes) == 1

    def test_without_a_file_area_only_inline_blocks_work(
        self, tmp_path: Path, renderer: FakeRenderer
    ) -> None:
        root = tmp_path / "allowed"
        root.mkdir()
        scope = ToolScope.personal([root])
        ok = document_creation.execute(
            "create_word",
            {
                "path": str(root / "a.docx"),
                "title": "A",
                "content": [{"type": "chart", "definition": SALES}],
            },
            scope=scope,
        )
        assert (root / "a.docx").is_file(), ok
        out = document_creation.execute(
            "create_word",
            {
                "path": str(root / "b.docx"),
                "title": "B",
                "content": [{"type": "chart", "artefact": 3}],
            },
            scope=scope,
        )
        assert "needs your file area" in out and not (root / "b.docx").exists()


class TestPowerPointAndPdf:
    def test_a_chart_slide_fits_a_sized_picture_under_its_title(
        self, bridge: Any, conversation: int, renderer: FakeRenderer
    ) -> None:
        fid = chart(bridge, conversation)
        out, target = create(
            "create_powerpoint",
            {
                "slides": [
                    {"layout": "chart", "title": "Sales", "artefact": fid},
                    {
                        "layout": "diagram",
                        "title": "Flow",
                        "source": FLOW,
                        "caption": "How a release ships",
                        "alignment": "left",
                    },
                ]
            },
            server_scope(bridge, ADA, conversation),
        )
        assert target.is_file(), out
        prs = Presentation(str(target))
        first, second = prs.slides
        assert first.shapes.title.text == "Sales"
        (pic,) = [s for s in first.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
        # 9 by 5.4 inches does not fit 9 by 4.9 under the title with a caption: shrunk.
        assert pic.top >= PptxInches(1.4) and pic.top + pic.height <= prs.slide_height
        assert pic.width <= PptxInches(9) and abs(pic.width / pic.height - 1 / 0.6) < 0.01
        assert abs((pic.left + pic.width / 2) - prs.slide_width / 2) < PptxInches(0.05)
        assert renderer.calls[0][1].width == 648
        texts = [s.text_frame.text for s in first.shapes if s.has_text_frame]
        assert "Q2 is up." in texts
        (pic2,) = [s for s in second.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
        assert pic2.left == PptxInches(0.5)
        assert pic2.width == PptxInches(400 / 72)
        assert "How a release ships" in [
            s.text_frame.text for s in second.shapes if s.has_text_frame
        ]

    def test_a_pdf_carries_the_picture_and_caption(
        self, bridge: Any, conversation: int, renderer: FakeRenderer
    ) -> None:
        import pdfplumber

        fid = chart(bridge, conversation)
        out, target = create(
            "create_pdf",
            {"content": [{"type": "chart", "artefact": fid, "width": 4}]},
            server_scope(bridge, ADA, conversation),
        )
        assert target.is_file(), out
        with pdfplumber.open(str(target)) as pdf:
            page = pdf.pages[0]
            (image,) = page.images
            assert abs((image["x1"] - image["x0"]) - 4 * 72) < 1
            assert "Q2 is up." in (page.extract_text() or "")


class TestSettings:
    def test_the_configured_rendering_settings_reach_the_renderer(
        self, bridge: Any, conversation: int, renderer: FakeRenderer
    ) -> None:
        rendering.configure(
            _Settings({"rendering.browser": "/opt/x/chrome", "rendering.time_limit": 12})
        )
        try:
            word(bridge, ADA, conversation, {"type": "chart", "definition": SALES})
        finally:
            rendering.reset()
        assert renderer.calls[0][2] == RenderSettings(browser="/opt/x/chrome", time_limit=12.0)

    def test_unconfigured_uses_the_defaults(self) -> None:
        rendering.reset()
        assert rendering.configured_settings() == RenderSettings()

    def test_a_bad_setting_refuses_the_block_by_name(
        self, bridge: Any, conversation: int, renderer: FakeRenderer
    ) -> None:
        rendering.configure(_Settings({"rendering.time_limit": "soon"}))
        try:
            out, target = create(
                "create_word",
                {"content": [{"type": "chart", "definition": SALES}]},
                server_scope(bridge, ADA, conversation),
            )
        finally:
            rendering.reset()
        assert "rendering.time_limit" in out and not target.exists()
