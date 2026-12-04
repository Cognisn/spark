"""Small synthetic Word and PowerPoint templates for the template tests.

Every template here is made on the fly for an invented organisation, Bellbird Analytics
Pty Ltd, and changed at the package level (extra parts, relationships and content
types) to stand for the templates people bring: a ``.dotx`` or ``.potx`` content type,
macros, embedded objects and links to outside files.
"""

from __future__ import annotations

import io
import re
import struct
import zipfile
import zlib
from collections.abc import Iterable, Mapping
from typing import Any

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from docx.shared import Cm, Pt
from pptx import Presentation
from pptx.util import Inches

ORGANISATION = "Bellbird Analytics Pty Ltd"
FOOTER = "Commercial in confidence"
BODY_STYLE = "Bellbird Body"
HEADING_STYLE = "Bellbird Heading"
TABLE_STYLE = "Bellbird Grid"
THEME_NAME = "Bellbird Theme"
COVER_LAYOUT = "Bellbird Cover"
CONTENT_LAYOUT = "Bellbird Content"
CLIENT_PLACEHOLDER = "Client"

WORD_DOCUMENT = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
WORD_TEMPLATE = "application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml"
PPT_PRESENTATION = (
    "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
)
PPT_TEMPLATE = "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml"

REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
VBA_REL = "http://schemas.microsoft.com/office/2006/relationships/vbaProject"
OLE_REL = f"{REL}/oleObject"
IMAGE_REL = f"{REL}/image"
HYPERLINK_REL = f"{REL}/hyperlink"
ATTACHED_TEMPLATE_REL = f"{REL}/attachedTemplate"


def _content_control(tag: str, alias: str, text: str) -> Any:
    return parse_xml(
        f'<w:sdt {nsdecls("w")}><w:sdtPr><w:alias w:val="{alias}"/>'
        f'<w:tag w:val="{tag}"/><w:showingPlcHdr/></w:sdtPr>'
        f"<w:sdtContent><w:r><w:t>{text}</w:t></w:r></w:sdtContent></w:sdt>"
    )


def _bookmark(paragraph: Any, name: str, text: str) -> None:
    start = parse_xml(f'<w:bookmarkStart {nsdecls("w")} w:id="7" w:name="{name}"/>')
    run = parse_xml(f"<w:r {nsdecls('w')}><w:t>{text}</w:t></w:r>")
    end = parse_xml(f'<w:bookmarkEnd {nsdecls("w")} w:id="7"/>')
    for element in (start, run, end):
        paragraph._p.append(element)


def word_template(*, template_type: bool = True, cover: bool = True) -> bytes:
    """A Word template with its own styles, margins, header and footer, and (``cover``) a
    cover page with a content control ``client`` and a bookmark ``report_date``; the
    header carries a content control ``reference``. ``template_type`` saves it as a
    ``.dotx`` (its content type), else as a ``.docx``."""
    doc = Document()
    body = doc.styles.add_style(BODY_STYLE, WD_STYLE_TYPE.PARAGRAPH)
    body.base_style = doc.styles["Normal"]
    body.font.name = "Georgia"
    body.font.size = Pt(10.5)
    heading = doc.styles.add_style(HEADING_STYLE, WD_STYLE_TYPE.PARAGRAPH)
    heading.font.name = "Georgia"
    heading.font.size = Pt(20)
    heading.font.bold = True
    doc.styles.add_style(TABLE_STYLE, WD_STYLE_TYPE.TABLE).base_style = doc.styles["Table Grid"]
    section = doc.sections[0]
    section.left_margin = section.right_margin = Cm(2)
    section.top_margin = section.bottom_margin = Cm(2.5)
    header = section.header.paragraphs[0]
    header.text = f"{ORGANISATION} | Reference "
    header._p.append(_content_control("reference", "Reference", "REF"))
    section.footer.paragraphs[0].text = FOOTER
    if cover:
        prepared = doc.add_paragraph("Prepared for ")
        prepared._p.append(_content_control("client", "Client", "Client name"))
        dated = doc.add_paragraph("Date: ")
        _bookmark(dated, "report_date", "DATE")
    out = io.BytesIO()
    doc.save(out)
    data = out.getvalue()
    return retype(data, WORD_DOCUMENT, WORD_TEMPLATE) if template_type else data


def powerpoint_template(*, template_type: bool = True, sample_slide: bool = True) -> bytes:
    """A 16:9 PowerPoint template with renamed layouts (``Bellbird Cover``, ``Bellbird
    Content``), a cover placeholder named ``Client``, its own theme name and, with
    ``sample_slide``, one sample slide the tool must not keep."""
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    cover, content = prs.slide_layouts[0], prs.slide_layouts[1]
    cover.name, content.name = COVER_LAYOUT, CONTENT_LAYOUT
    for placeholder in cover.placeholders:
        if placeholder.placeholder_format.idx == 1:
            placeholder.name = CLIENT_PLACEHOLDER
    if sample_slide:
        slide = prs.slides.add_slide(content)
        slide.shapes.title.text = "Sample slide from the template"
    out = io.BytesIO()
    prs.save(out)
    data = rewrite(
        out.getvalue(),
        {
            "ppt/theme/theme1.xml": lambda xml: re.sub(
                rb'name="[^"]*"', f'name="{THEME_NAME}"'.encode(), xml, count=1
            )
        },
    )
    return retype(data, PPT_PRESENTATION, PPT_TEMPLATE) if template_type else data


