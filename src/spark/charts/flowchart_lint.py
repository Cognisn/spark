"""The common flowchart mistakes, caught before a diagram is kept (create_diagram).

SPARK has no Mermaid parser on the server: the page draws a diagram with Mermaid in the
browser. :func:`diagram_mistakes` finds only the unambiguous mistakes that stop Mermaid
(the vendored 11.17.2) drawing a diagram, so the model can fix them before the diagram
is kept:

* a first line that is not a Mermaid diagram type (any diagram);
* in a ``flowchart`` or ``graph`` only: ``(`` or ``)`` in an unquoted node label, edge
  label (``-->|...|``) or subgraph title; a double quote inside a label, quoted or not;
  and a node named ``end`` in lower case.

It never refuses a diagram Mermaid draws: anything it cannot read for certain is passed,
and ``tests/test_flowchart_lint_browser.py`` proves both directions in a real browser.
``;`` and ``#`` in a label are not refused: Mermaid 11 draws them.

Each mistake names its line (counted in the source as given) and the fix. The message
never quotes the source, so a log line about a refused call carries none of it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

__all__ = ["DIAGRAM_TYPES", "Mistake", "diagram_mistakes"]

#: How Mermaid recognises a diagram's type: the start of its first line (after front
#: matter, directives and comments), case-sensitive, as its own detectors read it.
DIAGRAM_TYPES: Final = (
    "flowchart",
    "graph",
    "sequenceDiagram",
    "classDiagram",
    "stateDiagram",
    "erDiagram",
    "gantt",
    "pie",
    "journey",
    "gitGraph",
    "mindmap",
    "timeline",
    "quadrantChart",
    "requirement",
    "C4Context",
    "C4Container",
    "C4Component",
    "C4Dynamic",
    "C4Deployment",
    "sankey",
    "xychart",
    "block",
    "packet",
    "kanban",
    "architecture",
    "radar-beta",
    "treemap",
    "info",
    "zenuml",
    "eventmodeling",
    "swimlane-beta",
    "treeView-beta",
    "venn-beta",
    "cynefin-beta",
)
# Types Mermaid recognises in any case.
_ANY_CASE_TYPES: Final = ("ishikawa", "railroad", "wardley-beta")
_FLOWCHART_WORDS: Final = frozenset({"flowchart", "graph", "flowchart-elk"})
# Shape openers and their closers, longest opener first.
_SHAPES: Final = (
    ("(((", (")))",)),
    ("((", ("))",)),
    ("([", ("])",)),
    ("(", (")",)),
    ("[[", ("]]",)),
    ("[(", (")]",)),
    ("[/", ("/]", "\\]")),
    ("[\\", ("\\]", "/]")),
    ("[", ("]",)),
    ("{{", ("}}",)),
    ("{", ("}",)),
    (">", ("]",)),
)
# Lines Mermaid reads as something other than nodes and edges.
_SKIPPED: Final = re.compile(
    r"^(?:%%|classDef\b|class\b|style\b|linkStyle\b|click\b|accTitle\s*:|accDescr\s*:|direction\b)"
)
_ACC_BLOCK: Final = re.compile(r"^accDescr\s*\{")
_SUBGRAPH: Final = re.compile(r"^subgraph\b\s*(.*)$")
_ARROW_BEFORE_END: Final = re.compile(
    r"(?:-->|---|==>|===|-\.->|\.->|--o|--x|==o|==x|~~~|<-->|&|\|)\s*end"
    r"(?=\s*(?:$|;|&|[\[\(\{>]|:::|--|==|-\.|~~))"
)
_LINK_TEXT_END: Final = re.compile(r"--[->ox]|==[=>ox]|\.-")
_END_SOURCE: Final = re.compile(r"^end(?=\s*(?:;|&|[\[\(\{>]|:::|--|==|-\.|~~|<-))")

_PAREN_FIX: Final = (
    "Mermaid cannot draw ( or ) in a label without quotes. Put the whole label in double "
    'quotes, for example A["Sign in (SSO)"] instead of A[Sign in (SSO)], or '
    '-->|"yes (default)"| for an edge label.'
)
_QUOTE_FIX: Final = (
    "Mermaid ends a label at a double quote. Write #quot; for each double quote inside the "
    'label and quote the whole label, for example A["Say #quot;hello#quot;"].'
)
_END_FIX: Final = (
    "A node named end in lower case closes a subgraph instead. Rename the node (End, or "
    "done), or keep the word as a label: done[end]."
)


@dataclass(frozen=True)
class Mistake:
    """One mistake: the line (1-based) and what to do."""

    line: int
    rule: str
    fix: str

    def __str__(self) -> str:
        return f"Line {self.line}: {self.rule}. {self.fix}"


def diagram_mistakes(source: str) -> list[Mistake]:
    """The unambiguous mistakes in Mermaid ``source`` (empty when none is found)."""
    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    first = _first_statement(lines)
    if first is None:
        return []
    index, text = first
    word = text.split(None, 1)[0] if text.split() else ""
    if not _is_diagram_type(text, source):
        return [
            Mistake(
                index + 1,
                "the first line is not a Mermaid diagram type",
                _type_fix(word),
            )
        ]
    if word not in _FLOWCHART_WORDS:
        return []
    return _flowchart_mistakes(lines, index + 1)


def _first_statement(lines: list[str]) -> tuple[int, str] | None:
    """The index and text of the first line Mermaid reads the type from."""
    i = 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i < len(lines) and lines[i].strip() == "---":
        # Front matter: up to the closing ---.
        i += 1
        while i < len(lines) and lines[i].strip() != "---":
            i += 1
        i += 1
    while i < len(lines):
        stripped = lines[i].strip()
        if stripped and not stripped.startswith("%%"):
            return i, stripped
        i += 1
    return None


def _is_diagram_type(text: str, source: str) -> bool:
    if text.startswith(DIAGRAM_TYPES):
        return True
    lowered = text.lower()
    if lowered.startswith(_ANY_CASE_TYPES):
        return True
    # Mermaid's C4 detector matches these words anywhere in the text.
    return any(name in source for name in ("C4Container", "C4Component", "C4Dynamic"))


def _type_fix(word: str) -> str:
    for name in DIAGRAM_TYPES:
        if word.lower() == name.lower():
            return (
                f"Diagram types are case-sensitive: start the source with {name}, written "
                "exactly so (for example flowchart TD or sequenceDiagram)."
            )
    return (
        "Start the source with the diagram type on its own first line, such as "
        "flowchart TD, sequenceDiagram or timeline, with no text before it."
    )


def _flowchart_mistakes(lines: list[str], start: int) -> list[Mistake]:
    found: list[Mistake] = []
    in_block = False
    for number, raw in enumerate(lines[start:], start + 1):
        text = raw.strip()
        if in_block:
            in_block = "}" not in text
            continue
        if not text or _SKIPPED.match(text):
            continue
        if _ACC_BLOCK.match(text):
            in_block = "}" not in text
            continue
        subgraph = _SUBGRAPH.match(text)
        if subgraph:
            rule = _subgraph_title(subgraph.group(1).strip())
            if rule:
                found.append(_mistake(number, rule))
            continue
        if text == "end":
            continue
        rule, skeleton = _statement(text)
        if rule:
            found.append(_mistake(number, rule))
        elif _END_SOURCE.match(skeleton) or _ARROW_BEFORE_END.search(skeleton):
            found.append(Mistake(number, "a node is named end in lower case", _END_FIX))
    return found


def _mistake(number: int, rule: str) -> Mistake:
    if rule == "quote":
        return Mistake(number, "a label holds a double quote", _QUOTE_FIX)
    return Mistake(number, "a label holds ( or ) without quotes", _PAREN_FIX)


def _subgraph_title(rest: str) -> str | None:
    """The mistake in a subgraph's id and title, or None."""
    if not rest or rest.startswith('"'):
        return _quoted(rest, 0, ())[0] if rest.startswith('"') else None
    match = re.match(r"([\w-]+)\s*\[", rest)
    if match:
        return _label(rest, match.end() - 1, ("]",))[0]
    if "(" in rest or ")" in rest:
        return "paren"
    if '"' in rest:
        return "quote"
    return None


