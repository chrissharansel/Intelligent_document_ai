"""Search and document endpoints (list, details, preview, pages, download)."""
from __future__ import annotations

import re
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response, StreamingResponse

from app.api.deps import client_ip, get_container, get_current_user
from app.core.container import Container
from app.core.exceptions import NotFoundError
from app.core.perf import timed
from app.core.security import CurrentUser
from app.schemas.requests import SearchRequest
from app.services.download_service import content_disposition
from app.services.search_service import SearchFilters

router = APIRouter()

PUBLIC_DOC_FIELDS = ("document_id", "source_document_id", "document_name", "document_title", "document_description",
                     "document_type", "file_extension", "mime_type", "file_size", "department", "category", "version",
                     "revision", "ingestion_status", "processing_status", "total_chunks", "total_pages",
                     "embedding_model", "embedding_dimension", "ocr_used", "created_date", "updated_date",
                     "last_ingested_date", "source_modified_date", "error_message", "retry_count", "metadata",
                     "uvs_only")


def public_doc(doc: dict) -> dict:
    """Destination row without internal fields (no hashes, source keys or BLOB references)."""
    return {k: doc.get(k) for k in PUBLIC_DOC_FIELDS}


def _authorized_doc(c: Container, document_id: int, user: CurrentUser) -> dict:
    return c.downloads.authorize(document_id, user)


# --------------------------------------------------------------------------- search
@router.post("/search", tags=["search"])
async def search(body: SearchRequest, c: Container = Depends(get_container),
                 user: CurrentUser = Depends(get_current_user)):
    filters = SearchFilters(document_type=body.document_type, department=body.department, category=body.category,
                            file_extension=body.file_extension, modified_from=body.modified_from,
                            modified_to=body.modified_to)
    t0 = time.time()
    result = await run_in_threadpool(c.search.search_documents, body.query, filters, user,
                                     body.top_k or c.settings.search_top_k)
    fdict = {k: v for k, v in body.model_dump(exclude={"query", "top_k"}).items() if v}
    c.repos.history.add(user.user_id, body.query, result["interpretation"]["expanded_query"], fdict or None,
                        result["total"], int((time.time() - t0) * 1000))
    return result


@router.get("/search/suggestions", tags=["search"])
def suggestions(q: str = Query("", max_length=200), c: Container = Depends(get_container),
                user: CurrentUser = Depends(get_current_user)):
    items = c.search.suggestions(q)
    items += [{"text": t, "type": "popular", "detail": None} for t in c.repos.history.popular(q or None, 5)]
    if not q:
        items += [{"text": t, "type": "example", "detail": None} for t in
                  ("How to monitor long-running scheduled jobs", "ESS", "API integration steps",
                   "Purchase order approval")]
    seen, out = set(), []
    for i in items:
        if i["text"].lower() not in seen:
            seen.add(i["text"].lower())
            out.append(i)
    return out[:10]


@router.get("/search/history", tags=["search"])
def history(limit: int = Query(20, ge=1, le=100), c: Container = Depends(get_container),
            user: CurrentUser = Depends(get_current_user)):
    return c.repos.history.for_user(user.user_id, limit)


# --------------------------------------------------------------------------- documents
@router.get("/documents", tags=["documents"])
def list_documents(search: str | None = Query(None, max_length=200), document_type: str | None = None,
                   department: str | None = None, category: str | None = None, status: str | None = None,
                   offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=200), order: str = "updated",
                   ids: list[int] | None = Query(None, max_length=200),
                   c: Container = Depends(get_container), user: CurrentUser = Depends(get_current_user)):
    allowed = None if user.is_admin or user.departments is None else user.departments
    if ids:
        # Optional: fetch specific documents (e.g. a chat session's documents) by ID in one call.
        found = c.documents.get_many(ids)
        rows = [found[i] for i in ids if i in found and user.can_access_department(found[i].get("department"))]
        return {"items": [public_doc(r) for r in rows], "total": len(rows), "offset": 0, "limit": len(rows)}
    with timed("documents.list", offset=offset, limit=limit):
        rows, total = c.documents.list(search=search, document_type=document_type, department=department,
                                       category=category, status=status, allowed_departments=allowed,
                                       offset=offset, limit=limit, order=order)
    return {"items": [public_doc(r) for r in rows], "total": total, "offset": offset, "limit": limit}


@router.get("/documents/facets", tags=["documents"])
def facets(c: Container = Depends(get_container), _: CurrentUser = Depends(get_current_user)):
    # Distinct values change only when documents are ingested: cached (facets_cache_seconds).
    with timed("documents.facets"):
        return c.caches.facets.get_or_compute("facets", lambda: {
            k: c.documents.distinct(k) for k in ("document_type", "department", "category", "file_extension")})


