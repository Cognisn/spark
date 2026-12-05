"""A user's saved layout of a network chart (CL1 to CL3): the checks and the store.

* :mod:`spark.charts.layout`: what a saved layout may hold (a lock flag and each node's
  normalised position, by node name, at most one per node of the chart and never more
  than the chart limit), which charts have one (a graph series with a force layout),
  and the refusal for anything else.
* :mod:`spark.database.chart_layouts`, on SQLite and PostgreSQL: one layout per user
  and chart; every read and write is scoped by the user and by a chart they may read
  (their own, or one of a conversation they may read), so another user's layout is
  never returned, overwritten or removed, and a member of a shared conversation keeps
  their own. A layout goes with its chart.
"""

from __future__ import annotations

import json
import math
from typing import Any

import pytest

from spark.charts.artefact import Chart, payload
from spark.charts.layout import (
    MAX_BODY_BYTES,
    Layout,
    LayoutRefused,
    graph_nodes,
    parse_layout,
)
from spark.charts.schema import LIMITS
from spark.charts.theme import theme_named
from spark.database import chart_layouts as layouts
from spark.database import conversation_members
from spark.database import conversations as convdb
from spark.database import files as files_db
from spark.database.scope import Role
from tests.test_charts_definition import GOOD, make

ADA = "user-ada-0001"
CORA = "user-cora-0002"
SAM = "user-sam-0004"

NODES = ["Email", "Visit", "Search"]


def _option(name: str) -> dict[str, Any]:
    body = payload(Chart("T", "", make(name)), theme_named("light"))
    option: dict[str, Any] = body["option"]
    return option


# -- What a layout may hold -------------------------------------------------------------


def test_only_a_force_graph_has_nodes_to_arrange() -> None:
    nodes = graph_nodes(_option("graph"))
    assert nodes is not None and "Email" in nodes and len(nodes) == len(set(nodes))
    for name in sorted(GOOD):
        if name != "graph":
            assert graph_nodes(_option(name)) is None, name
    circular = _option("graph")
    circular["series"][0]["layout"] = "circular"
    assert graph_nodes(circular) is None
    assert graph_nodes({}) is None and graph_nodes({"series": "x"}) is None


def test_a_layout_parses() -> None:
    got = parse_layout({"locked": True, "positions": {"Email": [0, 0.5], "Visit": [1, 0.25]}})
    assert got == Layout(True, {"Email": (0.0, 0.5), "Visit": (1.0, 0.25)})
    assert parse_layout({"locked": False}) == Layout(False, {})
    assert got.as_json() == {
        "locked": True,
        "positions": {"Email": [0.0, 0.5], "Visit": [1.0, 0.25]},
    }


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        "x",
        {},
        {"locked": "yes"},
        {"locked": 1},
        {"locked": True, "positions": []},
        {"locked": True, "positions": {"Email": [0.5]}},
        {"locked": True, "positions": {"Email": [0.5, 0.5, 0.5]}},
        {"locked": True, "positions": {"Email": "0.5,0.5"}},
        {"locked": True, "positions": {"Email": [True, 0.5]}},
        {"locked": True, "positions": {"Email": ["0.5", 0.5]}},
        {"locked": True, "positions": {"Email": [math.nan, 0.5]}},
        {"locked": True, "positions": {"Email": [math.inf, 0.5]}},
        {"locked": True, "positions": {"Email": [-0.01, 0.5]}},
        {"locked": True, "positions": {"Email": [0.5, 1.01]}},
        {"locked": True, "positions": {"": [0.5, 0.5]}},
        {"locked": True, "positions": {"x" * (LIMITS.label + 1): [0.5, 0.5]}},
        {"locked": True, "positions": {}, "extra": 1},
    ],
)
def test_a_bad_layout_is_refused(body: Any) -> None:
    with pytest.raises(LayoutRefused):
        parse_layout(body)


def test_no_more_nodes_than_a_chart_may_have() -> None:
    many = {f"n{i}": [0.5, 0.5] for i in range(LIMITS.nodes)}
    assert len(parse_layout({"locked": True, "positions": many}).positions) == LIMITS.nodes
    many["one more"] = [0.5, 0.5]
    with pytest.raises(LayoutRefused, match=str(LIMITS.nodes)):
        parse_layout({"locked": True, "positions": many})


def test_the_largest_layout_fits_the_body_limit() -> None:
    names = {
        ("n" * (LIMITS.label - 4)) + f"{i:04d}": [0.123456789, 0.987654321] for i in range(200)
    }
    body = json.dumps({"locked": True, "positions": names}).encode()
    assert len(body) < MAX_BODY_BYTES


