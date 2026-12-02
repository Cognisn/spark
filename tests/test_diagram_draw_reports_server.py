"""Server mode: diagram drawing failures reach the model (PostgreSQL, warden).

Ada owns a conversation shared with Cora (contributor) and Vic (viewer); Sam is a
stranger. The stub model draws a diagram at Ada's first turn. Vic's page reports that
it could not be drawn; the next turn (Cora's) tells the model once, and the turn after
does not. Sam's report, and one naming his own conversation, answer 404 and change
nothing.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest
from conduit import ModelRequest
from conduit.providers.stub import StubToolCall, StubTurn
from fastapi.testclient import TestClient

from spark.charts import draw_reports
from tests.test_conversation_sharing_web import (  # noqa: F401 - fixtures used by name
    Person,
    install_runtime,
    new_conversation,
    people,
    person,
    share,
)
from tests.test_diagram_draw_reports import ERROR, FLOW, _lines
from tests.test_user_scoping_web import client, host, server_db  # noqa: F401

pytestmark = pytest.mark.postgres


@pytest.fixture(autouse=True)
def _fresh() -> Iterator[None]:
    draw_reports.reset()
    yield
    draw_reports.reset()


class DiagramScript:
    """The first turn draws a diagram; every turn after answers with text. Keeps requests."""

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []
        self.lock = threading.Lock()

    def __call__(self, request: ModelRequest, index: int) -> StubTurn:
        with self.lock:
            self.requests.append(request)
            first = index == 0
        if first:
            return StubTurn(
                tool_calls=(
                    StubToolCall(
                        name="create_diagram",
                        input={"title": "Release flow", "source": FLOW},
                        id="call-1",
                    ),
                )
            )
        return StubTurn(text="Here it is.")


@pytest.fixture
def script(client: TestClient) -> DiagramScript:  # noqa: F811
    drawn = DiagramScript()
    install_runtime(client.app, drawn, ("user", "power_user", "auditor", "administrator"))  # type: ignore[arg-type]
    return drawn


class TestServer:
    @pytest.fixture
    def setup(
        self,
        client: TestClient,  # noqa: F811
        script: DiagramScript,
        people: dict[str, Person],  # noqa: F811
    ) -> tuple[dict[str, Person], int, int]:
        cid = new_conversation(people["ada"])
        assert share(people["ada"], cid, people["cora"], "contributor").json()["status"] == "added"
        assert share(people["ada"], cid, people["vic"], "viewer").json()["status"] == "added"
        sent = people["ada"].browser.post(f"/chat/{cid}/api/send", json={"message": "Draw it"})
        assert sent.status_code == 200, sent.text
        rows = client.app.state.sync_db.fetch_all(  # type: ignore[attr-defined]
            "SELECT id FROM user_files WHERE conversation_id = ? AND kind = 'diagram'",
            (cid,),
        )
        assert len(rows) == 1
        return people, cid, int(rows[0]["id"])

    def test_a_viewer_reports_and_the_next_turn_tells_the_model_once(
        self, setup: tuple[dict[str, Person], int, int], script: DiagramScript
    ) -> None:
        people_, cid, fid = setup
        body = {"conversation_id": cid, "status": "failed", "error": ERROR}
        got = people_["vic"].browser.post(f"/charts/api/{fid}/drawn", json=body)
        assert got.status_code == 204, got.text
        before = len(script.requests)
        sent = people_["cora"].browser.post(f"/chat/{cid}/api/send", json={"message": "Again"})
        assert sent.status_code == 200, sent.text
        sent = people_["ada"].browser.post(f"/chat/{cid}/api/send", json={"message": "Next"})
        assert sent.status_code == 200, sent.text
        told = [_lines(r) for r in script.requests[before:]]
        assert told[0] == [
            f"Diagram file {fid} (Release flow) could not be drawn in the browser: {ERROR}. "
            "Fix the Mermaid source (see the mermaid-diagrams skill) and call create_diagram "
            "again."
        ]
        assert all(lines == [] for lines in told[1:])

    def test_a_stranger_or_another_conversation_is_refused(
        self, setup: tuple[dict[str, Person], int, int]
    ) -> None:
        people_, cid, fid = setup
        body = {"conversation_id": cid, "status": "failed", "error": ERROR}
        assert people_["sam"].browser.post(f"/charts/api/{fid}/drawn", json=body).status_code == 404
        mine = new_conversation(people_["sam"], "Sam's")
        other = {**body, "conversation_id": mine}
        assert (
            people_["sam"].browser.post(f"/charts/api/{fid}/drawn", json=other).status_code == 404
        )
        assert draw_reports.outcome(cid, fid) is None
        assert draw_reports.outcome(mine, fid) is None
