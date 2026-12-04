"""Word and PowerPoint templates a skill carries (SC11, SC12).

A skill may carry templates as resources (``.docx``, ``.dotx``, ``.pptx``, ``.potx``),
imported with the skill and kept with it. ``create_word`` and ``create_powerpoint``
start a document from one, named as ``{"skill": <name>, "file": <path in the skill>}``.

Which templates may be used:

* Only a skill the sender can see and has enabled, globally and for the conversation
  (:func:`spark.database.skills.resolve_enabled`). Another user's unshared skill is
  answered exactly as a skill that does not exist.
* The file must be one of the skill's own files with a template extension; the path is
  confined to the skill's folder.

What a template may carry (a template is untrusted input):

* **Macros are never kept.** A template with a VBA project, a macro-enabled content type
  or Word's key mapping and toolbar customisations is refused; so is a skill whose
  files include a macro-enabled Office file (``.docm``, ``.dotm``, ``.pptm``, ``.potm``,
  ``.ppsm``), at import.
* **Embedded objects are refused**: OLE objects, ActiveX controls, embedded packages
  and alternative format chunks.
* **Links to outside files are refused**, except hyperlinks (kept: nothing is fetched
  until a reader clicks one) and Word's link to the template it was made from
  (``attachedTemplate``), which is removed with its setting.
* XML is read without DTDs, entities or network access.

Limits: at most :data:`TEMPLATES_PER_SKILL` templates in a skill, each at most
:data:`TEMPLATE_MAX` bytes (a skill file's limit), unpacking to at most
:data:`UNPACKED_MAX` bytes in at most :data:`PARTS_MAX` parts.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Final

from lxml import etree

from spark.skills.manager import SkillValidationError

__all__ = [
    "MACRO_SUFFIXES",
    "PARTS_MAX",
    "SUFFIXES",
    "TEMPLATES_PER_SKILL",
    "TEMPLATE_MAX",
    "UNPACKED_MAX",
    "Template",
    "TemplateRefused",
    "check_skill_templates",
    "clean",
    "find_template",
]

#: The template file types, by the document they make.
SUFFIXES: Final[dict[str, str]] = {
    ".docx": "word",
    ".dotx": "word",
    ".pptx": "powerpoint",
    ".potx": "powerpoint",
}
#: Macro-enabled Office files: never accepted in a skill, never used as a template.
MACRO_SUFFIXES: Final = frozenset({".docm", ".dotm", ".pptm", ".potm", ".ppsm", ".xlsm", ".xltm"})

TEMPLATES_PER_SKILL: Final = 10
TEMPLATE_MAX: Final = 10 * 1024 * 1024
UNPACKED_MAX = 50 * 1024 * 1024
PARTS_MAX = 1000

_KINDS: Final = {"word": "Word", "powerpoint": "PowerPoint"}
_EXTENSIONS: Final = {"word": ".docx or .dotx", "powerpoint": ".pptx or .potx"}

_PKG_RELS: Final = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT: Final = "http://schemas.openxmlformats.org/package/2006/content-types"
_W: Final = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R: Final = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

# The main part's content type: a template's becomes a document's.
_MAIN_TYPES: Final = {
    "word": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml",
    ),
    "powerpoint": (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
        "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml",
    ),
}

# Relationship types (their last path segment) that carry macros or embedded objects.
_MACRO_RELS: Final = frozenset(
    {
        "vbaProject",
        "vbaProjectSignature",
        "keyMapCustomizations",
        "attachedToolbars",
        "wordVbaData",
    }
)
_EMBEDDED_RELS: Final = frozenset(
    {"oleObject", "package", "control", "activeXControlBinary", "aFChunk"}
)
_KEPT_EXTERNAL: Final = frozenset({"hyperlink"})
_REMOVED_EXTERNAL: Final = frozenset({"attachedTemplate"})


class TemplateRefused(ValueError):
    """A template that cannot be used; the message says why."""


@dataclass(frozen=True)
class Template:
    """A cleaned template, ready to open: its kind (``word`` or ``powerpoint``), the
    file it came from and the package bytes with a document's main content type."""

    kind: str
    name: str
    data: bytes


