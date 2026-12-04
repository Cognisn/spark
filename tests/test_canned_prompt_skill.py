"""The built-in canned-prompts skill (SC16, SC17).

It ships read-only with the other System skills, is listed and offered to the model,
loads through ``use_skill`` and the ``/canned-prompts`` trigger, names every tool and
parameter it teaches (read from the tools themselves), and states the rules the tools
enforce: never saving, a request in the user's own words, one unprompted suggestion
per conversation, the preference, and no one-off details or personal data.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import spark
from spark.canned_prompts import suggestions
from spark.skills.manager import SkillsManager
from spark.skills.session import TurnSkills
from spark.skills.source import SparkSkillSource
from spark.skills.trigger import apply_skill_trigger
from spark.tools import canned_prompts as tool_module
from tests.test_builtin_skills import missing, schema_names

BUNDLED = Path(spark.__file__).parent / "resources" / "skills"
NAME = "canned-prompts"
TOOL_DOCS = Path(spark.__file__).parent / "resources" / "tool_docs"


def text() -> str:
    return (BUNDLED / NAME / "SKILL.md").read_text(encoding="utf-8")


@pytest.fixture()
def source(tmp_path: Path) -> SparkSkillSource:
    return SparkSkillSource(tmp_path / "user", BUNDLED)


def test_it_is_a_bundled_skill_with_its_front_matter() -> None:
    manager = SkillsManager(Path("."), bundled_dir=BUNDLED)
    record = manager.get_skill(NAME)
    assert record is not None
    assert record["name"] == NAME
    description = record["description"].lower()
    for words in ("canned prompt", "reusable prompt", "prompt template", "repeating"):
        assert words in description, words


def test_it_is_listed_and_offered_to_the_model(source: SparkSkillSource) -> None:
    turn = TurnSkills(source)
    try:
        assert NAME in turn.listed()
        assert f"- {NAME} (version" in turn.system("You are SPARK.")
    finally:
        turn.close()


def test_use_skill_loads_it(source: SparkSkillSource) -> None:
    turn = TurnSkills(source)
    try:
        loaded, is_error = turn.use(NAME)
        assert not is_error, loaded
        assert NAME in turn.loaded
        system = turn.system("You are SPARK.")
        assert f'<skill name="{NAME}"' in system and "propose_canned_prompt" in system
    finally:
        turn.close()


def test_the_slash_trigger_names_it() -> None:
    assert f"use_skill('{NAME}')" in apply_skill_trigger(f"/{NAME} save this", {NAME})


def test_it_names_every_tool_and_parameter() -> None:
    entries: set[str] = set()
    for tool in tool_module.get_tools():
        entries.add(tool["name"])
        entries |= schema_names(tool["inputSchema"])
    assert missing(text(), entries) == []


def test_the_coverage_check_catches_a_missing_parameter() -> None:
    cut = text().replace("`requested_by_user`", "requested by user")
    assert missing(cut, {"requested_by_user"}) == ["requested_by_user"]


def test_it_states_the_rules_the_tools_enforce() -> None:
    body = text()
    for rule in (
        "never save",
        "only when the user presses Save",
        "never say a prompt was saved",
        "user's own message",
        "one unprompted suggestion per conversation",
        "Suggestions are off",
        "no one-off details",
        "no secrets",
        "personal data",
        "list_canned_prompts",
    ):
        assert rule.lower() in body.lower(), rule
    assert f"at most {suggestions.DAYS_MAX}" in body
    assert "At most 200 characters" in body and "At most 20,000 characters" in body


def test_its_examples_are_proposals_spark_accepts() -> None:
    blocks = re.findall(r"```json\n(.*?)```", text(), re.DOTALL)
    assert len(blocks) == 2
    names = {name for tool in tool_module.get_tools() for name in tool["inputSchema"]["properties"]}
    for block in blocks:
        example = json.loads(block)
        assert set(example) <= names
        assert len(example["title"]) <= 200 and example["instructions"].strip()


def test_every_tool_has_its_documentation() -> None:
    index = (TOOL_DOCS / "_index.md").read_text(encoding="utf-8")
    for tool in tool_module.get_tools():
        doc = (TOOL_DOCS / f"{tool['name']}.md").read_text(encoding="utf-8")
        assert doc.startswith(f"# {tool['name']}\n")
        assert f"`{tool['name']}`" in index
        for param in tool["inputSchema"]["properties"]:
            assert param in doc, (tool["name"], param)


def test_no_long_dashes_in_the_skill_or_its_docs() -> None:
    paths = [BUNDLED / NAME / "SKILL.md"] + [
        TOOL_DOCS / f"{t['name']}.md" for t in tool_module.get_tools()
    ]
    for path in paths:
        body = path.read_text(encoding="utf-8")
        assert "\u2014" not in body and "\u2013" not in body, path