# -- Package surgery -------------------------------------------------------------------------


def read_parts(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {info.filename: archive.read(info) for info in archive.infolist()}


def write_parts(parts: Mapping[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)
    return out.getvalue()


def rewrite(data: bytes, changes: Mapping[str, Any]) -> bytes:
    """Apply ``changes`` (part name to a function of its bytes) to the package."""
    parts = read_parts(data)
    for name, change in changes.items():
        parts[name] = change(parts[name])
    return write_parts(parts)


def retype(data: bytes, old: str, new: str) -> bytes:
    """Change the main part's content type (a document into a template and back)."""
    return rewrite(
        data,
        {"[Content_Types].xml": lambda xml: xml.replace(old.encode(), new.encode())},
    )


def add_relationship(
    data: bytes,
    rels_part: str,
    rel_type: str,
    target: str,
    *,
    external: bool = False,
    rid: str = "rIdTest1",
) -> bytes:
    mode = ' TargetMode="External"' if external else ""
    entry = f'<Relationship Id="{rid}" Type="{rel_type}" Target="{target}"{mode}/>'
    return rewrite(
        data,
        {
            rels_part: lambda xml: xml.replace(
                b"</Relationships>", entry.encode() + b"</Relationships>"
            )
        },
    )


def add_part(
    data: bytes,
    name: str,
    content: bytes,
    content_type: str,
    *,
    rels_part: str | None = None,
    rel_type: str | None = None,
) -> bytes:
    """Add a part with its content type and, given ``rels_part``, a relationship to it."""
    override = f'<Override PartName="/{name}" ContentType="{content_type}"/>'
    parts = read_parts(data)
    parts[name] = content
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
        b"</Types>", override.encode() + b"</Types>"
    )
    data = write_parts(parts)
    if rels_part is not None and rel_type is not None:
        target = name.split("/", 1)[1]
        data = add_relationship(data, rels_part, rel_type, target, rid="rIdPart1")
    return data


def with_macros(data: bytes, word: bool = True) -> bytes:
    """A template carrying a VBA project, as a macro-enabled file does."""
    folder, rels = (
        ("word", "word/_rels/document.xml.rels")
        if word
        else (
            "ppt",
            "ppt/_rels/presentation.xml.rels",
        )
    )
    return add_part(
        data,
        f"{folder}/vbaProject.bin",
        b"\xd0\xcf\x11\xe0synthetic vba",
        "application/vnd.ms-office.vbaProject",
        rels_part=rels,
        rel_type=VBA_REL,
    )


def with_embedded_object(data: bytes) -> bytes:
    return add_part(
        data,
        "word/embeddings/oleObject1.bin",
        b"\xd0\xcf\x11\xe0synthetic ole",
        "application/vnd.openxmlformats-officedocument.oleObject",
        rels_part="word/_rels/document.xml.rels",
        rel_type=OLE_REL,
    )


def with_settings_rels(data: bytes, entries: Iterable[str]) -> bytes:
    """``word/_rels/settings.xml.rels`` with ``entries`` (its relationships)."""
    parts = read_parts(data)
    parts["word/_rels/settings.xml.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{''.join(entries)}</Relationships>"
    ).encode()
    return write_parts(parts)


def with_attached_template(data: bytes) -> bytes:
    """A template that points at an outside template file, as Word saves them."""
    data = with_settings_rels(
        data,
        [
            f'<Relationship Id="rIdAt1" Type="{ATTACHED_TEMPLATE_REL}" '
            'Target="file:///C:/Templates/Bellbird.dotm" TargetMode="External"/>'
        ],
    )
    return rewrite(
        data,
        {
            "word/settings.xml": lambda xml: re.sub(
                rb"(<w:settings[^>]*>)",
                rb'\1<w:attachedTemplate r:id="rIdAt1"/>',
                xml,
                count=1,
            )
        },
    )


def settings_namespaced(data: bytes) -> bytes:
    """Make sure ``word/settings.xml`` declares the ``r`` namespace prefix."""
    return rewrite(
        data,
        {
            "word/settings.xml": lambda xml: (
                xml
                if b'xmlns:r="' in xml
                else xml.replace(b"<w:settings ", f'<w:settings xmlns:r="{REL}" '.encode(), 1)
            )
        },
    )


def png() -> bytes:
    """A small synthetic PNG."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0)
    rows = b"".join(b"\x00" + b"\x20\x80\x40" * 4 for _ in range(4))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )
