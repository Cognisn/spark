"""A synthetic KVASIR-shaped MCP server for the live tables and buttons suite (test only).

    python -I kvasir_synthetic.py            # 127.0.0.1:8766, links on that origin
    KVASIR_SYNTHETIC_PORT=22270 python -I kvasir_synthetic.py

It offers the tools a document review and coding table uses, shaped as KVASIR's are:
a search whose results carry document ids, titles, dates and tags; a tag read; a tag
write that replaces a document's whole set (as KVASIR's ``update_document_tags``); a
write that adds tags to several documents; the native binary and a PDF rendition job,
each answering a link on this server's own origin (so SPARK's fetch guard lets the
preview fetch it); a metadata read; and a destructive delete. Some tools carry MCP
hints (``readOnlyHint``, ``destructiveHint``) and some carry none (:data:`HINTS`), so
the suite sees both.

Everything it serves is synthetic and held in memory: invented documents by authors at
``example.com`` and ``example.org``, made when the process starts. It reads no file
and calls nothing. Plain routes beside the MCP endpoint serve the documents
(``/files/<id>/native`` and ``/files/<id>/pdf``) and let the suite act on the library
directly, as someone working in KVASIR itself would (``POST /_synthetic/tags/<id>``),
read which tools were called (``GET /_synthetic/calls``) and put the library back as it
started (``POST /_synthetic/reset``), so the server keeps running, and SPARK keeps its
MCP session, from one run of the suite to the next.

In the server-mode stack it runs from the SPARK image (which carries the ``mcp`` SDK)
in web's network namespace, so web reaches it on loopback (conduit allows plain http
only there); in personal mode it runs on the host. It imports nothing from the
repository, so it runs as a single file.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

HOST: Final = "127.0.0.1"
PORT: Final = int(os.environ.get("KVASIR_SYNTHETIC_PORT", "8766"))
NAME: Final = "kvasir-synthetic"

#: Each tool's MCP hints, or None for a tool that gives none.
HINTS: Final[dict[str, dict[str, bool] | None]] = {
    "search_documents": {"readOnlyHint": True},
    "get_document_tags": {"readOnlyHint": True},
    "get_document_metadata": {"readOnlyHint": True},
    "update_document_tags": {"readOnlyHint": False, "destructiveHint": False},
    "tag_documents": {"readOnlyHint": False, "destructiveHint": False},
    "delete_document": {"readOnlyHint": False, "destructiveHint": True},
    "get_document_binary": None,
    "render_documents": None,
    "get_render_job": None,
}

#: How many status reads a rendition job answers ``running`` before it is ready.
RENDER_STEPS: Final = 1


def _document(
    number: int,
    title: str,
    date: str,
    sent: str,
    author: str,
    pages: int,
    score: float,
    privileged: bool,
    tags: list[str],
) -> dict[str, Any]:
    return {
        "document_id": f"DOC-{number:03d}",
        "title": title,
        "tags": tags,
        "score": score,
        "privileged": privileged,
        "metadata": {"date": date, "sent": sent, "author": author, "pages": pages},
    }


#: The library as it starts: twelve invented documents, four with titles that a
#: spreadsheet would read as a formula.
DOCUMENTS: Final[tuple[dict[str, Any], ...]] = (
    _document(
        1,
        "Supplier agreement with Example Pty Ltd",
        "2026-03-02",
        "2026-03-02T09:15:00Z",
        "ana@example.com",
        14,
        92.5,
        False,
        ["contract"],
    ),
    _document(
        2,
        "Supplier pricing schedule",
        "2026-03-09",
        "2026-03-09T23:40:00Z",
        "ben@example.org",
        6,
        81.0,
        False,
        [],
    ),
    _document(
        3,
        "Board minutes on the supplier dispute",
        "2026-04-17",
        "2026-04-17T05:05:00Z",
        "cleo@example.com",
        22,
        77.25,
        True,
        ["minutes"],
    ),
    _document(
        4,
        "Legal advice on termination",
        "2026-05-01",
        "2026-05-01T11:00:00Z",
        "dev@example.org",
        9,
        88.0,
        True,
        ["advice"],
    ),
    _document(
        5,
        "Warehouse inspection report",
        "2025-11-20",
        "2025-11-20T02:30:00Z",
        "eli@example.com",
        31,
        40.5,
        False,
        [],
    ),
    _document(
        6,
        "Supplier invoice 1042",
        "2026-02-14",
        "2026-02-14T16:45:00Z",
        "fay@example.org",
        2,
        65.0,
        False,
        ["invoice"],
    ),
    _document(
        7,
        "Email thread about delivery delays",
        "2026-06-30",
        "2026-06-30T08:00:00Z",
        "gus@example.com",
        4,
        58.75,
        False,
        [],
    ),
    _document(
        8,
        "Insurance certificate",
        "2025-08-01",
        "2025-08-01T00:00:00Z",
        "hal@example.org",
        3,
        12.0,
        False,
        [],
    ),
    _document(
        9,
        '=HYPERLINK("http://example.com","open me")',
        "2026-07-04",
        "2026-07-04T12:00:00Z",
        "ivy@example.com",
        1,
        5.0,
        False,
        [],
    ),
    _document(
        10,
        "+61 2 5550 0100 call notes",
        "2026-07-05",
        "2026-07-05T12:00:00Z",
        "jo@example.org",
        1,
        6.0,
        False,
        [],
    ),
    _document(
        11,
        "-2+3 budget variance",
        "2026-07-06",
        "2026-07-06T12:00:00Z",
        "kai@example.com",
        1,
        7.0,
        False,
        [],
    ),
    _document(
        12,
        "@SUM(1,2) spreadsheet export",
        "2026-07-07",
        "2026-07-07T12:00:00Z",
        "lee@example.org",
        1,
        8.0,
        False,
        [],
    ),
)

#: A minimal one-page PDF (synthetic text only).
PDF_TEMPLATE: Final = (
    "%PDF-1.4\n"
    "1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    "2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    "3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 144]/Contents 4 0 R"
    "/Resources<</Font<</F1 5 0 R>>>>>>endobj\n"
    "4 0 obj<</Length {length}>>stream\n{stream}\nendstream endobj\n"
    "5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\n"
    "trailer<</Root 1 0 R>>\n%%EOF\n"
)


def pdf_for(document_id: str) -> bytes:
    stream = f"BT /F1 12 Tf 20 100 Td (Synthetic rendition of {document_id}) Tj ET"
    return PDF_TEMPLATE.format(length=len(stream), stream=stream).encode("ascii")


@dataclass
class Job:
    document_ids: list[str]
    reads: int = 0


@dataclass
class Library:
    """The synthetic library: documents, tags, rendition jobs and a log of tool calls."""

    public: str
    documents: dict[str, dict[str, Any]] = field(default_factory=dict)
    jobs: dict[str, Job] = field(default_factory=dict)
    calls: list[dict[str, Any]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self.public = self.public.rstrip("/")
        if not self.documents:
            self.documents = {d["document_id"]: json.loads(json.dumps(d)) for d in DOCUMENTS}

    # -- the record ---------------------------------------------------------------------

    def _called(self, tool: str, **arguments: Any) -> None:
        with self.lock:
            self.calls.append({"tool": tool, "arguments": arguments})

    def _get(self, document_id: str) -> dict[str, Any]:
        found = self.documents.get(document_id)
        if found is None:
            raise ValueError(f"No document {document_id} in this library.")
        return found

    # -- the tools ----------------------------------------------------------------------

    def search_documents(self, query: str, limit: int = 50) -> str:
        """Documents whose title holds every word of ``query`` (``*`` for all); a query
        ``bulk:N`` makes N synthetic results, for tables at their size limits."""
        self._called("search_documents", query=query, limit=limit)
        if query.startswith("bulk:"):
            count = int(query.split(":", 1)[1])
            results = [
                {
                    "document_id": f"BULK-{n:04d}",
                    "title": f"Bulk synthetic document {n}",
                    "tags": [],
                    "score": float(n % 100),
                    "privileged": n % 2 == 0,
                    "metadata": {
                        "date": "2026-01-01",
                        "sent": "2026-01-01T00:00:00Z",
                        "author": "bulk@example.com",
                        "pages": n,
                    },
                }
                for n in range(1, count + 1)
            ]
        else:
            words = [w for w in query.lower().split() if w != "*"]
            with self.lock:
                every = [json.loads(json.dumps(d)) for d in self.documents.values()]
            results = [d for d in every if all(w in d["title"].lower() for w in words)]
        return json.dumps({"total": len(results), "results": results[: max(0, limit)]})

    def get_document_tags(self, document_id: str) -> str:
        self._called("get_document_tags", document_id=document_id)
        with self.lock:
            tags = list(self._get(document_id)["tags"])
        return json.dumps({"document_id": document_id, "tags": tags})

    def get_document_metadata(self, document_id: str) -> str:
        self._called("get_document_metadata", document_id=document_id)
        with self.lock:
            doc = self._get(document_id)
            return json.dumps(
                {"document_id": document_id, "title": doc["title"], **doc["metadata"]}
            )

    def update_document_tags(self, document_id: str, tags: list[str]) -> str:
        """Replace the document's whole tag set (KVASIR's update_document_tags)."""
        self._called("update_document_tags", document_id=document_id, tags=list(tags))
        with self.lock:
            self._get(document_id)["tags"] = [str(t) for t in tags]
        return json.dumps({"document_id": document_id, "tags": [str(t) for t in tags]})

    def tag_documents(self, document_ids: list[str], tags: list[str]) -> str:
        """Add ``tags`` to each document's set."""
        self._called("tag_documents", document_ids=list(document_ids), tags=list(tags))
        with self.lock:
            docs = [self._get(d) for d in document_ids]
            for doc in docs:
                doc["tags"] = doc["tags"] + [t for t in tags if t not in doc["tags"]]
        return json.dumps({"updated": len(docs), "tags": list(tags)})

    def delete_document(self, document_id: str) -> str:
        self._called("delete_document", document_id=document_id)
        with self.lock:
            self._get(document_id)
            del self.documents[document_id]
        return json.dumps({"deleted": document_id})

    def get_document_binary(self, document_id: str) -> str:
        self._called("get_document_binary", document_id=document_id)
        with self.lock:
            doc = self._get(document_id)
        return json.dumps(
            {
                "document_id": document_id,
                "filename": f"{document_id}.txt",
                "media_type": "text/plain",
                "title": doc["title"],
                "url": f"{self.public}/files/{document_id}/native",
            }
        )

    def render_documents(self, document_ids: list[str]) -> str:
        self._called("render_documents", document_ids=list(document_ids))
        with self.lock:
            for doc in document_ids:
                self._get(doc)
            job_id = f"job-{len(self.jobs) + 1}"
            self.jobs[job_id] = Job(list(document_ids))
        return json.dumps({"job_id": job_id, "status": "queued", "count": len(document_ids)})

    def get_render_job(self, job_id: str) -> str:
        """``running`` with progress for the first :data:`RENDER_STEPS` reads, then
        ``ready`` with the first document's PDF link."""
        self._called("get_render_job", job_id=job_id)
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise ValueError(f"No render job {job_id}.")
            job.reads += 1
            reads = job.reads
        if reads <= RENDER_STEPS:
            progress = round(reads / (RENDER_STEPS + 1), 2)
            return json.dumps({"job_id": job_id, "status": "running", "progress": progress})
        return json.dumps(
            {
                "job_id": job_id,
                "status": "ready",
                "progress": 1.0,
                "url": f"{self.public}/files/{job.document_ids[0]}/pdf",
            }
        )

    # -- direct changes (as someone working in KVASIR itself) ---------------------------

    def reset(self) -> None:
        """The library as it started, with no jobs and an empty call log."""
        with self.lock:
            self.documents = {d["document_id"]: json.loads(json.dumps(d)) for d in DOCUMENTS}
            self.jobs.clear()
            self.calls.clear()

    def set_tags(self, document_id: str, tags: list[str]) -> None:
        with self.lock:
            self._get(document_id)["tags"] = [str(t) for t in tags]


