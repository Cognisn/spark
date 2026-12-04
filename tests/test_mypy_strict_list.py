"""The one list of modules mypy checks strictly, shared by the wave gate and CI."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIST_FILE = "scripts/mypy_strict.txt"
GATE = ROOT / "scripts" / "wave-gate.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def listed_paths() -> list[str]:
    lines = (ROOT / LIST_FILE).read_text(encoding="utf-8").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]


def strict_step(text: str) -> str:
    """The text of the blocking strict step in ci.yml."""
    match = re.search(r"- name: Strict type checking.*?(?=\n      - name:)", text, re.S)
    assert match, "the strict step is missing from ci.yml"
    return match.group(0)


def gate_function(text: str) -> str:
    match = re.search(r"mypy_strict\(\) \{.*?\n\}", text, re.S)
    assert match, "mypy_strict is missing from the wave gate"
    return match.group(0)


def test_the_list_is_not_empty_and_has_no_duplicates() -> None:
    paths = listed_paths()
    assert paths
    assert len(paths) == len(set(paths))


def test_every_listed_path_exists() -> None:
    missing = [p for p in listed_paths() if not (ROOT / p).exists()]
    assert missing == []


def test_the_tables_and_plans_modules_are_listed() -> None:
    paths = set(listed_paths())
    assert {
        "src/spark/tables",
        "src/spark/tools/tables.py",
        "src/spark/web/endpoints/tables.py",
        "src/spark/plans",
        "src/spark/web/endpoints/plans.py",
    } <= paths


def test_the_wave_gate_reads_the_list_file() -> None:
    body = gate_function(GATE.read_text(encoding="utf-8"))
    assert LIST_FILE in body
    assert "src/spark/" not in body, "the gate must not carry its own copy of the list"


def test_ci_reads_the_list_file() -> None:
    step = strict_step(WORKFLOW.read_text(encoding="utf-8"))
    assert LIST_FILE in step
    assert "mypy --strict" in step
    assert "src/spark/" not in step, "ci.yml must not carry its own copy of the list"
