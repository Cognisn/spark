"""The layout routes of the chart API (CL1 to CL3), on SQLite and PostgreSQL.

* ``GET /charts/api/<file>/layout`` answers the caller's own saved layout of a network
  chart, or none; ``PUT`` keeps it (only the chart's own nodes, checked positions, a
  bounded body); ``DELETE`` resets it.
* The chart's view (``GET /charts/api/<file>``) carries the caller's layout of a network
  chart, so a drawn chart and the preview pane start from it; other charts carry none.
* Every member of a shared conversation keeps their own layout; a stranger, a removed
  member and anyone asking about a file that is not a network chart get 404, and no
  other user's layout is ever returned, changed or removed.
* A state-changing request without the CSRF token is refused before the endpoint runs.

Users are switched as the personal-mode tests switch them (``app.state.user_guid``).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from spark.charts.layout import MAX_BODY_BYTES, MAX_NODES
from spark.web.security import CSRF_HEADER
from tests.test_charts_web import (  # noqa: F401
    ADA,
    CORA,
    SALES,
    SAM,
    VIC,
    _as,
    _db,
    _make,
    client,
    shared,
)

FLOWS = {
    "type": "graph",
    "data": {
        "columns": ["From", "To", "Calls"],
        "rows": [["Ada", "Cora", 4], ["Cora", "Vic", 2], ["Vic", "Ada", 1]],
    },
    "encoding": {"x": "From", "y": "To", "size": "Calls"},
}
ADA_LAYOUT = {"locked": True, "positions": {"Ada": [0.0, 0.0], "Cora": [1.0, 0.5]}}
CORA_LAYOUT = {"locked": True, "positions": {"Vic": [0.25, 0.75]}}


def _url(fid: int) -> str:
    return f"/charts/api/{fid}/layout"


@pytest.fixture
def network(client: TestClient, shared: int) -> int:
    return _make(client, "create_chart", {"title": "Calls", "definition": FLOWS}, ADA, shared)


def test_none_until_saved_then_ones_own(client: TestClient, network: int) -> None:
    got = client.get(_url(network))
    assert got.status_code == 200 and got.json() == {"layout": None}
    assert got.headers["cache-control"] == "private, no-store"
    put = client.put(_url(network), json=ADA_LAYOUT)
    assert put.status_code == 200, put.text
    assert put.json() == {"layout": ADA_LAYOUT}
    assert client.get(_url(network)).json() == {"layout": ADA_LAYOUT}
    view = client.get(f"/charts/api/{network}").json()
    assert view["layout"] == ADA_LAYOUT and view["arrangeable"] is True


def test_each_member_keeps_their_own(client: TestClient, network: int) -> None:
    client.put(_url(network), json=ADA_LAYOUT)
    for who in (CORA, VIC):
        _as(client, who)
        assert client.get(_url(network)).json() == {"layout": None}, who
        assert client.get(f"/charts/api/{network}").json()["layout"] is None
    _as(client, CORA)
    assert client.put(_url(network), json=CORA_LAYOUT).status_code == 200
    assert client.get(_url(network)).json() == {"layout": CORA_LAYOUT}
    # A read-only member arranges their own view too.
    _as(client, VIC)
    assert client.put(_url(network), json={"locked": False}).status_code == 200
    assert client.delete(_url(network)).status_code == 204
    _as(client, CORA)
    assert client.delete(_url(network)).status_code == 204
    assert client.get(_url(network)).json() == {"layout": None}
    _as(client, ADA)
    assert client.get(_url(network)).json() == {"layout": ADA_LAYOUT}


def test_a_stranger_and_a_removed_member_get_404(client: TestClient, network: int) -> None:
    from spark.database import conversation_members

    client.put(_url(network), json=ADA_LAYOUT)
    _as(client, SAM)
    assert client.get(_url(network)).status_code == 404
    assert client.put(_url(network), json=CORA_LAYOUT).status_code == 404
    assert client.delete(_url(network)).status_code == 404
    _as(client, VIC)
    client.put(_url(network), json=CORA_LAYOUT)
    _as(client, ADA)
    _db(client).call(conversation_members.remove_member, ADA, _shared_of(client, network), VIC)
    _as(client, VIC)
    assert client.get(_url(network)).status_code == 404
    assert client.put(_url(network), json=CORA_LAYOUT).status_code == 404
    _as(client, ADA)
    assert client.get(_url(network)).json() == {"layout": ADA_LAYOUT}


def _shared_of(client: TestClient, fid: int) -> int:
    from spark.database import files as files_db

    row = _db(client).call(files_db.get_user_file, ADA, fid)
    return int(row["conversation_id"])


def test_only_a_network_chart_has_a_layout(client: TestClient, shared: int) -> None:
    bar = _make(client, "create_chart", {"title": "Sales", "definition": SALES}, ADA, shared)
    flow = _make(
        client,
        "create_diagram",
        {"title": "Flow", "source": "graph TD\nA-->B"},
        ADA,
        shared,
    )
    for fid in (bar, flow, 999_999):
        assert client.get(_url(fid)).status_code == 404, fid
        assert client.put(_url(fid), json=ADA_LAYOUT).status_code == 404, fid
        assert client.delete(_url(fid)).status_code == 404, fid
    view = client.get(f"/charts/api/{bar}").json()
    assert "layout" not in view and view.get("arrangeable") is not True


def test_only_the_charts_own_nodes_are_kept(client: TestClient, network: int) -> None:
    body = {
        "locked": True,
        "positions": {"Ada": [0.5, 0.5], "Somebody else": [0.1, 0.1]},
    }
    got = client.put(_url(network), json=body)
    assert got.json() == {"layout": {"locked": True, "positions": {"Ada": [0.5, 0.5]}}}


@pytest.mark.parametrize(
    "body",
    [
        {"locked": "yes"},
        {"locked": True, "positions": {"Ada": [2, 0]}},
        {"locked": True, "positions": {"Ada": [0.5]}},
        {"locked": True, "positions": {"Ada": [0.5, "x"]}},
        {
            "locked": True,
            "positions": {f"n{i}": [0.5, 0.5] for i in range(MAX_NODES + 1)},
        },
        {"locked": True, "extra": 1},
        [1, 2],
    ],
)
def test_a_bad_layout_is_refused(client: TestClient, network: int, body: Any) -> None:
    got = client.put(_url(network), json=body)
    assert got.status_code == 400, got.text
    assert client.get(_url(network)).json() == {"layout": None}


def test_not_json_and_too_large_are_refused(client: TestClient, network: int) -> None:
    got = client.put(
        _url(network),
        content=b"{not json",
        headers={"Content-Type": "application/json"},
    )
    assert got.status_code == 400
    big = json.dumps({"locked": True, "positions": {}, "pad": "x" * MAX_BODY_BYTES}).encode()
    got = client.put(_url(network), content=big, headers={"Content-Type": "application/json"})
    assert got.status_code == 413
    assert client.get(_url(network)).json() == {"layout": None}


def test_csrf_is_required(client: TestClient, network: int) -> None:
    token = client.headers.pop(CSRF_HEADER)
    try:
        assert client.put(_url(network), json=ADA_LAYOUT).status_code == 403
        assert client.delete(_url(network)).status_code == 403
    finally:
        client.headers[CSRF_HEADER] = token
    assert client.get(_url(network)).json() == {"layout": None}
