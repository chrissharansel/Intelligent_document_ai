"""API: auth/roles, download (17), preview (18), terminology, dashboard, health.
RAG: Gemini chatbot (19), citations (20), Gemini failures (24), conversation history (25)."""
import sqlite3

import pytest
from google.genai import errors

from app.core.security import CurrentUser
from app.services.rag_service import extract_citations


@pytest.fixture
def api(client):
    job = client.post("/api/ingestion/start", json={"mode": "incremental"}).json()
    client.container.ingestion._worker.join(timeout=0.1) if client.container.ingestion._worker else None
    # wait for the background worker
    import time
    for _ in range(300):
        if not client.container.ingestion.busy:
            break
        time.sleep(0.1)
    client.job = job
    return client


def doc_id(client, source_id):
    return client.container.documents.get_by_source_id(source_id)["document_id"]


# ----------------------------------------------------------------------------- auth & roles
def test_auth_required_and_roles(api):
    from fastapi.testclient import TestClient
    anon = TestClient(api.app)
    assert anon.get("/api/documents").status_code == 401
    assert anon.post("/api/auth/login", json={"username": "admin", "password": "wrong"}).status_code == 401

    from app.core.security import hash_password
    api.container.repos.users.create("sales1", hash_password("sales-pass-1"), "USER", departments=["Sales"])
    tok = anon.post("/api/auth/login", json={"username": "sales1", "password": "sales-pass-1"}).json()["access_token"]
    user = {"Authorization": f"Bearer {tok}"}
    assert anon.post("/api/ingestion/start", json={}, headers=user).status_code == 403          # admin only
    assert anon.post("/api/terminology", json={"original_term": "X1", "expanded_term": "Xray One"},
                     headers=user).status_code == 403
    it_doc = doc_id(api, "1")
    assert anon.get(f"/api/documents/{it_doc}/download", headers=user).status_code == 403      # other department
    listed = anon.get("/api/documents", headers=user).json()["items"]
    assert listed and all(d["department"] == "Sales" for d in listed)


def test_no_internal_fields_exposed(api):
    d = api.get(f"/api/documents/{doc_id(api, '1')}").json()
    for forbidden in ("content_hash", "source_key", "source_location", "embedding_vector"):
        assert forbidden not in d
    assert d["document_title"] == "Supplier Integration Guide"


# ----------------------------------------------------------------------------- download & preview
def test_download_streams_original_file(api, source_db_file):
    con = sqlite3.connect(source_db_file)
    original = con.execute("SELECT DOCUMENT_BLOB FROM DOCUMENT_REPOSITORY WHERE DOCUMENT_ID = 2").fetchone()[0]
    con.close()
    r = api.get(f"/api/documents/{doc_id(api, '2')}/download")
    assert r.status_code == 200
    assert r.content == original                                   # the original bytes, not extracted text
    assert 'filename="ess_job_monitoring.docx"' in r.headers["content-disposition"]
    assert r.headers["content-disposition"].startswith("attachment")
    assert "wordprocessingml" in r.headers["content-type"]
    assert api.get("/api/documents/999999/download").status_code == 404


def test_pdf_preview_and_inline_content(api):
    pid = doc_id(api, "1")
    p = api.get(f"/api/documents/{pid}/preview").json()
    assert p["kind"] == "pdf" and p["content_url"].endswith("inline=true")
    r = api.get(p["content_url"])
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert r.headers["content-disposition"].startswith("inline")
    page = api.get(f"/api/documents/{pid}/pages/2").json()
    assert page["chunks"] and "backoff" in page["chunks"][0]["text"]


@pytest.mark.parametrize("source_id,kind,needle", [
    ("2", "html", "<h1"), ("3", "slides", "Architecture"), ("5", "sheets", "Freight"),
    ("6", "sheets", "Acme Plastics"), ("4", "text", "RMAN"), ("7", "extracted", "thirty days"),
])
def test_office_previews(api, source_id, kind, needle):
    p = api.get(f"/api/documents/{doc_id(api, source_id)}/preview").json()
    assert p["kind"] == kind
    assert needle in str(p)
    assert "<script" not in str(p)