def _statement(text: str) -> tuple[str | None, str]:
    """The first label mistake in a node and edge statement, and the statement with its
    labels and quoted strings taken out (for the ``end`` check)."""
    skeleton: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        char = text[i]
        if char == '"':
            close = text.find('"', i + 1)
            if close < 0:
                return None, "".join(skeleton)
            skeleton.append('""')
            i = close + 1
            continue
        if char == "@" and text.startswith("@{", i):
            close = text.find("}", i)
            if close < 0:
                return None, "".join(skeleton)
            i = close + 1
            continue
        if text.startswith(("--", "==", "-."), i) and text[i + 2 : i + 3].isspace():
            # Text on a link (-- text -->, == text ==>, -. text .->): Mermaid reads it
            # as edge text, so nothing in it is a node or a shape.
            end = _LINK_TEXT_END.search(text, i + 2)
            if end is not None:
                skeleton.append("-- --")
                i = end.start()
                continue
        if char == "|":
            close = text.find("|", i + 1)
            if close < 0:
                return None, "".join(skeleton)
            content = text[i + 1 : close]
            rule = _content(content) if not content.startswith('"') else None
            if content.startswith('"'):
                rule = _quoted(content, 0, ())[0]
            if rule:
                return rule, "".join(skeleton)
            skeleton.append("|")
            i = close + 1
            continue
        if (char.isalnum() or char == "_") and (i == 0 or not _id_char(text[i - 1])):
            j = i
            while j < n and _id_char(text[j]):
                j += 1
            skeleton.append(text[i:j])
            opener = _opener(text, j)
            if opener is None:
                i = j
                continue
            rule, after = _label(text, j, None)
            if rule:
                return rule, "".join(skeleton)
            if after < 0:
                return None, "".join(skeleton)
            skeleton.append("[]")
            i = after
            continue
        skeleton.append(char)
        i += 1
    return None, "".join(skeleton)