# -- At import ------------------------------------------------------------------------------


def check_skill_templates(files: Mapping[str, bytes]) -> None:
    """Refuse a skill that carries a macro-enabled Office file or too many templates.

    The templates themselves are checked when they are used (:func:`clean`).
    """
    count = 0
    for path in files:
        suffix = PurePosixPath(path).suffix.lower()
        if suffix in MACRO_SUFFIXES:
            raise SkillValidationError(
                f"'{path}' is a macro-enabled Office file; skills do not take macros. "
                "Save it as a .docx, .dotx, .pptx or .potx without macros."
            )
        if suffix in SUFFIXES:
            count += 1
    if count > TEMPLATES_PER_SKILL:
        raise SkillValidationError(
            f"A skill may carry at most {TEMPLATES_PER_SKILL} Word and PowerPoint templates"
        )


# -- Finding a template ------------------------------------------------------------------------


def _reference(ref: Any) -> tuple[str, str]:
    if not isinstance(ref, dict):
        raise TemplateRefused(
            'give template as {"skill": <skill name>, "file": <the template\'s path in the skill>}.'
        )
    skill, file = ref.get("skill"), ref.get("file")
    if not isinstance(skill, str) or not skill.strip():
        raise TemplateRefused("template.skill must name one of your enabled skills.")
    if not isinstance(file, str) or not file.strip():
        raise TemplateRefused("template.file must be the template's path in the skill.")
    return skill.strip(), file.strip().replace("\\", "/")


def find_template(
    ref: Any, kind: str, *, user_guid: str, db: Any, conversation_id: int | None
) -> Template:
    """The cleaned template ``ref`` names for a ``kind`` document, from a skill
    ``user_guid`` can see and has enabled (for ``conversation_id`` too, when given).

    Raises :class:`TemplateRefused` saying why; a skill the user cannot see is refused
    in the same words as one that does not exist.
    """
    from spark.database import skills as skills_db
    from spark.skills.manager import get_skills_manager

    name, file = _reference(ref)
    enabled = db.call(skills_db.resolve_enabled, get_skills_manager(), user_guid, conversation_id)
    record = next((s for s in enabled if s.get("name") == name), None)
    if record is None or not record.get("path"):
        raise TemplateRefused(f"no skill '{name}' among your enabled skills.")
    suffix = PurePosixPath(file).suffix.lower()
    if suffix in MACRO_SUFFIXES:
        raise TemplateRefused(f"'{file}' is a macro-enabled file; templates never carry macros.")
    if SUFFIXES.get(suffix) != kind:
        raise TemplateRefused(
            f"'{file}' is not a {_KINDS[kind]} template: give a {_EXTENSIONS[kind]} file."
        )
    data = _read(Path(record["path"]), file, name)
    return Template(kind, file, clean(data, kind))


def _read(root: Path, file: str, skill: str) -> bytes:
    relative = PurePosixPath(file)
    missing = TemplateRefused(f"skill '{skill}' has no template '{file}'.")
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise missing
    base = root.resolve()
    target = base.joinpath(*relative.parts)
    if target.is_symlink():
        raise missing
    resolved = target.resolve()
    if not resolved.is_relative_to(base) or not resolved.is_file():
        raise missing
    if resolved.stat().st_size > TEMPLATE_MAX:
        raise TemplateRefused(f"'{file}' is larger than {TEMPLATE_MAX // (1024 * 1024)} MB.")
    return resolved.read_bytes()


# -- Cleaning a template -----------------------------------------------------------------------


def _parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _xml(data: bytes, name: str) -> Any:
    try:
        return etree.fromstring(data, _parser())
    except etree.XMLSyntaxError:
        raise TemplateRefused(f"its part {name} is not well-formed XML.") from None


def _rel_kind(rel_type: str) -> str:
    return rel_type.rstrip("/").rsplit("/", 1)[-1]