# ----------------------------------------------------------------------------- search API & terminology
def test_search_api_and_history(api):
    r = api.post("/api/search", json={"query": "ESS"}).json()
    assert r["results"][0]["document_name"] == "ess_job_monitoring.docx"
    assert r["interpretation"]["acronyms"][0]["meanings"][0]["expansion"] == "Enterprise Scheduler Service"
    hist = api.get("/api/search/history").json()
    assert hist[0]["query_text"] == "ESS" and hist[0]["result_count"] >= 1
    sugg = api.get("/api/search/suggestions", params={"q": "ES"}).json()
    assert any(s["text"] == "ESS" for s in sugg)


def test_terminology_crud_changes_search(api):
    before = api.post("/api/search", json={"query": "FLT"}).json()["results"]
    assert not any(r["document_name"] == "budget_2026.xlsx" for r in before)
    t = api.post("/api/terminology", json={"original_term": "FLT", "expanded_term": "forklift",
                                           "term_type": "ACRONYM"})
    assert t.status_code == 200
    term = t.json()
    after = api.post("/api/search", json={"query": "FLT"}).json()["results"]
    assert after[0]["document_name"] == "budget_2026.xlsx"
    assert api.post("/api/terminology", json={"original_term": "FLT", "expanded_term": "forklift"}).status_code == 409
    upd = api.put(f"/api/terminology/{term['term_id']}", json={"status": "REJECTED"}).json()
    assert upd["status"] == "REJECTED"
    assert api.delete(f"/api/terminology/{term['term_id']}").json()["status"] == "deleted"
    suggested = api.get("/api/terminology", params={"source": "AUTO"}).json()
    assert suggested["total"] >= 1


def test_dashboard_health_and_ingestion_status(api):
    s = api.get("/api/dashboard/statistics").json()
    assert s["total_documents"] >= 10 and s["indexed_documents"] >= 8 and s["failed_documents"] == 1
    assert s["total_chunks"] == s["total_embeddings"] > 0
    assert s["document_types"]
    assert api.get("/api/health").json()["status"] == "ok"
    assert api.get("/api/health/source-db").json()["read_only"] is True
    assert api.get("/api/health/vector-db").json()["status"] == "ok"
    assert api.get("/api/health/embedding-model").json()["dimension"] == 384
    st = api.get("/api/ingestion/status").json()
    assert st["failed"][0]["document_name"] == "broken_file.docx"
    logs = api.get("/api/ingestion/logs").json()
    assert logs and {"processing_stage", "status"} <= set(logs[0])
    retry = api.post(f"/api/ingestion/retry/{st['failed'][0]['document_id']}").json()
    assert retry["status"] == "FAILED"            # still corrupt at the source, error recorded again


# ----------------------------------------------------------------------------- RAG / Gemini
def admin(c):
    return CurrentUser(1, "admin", "ADMIN")


def test_document_chat_with_citations(indexed):
    d = indexed.documents.get_by_source_id("2")["document_id"]
    out = indexed.rag.chat(admin(indexed), "Where is the SQL query?", [d])
    assert out["mode"] == "answer" and out["grounded"]
    assert "[1]" in out["answer"] and "[99]" not in out["answer"]       # invalid citation removed
    cit = out["citations"][0]
    assert cit["document_id"] == d and cit["page_number"] == 1 and cit["chunk_id"]
    src1 = out["sources"][0]
    assert src1["chunk_id"] == cit["chunk_id"]
    # Gemini received only retrieved excerpts, never credentials or SQL connections
    sent = indexed.fake_gemini.models.calls[-2]["contents"][-1].parts[0].text   # last call is follow-ups
    assert "SOURCES" in sent and "admin-password" not in sent and "sqlite" not in sent.lower()
    assert out["follow_up_questions"]


def test_citation_accuracy_unit():
    sources = [{"index": 1, "document_id": 5, "document_name": "A", "page_number": 3, "section_heading": "S",
                "chunk_id": 11, "text": "alpha"},
               {"index": 2, "document_id": 6, "document_name": "B", "page_number": None, "section_heading": None,
                "chunk_id": 12, "text": "beta"}]
    text, cits = extract_citations("Fact one [2]. Fact two [1, 2]. Bogus [7].", sources)
    assert text == "Fact one [2]. Fact two [1][2]. Bogus ."
    assert [c["index"] for c in cits] == [2, 1]
    assert cits[1]["page_number"] == 3 and cits[1]["document_id"] == 5