def _annotations(name: str) -> ToolAnnotations | None:
    hints = HINTS[name]
    return ToolAnnotations.model_validate(hints) if hints is not None else None


def build_server(library: Library) -> MCPServer:
    """The MCP server over ``library``: its tools, then its plain routes."""
    server = MCPServer(NAME)

    @server.tool(annotations=_annotations("search_documents"))
    def search_documents(query: str, limit: int = 50) -> str:
        """Search the library. Results carry document_id, title, tags, score, privileged
        and metadata (date, sent, author, pages)."""
        return library.search_documents(query, limit)

    @server.tool(annotations=_annotations("get_document_tags"))
    def get_document_tags(document_id: str) -> str:
        """Get tags for a specific document."""
        return library.get_document_tags(document_id)

    @server.tool(annotations=_annotations("get_document_metadata"))
    def get_document_metadata(document_id: str) -> str:
        """Get a document's metadata."""
        return library.get_document_metadata(document_id)

    @server.tool(annotations=_annotations("update_document_tags"))
    def update_document_tags(document_id: str, tags: list[str]) -> str:
        """Update tags for a document: the tags given replace the whole set."""
        return library.update_document_tags(document_id, tags)

    @server.tool(annotations=_annotations("tag_documents"))
    def tag_documents(document_ids: list[str], tags: list[str]) -> str:
        """Add tags to several documents."""
        return library.tag_documents(document_ids, tags)

    @server.tool(annotations=_annotations("delete_document"))
    def delete_document(document_id: str) -> str:
        """Delete a document from the library."""
        return library.delete_document(document_id)

    @server.tool(annotations=_annotations("get_document_binary"))
    def get_document_binary(document_id: str) -> str:
        """Retrieve the original document binary: a link to it."""
        return library.get_document_binary(document_id)

    @server.tool(annotations=_annotations("render_documents"))
    def render_documents(document_ids: list[str]) -> str:
        """Render documents as PDF: answers a job id."""
        return library.render_documents(document_ids)

    @server.tool(annotations=_annotations("get_render_job"))
    def get_render_job(job_id: str) -> str:
        """Render job progress; when ready, the PDF's link."""
        return library.get_render_job(job_id)

    async def document_file(request: Request) -> Response:
        document_id = str(request.path_params["document_id"])
        form = str(request.path_params["form"])
        with library.lock:
            doc = library.documents.get(document_id)
        if doc is None or form not in ("native", "pdf"):
            return Response("not found", status_code=404, media_type="text/plain")
        if form == "pdf":
            return Response(
                pdf_for(document_id),
                media_type="application/pdf",
                headers={"Content-Disposition": f'inline; filename="{document_id}.pdf"'},
            )
        body = f"{document_id}\n{doc['title']}\nSynthetic native text for the live suite.\n"
        return Response(
            body,
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'inline; filename="{document_id}.txt"'},
        )

    async def set_tags(request: Request) -> Response:
        body: Any = await request.json()
        tags = body.get("tags") if isinstance(body, Mapping) else None
        if not isinstance(tags, list):
            return JSONResponse({"error": "tags must be a list"}, status_code=400)
        try:
            library.set_tags(str(request.path_params["document_id"]), [str(t) for t in tags])
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        return JSONResponse({"ok": True})

    async def reset(request: Request) -> Response:
        library.reset()
        return JSONResponse({"ok": True})

    async def calls(request: Request) -> Response:
        with library.lock:
            return JSONResponse(list(library.calls))

    # Registered by call: the SDK's route decorator is untyped.
    server.custom_route("/files/{document_id}/{form}", methods=["GET"])(document_file)
    server.custom_route("/_synthetic/tags/{document_id}", methods=["POST"])(set_tags)
    server.custom_route("/_synthetic/reset", methods=["POST"])(reset)
    server.custom_route("/_synthetic/calls", methods=["GET"])(calls)
    return server


def build_app(library: Library) -> Starlette:
    app: Starlette = build_server(library).streamable_http_app(host=HOST)
    return app


def main() -> None:
    import uvicorn

    public = os.environ.get("KVASIR_SYNTHETIC_PUBLIC", f"http://{HOST}:{PORT}")
    app = build_app(Library(public))
    started = time.strftime("%H:%M:%S")
    print(f"{NAME} on {HOST}:{PORT} from {started}", flush=True)
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
