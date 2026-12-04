"""Helpers for the skills sharing, canned prompts and Office documents live checks (wave 57).

Skills are imported as ZIPs through the skills page's API, canned prompts made through
the canned prompts API, and documents fetched back through ``/files/api/{id}`` and
opened with python-docx and python-pptx, as a person opening them would see them.
Every name, organisation and address is synthetic.
"""

from __future__ import annotations

import io
import json
import re
import subprocess
import time
import zipfile
from typing import Any

from tests.live.client import Browser, Event, named
from tests.live.conftest import Person, Stack
from tests.live.live_helpers import call64, chats_since, ok

#: The answer of create_word and create_powerpoint names the document's file id.
FILE_ID = re.compile(r"\bfile (\d+)\b")
#: Where the web container keeps the instance skills folder of earlier releases.
INSTANCE_SKILLS = "/var/lib/spark/data/spark/skills"


def skill_md(name: str, heading: str, body: str = "") -> str:
    return (
        "---\n"
        f"name: {name}\n"
        f"description: {heading} for the live check. Use it when asked for {heading.lower()}.\n"
        "---\n\n"
        f"# {heading}\n\n"
        f"{body or 'Write three short lines for the team.'}\n"
    )


def skill_zip(name: str, text: str, extra: dict[str, bytes] | None = None) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"{name}/SKILL.md", text)
        for path, data in (extra or {}).items():
            archive.writestr(f"{name}/{path}", data)
    return out.getvalue()


def import_skill(
    person: Person, name: str, text: str, extra: dict[str, bytes] | None = None
) -> Any:
    """Import a skill into the person's My Skills; its id (a number on a server, the
    skill's name in personal mode)."""
    data = skill_zip(name, text, extra)
    resp = person.browser.post(
        "/skills/api/import", files={"file": (f"{name}.zip", data, "application/zip")}
    )
    assert ok(resp)["name"] == name
    return skill_entry(person, name)["id"]


def skills(person: Person) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = ok(person.browser.get("/skills/api/list"))["skills"]
    return found


def skill_entry(person: Person, name: str) -> dict[str, Any]:
    found = [s for s in skills(person) if s["name"] == name]
    assert len(found) == 1, (name, [(s["name"], s["section"]) for s in skills(person)])
    return found[0]


def sees_skill(person: Person, name: str) -> bool:
    return any(s["name"] == name for s in skills(person))


# -- canned prompts ----------------------------------------------------------------------


def canned(person: Person) -> dict[str, Any]:
    found: dict[str, Any] = ok(person.browser.get("/api/canned-prompts"))
    return found


def folder(person: Person, name: str, parent_id: int | None = None) -> int:
    body = {"name": name, "parent_id": parent_id}
    found = ok(person.browser.post("/api/canned-prompts/folders", json=body), 200, 201)
    return int(found.get("id") or found["folder"]["id"])


def prompt(person: Person, title: str, instructions: str, folder_id: int | None = None) -> int:
    body = {"title": title, "instructions": instructions, "folder_id": folder_id}
    found = ok(person.browser.post("/api/canned-prompts", json=body), 200, 201)
    return int(found.get("id") or found["prompt"]["id"])


def walk_prompts(section: dict[str, Any]) -> list[dict[str, Any]]:
    """Every prompt of a System or Mine section, at any folder depth."""
    found = list(section.get("prompts") or [])
    stack = list(section.get("folders") or [])
    while stack:
        current = stack.pop()
        found += current.get("prompts") or []
        stack += current.get("folders") or []
    return found


def shared_prompts(person: Person) -> list[dict[str, Any]]:
    listing = canned(person)
    owners = (listing.get("shared") or {}).get("owners") or []
    return [p for owner in owners for p in owner["prompts"]]


def mine(person: Person) -> list[dict[str, Any]]:
    return walk_prompts(canned(person)["mine"])


# -- turns ------------------------------------------------------------------------------


def scripted(
    stack: Stack,
    person: Person,
    conversation_id: int,
    text: str,
    tool: str,
    arguments: dict[str, Any],
    *,
    approve: str | None = None,
) -> tuple[list[Event], str]:
    """A turn in which the model calls ``tool``: the stream's events and the tool result
    SPARK passed back to the model (the stub's record)."""
    marker = f"turn-{time.time_ns()}"
    since = time.time()
    events = person.browser.chat(
        conversation_id, f"{text} {marker} {call64(tool, arguments)}", approve=approve
    )
    assert named(events, "complete"), [(e.name, e.data) for e in events][-5:]
    sent = [r for r in chats_since(stack, since) if marker in r["user"]]
    follow = [r for r in sent if r["last_role"] == "tool"]
    assert follow, f"SPARK did not answer {tool}: {[(e.name, e.data) for e in events][-6:]}"
    return events, str(follow[0]["last"])


