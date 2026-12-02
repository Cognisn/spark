"""The synthetic KVASIR-shaped MCP server, checked without a stack (the default suite runs it).

The live tables and buttons suite (``test_tables_buttons_live.py``) relies on this server
behaving as KVASIR's tools do: a search whose results carry ids, titles, dates and
tags; a tag read and a tag write that replaces the whole set; a native binary and a PDF
rendition job, each answering a link on the server's own origin; tool hints on some
tools and none on others. These checks call the tools and the routes in process.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from starlette.testclient import TestClient

from tests.live import kvasir_synthetic as ks


@pytest.fixture()
def library() -> ks.Library:
    return ks.Library("http://127.0.0.1:8766")


def _json(text: str) -> Any:
    return json.loads(text)


def test_the_search_returns_every_synthetic_document_with_ids_and_types(
    library: ks.Library,
) -> None:
    found = _json(library.search_documents("*"))
    results = found["results"]
    assert found["total"] == len(results) == len(ks.DOCUMENTS)
    first = results[0]
    assert set(first) >= {
        "document_id",
        "title",
        "tags",
        "score",
        "privileged",
        "metadata",
    }
    assert set(first["metadata"]) >= {"date", "sent", "author", "pages"}
    assert all(r["metadata"]["author"].endswith(("@example.com", "@example.org")) for r in results)


def test_the_search_matches_words_and_honours_its_limit(library: ks.Library) -> None:
    found = _json(library.search_documents("supplier", limit=2))
    assert found["total"] >= 2 and len(found["results"]) == 2
    assert all("supplier" in r["title"].lower() for r in found["results"])


def test_a_bulk_search_makes_that_many_synthetic_rows(library: ks.Library) -> None:
    found = _json(library.search_documents("bulk:501", limit=1000))
    assert found["total"] == 501 and len(found["results"]) == 501
    assert found["results"][500]["document_id"] == "BULK-0501"


def test_the_formula_titles_are_in_the_library(library: ks.Library) -> None:
    titles = {r["title"] for r in _json(library.search_documents("*"))["results"]}
    assert {t[0] for t in titles if t[0] in "=+-@"} == set("=+-@"), titles


def test_tags_are_read_and_replaced_whole(library: ks.Library) -> None:
    doc = ks.DOCUMENTS[0]["document_id"]
    before = _json(library.get_document_tags(doc))["tags"]
    library.update_document_tags(doc, ["relevant"])
    assert _json(library.get_document_tags(doc)) == {
        "document_id": doc,
        "tags": ["relevant"],
    }
    assert before != ["relevant"]


def test_tag_documents_adds_to_each_set(library: ks.Library) -> None:
    a, b = (d["document_id"] for d in ks.DOCUMENTS[:2])
    library.update_document_tags(a, ["x"])
    answer = _json(library.tag_documents([a, b], ["reviewed"]))
    assert answer == {"updated": 2, "tags": ["reviewed"]}
    assert _json(library.get_document_tags(a))["tags"] == ["x", "reviewed"]
    assert "reviewed" in _json(library.get_document_tags(b))["tags"]


def test_an_unknown_document_is_an_error(library: ks.Library) -> None:
    with pytest.raises(ValueError, match="No document"):
        library.get_document_tags("DOC-999")


def test_the_binary_and_the_rendition_answer_links_on_the_servers_origin(
    library: ks.Library,
) -> None:
    doc = ks.DOCUMENTS[1]["document_id"]
    native = _json(library.get_document_binary(doc))
    assert native["url"] == f"http://127.0.0.1:8766/files/{doc}/native"
    job = _json(library.render_documents([doc]))
    assert job["status"] == "queued" and job["job_id"].startswith("job-")
    first = _json(library.get_render_job(job["job_id"]))
    assert first["status"] == "running" and 0 < first["progress"] < 1
    assert "url" not in first
    second = _json(library.get_render_job(job["job_id"]))
    assert second == {
        "job_id": job["job_id"],
        "status": "ready",
        "progress": 1.0,
        "url": f"http://127.0.0.1:8766/files/{doc}/pdf",
    }


def test_the_tools_carry_hints_or_none_as_the_suite_expects() -> None:
    hinted = {name: hints for name, hints in ks.HINTS.items() if hints is not None}
    assert hinted["search_documents"] == {"readOnlyHint": True}
    assert hinted["update_document_tags"] == {
        "readOnlyHint": False,
        "destructiveHint": False,
    }
    assert hinted["delete_document"] == {"readOnlyHint": False, "destructiveHint": True}
    bare = {name for name, hints in ks.HINTS.items() if hints is None}
    assert bare == {"get_document_binary", "render_documents", "get_render_job"}


def test_the_server_lists_every_tool_with_its_hints() -> None:
    import asyncio

    server = ks.build_server(ks.Library("http://127.0.0.1:8766"))
    listed = {t.name: t for t in asyncio.run(server.list_tools())}
    assert set(listed) == set(ks.HINTS)
    for name, hints in ks.HINTS.items():
        annotations = listed[name].annotations
        if hints is None:
            assert annotations is None, name
        else:
            assert annotations is not None, name
            assert annotations.model_dump(by_alias=True, exclude_none=True) == hints, name


def test_the_routes_serve_documents_and_change_tags_directly() -> None:
    library = ks.Library("http://127.0.0.1:8766")
    app = ks.build_app(library)
    doc = ks.DOCUMENTS[2]["document_id"]
    with TestClient(app) as client:
        native = client.get(f"/files/{doc}/native")
        assert native.status_code == 200
        assert native.headers["content-type"].startswith("text/plain")
        assert doc in native.text
        pdf = client.get(f"/files/{doc}/pdf")
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")
        assert pdf.headers["content-type"] == "application/pdf"
        assert client.get("/files/DOC-999/pdf").status_code == 404
        changed = client.post(f"/_synthetic/tags/{doc}", json={"tags": ["elsewhere"]})
        assert changed.status_code == 200
        assert _json(library.get_document_tags(doc))["tags"] == ["elsewhere"]
        calls = client.get("/_synthetic/calls").json()
        assert calls == [{"tool": "get_document_tags", "arguments": {"document_id": doc}}]


def test_a_reset_puts_the_library_back_as_it_started() -> None:
    library = ks.Library("http://127.0.0.1:8766")
    doc = ks.DOCUMENTS[0]["document_id"]
    library.update_document_tags(doc, ["changed"])
    library.render_documents([doc])
    with TestClient(ks.build_app(library)) as client:
        assert client.post("/_synthetic/reset").json() == {"ok": True}
    assert _json(library.get_document_tags(doc))["tags"] == ks.DOCUMENTS[0]["tags"]
    assert library.jobs == {} and library.calls == [
        {"tool": "get_document_tags", "arguments": {"document_id": doc}}
    ]