@router.get("/documents/{document_id}", tags=["documents"])
def get_document(document_id: int, request: Request, c: Container = Depends(get_container),
                 user: CurrentUser = Depends(get_current_user)):
    doc = _authorized_doc(c, document_id, user)
    terms, _ = c.repos.terms.list(document_id=document_id, limit=200)
    c.repos.access.log(document_id, "VIEW", user.user_id, user.username, client_ip(request))
    out = public_doc(doc)
    out["terms"] = [{"term_id": t["term_id"], "original_term": t["original_term"], "expanded_term": t["expanded_term"],
                     "status": t["status"], "confidence": t["confidence"]} for t in terms]
    # Distinct section headings only (no chunk text is read for the document header).
    with timed("document.sections"):
        if hasattr(c.documents, "section_headings"):
            out["sections"] = c.documents.section_headings(document_id, 200)
        else:
            out["sections"] = list(dict.fromkeys(ch["section_heading"] for ch in c.documents.get_chunks(document_id)
                                                 if ch.get("section_heading")))[:200]
    return out


@router.get("/documents/{document_id}/preview", tags=["documents"])
async def preview(document_id: int, request: Request, c: Container = Depends(get_container),
                  user: CurrentUser = Depends(get_current_user)):
    doc = _authorized_doc(c, document_id, user)
    try:
        result = await run_in_threadpool(c.viewer.preview, doc)
    except NotFoundError:
        raise
    except Exception as exc:  # noqa: BLE001 - fall back to the extracted text
        result = {"document_id": document_id, "document_name": doc["document_name"],
                  "file_extension": doc.get("file_extension"), **c.viewer._from_chunks(doc),
                  "warning": f"Original preview unavailable ({type(exc).__name__}); showing extracted text"}
    c.repos.access.log(document_id, "PREVIEW", user.user_id, user.username, client_ip(request))
    return result


@router.get("/documents/{document_id}/pages/{page_number}", tags=["documents"])
def page(document_id: int, page_number: int, c: Container = Depends(get_container),
         user: CurrentUser = Depends(get_current_user)):
    doc = _authorized_doc(c, document_id, user)
    chunks = c.documents.get_chunks(document_id, page_number)
    if not chunks and doc.get("total_pages") and page_number > doc["total_pages"]:
        raise HTTPException(404, "Page not found")
    return {"document_id": document_id, "page_number": page_number, "total_pages": doc.get("total_pages"),
            "chunks": [{"chunk_id": ch["chunk_id"], "chunk_index": ch["chunk_index"],
                        "section_heading": ch.get("section_heading"), "text": ch["chunk_text"]} for ch in chunks]}


_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _parse_range(header: str | None) -> tuple[int, int | None] | None:
    """Single byte range -> (start, end_inclusive or None). Suffix ranges return (-n, None)."""
    if not header:
        return None
    m = _RANGE_RE.match(header.strip())
    if not m or (not m.group(1) and not m.group(2)):
        return None
    if not m.group(1):
        return -int(m.group(2)), None
    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) else None
    if end is not None and end < start:
        return None
    return start, end


@router.get("/documents/{document_id}/download", tags=["documents"])
def download(document_id: int, request: Request, inline: bool = False, c: Container = Depends(get_container),
             user: CurrentUser = Depends(get_current_user)):
    doc = _authorized_doc(c, document_id, user)
    rng = _parse_range(request.headers.get("range"))
    if rng and rng[0] < 0:                       # suffix range needs the size first: use the known size
        size_known = int(doc.get("file_size") or 0)
        rng = (max(0, size_known + rng[0]), None) if size_known else None
    start = rng[0] if rng else 0
    length = (rng[1] - rng[0] + 1) if rng and rng[1] is not None else None
    total: dict = {}
    with timed("document.download.open", ranged=bool(rng)):
        stream, media, filename = c.downloads.open(doc, start=start, length=length,
                                                   size_hook=lambda n: total.setdefault("size", n))
        try:
            first = next(stream)            # surfaces "not found" / DB errors before headers are sent
        except StopIteration:
            first = b""
    size = total.get("size")

    def body():
        yield first
        yield from stream

    headers = {"Content-Disposition": content_disposition(filename, inline), "Cache-Control": "private, no-store",
               "X-Content-Type-Options": "nosniff", "Accept-Ranges": "bytes"}
    if doc.get("file_size"):
        headers["X-Original-Size"] = str(doc["file_size"])
    if rng and size is not None:
        if start >= size:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        end = size - 1 if length is None else min(size - 1, start + length - 1)
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        headers["Content-Length"] = str(end - start + 1)
        # Range requests come from the PDF viewer while reading one file: log the first one only.
        if start == 0:
            c.repos.access.log(document_id, "PREVIEW", user.user_id, user.username, client_ip(request))
        return StreamingResponse(body(), status_code=206, media_type=media, headers=headers)
    if size is not None:
        headers["Content-Length"] = str(size)
    c.repos.access.log(document_id, "PREVIEW" if inline else "DOWNLOAD", user.user_id, user.username,
                       client_ip(request))
    return StreamingResponse(body(), media_type=media, headers=headers)
