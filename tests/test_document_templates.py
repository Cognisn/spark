"""Word and PowerPoint documents made from a template a skill carries (SC11, SC12).

On SQLite and PostgreSQL, in server mode unless a test says otherwise. Ada owns the
skill ``bellbird-report``, which carries a Word and a PowerPoint template for an
invented organisation (tests/template_helpers.py); Rita is given it read-only and Sam
is a stranger.

* ``create_word`` and ``create_powerpoint`` take ``template: {skill, file}``; the
  document starts from the template: styles, theme, page setup, headers and footers,
  and for PowerPoint its masters and layouts (the template's own slides are left out).
* Blocks name the template's styles (``style``); a slide names a layout
  (``layout_name``) and fills its placeholders by name (``placeholders``).
* ``fields`` fill Word content controls (by tag or title) and bookmarks, in the body,
  headers and footers.
* Only a skill the sender can see and has enabled is used; another user's unshared
  skill is refused exactly as a skill that does not exist.
* A template that carries macros, embedded objects or links to outside files (other
  than hyperlinks) is refused; a link to an outside attached template is removed.
* Limits: templates per skill, unpacked size and parts per template.

Every refusal leaves no file.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from docx import Document
from docx.oxml.ns import qn
from docx.shared import Cm
from pptx import Presentation
from pptx.util import Inches

from spark import files as files_pkg
from spark import mode
from spark.database import conversations
from spark.database import files as files_db
from spark.database import skill_shares
from spark.database import skills as skills_db
from spark.database.skill_shares import READER
from spark.files.scope import ToolScope
from spark.mode import Mode, RuntimeSettings
from spark.skills import library, templates
from spark.skills.manager import SkillsManager, SkillValidationError, set_skills_manager
from spark.tools import document_creation
from tests import template_helpers as th

ADA, RITA, SAM = "ada-guid", "rita-guid", "sam-guid"
SKILL = "bellbird-report"
WORD = "templates/report.dotx"
SLIDES = "templates/deck.potx"
SKILL_MD = (
    f"---\nname: {SKILL}\ndescription: Write a Bellbird Analytics client report.\n---\n\n"
    f"Make the report with create_word and template {{skill: {SKILL}, file: {WORD}}}.\n"
).encode()


class _Settings:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    def get(self, key: str, default: Any = None, **_: Any) -> Any:
        return self.values.get(key, default)


@pytest.fixture
def server(spark_db_settings: Any) -> Iterator[None]:
    mode.configure(RuntimeSettings(Mode.SERVER, spark_db_settings))
    yield
    mode.reset()


@pytest.fixture
def bridge(spark_db_settings: Any, server: None) -> Iterator[Any]:
    from spark.db.standalone import open_standalone

    handle = open_standalone(spark_db_settings, auto_migrate=False)
    try:
        yield handle.sync_db
    finally:
        handle.close()


@pytest.fixture
def area(tmp_path: Path) -> Iterator[None]:
    values = _Settings({"files.root": str(tmp_path / "volume"), "files.quota_mb": 0})
    files_pkg.configure(values, data_dir=tmp_path, runtime_mode=Mode.SERVER)
    try:
        yield
    finally:
        files_pkg.reset()


@pytest.fixture
def manager(tmp_path: Path) -> Iterator[SkillsManager]:
    made = SkillsManager(tmp_path / "skills", bundled_dir=tmp_path / "bundled")
    set_skills_manager(made)
    try:
        yield made
    finally:
        set_skills_manager(None)


def skill_files(**extra: bytes) -> dict[str, bytes]:
    return {
        "SKILL.md": SKILL_MD,
        WORD: th.word_template(),
        SLIDES: th.powerpoint_template(),
        **extra,
    }


@pytest.fixture
def skill(bridge: Any, manager: SkillsManager, area: None) -> int:
    skill_id: int = bridge.call(library.create_skill, manager, ADA, SKILL, skill_files())
    return skill_id


def add_template(bridge: Any, skill_id: int, path: str, data: bytes) -> None:
    bridge.call(skills_db.put_user_skill_file, ADA, skill_id, path, data)


def scope(bridge: Any, user: str = ADA, cid: int | None = None) -> ToolScope:
    return ToolScope.server(files_pkg.file_area(bridge), user, conversation_id=cid, db=bridge)


def documents(bridge: Any, user: str) -> list[Any]:
    return [r for r in bridge.call(files_db.list_user_files, user) if r["kind"] == "document"]


def run(
    bridge: Any,
    tool: str,
    body: dict[str, Any],
    user: str = ADA,
    cid: int | None = None,
) -> tuple[str, Path]:
    suffix = ".docx" if tool == "create_word" else ".pptx"
    target_scope = scope(bridge, user, cid)
    target = target_scope.resolve(f"out/report{suffix}")
    out = document_creation.execute(
        tool,
        {"path": f"out/report{suffix}", "title": "Client report", **body},
        scope=target_scope,
    )
    return out, target


def word(bridge: Any, body: dict[str, Any], user: str = ADA, cid: int | None = None) -> Any:
    out, target = run(
        bridge,
        "create_word",
        {"template": {"skill": SKILL, "file": WORD}, **body},
        user,
        cid,
    )
    assert target.is_file(), out
    return Document(str(target))


def deck(bridge: Any, body: dict[str, Any], user: str = ADA) -> Any:
    out, target = run(
        bridge,
        "create_powerpoint",
        {"template": {"skill": SKILL, "file": SLIDES}, **body},
        user,
    )
    assert target.is_file(), out
    return Presentation(str(target))


def refused(bridge: Any, tool: str, body: dict[str, Any], user: str = ADA) -> str:
    out, target = run(bridge, tool, body, user)
    assert out.startswith("The document was not made: "), out
    assert isinstance(out, document_creation.DocumentRefusal)
    assert not target.exists() and documents(bridge, user) == []
    return out


def text(paragraph: Any) -> str:
    """A paragraph's whole text, content controls included (python-docx leaves them out)."""
    return "".join(t.text or "" for t in paragraph._p.iter(qn("w:t")))