def clean(data: bytes, kind: str) -> bytes:
    """``data`` as a safe ``kind`` package with a document's main content type.

    Raises :class:`TemplateRefused` for a file that is not a ``kind`` package, is over
    the limits, or carries macros, embedded objects or links to outside files.
    """
    label = f"not a {_KINDS[kind]} template"
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        infos = archive.infolist()
    except (zipfile.BadZipFile, ValueError):
        raise TemplateRefused(f"it is {label}.") from None
    if len(infos) > PARTS_MAX:
        raise TemplateRefused(f"it has more than {PARTS_MAX} parts.")
    if sum(info.file_size for info in infos) > UNPACKED_MAX:
        raise TemplateRefused(f"it is larger than {UNPACKED_MAX // (1024 * 1024)} MB unpacked.")
    names = [info.filename for info in infos]
    if "[Content_Types].xml" not in names:
        raise TemplateRefused(f"it is {label}.")
    try:
        parts = {name: archive.read(name) for name in names}
    except (zipfile.BadZipFile, ValueError, OSError):
        raise TemplateRefused(f"it is {label}.") from None

    for name in names:
        lowered = name.lower()
        if "vbaproject" in lowered or "vbadata" in lowered:
            raise TemplateRefused("it carries macros, which templates never keep.")
        if "/embeddings/" in lowered or "/activex/" in lowered:
            raise TemplateRefused("it carries embedded objects, which templates may not.")

    parts["[Content_Types].xml"] = _content_types(parts["[Content_Types].xml"], kind, label)
    for name in names:
        if name.endswith(".rels"):
            parts[name], removed = _relationships(parts[name], name)
            if removed:
                owner = _owner(name)
                if owner in parts:
                    parts[owner] = _drop_attached_template(parts[owner], owner, removed)

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as rebuilt:
        for name in names:
            rebuilt.writestr(name, parts[name])
    return out.getvalue()


def _content_types(data: bytes, kind: str, label: str) -> bytes:
    root = _xml(data, "[Content_Types].xml")
    document, template = _MAIN_TYPES[kind]
    main = False
    for element in root:
        content_type = str(element.get("ContentType") or "")
        lowered = content_type.lower()
        if "macroenabled" in lowered or "vbaproject" in lowered or "ms-office.vba" in lowered:
            raise TemplateRefused("it carries macros, which templates never keep.")
        if "oleobject" in lowered or "activex" in lowered:
            raise TemplateRefused("it carries embedded objects, which templates may not.")
        if content_type == template:
            element.set("ContentType", document)
            main = True
        elif content_type == document:
            main = True
    if not main:
        raise TemplateRefused(f"it is {label}.")
    return bytes(etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True))


def _relationships(data: bytes, name: str) -> tuple[bytes, set[str]]:
    """The part's relationships with the removable ones taken out, and their ids."""
    root = _xml(data, name)
    removed: set[str] = set()
    for rel in list(root):
        kind = _rel_kind(str(rel.get("Type") or ""))
        if kind in _MACRO_RELS:
            raise TemplateRefused("it carries macros, which templates never keep.")
        if kind in _EMBEDDED_RELS:
            raise TemplateRefused("it carries embedded objects, which templates may not.")
        if str(rel.get("TargetMode") or "").lower() != "external":
            continue
        if kind in _KEPT_EXTERNAL:
            continue
        if kind in _REMOVED_EXTERNAL:
            removed.add(str(rel.get("Id") or ""))
            root.remove(rel)
            continue
        raise TemplateRefused(
            f"it links to an outside file ({kind}); save the template with the file "
            "inside it, or without the link."
        )
    if not removed:
        return data, removed
    return (
        bytes(etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)),
        removed,
    )


def _owner(rels_name: str) -> str:
    """The part a ``.rels`` part belongs to (``word/_rels/settings.xml.rels`` gives
    ``word/settings.xml``)."""
    path = PurePosixPath(rels_name)
    return str(path.parent.parent / path.name.removesuffix(".rels")).lstrip("./")


def _drop_attached_template(data: bytes, name: str, ids: set[str]) -> bytes:
    """Remove the settings that point at the removed relationships (Word's
    ``attachedTemplate``)."""
    root = _xml(data, name)
    changed = False
    for element in list(root.iter(f"{{{_W}}}attachedTemplate")):
        if element.get(f"{{{_R}}}id") in ids:
            parent = element.getparent()
            if parent is not None:
                parent.remove(element)
                changed = True
    if not changed:
        return data
    return bytes(etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True))
