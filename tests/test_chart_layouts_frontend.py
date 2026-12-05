"""charts.js's network chart layout logic under Node (CL1 to CL3).

* Which charts are arrangeable (a graph series with the force layout, and the view says
  so), and the layout URL.
* Positions are normalised to the arrangement's bounding square (0 to 1, centred), so a
  small card and the larger pane draw the same arrangement.
* A layout from the frame or the server is checked before it is used or saved.
* The placement rule when the chart's nodes differ from the saved ones: a known node
  keeps its position, a new node is placed by its known neighbours (or on a ring around
  the arrangement with none), and a saved node the chart no longer has is dropped.
* The locked option draws every node at a fixed position with no simulation; the force
  option starts the simulation from given positions; a saved image draws the
  arrangement the user sees; the toggle's label names the action.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

JS = Path(__file__).resolve().parents[1] / "src" / "spark" / "web" / "static" / "js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="Node is not installed")

_SCRIPT = r"""
const charts = require(process.argv[1]);
const graph = {
  series: [{
    type: 'graph', layout: 'force', roam: true,
    data: [{name: 'A', value: 1}, {name: 'B', value: 2}, {name: 'C', value: 3}, {name: 'D', value: 4}],
    links: [{source: 'A', target: 'B'}, {source: 'C', target: 'B'}],
  }],
};
const bar = {series: [{type: 'bar', data: [1, 2]}]};
const circular = {series: [{type: 'graph', layout: 'circular', data: []}]};
const view = option => ({kind: 'chart', arrangeable: true, option});
const placed = charts.placeNodes(graph, {A: [0, 0], B: [1, 1], Gone: [0.5, 0.5]}, 1000);
const locked = charts.lockedOption(graph, {A: [1, 2], B: [3, 4]});
const forced = charts.forceOption(graph, {A: [5, 6]});
const out = {
  index: [charts.graphIndex(graph), charts.graphIndex(bar), charts.graphIndex(circular),
          charts.graphIndex(null)],
  arrangeable: [charts.isArrangeable(view(graph)), charts.isArrangeable(view(bar)),
                charts.isArrangeable({kind: 'chart', option: graph}),
                charts.isArrangeable({kind: 'diagram', arrangeable: true, option: graph}),
                charts.isArrangeable(null)],
  url: charts.layoutUrl(7),
  normalised: charts.normalise({A: [100, 50], B: [300, 50], C: [200, 150], X: [NaN, 1]}),
  single: charts.normalise({A: [42, 42]}),
  empty: charts.normalise({}),
  clean: [
    charts.cleanLayout({locked: true, positions: {A: [0, 1], B: [2, 0], C: ['x', 0], '': [0, 0]}}),
    charts.cleanLayout({locked: 'yes'}),
    charts.cleanLayout(null),
    charts.cleanLayout({locked: false}),
    Object.keys(charts.cleanLayout({locked: true, positions: Object.fromEntries(
      Array.from({length: 250}, (_, i) => ['n' + i, [0.5, 0.5]]))}).positions).length,
  ],
  placed,
  noneKnown: charts.placeNodes(graph, {}, 1000),
  notGraph: charts.placeNodes(bar, {A: [0, 0]}, 1000),
  locked: locked.series[0],
  lockedLeavesTheOriginal: graph.series[0].layout,
  forced: forced.series[0],
  exported: charts.exportOption(graph, {locked: true, positions: {A: [0, 0]}}).series[0].layout,
  notExported: charts.exportOption(graph, null) === graph,
  labels: [charts.lockLabel(false), charts.lockLabel(true)],
  delay: charts.LAYOUT_SAVE_DELAY,
};
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def node() -> dict[str, Any]:
    assert NODE is not None
    done = subprocess.run(
        [NODE, "-e", _SCRIPT, str(JS / "charts.js")],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    result: dict[str, Any] = json.loads(done.stdout)
    return result


def test_only_a_force_graph_is_arrangeable(node: dict[str, Any]) -> None:
    assert node["index"] == [0, -1, -1, -1]
    assert node["arrangeable"] == [True, False, False, False, False]
    assert node["url"] == "/charts/api/7/layout"


def test_positions_are_normalised_to_the_bounding_square(node: dict[str, Any]) -> None:
    # 200 wide, 100 high: the square is 200, the arrangement centred in it vertically.
    assert node["normalised"] == {"A": [0, 0.25], "B": [1, 0.25], "C": [0.5, 0.75]}
    assert node["single"] == {"A": [0.5, 0.5]}
    assert node["empty"] == {}


def test_a_layout_is_checked_before_use(node: dict[str, Any]) -> None:
    first, bad, none, unlocked, capped = node["clean"]
    assert first == {"locked": True, "positions": {"A": [0, 1]}}
    assert bad is None and none is None
    assert unlocked == {"locked": False, "positions": {}}
    assert capped == 200


def test_known_nodes_keep_their_place_and_new_ones_join_their_neighbours(
    node: dict[str, Any],
) -> None:
    placed = node["placed"]
    assert set(placed) == {"A", "B", "C", "D"}  # "Gone" is dropped
    assert placed["A"] == [0, 0] and placed["B"] == [1000, 1000]
    # C links to B only: it is placed close to B.
    assert abs(placed["C"][0] - 1000) <= 60 and abs(placed["C"][1] - 1000) <= 60
    # D has no known neighbour: on a ring around the arrangement's centre (500, 500).
    distance = ((placed["D"][0] - 500) ** 2 + (placed["D"][1] - 500) ** 2) ** 0.5
    assert 540 <= distance <= 560
    # Nothing known: every node on a ring, none on top of another.
    points = {tuple(round(v) for v in p) for p in node["noneKnown"].values()}
    assert len(points) == 4
    assert node["notGraph"] == {}


def test_the_locked_option_has_fixed_positions_and_no_simulation(
    node: dict[str, Any],
) -> None:
    locked = node["locked"]
    assert locked["layout"] == "none"
    assert [(n["name"], n.get("x"), n.get("y")) for n in locked["data"]] == [
        ("A", 1, 2),
        ("B", 3, 4),
        ("C", None, None),
        ("D", None, None),
    ]
    assert locked["data"][0]["value"] == 1  # the rest of the node is kept
    assert node["lockedLeavesTheOriginal"] == "force"
    forced = node["forced"]
    assert forced["layout"] == "force" and forced["data"][0]["x"] == 5


def test_a_saved_image_draws_what_is_seen(node: dict[str, Any]) -> None:
    assert node["exported"] == "none"
    assert node["notExported"] is True


def test_the_toggle_names_the_action_and_saving_waits(node: dict[str, Any]) -> None:
    assert node["labels"] == ["Lock nodes", "Unlock nodes"]
    assert 100 <= node["delay"] <= 2000
