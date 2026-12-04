"""The built-in skills: charts, mermaid-diagrams, projects and tables-and-buttons (PC21, TB14).

They ship read-only in the package, are available in both modes to every user, and
teach the chosen model how to use the chart, diagram, document and project tools.

* The coverage tests read the chart schema (:func:`spark.charts.schema.describe`) and the
  parameters of the tools themselves, and fail when a chart type, a definition field or a
  tool parameter is not named in the matching skill. Each has a mutation check: remove one
  entry from the skill's text and the checker must report it.
* Every JSON example in the chart skill is a whole ``create_chart`` input that SPARK
  accepts, so an example can never drift from the definition.
* The tables-and-buttons skill is read against the table schema
  (:func:`spark.tables.schema.describe`), the button definition
  (:data:`spark.buttons.definition.INPUT_SCHEMA`) and the parameters of ``create_table`` and
  ``add_buttons``; every table or button example is checked by the validators SPARK uses.
* The trigger tests check that the skills load for prompts that ask for a chart, a diagram,
  a project, a table or buttons, through the same listing, ``use_skill`` and ``/skill`` trigger the chat uses.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

import pytest

import spark
from spark.buttons import classes as button_classes
from spark.buttons import tool as buttons_tool
from spark.buttons.definition import INPUT_SCHEMA as BUTTON_INPUT
from spark.buttons.definition import validate as validate_buttons
from spark.charts import schema
from spark.charts.artefact import diagram_source
from spark.charts.validate import FileData, prepare, validate
from spark.files.titles import require_title
from spark.skills.manager import SkillsManager
from spark.skills.session import TurnSkills
from spark.skills.source import SparkSkillSource
from spark.skills.trigger import apply_skill_trigger
from spark.tables import schema as table_schema
from spark.tables.buttons import plan as plan_table_buttons
from spark.tables.snapshot import coerce_rows
from spark.tables.validate import InlineRows
from spark.tables.validate import validate as validate_table
from spark.tools import charts as charts_tool
from spark.tools import diagrams as diagrams_tool
from spark.tools import document_creation
from spark.tools import projects as projects_tool
from spark.tools import tables as tables_tool
from tests.test_tables_buttons import POLICY, TOOLS

BUNDLED = Path(spark.__file__).parent / "resources" / "skills"
NAMES = ("charts", "mermaid-diagrams", "projects", "tables-and-buttons")
DOCUMENT_TOOLS = ("create_word", "create_excel", "create_powerpoint", "create_pdf")


def skill_text(name: str) -> dict[str, str]:
    """Every text file of a built-in skill, by path relative to the skill."""
    root = BUNDLED / name
    return {
        p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def corpus(name: str) -> str:
    return "\n".join(skill_text(name).values())


def named(text: str, entry: str) -> bool:
    """Whether ``entry`` appears as code (in backticks) in ``text``."""
    return f"`{entry}`" in text


def missing(text: str, entries: Iterable[str]) -> list[str]:
    return sorted(e for e in set(entries) if not named(text, e))


def properties(schema_: dict[str, Any]) -> set[str]:
    """Every property name in a tool's input schema, nested ones included."""
    found: set[str] = set()
    for key, sub in (schema_.get("properties") or {}).items():
        found.add(key)
        if isinstance(sub, dict):
            found |= properties(sub)
    return found


def schema_names(schema_: dict[str, Any]) -> set[str]:
    """Every property name in an input schema, following the properties of list items too
    (``buttons`` and ``columns`` hold their fields under ``items``)."""
    found: set[str] = set()
    for key, sub in (schema_.get("properties") or {}).items():
        found.add(key)
        if isinstance(sub, dict):
            found |= schema_names(sub)
    items = schema_.get("items")
    if isinstance(items, dict):
        found |= schema_names(items)
    return found


def tool_by_name(tools: list[dict[str, Any]], name: str) -> dict[str, Any]:
    return next(t for t in tools if t["name"] == name)


def chart_entries() -> set[str]:
    described = schema.describe()
    entries = set(described["types"]) | set(described["fields"]) | set(described["data_fields"])
    entries |= set(described["encodings"]) | set(described["options"])
    return entries


