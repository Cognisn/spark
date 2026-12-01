"""Values coerced to cell types (spark.tables.cells), with no database.

Every type keeps only its own form; a value that cannot be read is left empty and
counted as lost; text is one line, cut with an ellipsis, and never interpreted.
"""

from __future__ import annotations

from typing import Any

import pytest

from spark.tables.cells import coerce

HOSTILE = '<img src=x onerror="alert(1)">'


@pytest.mark.parametrize(
    ("kind", "value", "expected", "lost"),
    [
        ("text", "plain", "plain", False),
        ("text", HOSTILE, HOSTILE, False),
        ("text", "a\nb‮c\x00d", "a b c d", False),
        ("text", "   ", None, False),
        ("text", None, None, False),
        ("text", 12, "12", False),
        ("text", 1.5, "1.5", False),
        ("text", 3.0, "3", False),
        ("text", True, "yes", False),
        ("text", ["a", 2, None], "a, 2,", False),
        ("text", {"k": "v"}, '{"k": "v"}', False),
        ("number", 7, 7, False),
        ("number", 2.5, 2.5, False),
        ("number", "1,234", 1234, False),
        ("number", " -12.50 ", -12.5, False),
        ("number", "1e3", 1000.0, False),
        ("number", "12 kg", None, True),
        ("number", "=1+1", None, True),
        ("number", True, None, True),
        ("number", float("nan"), None, True),
        ("number", "inf", None, True),
        ("number", 2**60, float(2**60), False),
        ("date", "2026-11-30", "2026-11-30", False),
        ("date", "2026-11-30T23:30:00+10:00", "2026-11-30", False),
        ("date", "30/11/2026", None, True),
        ("date", 20261130, None, True),
        ("datetime", "2026-11-30T09:15:00Z", "2026-11-30T09:15:00Z", False),
        ("datetime", "2026-11-30T19:15:00.123+10:00", "2026-11-30T09:15:00Z", False),
        ("datetime", "2026-11-30 09:15", "2026-11-30T09:15:00Z", False),
        ("datetime", "2026-11-30", "2026-11-30T00:00:00Z", False),
        ("datetime", "yesterday", None, True),
        ("boolean", True, True, False),
        ("boolean", "Yes", True, False),
        ("boolean", "n", False, False),
        ("boolean", 0, False, False),
        ("boolean", "maybe", None, True),
        ("boolean", 2, None, True),
        ("tags", ["a", "b", "A", None, " c "], ["a", "b", "c"], False),
        ("tags", "red; green,blue", ["red", "green", "blue"], False),
        ("tags", None, [], False),
        ("tags", [HOSTILE], [HOSTILE], False),
        ("tags", [{"x": 1}, "ok"], ["ok"], True),
        ("tags", {"x": 1}, [], True),
    ],
)
def test_coerce(kind: str, value: Any, expected: Any, lost: bool) -> None:
    got = coerce(kind, value)
    assert got.value == expected and type(got.value) is type(expected)
    assert got.lost is lost


def test_text_is_cut_to_the_limit_with_an_ellipsis() -> None:
    got = coerce("text", "x" * 1500)
    assert got.cut and len(got.value) == 1000 and got.value.endswith("…")


def test_tags_are_limited_per_cell() -> None:
    got = coerce("tags", [f"t{i}" for i in range(30)])
    assert got.cut and len(got.value) == 20
    long = coerce("tags", ["y" * 100])
    assert long.cut and len(long.value[0]) == 60
