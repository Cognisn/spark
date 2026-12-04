"""Canned prompts in personal mode (SC13, SC14), on SQLite.

The one local user has My Canned Prompts and System (the shipped examples, which the
local user manages, holding every permission), and nothing is shared: the sharing and
transfer routes answer 404. Writes need the session's CSRF token.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from spark.web.security import CSRF_HEADER
from spark.web.server import create_app
from tests.db_helpers import app_client
from tests.web_helpers import sign_in

API = "/api/canned-prompts"


def _settings_get(key: str, default: object = None, *, cast: type | None = None) -> object:
    return {"interface.session_timeout_minutes": 60}.get(key, default)


@pytest.fixture()
def client(sqlite_settings: Any) -> Iterator[TestClient]:
    ctx = MagicMock()
    ctx.settings.get = _settings_get
    app = create_app(ctx, first_run=False)
    with app_client(app, sqlite_settings) as test_client:
        app.state.user_guid = "local-user"
        sign_in(test_client)
        yield test_client


def test_signed_out_is_refused(sqlite_settings: Any) -> None:
    ctx = MagicMock()
    ctx.settings.get = _settings_get
    app = create_app(ctx, first_run=False)
    with app_client(app, sqlite_settings) as test_client:
        app.state.user_guid = "local-user"
        # Personal mode sends a signed-out browser to the sign-in page.
        for resp in (
            test_client.get(API, follow_redirects=False),
            test_client.get("/canned-prompts", follow_redirects=False),
            test_client.post(API, json={"title": "t", "instructions": "x"}, follow_redirects=False),
        ):
            assert resp.status_code in (303, 403), resp.status_code
            assert "Examples" not in resp.text


def test_the_list_has_system_and_mine_only(client: TestClient) -> None:
    body = client.get(API).json()
    assert body["server"] is False and body["sharing"] is False
    assert body["can_manage_system"] is True
    assert body["shared"] is None
    (examples,) = body["system"]["folders"]
    assert examples["name"] == "Examples" and len(examples["prompts"]) == 3
    assert all(p["can_edit"] and p["can_manage"] for p in examples["prompts"])
    assert body["mine"] == {"folders": [], "prompts": []}


def test_own_prompts_and_folders(client: TestClient) -> None:
    folder = client.post(f"{API}/folders", json={"name": "Drafts"}).json()["id"]
    made = client.post(
        API,
        json={
            "title": "Weekly summary",
            "instructions": "Summarise.",
            "folder_id": folder,
        },
    )
    assert made.status_code == 200, made.text
    prompt_id = made.json()["id"]
    assert client.patch(f"{API}/{prompt_id}", json={"title": "Weekly"}).status_code == 200
    (drafts,) = client.get(API).json()["mine"]["folders"]
    assert [(p["id"], p["title"]) for p in drafts["prompts"]] == [(prompt_id, "Weekly")]
    assert "shared" not in drafts["prompts"][0]
    assert client.delete(f"{API}/{prompt_id}").status_code == 200
    assert client.delete(f"{API}/folders/{folder}").status_code == 200


def test_the_local_user_manages_system(client: TestClient) -> None:
    made = client.post(API, json={"title": "House", "instructions": "x", "system": True})
    assert made.status_code == 200
    system = client.get(API).json()["system"]
    assert made.json()["id"] in {p["id"] for p in system["prompts"]}


def test_nothing_is_shared_or_transferred(client: TestClient) -> None:
    prompt_id = client.post(API, json={"title": "t", "instructions": "x"}).json()["id"]
    assert client.get(f"{API}/{prompt_id}/shares").status_code == 404
    assert (
        client.post(
            f"{API}/{prompt_id}/share", json={"everyone": True, "role": "reader"}
        ).status_code
        == 404
    )
    assert client.post(f"{API}/{prompt_id}/unshare", json={"everyone": True}).status_code == 404
    assert (
        client.post(f"{API}/{prompt_id}/transfer", json={"user_id": "someone"}).status_code == 404
    )


def test_writes_need_the_csrf_token(client: TestClient) -> None:
    token = client.headers.pop(CSRF_HEADER)
    try:
        assert client.post(API, json={"title": "t", "instructions": "x"}).status_code == 403
    finally:
        client.headers[CSRF_HEADER] = token
    assert client.get(API).json()["mine"]["prompts"] == []


def test_bad_input_answers_400(client: TestClient) -> None:
    assert client.post(API, json={"title": "", "instructions": "x"}).status_code == 400
    assert (
        client.post(API, json={"title": "t", "instructions": "x", "folder_id": "a"}).status_code
        == 400
    )
    assert (
        client.post(
            API, content=b"not json", headers={"Content-Type": "application/json"}
        ).status_code
        == 400
    )
    too_long = client.post(API, json={"title": "t", "instructions": "x" * 20001})
    assert too_long.status_code == 400 and "20,000" in too_long.json()["error"]


def test_the_page_and_the_navigation(client: TestClient) -> None:
    page = client.get("/canned-prompts")
    assert page.status_code == 200 and "My Canned Prompts" in page.text
    assert 'href="/canned-prompts"' in page.text