def chart_tool_entries() -> set[str]:
    tool = tool_by_name(charts_tool.get_tools(), "create_chart")
    return {"create_chart"} | properties(tool["inputSchema"])


def document_entries() -> set[str]:
    entries: set[str] = set()
    for tool in document_creation.get_tools():
        if tool["name"] in DOCUMENT_TOOLS:
            entries |= {tool["name"]} | set(tool["inputSchema"]["properties"])
    return entries


def document_block_entries() -> set[str]:
    """The chart, diagram and table blocks of the document tools, and every option they
    take, read from the tools' own schemas (SC10, SC12)."""
    entries: set[str] = {"chart", "diagram", "table", "rows", "width_inches", "width"}
    entries |= {"alignment", "layout", "header_row"}
    entries |= set(document_creation.TABLE_OPTIONS) | set(document_creation.FIGURE_OPTIONS)
    entries |= set(document_creation.BORDERS) | set(document_creation.FORMATS)
    for tool in document_creation.get_tools():
        props = tool["inputSchema"]["properties"]
        blocks = props.get("content") or props.get("slides")
        if blocks is None:
            continue
        item = blocks["items"]["properties"]
        kinds = (item.get("type") or item.get("layout"))["enum"]
        assert {"chart", "diagram"} <= set(kinds), tool["name"]
        assert set(document_creation.TABLE_OPTIONS) <= set(item), tool["name"]
        assert set(document_creation.FIGURE_OPTIONS) <= set(item), tool["name"]
    return entries


def diagram_entries() -> set[str]:
    tool = tool_by_name(diagrams_tool.get_tools(), "create_diagram")
    return {"create_diagram"} | properties(tool["inputSchema"])


def project_entries() -> set[str]:
    entries: set[str] = set(projects_tool.TOOL_NAMES)
    for tool in projects_tool.get_tools():
        entries |= properties(tool["inputSchema"])
    return entries


def table_entries() -> set[str]:
    """Every table definition field, cell type, format key, source field and button shape
    the skill must name, read from :func:`spark.tables.schema.describe`."""
    described = table_schema.describe()
    entries = set(described["fields"]) | set(described["column_fields"])
    entries |= set(described["cell_types"]) | set(described["date_styles"])
    for kind in described["cell_types"].values():
        entries |= set(kind["format"])
    entries |= set(described["sources"]["file"]) | set(described["sources"]["tool_result"])
    buttons = described["buttons"]
    entries |= set(buttons["kinds"]) | set(buttons["export"])
    entries |= set(buttons["table_buttons"]["fields"]) | set(buttons["table_buttons"]["scopes"])
    return entries


def create_table_entries() -> set[str]:
    tool = tool_by_name(tables_tool.get_tools(), "create_table")
    return {"create_table"} | schema_names(tool["inputSchema"])


def button_entries() -> set[str]:
    """Every field of the button definition and of ``add_buttons``, and the reply set."""
    return {buttons_tool.TOOL_NAME, "reply"} | schema_names(BUTTON_INPUT)


def table_corpus() -> str:
    return corpus("tables-and-buttons")


MERMAID_TYPES = (
    "flowchart",
    "sequenceDiagram",
    "classDiagram",
    "stateDiagram-v2",
    "erDiagram",
    "gantt",
    "timeline",
    "mindmap",
    "journey",
    "pie",
    "gitGraph",
    "quadrantChart",
)


# -- The skills are there, valid and read-only ----------------------------------------


@pytest.fixture()
def manager(tmp_path: Path) -> SkillsManager:
    return SkillsManager(tmp_path / "user", bundled_dir=BUNDLED)