def test_only_the_charts_own_nodes_are_kept() -> None:
    got = parse_layout({"locked": True, "positions": {"Email": [0, 0], "Gone": [1, 1]}})
    assert got.keeping(["Email", "Visit"]) == Layout(True, {"Email": (0.0, 0.0)})


# -- The store ------------------------------------------------------------------------


async def _chart(db: Any, owner: str, conversation_id: int | None, key: str) -> int:
    fid = await files_db.record_user_file(
        db,
        owner,
        files_db.NewUserFile(
            key=key,
            filename=f"{key}.json",
            size=10,
            mime_type="application/json",
            conversation_id=conversation_id,
            source="chart",
            title="Who talks to whom",
            kind="chart",
        ),
        quota_bytes=None,
    )
    return int(fid)


@pytest.fixture
async def setting(spark_db: Any) -> dict[str, Any]:
    cid = await convdb.create_conversation(spark_db, "Shared", "stub/model", ADA)
    await conversation_members.share(spark_db, ADA, cid, CORA, Role.VIEWER)
    shared = await _chart(spark_db, ADA, cid, "charts/shared")
    private = await _chart(spark_db, ADA, None, "charts/private")
    return {"db": spark_db, "cid": cid, "shared": shared, "private": private}


LOCKED = Layout(True, {"Email": (0.1, 0.2), "Visit": (0.9, 0.8)})


async def test_save_read_and_reset_ones_own(setting: dict[str, Any]) -> None:
    db, fid = setting["db"], setting["shared"]
    assert await layouts.get_layout(db, ADA, fid) is None
    assert await layouts.save_layout(db, ADA, fid, LOCKED) is True
    assert await layouts.get_layout(db, ADA, fid) == LOCKED
    moved = Layout(True, {"Email": (0.5, 0.5)})
    assert await layouts.save_layout(db, ADA, fid, moved) is True
    assert await layouts.get_layout(db, ADA, fid) == moved
    assert await layouts.delete_layout(db, ADA, fid) is True
    assert await layouts.get_layout(db, ADA, fid) is None
    assert await layouts.delete_layout(db, ADA, fid) is False


async def test_each_member_keeps_their_own(setting: dict[str, Any]) -> None:
    db, fid = setting["db"], setting["shared"]
    await layouts.save_layout(db, ADA, fid, LOCKED)
    assert await layouts.get_layout(db, CORA, fid) is None
    cora = Layout(False, {})
    assert await layouts.save_layout(db, CORA, fid, cora) is True
    assert await layouts.get_layout(db, CORA, fid) == cora
    assert await layouts.get_layout(db, ADA, fid) == LOCKED
    assert await layouts.delete_layout(db, CORA, fid) is True
    assert await layouts.get_layout(db, ADA, fid) == LOCKED


async def test_a_chart_one_may_not_read_has_no_layout(setting: dict[str, Any]) -> None:
    db = setting["db"]
    for fid in (setting["shared"], setting["private"]):
        await layouts.save_layout(db, ADA, fid, LOCKED)
        assert await layouts.save_layout(db, SAM, fid, Layout(False, {})) is False
        assert await layouts.get_layout(db, SAM, fid) is None
        assert await layouts.delete_layout(db, SAM, fid) is False
        assert await layouts.get_layout(db, ADA, fid) == LOCKED
    # Cora reads the shared conversation's chart, not Ada's private one.
    assert await layouts.save_layout(db, CORA, setting["private"], LOCKED) is False
    assert await layouts.save_layout(db, CORA, 999_999, LOCKED) is False


async def test_a_removed_member_loses_their_layout_with_their_access(
    setting: dict[str, Any],
) -> None:
    db, fid = setting["db"], setting["shared"]
    await layouts.save_layout(db, CORA, fid, LOCKED)
    await conversation_members.remove_member(db, ADA, setting["cid"], CORA)
    assert await layouts.get_layout(db, CORA, fid) is None
    assert await layouts.save_layout(db, CORA, fid, LOCKED) is False


async def test_only_a_chart_has_a_layout(setting: dict[str, Any]) -> None:
    db = setting["db"]
    upload = await files_db.record_user_file(
        db,
        ADA,
        files_db.NewUserFile(key="uploads/a.csv", filename="a.csv", size=3),
        quota_bytes=None,
    )
    assert await layouts.save_layout(db, ADA, int(upload), LOCKED) is False
    assert await layouts.get_layout(db, ADA, int(upload)) is None


async def test_a_layout_goes_with_its_chart(setting: dict[str, Any]) -> None:
    db, fid = setting["db"], setting["private"]
    await layouts.save_layout(db, ADA, fid, LOCKED)
    assert await files_db.delete_user_file(db, ADA, fid) is not None
    assert await db.fetch_value("SELECT COUNT(*) FROM chart_layouts WHERE file_id = ?", (fid,)) == 0