def tool_status(events: list[Event], tool: str) -> str:
    """The status the stream reported for the tool's result (success or error)."""
    done = [
        e.data
        for e in named(events, "tool_complete")
        if isinstance(e.data, dict) and e.data.get("tool_name") == tool
    ]
    assert done, [(e.name, e.data) for e in events][-6:]
    return str(done[-1]["status"])


def document(browser: Browser, result: str) -> tuple[int, bytes]:
    """The file id the document tool's answer names, and the file's bytes."""
    found = FILE_ID.search(result)
    assert found, result[:2000]
    file_id = int(found.group(1))
    resp = browser.get(f"/files/api/{file_id}")
    assert resp.status_code == 200, (resp.status_code, resp.text[:500])
    return file_id, resp.content


def word_parts(data: bytes) -> dict[str, Any]:
    """What a person opening the Word document sees: its pictures, tables, text and the
    header shading of its first table."""
    from docx import Document

    doc = Document(io.BytesIO(data))
    xml = doc.element.xml
    pictures = len(doc.inline_shapes)
    tables = doc.tables
    shading = (
        re.findall(r'<w:shd [^>]*w:fill="([0-9A-Fa-f]{6})"', tables[0]._tbl.xml) if tables else []
    )
    return {
        "pictures": pictures,
        "tables": tables,
        "text": "\n".join(p.text for p in doc.paragraphs),
        "styles": [p.style.name for p in doc.paragraphs if p.style is not None],
        "header": "\n".join(p.text for p in doc.sections[0].header.paragraphs),
        "header_xml": doc.sections[0].header._element.xml,
        "footer": "\n".join(p.text for p in doc.sections[0].footer.paragraphs),
        "repeat_header": "<w:tblHeader" in (tables[0]._tbl.xml if tables else ""),
        "shading": [s.upper() for s in shading],
        "xml": xml,
    }


def png_sizes(data: bytes) -> list[tuple[int, int]]:
    """The pixel sizes of the PNG pictures inside an Office package."""
    sizes = []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            if name.lower().endswith(".png"):
                blob = archive.read(name)
                assert blob[:8] == b"\x89PNG\r\n\x1a\n", name
                sizes.append(
                    (
                        int.from_bytes(blob[16:20], "big"),
                        int.from_bytes(blob[20:24], "big"),
                    )
                )
    return sizes


def slides(data: bytes) -> list[dict[str, Any]]:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    deck = Presentation(io.BytesIO(data))
    out = []
    for slide in deck.slides:
        out.append(
            {
                "layout": slide.slide_layout.name,
                "title": slide.shapes.title.text if slide.shapes.title is not None else None,
                "pictures": sum(1 for s in slide.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE),
                "tables": [s.table for s in slide.shapes if s.has_table],
                "text": [s.text_frame.text for s in slide.shapes if s.has_text_frame],
                "placeholders": {p.name: p.text_frame.text for p in slide.placeholders},
            }
        )
    return out


def write_instance_skill(stack: Stack, name: str, text: str) -> None:
    """Put a skill in web's instance skills folder, as a release before 0.3.0 left it,
    as the container's own user (the files the move sets aside stay readable)."""
    container = stack.container("web")
    script = f'mkdir -p "{INSTANCE_SKILLS}/{name}" && cat > "{INSTANCE_SKILLS}/{name}/SKILL.md"'
    done = subprocess.run(
        ["docker", "exec", "-i", container, "sh", "-c", script],
        input=text,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def instance_folder(stack: Stack) -> list[str]:
    """The entries of web's instance skills folder (hidden ones included)."""
    listing = stack.docker("exec", stack.container("web"), "ls", "-A", INSTANCE_SKILLS)
    return [line for line in listing.splitlines() if line.strip()]


def adopted(stack: Stack, name: str) -> list[str]:
    """The set-aside folders holding ``name`` after the move."""
    found = stack.docker(
        "exec",
        stack.container("web"),
        "sh",
        "-c",
        f'ls -d "{INSTANCE_SKILLS}"/.adopted-*/"{name}" 2>/dev/null || true',
    )
    return [line for line in found.splitlines() if line.strip()]


def dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True)