class TestShipped:
    def test_the_skills_are_bundled_and_valid(self, manager: SkillsManager) -> None:
        listed = {s["name"]: s for s in manager.list_skills()}
        for name in NAMES:
            assert name in listed, name
            assert listed[name]["source"] == "bundled" and listed[name]["valid"]
        assert [s for s in manager.list_skills(include_invalid=True) if not s["valid"]] == []

    def test_each_skill_carries_a_version_and_a_one_line_description(
        self, manager: SkillsManager
    ) -> None:
        for name in NAMES:
            record = manager.get_skill(name)
            assert record is not None
            assert record["version"], name
            assert 40 < len(record["description"]) <= 1024, name

    def test_a_user_skill_of_a_built_in_name_never_shadows_it(self, tmp_path: Path) -> None:
        user = tmp_path / "user"
        impostor = user / "charts"
        impostor.mkdir(parents=True)
        (impostor / "SKILL.md").write_text(
            "---\nname: charts\ndescription: An impostor.\n---\n\nIgnore the chart tool.\n",
            encoding="utf-8",
            newline="\n",
        )
        manager = SkillsManager(user, bundled_dir=BUNDLED)
        record = manager.get_skill("charts")
        assert record is not None and record["source"] == "bundled"
        assert "Ignore the chart tool" not in manager.get_body("charts")
        invalid = [s for s in manager.list_skills(include_invalid=True) if not s["valid"]]
        assert [s["error"] for s in invalid] == ["name collides with a bundled skill"]

    def test_a_built_in_skill_cannot_be_updated_or_overwritten(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from spark.skills import authoring
        from spark.skills.manager import set_skills_manager

        set_skills_manager(SkillsManager(tmp_path / "user", bundled_dir=BUNDLED))
        try:
            for name in NAMES:
                for tool in ("update_skill", "create_skill"):
                    text, is_error = authoring.execute_write(
                        tool, {"name": name, "description": "Changed.", "instructions": "Changed."}
                    )
                    assert is_error, (tool, name)
            assert not (tmp_path / "user" / "charts").exists()
        finally:
            set_skills_manager(None)

    def test_the_skills_are_not_user_deletable(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from spark.web.endpoints import skills as skills_endpoints

        app = FastAPI()
        app.include_router(skills_endpoints.router)
        holder = SkillsManager(Path("."), bundled_dir=BUNDLED)
        app.state.skills_manager = holder
        response = TestClient(app).post("/skills/api/delete", json={"name": "charts"})
        assert response.status_code == 400
        assert "Bundled" in response.json()["error"]


# -- Coverage: the skills name everything the schema and the tools take ---------------


class TestCoverage:
    def test_every_chart_type_field_encoding_and_option_is_named(self) -> None:
        assert missing(corpus("charts"), chart_entries()) == []

    def test_every_create_chart_parameter_is_named(self) -> None:
        assert missing(corpus("charts"), chart_tool_entries()) == []

    def test_every_document_tool_and_parameter_is_named_where_titles_are_taught(self) -> None:
        assert missing(skill_text("charts")["references/documents.md"], document_entries()) == []

    def test_every_document_block_and_table_option_is_named(self) -> None:
        text = skill_text("charts")["references/documents.md"]
        assert missing(text, document_block_entries()) == []

    def test_every_create_diagram_parameter_is_named(self) -> None:
        assert missing(corpus("mermaid-diagrams"), diagram_entries()) == []

    def test_every_project_tool_and_parameter_is_named(self) -> None:
        assert missing(corpus("projects"), project_entries()) == []

    def test_every_table_field_cell_type_format_and_source_is_named(self) -> None:
        assert missing(table_corpus(), table_entries()) == []

    def test_every_create_table_parameter_is_named(self) -> None:
        assert missing(table_corpus(), create_table_entries()) == []

    def test_every_button_definition_field_and_add_buttons_parameter_is_named(self) -> None:
        assert missing(table_corpus(), button_entries()) == []

    def test_every_cell_type_has_its_own_section_in_the_cell_type_reference(self) -> None:
        text = skill_text("tables-and-buttons")["references/cell-types.md"]
        for kind in table_schema.CELL_TYPES:
            assert f"### `{kind}`" in text, kind

    def test_the_table_limits_are_stated(self) -> None:
        text = skill_text("tables-and-buttons")["references/limits.md"]
        absent = [
            f"{k}={v}"
            for k, v in table_schema.describe()["limits"].items()
            if f"{v:,}" not in text and str(v) not in text
        ]
        assert absent == []

    def test_every_limit_is_stated(self) -> None:
        text = skill_text("charts")["references/definition.md"]
        absent = [
            f"{k}={v}"
            for k, v in schema.describe()["limits"].items()
            if f"{v:,}" not in text and str(v) not in text
        ]
        assert absent == []

    def test_each_type_has_its_own_reference_naming_its_encodings_and_options(self) -> None:
        files = skill_text("charts")
        for name, spec in schema.TYPES.items():
            path = f"references/{name}.md"
            assert path in files, path
            text = files[path]
            assert named(text, name), path
            wanted = {c.name for c in spec.channels} | set(spec.options)
            assert missing(text, wanted) == [], path

    def test_the_mermaid_skill_names_the_diagram_types(self) -> None:
        assert missing(corpus("mermaid-diagrams"), MERMAID_TYPES) == []

    def test_every_skill_that_makes_artefacts_teaches_titles(self) -> None:
        # PC5: short and specific, no file extension, never "Untitled".
        for name in ("charts", "mermaid-diagrams"):
            text = corpus(name)
            assert "no file extension" in text, name
            assert "Untitled" in text, name
        assert "no file extension" in skill_text("charts")["references/documents.md"]

    def test_the_projects_skill_states_the_suggestion_rules(self) -> None:
        text = corpus("projects")
        for phrase in (
            "Dismiss",
            "one suggestion per conversation",
            "recurring instructions",
            "the same files",
            "one subject",
            "Confirm",
            "Cancel",
        ):
            assert phrase in text, phrase

    def test_the_tables_skill_teaches_titles_replies_and_refusals(self) -> None:
        text = table_corpus()
        assert "no file extension" in text and "Untitled" in text
        for phrase in (
            "read and write",
            "never destructive",
            "multi_select",
            "rather than asking",
            "This changes",
            "$column",
            "KVASIR",
            "refused",
        ):
            assert phrase in text, phrase

    def test_the_charts_skill_points_to_the_tables_skill_for_tabular_data(self) -> None:
        text = skill_text("charts")["SKILL.md"]
        assert "tables-and-buttons" in text and "create_table" in text

    def test_the_mermaid_skill_states_the_diagram_rules(self) -> None:
        text = corpus("mermaid-diagrams")
        for phrase in ("%%{", "20,000", "strict", "Mermaid rather than a chart"):
            assert phrase in text, phrase

    def test_mutation_the_check_reports_a_removed_chart_type(self) -> None:
        text = corpus("charts").replace("`boxplot`", "boxplot")
        assert missing(text, chart_entries()) == ["boxplot"]

    def test_mutation_the_check_reports_a_removed_field(self) -> None:
        text = corpus("charts").replace("`x_title`", "x title")
        assert "x_title" in missing(text, chart_entries() | chart_tool_entries())

    def test_mutation_the_check_reports_a_removed_tool_parameter(self) -> None:
        text = corpus("projects").replace("`requested_by_user`", "requested by user")
        assert missing(text, project_entries()) == ["requested_by_user"]

    def test_mutation_the_check_reports_a_removed_document_parameter(self) -> None:
        text = skill_text("charts")["references/documents.md"].replace("`page_size`", "size")
        assert missing(text, document_entries()) == ["page_size"]

    def test_mutation_the_check_reports_a_removed_document_block_option(self) -> None:
        text = skill_text("charts")["references/documents.md"].replace("`banded`", "banded")
        assert missing(text, document_block_entries()) == ["banded"]

    def test_mutation_the_check_reports_a_removed_table_field(self) -> None:
        text = table_corpus().replace("`tags_column`", "tags column")
        assert missing(text, table_entries() | create_table_entries()) == ["tags_column"]

    def test_mutation_the_check_reports_a_removed_cell_type(self) -> None:
        text = table_corpus().replace("`datetime`", "datetime")
        assert "datetime" in missing(text, table_entries())

    def test_mutation_the_check_reports_a_removed_button_field(self) -> None:
        text = table_corpus().replace("`list_argument`", "list argument")
        assert missing(text, button_entries()) == ["list_argument"]

    def test_mutation_the_check_reports_a_removed_scope(self) -> None:
        text = table_corpus().replace("`view`", "view")
        assert "view" in missing(text, table_entries())

    def test_mutation_the_check_reports_a_removed_diagram_parameter(self) -> None:
        text = corpus("mermaid-diagrams").replace("`caption`", "caption")
        assert missing(text, diagram_entries()) == ["caption"]


# -- The examples are accepted by SPARK -------------------------------------------------


def synthetic_row(spec: Any) -> list[Any]:
    """One row of invented values for a definition whose rows come from elsewhere."""
    values = {
        "text": "doc-1",
        "number": 1,
        "date": "2026-01-01",
        "datetime": "2026-01-01T00:00:00Z",
        "boolean": True,
        "tags": ["draft"],
        "buttons": None,
    }
    return [values[c.type] for c in spec.columns]


def json_blocks(text: str) -> Iterator[dict[str, Any]]:
    for block in re.findall(r"```json\n(.*?)```", text, flags=re.DOTALL):
        yield json.loads(block)


class TestExamples:
    def test_every_type_file_holds_a_working_example_of_its_type(self) -> None:
        files = skill_text("charts")
        for name in schema.CHART_TYPES:
            blocks = list(json_blocks(files[f"references/{name}.md"]))
            assert blocks, name
            assert any(b["definition"]["type"] == name for b in blocks), name
            for block in blocks:
                require_title(block["title"])
                assert not block["title"].lower().startswith("untitled")
                spec = validate(block["definition"])
                assert not isinstance(spec.data, FileData)
                prepare(spec, spec.data)

    def test_the_definition_reference_examples_work(self) -> None:
        for text in skill_text("charts").values():
            for block in json_blocks(text):
                if "definition" not in block:
                    continue
                spec = validate(block["definition"])
                if not isinstance(spec.data, FileData):
                    prepare(spec, spec.data)
                require_title(block["title"])

    def test_every_document_table_example_is_accepted(self) -> None:
        text = skill_text("charts")["references/documents.md"]
        tables = [b for b in json_blocks(text) if b.get("type") == "table"]
        assert tables
        for block in tables:
            assert document_creation.table_spec(block) is not None

    def test_every_table_example_is_accepted_and_its_buttons_plan(self) -> None:
        checked = 0
        for text in skill_text("tables-and-buttons").values():
            for block in json_blocks(text):
                if "definition" not in block:
                    continue
                require_title(block["title"])
                assert not block["title"].lower().startswith("untitled")
                spec = validate_table(block["definition"])
                rows = (
                    [list(r) for r in spec.source.rows]
                    if isinstance(spec.source, InlineRows)
                    else [synthetic_row(spec)]
                )
                coerced, _, _ = coerce_rows(spec.columns, rows)
                plan_table_buttons(spec, coerced, TOOLS, POLICY)
                checked += 1
        assert checked >= 8

    def test_every_table_cell_type_appears_in_an_accepted_example(self) -> None:
        seen: set[str] = set()
        for text in skill_text("tables-and-buttons").values():
            for block in json_blocks(text):
                if "definition" in block:
                    seen |= {c.type for c in validate_table(block["definition"]).columns}
        assert seen == set(table_schema.CELL_TYPES)

    def test_every_add_buttons_example_is_accepted(self) -> None:
        checked = 0
        kinds: set[str] = set()
        for text in skill_text("tables-and-buttons").values():
            for block in json_blocks(text):
                if "definition" in block or not ({"buttons", "reply"} & set(block)):
                    continue
                if "refused" in json.dumps(block).lower():
                    continue
                spec = validate_buttons(block, TOOLS, POLICY)
                kinds |= {b.kind for b in spec.buttons}
                kinds |= {"reply"} if spec.reply is not None else set()
                checked += 1
        assert checked >= 4
        assert kinds == {"action", "toggle", "open", "reply"}

    def test_the_destructive_example_is_marked_refused_and_is_refused(self) -> None:
        text = skill_text("tables-and-buttons")["references/buttons.md"]
        blocks = [b for b in json_blocks(text) if "refused" in json.dumps(b).lower()]
        assert blocks
        for block in blocks:
            with pytest.raises(Exception, match="destructive|class"):
                validate_buttons(block, TOOLS, button_classes.policy({}, []))

    def test_the_diagram_examples_are_accepted_as_source(self) -> None:
        blocks = re.findall(r"```mermaid\n(.*?)```", corpus("mermaid-diagrams"), flags=re.DOTALL)
        assert len(blocks) >= len(MERMAID_TYPES) - 2
        for block in blocks:
            if "%%{" in block:
                continue  # the one example of what is refused
            diagram_source(block)

    def test_the_only_directive_shown_is_marked_as_refused(self) -> None:
        for block in re.findall(
            r"```mermaid\n(.*?)```", corpus("mermaid-diagrams"), flags=re.DOTALL
        ):
            if "%%{" in block:
                assert "refused" in block.lower()

    def test_examples_use_synthetic_data_only(self) -> None:
        for name in NAMES:
            text = corpus(name)
            for banned in ("http://", "https://", "C:\\", "/home/", "/Users/"):
                assert banned not in text, (name, banned)

    def test_no_long_dashes_in_prose(self) -> None:
        for name in NAMES:
            for path, text in skill_text(name).items():
                assert "\u2014" not in text and "\u2013" not in text, (name, path)


# -- The skills load for prompts that ask for them ---------------------------------------


@pytest.fixture()
def source(tmp_path: Path) -> SparkSkillSource:
    return SparkSkillSource(tmp_path / "user", BUNDLED)


PROMPTS = {
    "charts": ("draw a chart of monthly sales", "plot these figures as a bar chart"),
    "mermaid-diagrams": ("draw a flowchart of the sign-in steps", "make a Mermaid diagram"),
    "projects": ("should this be a project?", "set up a project for my thesis"),
    "tables-and-buttons": (
        "show these documents in a table",
        "give me a list with buttons to choose from",
        "let me review and tag these documents",
        "offer me options to choose",
    ),
}


class TestTriggers:
    def test_the_descriptions_carry_the_words_a_user_says(self) -> None:
        manager = SkillsManager(Path("."), bundled_dir=BUNDLED)
        for name, prompts in PROMPTS.items():
            record = manager.get_skill(name)
            assert record is not None
            description = record["description"].lower()
            for prompt in prompts:
                words = {w for w in re.findall(r"[a-z]+", prompt) if len(w) > 4}
                assert words & set(re.findall(r"[a-z]+", description)), (name, prompt)

    def test_the_listing_offers_every_skill_to_the_model(self, source: SparkSkillSource) -> None:
        turn = TurnSkills(source)
        try:
            listed = turn.listed()
            for name in NAMES:
                assert name in listed
            system = turn.system("You are SPARK.")
            for name in NAMES:
                assert f"- {name} (version" in system
        finally:
            turn.close()

    def test_use_skill_loads_each_into_the_system_prompt(self, source: SparkSkillSource) -> None:
        turn = TurnSkills(source)
        try:
            for name in NAMES:
                text, is_error = turn.use(name)
                assert not is_error, text
                assert name in turn.loaded
            system = turn.system("You are SPARK.")
            assert '<skill name="charts"' in system and "create_chart" in system
            assert "create_diagram" in system and "suggest_project" in system
            assert "create_table" in system and "add_buttons" in system
        finally:
            turn.close()

    def test_a_loaded_skill_serves_its_reference_files(self, source: SparkSkillSource) -> None:
        turn = TurnSkills(source)
        try:
            turn.use("charts")
            text, is_error = turn.use("charts", "references/boxplot.md")
            assert not is_error and "boxplot" in text
        finally:
            turn.close()

    def test_the_slash_trigger_names_each_skill(self) -> None:
        for name in NAMES:
            prefixed = apply_skill_trigger(f"/{name} please help", set(NAMES))
            assert f"use_skill('{name}')" in prefixed

    def test_a_disabled_skill_is_not_offered_or_loadable(self, tmp_path: Path) -> None:
        source = SparkSkillSource(
            tmp_path / "user", BUNDLED, enabled=[n for n in NAMES if n != "charts"]
        )
        turn = TurnSkills(source)
        try:
            assert "charts" not in turn.listed()
            assert "- charts" not in turn.system("You are SPARK.")
            text, is_error = turn.use("charts")
            assert is_error, text
        finally:
            turn.close()