def _id_char(char: str) -> bool:
    return char.isalnum() or char == "_"


def _opener(text: str, at: int) -> tuple[str, tuple[str, ...]] | None:
    for opener, closers in _SHAPES:
        if text.startswith(opener, at):
            return opener, closers
    return None


def _label(text: str, at: int, closers: tuple[str, ...] | None) -> tuple[str | None, int]:
    """The mistake in the shape label opening at ``at`` and the index after its closer
    (-1 when the closer cannot be found for certain: passed, never refused)."""
    if closers is None:
        shape = _opener(text, at)
        if shape is None:
            return None, -1
        opener, closers = shape
    else:
        opener = text[at]
    start = at + len(opener)
    if text.startswith('"', start):
        return _quoted(text, start, closers)
    ends = [(text.find(c, start), c) for c in closers]
    ends = [(e, c) for e, c in ends if e >= 0]
    if not ends:
        return None, -1
    content_end, closer = min(ends)
    rule = _content(text[start:content_end])
    if rule:
        return rule, -1
    return None, content_end + len(closer)


def _quoted(text: str, start: int, closers: tuple[str, ...]) -> tuple[str | None, int]:
    """A quoted label from ``start`` (its opening quote): only spaces may follow its
    closing quote before the shape's closer (or the end of an edge label)."""
    close = text.find('"', start + 1)
    if close < 0:
        return None, -1
    rest = text[close + 1 :]
    if not closers:
        return ("quote" if rest.strip() else None), -1
    stripped = rest.lstrip(" ")
    for closer in closers:
        if stripped.startswith(closer):
            return None, len(text) - len(stripped) + len(closer)
    if '"' in rest.split(closers[0], 1)[0]:
        return "quote", -1
    return None, -1


def _content(content: str) -> str | None:
    if "(" in content or ")" in content:
        return "paren"
    if '"' in content:
        return "quote"
    return None
