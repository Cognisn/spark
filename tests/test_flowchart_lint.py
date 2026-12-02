"""The common flowchart mistakes create_diagram refuses (:mod:`spark.charts.flowchart_lint`).

The check refuses each listed mistake with its line and the fix, passes every diagram
of the valid corpus (every node shape, edge form, subgraph and quoted label, and the
other diagram types), and leaves every other diagram type alone. Its messages never
quote the source. ``test_flowchart_lint_browser.py`` proves in a real browser that
Mermaid draws the whole corpus and refuses every mistake.

Guard under test (mutation-checked): the quoting rule.
"""

from __future__ import annotations

from typing import Any

import pytest

from spark.charts.flowchart_lint import diagram_mistakes
from tests.flowchart_corpus import MISTAKES, VALID

RULES = {
    "parentheses": "( or ) without quotes",
    "double quote": "a double quote",
    "end": "named end in lower case",
    "diagram type": "not a Mermaid diagram type",
}
FIXES = {
    "parentheses": 'A["Sign in (SSO)"]',
    "double quote": "#quot;",
    "end": "Rename the node",
    "diagram type": "flowchart TD",
}


@pytest.mark.parametrize("name", sorted(VALID))
def test_the_valid_corpus_passes(name: str) -> None:
    assert diagram_mistakes(VALID[name]) == []


@pytest.mark.parametrize("name", sorted(MISTAKES))
def test_each_mistake_is_refused_with_its_line_and_fix(name: str) -> None:
    source, line, rule = MISTAKES[name]
    found = diagram_mistakes(source)
    assert found, name
    first = found[0]
    assert first.line == line
    assert RULES[rule] in first.rule
    assert FIXES[rule] in first.fix
    assert str(first).startswith(f"Line {line}: ")


def test_the_message_never_quotes_the_source() -> None:
    source = "flowchart TD\n  A[Synthetic secret label (x)] --> B"
    (found,) = diagram_mistakes(source)
    assert "Synthetic secret" not in str(found)


def test_a_capitalised_type_names_the_right_one() -> None:
    (found,) = diagram_mistakes("Flowchart TD\n  A --> B")
    assert "start the source with flowchart" in found.fix


def test_every_mistake_is_listed() -> None:
    source = "flowchart TD\n  A[a (b)] --> B\n  B --> C\n  C[x] -->|y (z)| D\n  D --> end"
    assert [m.line for m in diagram_mistakes(source)] == [2, 4, 5]


@pytest.mark.parametrize(
    "source",
    [
        "sequenceDiagram\n  A->>B: hi (x)",
        "timeline\n  2026 : Start (alpha)",
        'pie title Pets (adopted)\n  "Dogs" : 386',
        "classDiagram\n  A : +f() (x)",
    ],
)
def test_other_diagram_types_are_unchanged(source: Any) -> None:
    assert diagram_mistakes(source) == []
