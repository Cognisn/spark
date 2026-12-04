"""Richer tables in create_word, create_powerpoint and create_pdf (SC10, SC12).

Each produced file is opened again with python-docx, python-pptx or pdfplumber and checked:

* a header row, shaded and bold, repeated on each page in Word (``w:tblHeader``);
* column widths, per-column alignment (numbers right-aligned by default), number formats
  for integers, decimals, percentages and currency;
* banded rows, borders (all, horizontal, outer, none), cell shading, bold and italic
  cells, merged cells (row and column spans, placed as HTML places them);
* a caption;
* the existing input (rows of strings and ``header_row``) still works unchanged;
* a table that cannot be built is refused with a clear reason and no file is written.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Inches
from pptx import Presentation
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches as PptxInches

from spark.files.scope import ToolScope
from spark.tools import document_creation

SALES: list[list[Any]] = [
    ["Region", "Units", "Revenue", "Share", "Growth"],
    ["North", 1234, 98765.4, 41.256, "3"],
    ["South", "980", "-1200.5", 12.5, 0.25],
    ["West", None, "n/a", "", "1,500.75"],
]
FORMATS = ["text", "integer", "currency", "percent", "decimal:1"]
FORMATTED = [
    ["North", "1,234", "$98,765.40", "41.3%", "3.0"],
    ["South", "980", "-$1,200.50", "12.5%", "0.3"],
    ["West", "", "n/a", "", "1,500.8"],
]


def scope(tmp_path: Path) -> ToolScope:
    root = tmp_path / "allowed"
    root.mkdir(exist_ok=True)
    return ToolScope.personal([root])


def word(tmp_path: Path, *blocks: dict[str, Any]) -> Any:
    target = tmp_path / "allowed" / "t.docx"
    out = document_creation.execute(
        "create_word",
        {"path": str(target), "title": "Tables", "content": list(blocks)},
        scope=scope(tmp_path),
    )
    assert target.is_file(), out
    return Document(str(target))


def slides(tmp_path: Path, *defs: dict[str, Any]) -> Any:
    target = tmp_path / "allowed" / "t.pptx"
    out = document_creation.execute(
        "create_powerpoint",
        {"path": str(target), "title": "Tables", "slides": list(defs)},
        scope=scope(tmp_path),
    )
    assert target.is_file(), out
    return Presentation(str(target))


def refused(tmp_path: Path, tool: str, body: dict[str, Any]) -> str:
    suffix = {
        "create_word": ".docx",
        "create_powerpoint": ".pptx",
        "create_pdf": ".pdf",
    }[tool]
    target = tmp_path / "allowed" / f"t{suffix}"
    out = document_creation.execute(
        tool, {"path": str(target), "title": "Tables", **body}, scope=scope(tmp_path)
    )
    assert not target.exists(), out
    assert out.startswith("The document was not made: "), out
    return out


def texts(table: Any) -> list[list[str]]:
    return [[cell.text for cell in row.cells] for row in table.rows]


def fill(cell: Any) -> str | None:
    shd = cell._tc.tcPr.find(qn("w:shd")) if cell._tc.tcPr is not None else None
    return None if shd is None else shd.get(qn("w:fill"))


def ppt_table(prs: Any, index: int = 0) -> Any:
    return next(s for s in prs.slides[index].shapes if s.has_table).table


def ppt_fill(cell: Any) -> str | None:
    solid = cell._tc.tcPr.find(qn("a:solidFill")) if cell._tc.tcPr is not None else None
    if solid is None:
        return None
    return str(solid.find(qn("a:srgbClr")).get("val"))


# ---------------------------------------------------------------------------
# Word
# ---------------------------------------------------------------------------


class TestWordTables:
    def test_the_existing_input_still_works(self, tmp_path: Path) -> None:
        doc = word(tmp_path, {"type": "table", "rows": [["A", "B"], ["1", "2"]]})
        (table,) = doc.tables
        assert texts(table) == [["A", "B"], ["1", "2"]]
        assert all(r.bold for r in table.rows[0].cells[0].paragraphs[0].runs)

    def test_header_row_false_leaves_the_first_row_as_data(self, tmp_path: Path) -> None:
        doc = word(
            tmp_path,
            {"type": "table", "rows": [["A", "B"], ["1", "2"]], "header_row": False},
        )
        (table,) = doc.tables
        first = table.rows[0]
        assert first._tr.trPr is None or first._tr.trPr.find(qn("w:tblHeader")) is None
        assert not any(r.bold for r in first.cells[0].paragraphs[0].runs)

    def test_the_header_row_repeats_on_each_page_and_is_shaded(self, tmp_path: Path) -> None:
        rows = [["Name", "Value"]] + [[f"Row {i}", str(i)] for i in range(120)]
        doc = word(tmp_path, {"type": "table", "rows": rows})
        (table,) = doc.tables
        header = table.rows[0]._tr
        assert header.trPr is not None and header.trPr.find(qn("w:tblHeader")) is not None
        # Only the header repeats.
        assert all(
            r._tr.trPr is None or r._tr.trPr.find(qn("w:tblHeader")) is None
            for r in list(table.rows)[1:]
        )
        assert fill(table.rows[0].cells[0]) == "4472C4"
        run = table.rows[0].cells[0].paragraphs[0].runs[0]
        assert run.bold and str(run.font.color.rgb) == "FFFFFF"

    def test_number_formats_and_numbers_right_aligned(self, tmp_path: Path) -> None:
        doc = word(tmp_path, {"type": "table", "rows": SALES, "column_formats": FORMATS})
        (table,) = doc.tables
        assert texts(table)[1:] == FORMATTED
        assert texts(table)[0] == SALES[0]
        body = table.rows[1].cells
        assert body[0].paragraphs[0].alignment in (None, WD_ALIGN_PARAGRAPH.LEFT)
        for cell in body[1:]:
            assert cell.paragraphs[0].alignment == WD_ALIGN_PARAGRAPH.RIGHT

    def test_currency_symbol_and_places(self, tmp_path: Path) -> None:
        doc = word(
            tmp_path,
            {
                "type": "table",
                "rows": [["Cost"], [1234.567], [-5]],
                "column_formats": ["currency:0"],
                "currency_symbol": "€",
            },
        )
        assert texts(doc.tables[0])[1:] == [["€1,235"], ["-€5"]]

    def test_column_alignment_overrides_the_default(self, tmp_path: Path) -> None:
        doc = word(
            tmp_path,
            {
                "type": "table",
                "rows": [["A", "B", "C"], ["x", "1", "z"]],
                "column_alignment": ["centre", "left", "right"],
                "column_formats": ["text", "integer", "text"],
            },
        )
        row = doc.tables[0].rows[1].cells
        assert [c.paragraphs[0].alignment for c in row] == [
            WD_ALIGN_PARAGRAPH.CENTER,
            WD_ALIGN_PARAGRAPH.LEFT,
            WD_ALIGN_PARAGRAPH.RIGHT,
        ]
        # The header follows its column.
        header = doc.tables[0].rows[0].cells
        assert header[0].paragraphs[0].alignment == WD_ALIGN_PARAGRAPH.CENTER

    def test_column_widths(self, tmp_path: Path) -> None:
        doc = word(
            tmp_path,
            {
                "type": "table",
                "rows": [["A", "B"], ["1", "2"]],
                "column_widths": [1.5, 3],
            },
        )
        table = doc.tables[0]
        assert [c.width for c in table.columns] == [Inches(1.5), Inches(3)]
        assert [table.rows[1].cells[i].width for i in range(2)] == [
            Inches(1.5),
            Inches(3),
        ]
        assert table.autofit is False

    def test_banded_rows_by_default_and_off_on_request(self, tmp_path: Path) -> None:
        rows = [["H"], ["a"], ["b"], ["c"], ["d"]]
        doc = word(tmp_path, {"type": "table", "rows": rows})
        assert [fill(r.cells[0]) for r in doc.tables[0].rows][1:] == [
            None,
            "F2F2F2",
            None,
            "F2F2F2",
        ]
        doc = word(tmp_path, {"type": "table", "rows": rows, "banded": False})
        assert [fill(r.cells[0]) for r in doc.tables[0].rows][1:] == [None] * 4

    @pytest.mark.parametrize(
        ("borders", "shown"),
        [
            ("all", {"top", "left", "bottom", "right", "insideH", "insideV"}),
            ("horizontal", {"top", "bottom", "insideH"}),
            ("outer", {"top", "left", "bottom", "right"}),
            ("none", set()),
        ],
    )
    def test_borders(self, tmp_path: Path, borders: str, shown: set[str]) -> None:
        doc = word(
            tmp_path,
            {"type": "table", "rows": [["A", "B"], ["1", "2"]], "borders": borders},
        )
        found = doc.tables[0]._tbl.tblPr.find(qn("w:tblBorders"))
        assert found is not None
        drawn = {
            edge
            for edge in ("top", "left", "bottom", "right", "insideH", "insideV")
            if (el := found.find(qn(f"w:{edge}"))) is not None and el.get(qn("w:val")) == "single"
        }
        assert drawn == shown

    def test_cell_shading_bold_italic_and_alignment(self, tmp_path: Path) -> None:
        rows: list[list[Any]] = [
            ["A", "B"],
            [
                {"text": "Total", "bold": True, "shading": "#FFF2CC"},
                {"text": "9", "italic": True},
            ],
            ["x", {"text": "y", "align": "center"}],
        ]
        doc = word(tmp_path, {"type": "table", "rows": rows})
        total, nine = doc.tables[0].rows[1].cells
        assert fill(total) == "FFF2CC" and total.paragraphs[0].runs[0].bold
        assert nine.paragraphs[0].runs[0].italic
        assert doc.tables[0].rows[2].cells[1].paragraphs[0].alignment == WD_ALIGN_PARAGRAPH.CENTER

    def test_merged_cells_place_as_html_places_them(self, tmp_path: Path) -> None:
        rows: list[list[Any]] = [
            [{"text": "Region", "rowspan": 2}, {"text": "2026", "colspan": 2}],
            ["H1", "H2"],
            ["North", "1", "2"],
        ]
        doc = word(tmp_path, {"type": "table", "rows": rows, "header_row": False})
        table = doc.tables[0]
        assert len(table.columns) == 3 and len(table.rows) == 3
        assert table.cell(0, 0)._tc is table.cell(1, 0)._tc  # rowspan
        assert table.cell(0, 1)._tc is table.cell(0, 2)._tc  # colspan
        assert table.cell(0, 0).text == "Region" and table.cell(0, 1).text == "2026"
        assert [table.cell(1, i).text for i in (1, 2)] == ["H1", "H2"]
        assert [table.cell(2, i).text for i in range(3)] == ["North", "1", "2"]

    def test_short_rows_are_filled_out(self, tmp_path: Path) -> None:
        doc = word(tmp_path, {"type": "table", "rows": [["A", "B", "C"], ["1"]]})
        assert texts(doc.tables[0]) == [["A", "B", "C"], ["1", "", ""]]

    def test_caption_above_the_table(self, tmp_path: Path) -> None:
        doc = word(
            tmp_path,
            {"type": "paragraph", "text": "Before"},
            {
                "type": "table",
                "rows": [["A"], ["1"]],
                "caption": "Table 1. Units by region",
            },
        )
        body = doc.element.body
        children = [c.tag.split("}")[1] for c in body.iterchildren()]
        tbl_at = children.index("tbl")
        caption = body[tbl_at - 1]
        assert "Table 1. Units by region" in "".join(caption.itertext())
        captions = [p for p in doc.paragraphs if p.style.name == "Caption"]
        assert [p.text for p in captions] == ["Table 1. Units by region"]

    def test_header_colour(self, tmp_path: Path) -> None:
        doc = word(
            tmp_path,
            {"type": "table", "rows": [["A"], ["1"]], "header_colour": "1f3864"},
        )
        assert fill(doc.tables[0].rows[0].cells[0]) == "1F3864"


# ---------------------------------------------------------------------------
# PowerPoint
# ---------------------------------------------------------------------------


class TestPowerPointTables:
    def test_the_existing_input_still_works(self, tmp_path: Path) -> None:
        prs = slides(
            tmp_path,
            {"layout": "table", "title": "T", "rows": [["A", "B"], ["1", "2"]]},
        )
        table = ppt_table(prs)
        assert [[c.text for c in r.cells] for r in table.rows] == [
            ["A", "B"],
            ["1", "2"],
        ]
        assert table.first_row is True

    def test_header_shading_banding_formats_and_alignment(self, tmp_path: Path) -> None:
        prs = slides(
            tmp_path,
            {
                "layout": "table",
                "title": "Sales",
                "rows": SALES,
                "column_formats": FORMATS,
            },
        )
        table = ppt_table(prs)
        assert [[c.text for c in r.cells] for r in list(table.rows)[1:]] == FORMATTED
        assert ppt_fill(table.cell(0, 0)) == "4472C4"
        assert table.cell(0, 0).text_frame.paragraphs[0].runs[0].font.bold
        assert [ppt_fill(table.cell(r, 0)) for r in (1, 2, 3)] == [
            "FFFFFF",
            "F2F2F2",
            "FFFFFF",
        ]
        assert table.cell(1, 2).text_frame.paragraphs[0].alignment == PP_ALIGN.RIGHT
        assert table.cell(1, 0).text_frame.paragraphs[0].alignment in (
            None,
            PP_ALIGN.LEFT,
        )

    def test_widths_merges_cell_styles_and_caption(self, tmp_path: Path) -> None:
        rows: list[list[Any]] = [
            [{"text": "Region", "rowspan": 2}, {"text": "2026", "colspan": 2}],
            ["H1", "H2"],
            [
                {"text": "North", "bold": True, "italic": True, "shading": "#E2EFDA"},
                "1",
                "2",
            ],
        ]
        prs = slides(
            tmp_path,
            {
                "layout": "table",
                "title": "Merged",
                "rows": rows,
                "column_widths": [2, 3, 4],
                "column_alignment": ["left", "center", "right"],
                "banded": False,
                "caption": "Units by half",
            },
        )
        table = ppt_table(prs)
        assert [c.width for c in table.columns] == [
            PptxInches(2),
            PptxInches(3),
            PptxInches(4),
        ]
        origin = table.cell(0, 0)
        assert origin.is_merge_origin and origin.span_height == 2 and origin.span_width == 1
        assert table.cell(1, 0).is_spanned
        assert table.cell(0, 1).span_width == 2 and table.cell(0, 2).is_spanned
        north = table.cell(2, 0)
        run = north.text_frame.paragraphs[0].runs[0]
        assert run.font.bold and run.font.italic and ppt_fill(north) == "E2EFDA"
        assert table.cell(2, 1).text_frame.paragraphs[0].alignment == PP_ALIGN.CENTER
        texts_on_slide = [s.text_frame.text for s in prs.slides[0].shapes if s.has_text_frame]
        assert "Units by half" in texts_on_slide

    @pytest.mark.parametrize(
        ("borders", "edges"),
        [
            ("all", {"lnL", "lnR", "lnT", "lnB"}),
            ("none", set()),
        ],
    )
    def test_borders(self, tmp_path: Path, borders: str, edges: set[str]) -> None:
        prs = slides(
            tmp_path,
            {"layout": "table", "rows": [["A", "B"], ["1", "2"]], "borders": borders},
        )
        tc_pr = ppt_table(prs).cell(1, 1)._tc.tcPr
        drawn = {
            edge
            for edge in ("lnL", "lnR", "lnT", "lnB")
            if (el := tc_pr.find(qn(f"a:{edge}"))) is not None and el.find(qn("a:noFill")) is None
        }
        assert drawn == edges

    def test_horizontal_borders_leave_out_the_verticals(self, tmp_path: Path) -> None:
        prs = slides(
            tmp_path,
            {
                "layout": "table",
                "rows": [["A", "B"], ["1", "2"]],
                "borders": "horizontal",
            },
        )
        tc_pr = ppt_table(prs).cell(1, 0)._tc.tcPr
        for edge, drawn in (
            ("lnL", False),
            ("lnR", False),
            ("lnT", True),
            ("lnB", True),
        ):
            el = tc_pr.find(qn(f"a:{edge}"))
            assert (el is not None and el.find(qn("a:noFill")) is None) is drawn, edge


# ---------------------------------------------------------------------------
# PDF and refusals
# ---------------------------------------------------------------------------


class TestPdfTables:
    def test_formats_spans_and_caption_reach_the_pdf(self, tmp_path: Path) -> None:
        import pdfplumber

        rows: list[list[Any]] = SALES + [[{"text": "All regions", "colspan": 5}]]
        target = tmp_path / "allowed" / "t.pdf"
        out = document_creation.execute(
            "create_pdf",
            {
                "path": str(target),
                "title": "Tables",
                "content": [
                    {
                        "type": "table",
                        "rows": rows,
                        "column_formats": FORMATS,
                        "caption": "Sales by region",
                    }
                ],
            },
            scope=scope(tmp_path),
        )
        assert target.is_file(), out
        with pdfplumber.open(str(target)) as pdf:
            text = pdf.pages[0].extract_text()
        for expected in (
            "Sales by region",
            "$98,765.40",
            "41.3%",
            "1,234",
            "All regions",
        ):
            assert expected in text


class TestRefusals:
    @pytest.mark.parametrize(
        ("rows", "options", "reason"),
        [
            (
                [["A"], [{"text": "x", "rowspan": 3}]],
                {},
                "rowspan runs past the last row",
            ),
            (
                [["A"], [{"text": "x", "colspan": 0}]],
                {},
                "colspan must be a whole number",
            ),
            (
                [["A"], [{"text": "x", "shading": "yellow"}]],
                {},
                "shading must be a hex colour",
            ),
            ([["A"], ["1"]], {"column_formats": ["money"]}, "column_formats"),
            ([["A"], ["1"]], {"column_alignment": ["middle"]}, "column_alignment"),
            ([["A"], ["1"]], {"column_widths": [1, 2]}, "column_widths"),
            ([["A"], ["1"]], {"column_widths": [-1]}, "column_widths"),
            ([["A"], ["1"]], {"borders": "dotted"}, "borders"),
            ([["A"], ["1"]], {"header_colour": "blue"}, "header_colour"),
            ("not rows", {}, "rows must be"),
            ([["A"], "B"], {}, "rows must be"),
            ([[{"text": "x"} for _ in range(64)]], {}, "at most 63 columns"),
        ],
    )
    @pytest.mark.parametrize("tool", ["create_word", "create_powerpoint", "create_pdf"])
    def test_a_bad_table_is_refused_and_nothing_written(
        self, tmp_path: Path, tool: str, rows: Any, options: dict[str, Any], reason: str
    ) -> None:
        table = {"rows": rows, **options}
        if tool == "create_powerpoint":
            body: dict[str, Any] = {
                "slides": [
                    {"layout": "title", "title": "A"},
                    {"layout": "table", **table},
                ]
            }
            where = "slide 2"
        else:
            body = {
                "content": [
                    {"type": "paragraph", "text": "A"},
                    {"type": "table", **table},
                ]
            }
            where = "block 2"
        out = refused(tmp_path, tool, body)
        assert where in out and reason in out