def package(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        return {info.filename: archive.read(info) for info in archive.infolist()}


# -- Word --------------------------------------------------------------------------------------


class TestWordTemplate:
    def test_styles_page_setup_header_and_footer_come_from_the_template(
        self, bridge: Any, skill: int
    ) -> None:
        doc = word(
            bridge,
            {
                "content": [
                    {"type": "heading", "text": "Findings", "style": th.HEADING_STYLE},
                    {
                        "type": "paragraph",
                        "text": "Revenue grew.",
                        "style": th.BODY_STYLE,
                    },
                    {"type": "paragraph", "text": "Plain text."},
                ]
            },
        )
        section = doc.sections[0]
        # Word keeps margins in twentieths of a point: within a hundredth of a centimetre.
        assert abs(section.left_margin - Cm(2)) < Cm(0.01)
        assert abs(section.top_margin - Cm(2.5)) < Cm(0.01)
        assert th.ORGANISATION in section.header.paragraphs[0].text
        assert section.footer.paragraphs[0].text == th.FOOTER
        by_text = {p.text: p for p in doc.paragraphs}
        assert by_text["Findings"].style.name == th.HEADING_STYLE
        assert by_text["Revenue grew."].style.name == th.BODY_STYLE
        assert doc.styles[th.BODY_STYLE].font.name == "Georgia"
        assert doc.core_properties.title == "Client report"

    def test_the_cover_page_is_kept_and_content_follows_it(self, bridge: Any, skill: int) -> None:
        doc = word(bridge, {"content": [{"type": "paragraph", "text": "Body text."}]})
        texts = [p.text for p in doc.paragraphs]
        assert texts.index("Body text.") > max(
            i for i, t in enumerate(texts) if t.startswith(("Prepared for", "Date:"))
        )

    def test_a_dotx_is_saved_as_a_document(self, bridge: Any, skill: int) -> None:
        _, target = run(
            bridge,
            "create_word",
            {"template": {"skill": SKILL, "file": WORD}, "content": []},
        )
        types = package(target)["[Content_Types].xml"]
        assert th.WORD_DOCUMENT.encode() in types and th.WORD_TEMPLATE.encode() not in types

    def test_a_table_takes_a_template_table_style(self, bridge: Any, skill: int) -> None:
        doc = word(
            bridge,
            {
                "content": [
                    {
                        "type": "table",
                        "rows": [["A", "B"], [1, 2]],
                        "style": th.TABLE_STYLE,
                    }
                ]
            },
        )
        assert doc.tables[0].style.name == th.TABLE_STYLE

    def test_a_style_the_template_lacks_is_refused_with_the_styles_it_has(
        self, bridge: Any, skill: int
    ) -> None:
        out = refused(
            bridge,
            "create_word",
            {
                "template": {"skill": SKILL, "file": WORD},
                "content": [{"type": "paragraph", "text": "x", "style": "Fancy Body"}],
            },
        )
        assert "block 1 (paragraph)" in out and "Fancy Body" in out and th.BODY_STYLE in out

    def test_a_template_without_heading_or_list_styles_still_takes_headings_and_lists(
        self, bridge: Any, skill: int
    ) -> None:
        bare = th.rewrite(
            th.word_template(),
            {
                "word/styles.xml": lambda xml: (
                    xml.replace(b'w:styleId="Heading1"', b'w:styleId="Gone1"')
                    .replace(b'w:val="heading 1"', b'w:val="gone 1"')
                    .replace(b'w:styleId="ListBullet"', b'w:styleId="GoneList"')
                    .replace(b'w:val="List Bullet"', b'w:val="Gone List"')
                )
            },
        )
        add_template(bridge, skill, "templates/bare.dotx", bare)
        out, target = run(
            bridge,
            "create_word",
            {
                "template": {"skill": SKILL, "file": "templates/bare.dotx"},
                "content": [
                    {"type": "heading", "text": "Summary", "level": 1},
                    {"type": "list", "items": ["One", "Two"]},
                ],
            },
        )
        assert target.is_file(), out
        texts = [p.text for p in Document(str(target)).paragraphs]
        assert "Summary" in texts and any(t.endswith("One") for t in texts)


class TestWordFields:
    def test_content_controls_and_bookmarks_are_filled_in_the_body_and_header(
        self, bridge: Any, skill: int
    ) -> None:
        doc = word(
            bridge,
            {
                "fields": {
                    "client": "Wattle Creek Council",
                    "report_date": "4 December 2026",
                    "Reference": "BA-0042",
                },
                "content": [],
            },
        )
        texts = [text(p) for p in doc.paragraphs]
        assert "Prepared for Wattle Creek Council" in texts
        assert "Date: 4 December 2026" in texts
        assert text(doc.sections[0].header.paragraphs[0]).endswith("| Reference BA-0042")
        xml = doc.element.xml
        assert "showingPlcHdr" not in xml and "Client name" not in xml

    def test_a_field_the_template_lacks_is_refused_with_the_fields_it_has(
        self, bridge: Any, skill: int
    ) -> None:
        out = refused(
            bridge,
            "create_word",
            {
                "template": {"skill": SKILL, "file": WORD},
                "fields": {"project": "x"},
                "content": [],
            },
        )
        assert "project" in out and "client" in out and "report_date" in out

    def test_fields_need_a_template(self, bridge: Any, skill: int) -> None:
        out = refused(bridge, "create_word", {"fields": {"client": "x"}, "content": []})
        assert "template" in out


# -- PowerPoint --------------------------------------------------------------------------------


class TestPowerPointTemplate:
    def test_masters_theme_and_size_come_from_the_template_and_its_slides_are_left_out(
        self, bridge: Any, skill: int
    ) -> None:
        prs = deck(
            bridge,
            {"slides": [{"layout": "content", "title": "Agenda", "bullets": ["A"]}]},
        )
        assert prs.slide_width == Inches(13.333)
        assert [s.shapes.title.text for s in prs.slides] == ["Agenda"]
        assert {layout.name for layout in prs.slide_layouts} >= {
            th.COVER_LAYOUT,
            th.CONTENT_LAYOUT,
        }

    def test_the_theme_is_carried_over(self, bridge: Any, skill: int) -> None:
        _, target = run(
            bridge,
            "create_powerpoint",
            {
                "template": {"skill": SKILL, "file": SLIDES},
                "slides": [{"layout": "blank"}],
            },
        )
        themes = [v for k, v in package(target).items() if k.startswith("ppt/theme/")]
        assert any(th.THEME_NAME.encode() in theme for theme in themes)

    def test_a_layout_chosen_by_name_and_its_placeholders_filled(
        self, bridge: Any, skill: int
    ) -> None:
        prs = deck(
            bridge,
            {
                "slides": [
                    {
                        "layout": "title",
                        "layout_name": th.COVER_LAYOUT,
                        "title": "Water quality review",
                        "placeholders": {th.CLIENT_PLACEHOLDER: "Wattle Creek Council"},
                    },
                    {
                        "layout": "content",
                        "layout_name": th.CONTENT_LAYOUT.lower(),
                        "title": "Findings",
                        "bullets": ["Turbidity fell", "Nitrates steady"],
                    },
                ]
            },
        )
        cover, findings = prs.slides
        assert cover.slide_layout.name == th.COVER_LAYOUT
        assert cover.shapes.title.text == "Water quality review"
        client = next(s for s in cover.placeholders if s.name == th.CLIENT_PLACEHOLDER)
        assert client.text_frame.text == "Wattle Creek Council"
        assert findings.slide_layout.name == th.CONTENT_LAYOUT
        body = [s for s in findings.placeholders if s.placeholder_format.idx == 1][0]
        assert [p.text for p in body.text_frame.paragraphs] == [
            "Turbidity fell",
            "Nitrates steady",
        ]

    def test_an_unknown_layout_is_refused_with_the_layouts_it_has(
        self, bridge: Any, skill: int
    ) -> None:
        out = refused(
            bridge,
            "create_powerpoint",
            {
                "template": {"skill": SKILL, "file": SLIDES},
                "slides": [{"layout": "content", "layout_name": "Nowhere"}],
            },
        )
        assert "slide 1" in out and "Nowhere" in out and th.COVER_LAYOUT in out

    def test_an_unknown_placeholder_is_refused_with_the_names_it_has(
        self, bridge: Any, skill: int
    ) -> None:
        out = refused(
            bridge,
            "create_powerpoint",
            {
                "template": {"skill": SKILL, "file": SLIDES},
                "slides": [
                    {
                        "layout": "title",
                        "layout_name": th.COVER_LAYOUT,
                        "placeholders": {"Budget": "x"},
                    }
                ],
            },
        )
        assert "Budget" in out and th.CLIENT_PLACEHOLDER in out

    def test_figures_and_tables_fit_a_wide_slide(self, bridge: Any, skill: int) -> None:
        prs = deck(
            bridge,
            {
                "slides": [
                    {
                        "layout": "table",
                        "title": "Sites",
                        "rows": [["Site", "Count"], ["A", 2]],
                    }
                ]
            },
        )
        table = next(s for s in prs.slides[0].shapes if s.has_table)
        # The working area is the slide less half an inch each side: 12.333 inches here.
        assert table.left == Inches(0.5)
        assert abs(table.width - (prs.slide_width - Inches(1))) < Inches(0.01)

    @pytest.mark.parametrize("kind", ["table", "image"])
    def test_table_and_image_slides_fill_the_title_placeholder(
        self, bridge: Any, skill: int, kind: str
    ) -> None:
        picture = scope(bridge).resolve("pics/dot.png")
        picture.parent.mkdir(parents=True, exist_ok=True)
        picture.write_bytes(th.png())
        body: dict[str, Any] = {"layout": kind, "title": "Sites"}
        if kind == "table":
            body["rows"] = [["Site", "Count"], ["A", 2]]
        else:
            body["image_path"] = "pics/dot.png"
        slide = deck(bridge, {"slides": [body]}).slides[0]
        assert slide.shapes.title is not None and slide.shapes.title.text == "Sites"
        titles = [p for p in slide.placeholders if p.placeholder_format.type is not None]
        assert [p.text_frame.text for p in titles] == ["Sites"]
        assert [s for s in slide.shapes if not s.is_placeholder and s.has_text_frame] == []

    def test_without_a_template_the_default_layouts_are_unchanged(
        self, bridge: Any, skill: int
    ) -> None:
        out, target = run(
            bridge,
            "create_powerpoint",
            {"slides": [{"layout": "title", "title": "T", "subtitle": "S"}]},
        )
        prs = Presentation(str(target))
        assert prs.slide_width == Inches(10)
        assert [p.text_frame.text for p in prs.slides[0].placeholders] == ["T", "S"]


# -- Which templates may be used ---------------------------------------------------------------


class TestScoping:
    def test_a_stranger_naming_an_unshared_skill_is_refused_as_if_it_did_not_exist(
        self, bridge: Any, skill: int
    ) -> None:
        theirs = refused(
            bridge,
            "create_word",
            {"template": {"skill": SKILL, "file": WORD}, "content": []},
            user=SAM,
        )
        missing = refused(
            bridge,
            "create_word",
            {"template": {"skill": "no-such-skill", "file": WORD}, "content": []},
            user=SAM,
        )
        assert theirs == missing.replace("no-such-skill", SKILL)

    def test_a_reader_of_a_shared_skill_may_use_its_template(self, bridge: Any, skill: int) -> None:
        bridge.call(skill_shares.share, ADA, skill, RITA, READER)
        doc = word(bridge, {"content": []}, user=RITA)
        assert doc.sections[0].footer.paragraphs[0].text == th.FOOTER

    def test_a_skill_the_sender_switched_off_is_refused(self, bridge: Any, skill: int) -> None:
        bridge.call(skills_db.set_skill_enabled, SKILL, False, ADA)
        refused(
            bridge,
            "create_word",
            {"template": {"skill": SKILL, "file": WORD}, "content": []},
        )

    def test_a_skill_switched_off_for_the_conversation_is_refused(
        self, bridge: Any, skill: int
    ) -> None:
        cid: int = bridge.call(conversations.create_conversation, "Talk", "stub/model", ADA)
        bridge.call(skills_db.set_conversation_skill_enabled, ADA, cid, SKILL, False)
        out, target = run(
            bridge,
            "create_word",
            {"template": {"skill": SKILL, "file": WORD}, "content": []},
            cid=cid,
        )
        assert out.startswith("The document was not made: ") and not target.exists()

    @pytest.mark.parametrize(
        "file",
        [
            "templates/missing.dotx",
            "../bellbird-report/templates/report.dotx",
            "SKILL.md",
            "notes.txt",
        ],
    )
    def test_a_file_that_is_not_one_of_the_skills_templates_is_refused(
        self, bridge: Any, skill: int, file: str
    ) -> None:
        out = refused(
            bridge,
            "create_word",
            {"template": {"skill": SKILL, "file": file}, "content": []},
        )
        assert "template" in out

    def test_a_path_out_of_the_skill_into_another_users_skill_is_refused(
        self, bridge: Any, skill: int, manager: SkillsManager
    ) -> None:
        # Ada's skill is in this process's cache once she has used it.
        word(bridge, {"content": []})
        sam_md = SKILL_MD.replace(SKILL.encode(), b"sam-notes")
        bridge.call(library.create_skill, manager, SAM, "sam-notes", {"SKILL.md": sam_md})
        escape = f"../../{skill}-r1/{SKILL}/{WORD}"
        out = refused(
            bridge,
            "create_word",
            {"template": {"skill": "sam-notes", "file": escape}, "content": []},
            user=SAM,
        )
        assert "has no template" in out

    def test_a_powerpoint_template_for_a_word_document_is_refused(
        self, bridge: Any, skill: int
    ) -> None:
        out = refused(
            bridge,
            "create_word",
            {"template": {"skill": SKILL, "file": SLIDES}, "content": []},
        )
        assert ".docx or .dotx" in out

    def test_a_template_needs_the_senders_skills(self, tmp_path: Path) -> None:
        root = tmp_path / "allowed"
        root.mkdir()
        out = document_creation.execute(
            "create_word",
            {
                "path": str(root / "r.docx"),
                "title": "R",
                "template": {"skill": SKILL, "file": WORD},
                "content": [],
            },
            scope=ToolScope([root]),
        )
        assert (
            out.startswith("The document was not made: template") and not (root / "r.docx").exists()
        )


# -- What a template may carry -----------------------------------------------------------------


class TestSafety:
    @pytest.mark.parametrize("kind", ["word", "powerpoint"])
    def test_a_template_with_macros_is_refused(self, bridge: Any, skill: int, kind: str) -> None:
        if kind == "word":
            data, path, tool = (
                th.with_macros(th.word_template()),
                "templates/m.dotx",
                "create_word",
            )
            body: dict[str, Any] = {"content": []}
        else:
            data, path, tool = (
                th.with_macros(th.powerpoint_template(), word=False),
                "templates/m.potx",
                "create_powerpoint",
            )
            body = {"slides": [{"layout": "blank"}]}
        add_template(bridge, skill, path, data)
        out = refused(bridge, tool, {"template": {"skill": SKILL, "file": path}, **body})
        assert "macros" in out

    def test_a_macro_content_type_alone_is_refused(self, bridge: Any, skill: int) -> None:
        macro_type = "application/vnd.ms-word.template.macroEnabledTemplate.main+xml"
        data = th.retype(th.word_template(), th.WORD_TEMPLATE, macro_type)
        add_template(bridge, skill, "templates/m2.dotx", data)
        out = refused(
            bridge,
            "create_word",
            {"template": {"skill": SKILL, "file": "templates/m2.dotx"}, "content": []},
        )
        assert "macros" in out

    @pytest.mark.parametrize("layer", ["part", "relationship"])
    def test_each_sign_of_macros_alone_is_refused(
        self, bridge: Any, skill: int, layer: str
    ) -> None:
        if layer == "part":  # a VBA project in the package, with no content type or link
            parts = th.read_parts(th.word_template())
            parts["word/vbaProject.bin"] = b"\xd0\xcf\x11\xe0synthetic vba"
            data = th.write_parts(parts)
        else:  # a link to a VBA project, with no part
            data = th.add_relationship(
                th.word_template(), "word/_rels/document.xml.rels", th.VBA_REL, "vbaProject.bin"
            )
        add_template(bridge, skill, f"templates/{layer}.dotx", data)
        out = refused(
            bridge,
            "create_word",
            {"template": {"skill": SKILL, "file": f"templates/{layer}.dotx"}, "content": []},
        )
        assert "macros" in out

    def test_a_macro_enabled_file_name_is_refused(self, bridge: Any, skill: int) -> None:
        add_template(bridge, skill, "templates/report.dotm", th.word_template())
        out = refused(
            bridge,
            "create_word",
            {
                "template": {"skill": SKILL, "file": "templates/report.dotm"},
                "content": [],
            },
        )
        assert "macro" in out

    def test_an_embedded_object_is_refused(self, bridge: Any, skill: int) -> None:
        add_template(
            bridge,
            skill,
            "templates/ole.dotx",
            th.with_embedded_object(th.word_template()),
        )
        out = refused(
            bridge,
            "create_word",
            {"template": {"skill": SKILL, "file": "templates/ole.dotx"}, "content": []},
        )
        assert "embedded" in out

    def test_a_link_to_an_outside_file_is_refused(self, bridge: Any, skill: int) -> None:
        data = th.add_relationship(
            th.word_template(),
            "word/_rels/document.xml.rels",
            th.IMAGE_REL,
            "https://intranet.example.com/logo.png",
            external=True,
        )
        add_template(bridge, skill, "templates/link.dotx", data)
        out = refused(
            bridge,
            "create_word",
            {
                "template": {"skill": SKILL, "file": "templates/link.dotx"},
                "content": [],
            },
        )
        assert "outside" in out

    def test_hyperlinks_are_kept_and_an_attached_template_link_is_removed(
        self, bridge: Any, skill: int
    ) -> None:
        data = th.add_relationship(
            th.with_attached_template(th.settings_namespaced(th.word_template())),
            "word/_rels/document.xml.rels",
            th.HYPERLINK_REL,
            "https://www.example.com/",
            external=True,
        )
        add_template(bridge, skill, "templates/attached.dotx", data)
        out, target = run(
            bridge,
            "create_word",
            {
                "template": {"skill": SKILL, "file": "templates/attached.dotx"},
                "content": [],
            },
        )
        assert target.is_file(), out
        parts = package(target)
        assert b"https://www.example.com/" in parts["word/_rels/document.xml.rels"]
        assert b"attachedTemplate" not in parts["word/settings.xml"]
        assert b"Bellbird.dotm" not in b"".join(parts.values())

    def test_a_file_that_is_not_an_office_package_is_refused(self, bridge: Any, skill: int) -> None:
        add_template(bridge, skill, "templates/fake.dotx", b"PK\x03\x04 not really")
        out = refused(
            bridge,
            "create_word",
            {
                "template": {"skill": SKILL, "file": "templates/fake.dotx"},
                "content": [],
            },
        )
        assert "not a Word template" in out


class TestLimits:
    def test_unpacked_size_is_limited(
        self, bridge: Any, skill: int, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(templates, "UNPACKED_MAX", 64 * 1024)
        data = th.add_part(
            th.word_template(), "word/media/big.png", b"\x00" * (65 * 1024), "image/png"
        )
        add_template(bridge, skill, "templates/big.dotx", data)
        out = refused(
            bridge,
            "create_word",
            {"template": {"skill": SKILL, "file": "templates/big.dotx"}, "content": []},
        )
        assert "unpacked" in out

    def test_the_stated_limits(self) -> None:
        assert templates.TEMPLATES_PER_SKILL == 10
        assert templates.UNPACKED_MAX == 50 * 1024 * 1024
        assert templates.PARTS_MAX == 1000
        assert templates.TEMPLATE_MAX == skills_db.FILE_MAX

    def test_part_count_is_limited(
        self, bridge: Any, skill: int, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(templates, "PARTS_MAX", 10)
        add_template(bridge, skill, "templates/many.dotx", th.word_template())
        out = refused(
            bridge,
            "create_word",
            {
                "template": {"skill": SKILL, "file": "templates/many.dotx"},
                "content": [],
            },
        )
        assert "parts" in out

    def test_a_skill_with_too_many_templates_is_not_imported(
        self, bridge: Any, manager: SkillsManager, area: None
    ) -> None:
        many = {f"templates/t{i}.dotx": b"PK" for i in range(templates.TEMPLATES_PER_SKILL + 1)}
        with pytest.raises(SkillValidationError, match="templates"):
            bridge.call(
                library.create_skill,
                manager,
                ADA,
                SKILL,
                {"SKILL.md": SKILL_MD, **many},
            )

    def test_a_skill_with_a_macro_enabled_office_file_is_not_imported(
        self, bridge: Any, manager: SkillsManager, area: None
    ) -> None:
        with pytest.raises(SkillValidationError, match="macro"):
            bridge.call(
                library.create_skill,
                manager,
                ADA,
                SKILL,
                {"SKILL.md": SKILL_MD, "templates/report.dotm": th.word_template()},
            )

    def test_a_zip_import_keeps_the_templates_with_the_skill(
        self, bridge: Any, manager: SkillsManager, area: None
    ) -> None:
        out = io.BytesIO()
        sent = skill_files()
        with zipfile.ZipFile(out, "w") as archive:
            for path, data in sent.items():
                archive.writestr(f"{SKILL}/{path}", data)
        folder, files = library.files_from_zip(out.getvalue(), max_bytes=skills_db.SKILL_MAX)
        skill_id = bridge.call(library.create_skill, manager, ADA, folder, files)
        stored = bridge.call(skills_db.user_skill_files, ADA, skill_id)
        assert stored[WORD] == sent[WORD] and stored[SLIDES] == sent[SLIDES]
        doc = word(bridge, {"content": []})
        assert doc.sections[0].footer.paragraphs[0].text == th.FOOTER


# -- Personal mode ------------------------------------------------------------------------------


class TestPersonalMode:
    def test_a_template_from_the_skills_folder(self, sqlite_settings: Any, tmp_path: Path) -> None:
        from spark.db.standalone import open_standalone
        from spark.files.scope import Keeper

        mode.configure(RuntimeSettings(Mode.PERSONAL, sqlite_settings))
        manager = SkillsManager(tmp_path / "skills", bundled_dir=tmp_path / "bundled")
        folder = tmp_path / "skills" / SKILL
        for path, data in skill_files().items():
            (folder / path).parent.mkdir(parents=True, exist_ok=True)
            (folder / path).write_bytes(data)
        manager.reload()
        set_skills_manager(manager)
        values = _Settings({"files.root": str(tmp_path / "volume"), "files.quota_mb": 0})
        files_pkg.configure(values, data_dir=tmp_path, runtime_mode=Mode.PERSONAL)
        handle = open_standalone(sqlite_settings, auto_migrate=False)
        try:
            root = tmp_path / "allowed"
            root.mkdir()
            keeper = Keeper(files_pkg.file_area(handle.sync_db), ADA, None)
            out = document_creation.execute(
                "create_word",
                {
                    "path": str(root / "r.docx"),
                    "title": "R",
                    "template": {"skill": SKILL, "file": WORD},
                    "fields": {"client": "Wattle Creek Council"},
                    "content": [],
                },
                scope=ToolScope([root], keeper=keeper, db=handle.sync_db),
            )
            assert (root / "r.docx").is_file(), out
            texts = [text(p) for p in Document(str(root / "r.docx")).paragraphs]
            assert "Prepared for Wattle Creek Council" in texts
        finally:
            handle.close()
            files_pkg.reset()
            set_skills_manager(None)
            mode.reset()


class _Skills:
    """Stands in for the bridge: the sender's enabled skills are the one folder given."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def call(self, fn: Any, *args: Any) -> Any:
        assert fn is skills_db.resolve_enabled
        return [{"name": SKILL, "path": str(self.folder)}]


class TestLinksOutOfTheSkill:
    """A link inside a skill folder (personal mode keeps skills as folders) never reaches
    a file outside it, whether the link is the file or a folder on its path."""

    @pytest.fixture
    def outside(self, tmp_path: Path) -> Path:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "report.dotx").write_bytes(th.word_template())
        return elsewhere

    @pytest.mark.parametrize("link", ["folder", "file"])
    def test_a_link_out_of_the_skill_is_refused(
        self, tmp_path: Path, outside: Path, manager: SkillsManager, link: str
    ) -> None:
        folder = tmp_path / "skill"
        folder.mkdir()
        if link == "folder":
            (folder / "templates").symlink_to(outside, target_is_directory=True)
        else:
            (folder / "templates").mkdir()
            (folder / "templates" / "report.dotx").symlink_to(outside / "report.dotx")
        with pytest.raises(templates.TemplateRefused, match="has no template"):
            templates.find_template(
                {"skill": SKILL, "file": "templates/report.dotx"},
                "word",
                user_guid=ADA,
                db=_Skills(folder),
                conversation_id=None,
            )

    def test_a_real_file_in_the_skill_is_found(
        self, tmp_path: Path, manager: SkillsManager
    ) -> None:
        folder = tmp_path / "skill"
        (folder / "templates").mkdir(parents=True)
        (folder / "templates" / "report.dotx").write_bytes(th.word_template())
        found = templates.find_template(
            {"skill": SKILL, "file": "templates/report.dotx"},
            "word",
            user_guid=ADA,
            db=_Skills(folder),
            conversation_id=None,
        )
        assert found.kind == "word" and found.name == "templates/report.dotx"
