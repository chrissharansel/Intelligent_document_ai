"""Chat, ingestion and terminology endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool

from app.api.deps import client_ip, get_container, get_current_user, require_admin
from app.core.container import Container
from app.core.exceptions import NotFoundError, PermissionDeniedError
from app.core.security import CurrentUser
from app.schemas.requests import (ChatRequest, DocumentChatRequest, IngestionStartRequest, MultiDocumentChatRequest,
                                  TermCreate, TermUpdate)
from app.utils.text import normalize_term

router = APIRouter()


# --------------------------------------------------------------------------- chat
async def _chat(c: Container, user: CurrentUser, request: Request, question: str, doc_ids: list[int] | None,
                session_id: str | None):
    result = await run_in_threadpool(c.rag.chat, user, question, doc_ids, session_id)
    for d in (doc_ids or [])[:5]:
        c.repos.access.log(d, "CHAT", user.user_id, user.username, client_ip(request))
    return result


@router.post("/chat", tags=["chat"])
async def chat(body: ChatRequest, request: Request, c: Container = Depends(get_container),
               user: CurrentUser = Depends(get_current_user)):
    return await _chat(c, user, request, body.question, body.document_ids, body.session_id)


@router.post("/chat/document/{document_id}", tags=["chat"])
async def chat_document(document_id: int, body: DocumentChatRequest, request: Request,
                        c: Container = Depends(get_container), user: CurrentUser = Depends(get_current_user)):
    return await _chat(c, user, request, body.question, [document_id], body.session_id)


@router.post("/chat/multiple-documents", tags=["chat"])
async def chat_multi(body: MultiDocumentChatRequest, request: Request, c: Container = Depends(get_container),
                     user: CurrentUser = Depends(get_current_user)):
    return await _chat(c, user, request, body.question, list(dict.fromkeys(body.document_ids)), body.session_id)


def _own_session(c: Container, session_id: str, user: CurrentUser) -> dict:
    s = c.repos.chats.get_session(session_id)
    if s is None:
        raise NotFoundError("Chat session not found")
    if s["user_id"] != user.user_id:
        raise PermissionDeniedError("This chat session belongs to another user")
    return s


@router.get("/chat/sessions", tags=["chat"])
def sessions(c: Container = Depends(get_container), user: CurrentUser = Depends(get_current_user)):
    return c.repos.chats.list_sessions(user.user_id)


@router.get("/chat/history/{session_id}", tags=["chat"])
def chat_history(session_id: str, c: Container = Depends(get_container), user: CurrentUser = Depends(get_current_user)):
    s = _own_session(c, session_id, user)
    return {"session": s, "messages": c.repos.chats.messages(session_id)}


@router.delete("/chat/history/{session_id}", tags=["chat"])
def delete_history(session_id: str, c: Container = Depends(get_container),
                   user: CurrentUser = Depends(get_current_user)):
    _own_session(c, session_id, user)
    c.repos.chats.delete_session(session_id)
    return {"status": "deleted", "session_id": session_id}


@router.get("/chat/suggestions", tags=["chat"])
def chat_suggestions(document_ids: list[int] = Query(default=[]), c: Container = Depends(get_container),
                     user: CurrentUser = Depends(get_current_user)):
    return c.rag.suggested_questions(document_ids, user)


# --------------------------------------------------------------------------- ingestion (admin)
@router.post("/ingestion/start", tags=["ingestion"])
def ingestion_start(body: IngestionStartRequest, c: Container = Depends(get_container),
                    user: CurrentUser = Depends(require_admin)):
    if body.retry_failed:
        job = c.ingestion.submit("retry_failed", {"force": True}, user.username)
    elif body.source_document_ids:
        job = c.ingestion.submit("document", {"source_document_ids": body.source_document_ids, "force": body.force,
                                              "incremental": body.mode == "incremental"}, user.username)
    else:
        scope = body.model_dump(include={"document_type", "department", "category", "force"})
        scope["incremental"] = body.mode == "incremental" and not body.force
        job = c.ingestion.submit("bulk", scope, user.username)
    return {"job_id": job, "status": "queued"}


@router.post("/ingestion/document/{document_id}", tags=["ingestion"])
async def ingestion_document(document_id: str, force: bool = True, by: str = Query("source", pattern="^(source|destination)$"),
                             c: Container = Depends(get_container), user: CurrentUser = Depends(require_admin)):
    """Ingest one document now. `document_id` is the SOURCE document id unless by=destination."""
    source_id = document_id
    if by == "destination":
        doc = c.documents.get(int(document_id))
        if not doc:
            raise NotFoundError("Document not found")
        source_id = doc["source_document_id"]
    res = await run_in_threadpool(c.ingestion.ingest_by_source_id, source_id, force)
    return res.__dict__


@router.post("/ingestion/retry/{document_id}", tags=["ingestion"])
async def ingestion_retry(document_id: int, c: Container = Depends(get_container),
                          user: CurrentUser = Depends(require_admin)):
    doc = c.documents.get(document_id)
    if not doc:
        raise NotFoundError("Document not found")
    res = await run_in_threadpool(c.ingestion.ingest_by_source_id, doc["source_document_id"], True)
    return res.__dict__


@router.post("/ingestion/cancel", tags=["ingestion"])
def ingestion_cancel(c: Container = Depends(get_container), _: CurrentUser = Depends(require_admin)):
    return {"cancelled": c.ingestion.cancel()}


@router.get("/ingestion/status", tags=["ingestion"])
def ingestion_status(c: Container = Depends(get_container), _: CurrentUser = Depends(get_current_user)):
    status = c.ingestion.status()
    status["failed"] = [{"document_id": d["document_id"], "source_document_id": d["source_document_id"],
                         "document_name": d["document_name"], "error_message": d.get("error_message"),
                         "retry_count": d.get("retry_count"), "updated_date": d.get("updated_date")}
                        for d in c.documents.failed(50)]
    return status


@router.get("/ingestion/logs", tags=["ingestion"])
def ingestion_logs(status: str | None = None, source_document_id: str | None = None, job_id: int | None = None,
                   limit: int = Query(200, ge=1, le=1000), c: Container = Depends(get_container),
                   _: CurrentUser = Depends(get_current_user)):
    return c.repos.logs.list(status=status, source_document_id=source_document_id, job_id=job_id, limit=limit)


@router.get("/ingestion/source-documents", tags=["ingestion"])
def source_documents(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200),
                     document_type: str | None = None, department: str | None = None, category: str | None = None,
                     c: Container = Depends(get_container), _: CurrentUser = Depends(require_admin)):
    filters = {k: v for k, v in {"document_type": document_type, "department": department,
                                 "category": category}.items() if v}
    docs = c.source_db.list_documents(filters, offset, limit)
    indexed = {d: c.documents.get_by_source_id(d) for d in [x.source_document_id for x in docs]}
    return {"total": c.source_db.count_documents(filters), "items": [
        {"source_document_id": d.source_document_id, "document_name": d.document_name, "document_title": d.document_title,
         "document_type": d.document_type, "department": d.department, "category": d.category,
         "last_modified_date": d.last_modified_date,
         "status": (indexed[d.source_document_id] or {}).get("ingestion_status", "PENDING"),
         "document_id": (indexed[d.source_document_id] or {}).get("document_id")} for d in docs]}


# --------------------------------------------------------------------------- terminology
@router.get("/terminology", tags=["terminology"])
def terms(status: str | None = None, term_type: str | None = None, source: str | None = None,
          search: str | None = Query(None, max_length=200), document_id: int | None = None,
          offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
          c: Container = Depends(get_container), _: CurrentUser = Depends(get_current_user)):
    rows, total = c.repos.terms.list(status=status, term_type=term_type, source=source, search=search,
                                     document_id=document_id, offset=offset, limit=limit)
    return {"items": rows, "total": total}


@router.post("/terminology", tags=["terminology"])
def create_term(body: TermCreate, c: Container = Depends(get_container), user: CurrentUser = Depends(require_admin)):
    if body.document_id is not None and not c.documents.get(body.document_id):
        raise NotFoundError("Document not found")
    if c.repos.terms.find(body.original_term, body.expanded_term, body.document_id):
        raise HTTPException(409, "This mapping already exists")
    term_id = c.repos.terms.create(
        document_id=body.document_id, original_term=body.original_term, expanded_term=body.expanded_term,
        normalized_term=normalize_term(body.expanded_term), term_type=body.term_type, confidence=body.confidence,
        status="APPROVED", source="ADMIN", context_keywords=body.context_keywords, created_by=user.username)
    c.terminology.invalidate()
    return c.repos.terms.get(term_id)


@router.put("/terminology/{term_id}", tags=["terminology"])
def update_term(term_id: int, body: TermUpdate, c: Container = Depends(get_container),
                _: CurrentUser = Depends(require_admin)):
    if not c.repos.terms.get(term_id):
        raise NotFoundError("Term not found")
    values = body.model_dump(exclude_none=True)
    if "expanded_term" in values:
        values["normalized_term"] = normalize_term(values["expanded_term"])
    c.repos.terms.update(term_id, **values)
    c.terminology.invalidate()
    return c.repos.terms.get(term_id)


@router.delete("/terminology/{term_id}", tags=["terminology"])
def delete_term(term_id: int, c: Container = Depends(get_container), _: CurrentUser = Depends(require_admin)):
    if not c.repos.terms.delete(term_id):
        raise NotFoundError("Term not found")
    c.terminology.invalidate()
    return {"status": "deleted", "term_id": term_id}


@router.get("/terminology/expand", tags=["terminology"])
def expand(q: str = Query(..., min_length=1, max_length=500), c: Container = Depends(get_container),
           _: CurrentUser = Depends(get_current_user)):
    """Show how a query would be interpreted (useful when tuning terminology)."""
    return c.terminology.expand(q).to_dict()