def test_summary_and_multi_document_compare(indexed):
    a = indexed.documents.get_by_source_id("2")["document_id"]
    b = indexed.documents.get_by_source_id("3")["document_id"]
    s = indexed.rag.chat(admin(indexed), "Explain what this document is about.", [a])
    assert s["mode"] == "summary" and s["citations"]
    m = indexed.rag.chat(admin(indexed), "Compare these documents", [a, b])
    assert m["mode"] == "compare"
    assert {x["document_id"] for x in m["sources"]} == {a, b}


def test_conversation_history_and_follow_up(indexed):
    d = indexed.documents.get_by_source_id("2")["document_id"]
    first = indexed.rag.chat(admin(indexed), "What are the important steps?", [d])
    sid = first["session_id"]
    second = indexed.rag.chat(admin(indexed), "And which state means it failed?", session_id=sid)
    assert second["session_id"] == sid
    assert second["retrieval_query"].startswith("scheduled job monitoring")       # rewritten with history
    call = [c for c in indexed.fake_gemini.models.calls if "SOURCES" in c["contents"][-1].parts[0].text][-1]
    roles = [c.role for c in call["contents"]]
    assert roles[:2] == ["user", "model"] and len(roles) >= 3                  # prior turns were sent
    msgs = indexed.repos.chats.messages(sid)
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]
    other = CurrentUser(2, "someone", "USER")
    with pytest.raises(Exception):
        indexed.rag.chat(other, "hello", session_id=sid)


def test_gemini_failure_is_handled(indexed):
    d = indexed.documents.get_by_source_id("2")["document_id"]
    fake = indexed.fake_gemini.models
    fake.fail_with = errors.APIError(429, {"error": {"message": "quota", "status": "RESOURCE_EXHAUSTED"}})
    fake.fail_times = -1          # always fail
    try:
        out = indexed.rag.chat(admin(indexed), "Where is the SQL query?", [d])
    finally:
        fake.fail_with, fake.fail_times = None, 0
    assert out["error"] and "rate limit" in out["error"].lower()
    assert out["sources"] and out["citations"] == []
    fake.fail_with = errors.APIError(503, {"error": {"message": "overloaded"}})
    fake.fail_times = 1           # first attempt fails, retry succeeds
    try:
        ok = indexed.rag.chat(admin(indexed), "Where is the SQL query?", [d])
    finally:
        fake.fail_with, fake.fail_times = None, 0
    assert ok["error"] is None and ok["citations"]


def test_gemini_not_configured(tmp_path, source_db_file):
    from conftest import make_settings
    from app.integrations.gemini_client import GeminiClient
    from app.core.exceptions import LLMConfigurationError
    g = GeminiClient(make_settings(tmp_path, source_db_file))
    assert g.health()["status"] == "not_configured"
    with pytest.raises(LLMConfigurationError):
        g._get_client()


def test_not_found_without_sources(indexed):
    d = indexed.documents.get_by_source_id("6")["document_id"]
    calls = len(indexed.fake_gemini.models.calls)
    out = indexed.rag.chat(admin(indexed), "zzqx", [d])
    assert out["answer"].startswith("I could not find") or out["sources"]
    if not out["sources"]:
        assert len(indexed.fake_gemini.models.calls) == calls        # Gemini not called with empty context


def test_chat_api_endpoints(api):
    d = doc_id(api, "2")
    r = api.post(f"/api/chat/document/{d}", json={"question": "Where is the SQL query?"})
    assert r.status_code == 200
    body = r.json()
    hist = api.get(f"/api/chat/history/{body['session_id']}").json()
    assert len(hist["messages"]) == 2 and hist["messages"][1]["citations"]
    m = api.post("/api/chat/multiple-documents", json={"question": "Compare these documents",
                                                        "document_ids": [d, doc_id(api, "3")]})
    assert m.json()["mode"] == "compare"
    assert api.get("/api/chat/suggestions", params={"document_ids": [d]}).json()
    assert api.delete(f"/api/chat/history/{body['session_id']}").json()["status"] == "deleted"
    assert api.get(f"/api/chat/history/{body['session_id']}").status_code == 404
