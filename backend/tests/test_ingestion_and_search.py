"""Ingestion: duplicates (21), incremental (22), retry (23), versions. Search (12-16) + terminology."""
import shutil
import sqlite3
from datetime import datetime

import pytest

from app.services.search_service import SearchFilters
from conftest import make_container
from sample_factory import docx_bytes


def top_names(container, query, k=3, **filters):
    res = container.search.search_documents(query, SearchFilters(**filters) if filters else None, top_k=k)
    return [r["document_name"] for r in res["results"]], res


# ----------------------------------------------------------------------------- ingestion
def test_bulk_job_results(indexed):
    job = indexed.repos.logs.get_job(indexed.job_id)
    assert job["status"] == "COMPLETED"
    assert job["processed_documents"] == job["total_documents"]
    assert job["failed"] == 1                        # broken_file.docx
    assert job["skipped"] == 1                       # duplicate copy
    status = indexed.ingestion.status()
    assert status["indexed_documents"] == job["succeeded"]
    assert status["total_embeddings"] == status["total_chunks"] > 0


def test_duplicate_ingestion_is_skipped(indexed):
    dup = indexed.documents.get_by_source_id("9")
    assert dup["ingestion_status"] == "SKIPPED"
    assert "Duplicate of document" in dup["error_message"]
    assert dup["metadata"]["duplicate_of"] == indexed.documents.get_by_source_id("1")["document_id"]
    assert dup["total_chunks"] == 0


def test_failed_document_logged(indexed):
    bad = indexed.documents.get_by_source_id("10")
    assert bad["ingestion_status"] == "FAILED" and bad["error_message"]
    logs = indexed.repos.logs.list(source_document_id="10")
    assert any(l["status"] == "FAILED" and l["processing_stage"] == "ERROR" for l in logs)


def _copy_source(tmp_path, source_db_file):
    path = tmp_path / "source_copy.db"
    shutil.copy(source_db_file, path)
    return path


def test_incremental_ingestion_and_version_tracking(tmp_path, source_db_file):
    src = _copy_source(tmp_path, source_db_file)
    c, _ = make_container(tmp_path, src)
    c.ingestion.submit("bulk", {"incremental": True}, "t", run_inline=True)
    before = c.documents.get_by_source_id("4")
    assert before["revision"] == 1

    # second incremental run: nothing changed -> everything skipped without re-processing
    job2 = c.ingestion.submit("bulk", {"incremental": True}, "t", run_inline=True)
    j = c.repos.logs.get_job(job2)
    assert j["succeeded"] == 0 and j["skipped"] >= 8

    # the source document changes (done by the source system, outside this application)
    con = sqlite3.connect(src)
    con.execute("UPDATE DOCUMENT_REPOSITORY SET DOCUMENT_BLOB = ?, LAST_MODIFIED_DATE = ? WHERE DOCUMENT_ID = 4",
                (b"ORACLE DATABASE NOTES\n\nPatch the database quarterly using the release update bundle.",
                 datetime(2026, 12, 1, 8, 0).isoformat(sep=" ")))
    con.commit()
    con.close()
    job3 = c.ingestion.submit("bulk", {"incremental": True}, "t", run_inline=True)
    assert c.repos.logs.get_job(job3)["succeeded"] == 1
    after = c.documents.get_by_source_id("4")
    assert after["revision"] == 2 and after["content_hash"] != before["content_hash"]
    text = " ".join(ch["chunk_text"] for ch in c.documents.get_chunks(after["document_id"]))
    assert "release update bundle" in text and "tablespace" not in text


def test_failed_document_retry(tmp_path, source_db_file):
    src = _copy_source(tmp_path, source_db_file)
    c, _ = make_container(tmp_path, src)
    first = c.ingestion.ingest_by_source_id("10")
    assert first.status == "FAILED"
    con = sqlite3.connect(src)
    con.execute("UPDATE DOCUMENT_REPOSITORY SET DOCUMENT_BLOB = ? WHERE DOCUMENT_ID = 10", (docx_bytes(),))
    con.commit()
    con.close()
    job = c.ingestion.submit("retry_failed", {"force": True}, "t", run_inline=True)
    assert c.repos.logs.get_job(job)["succeeded"] == 1
    doc = c.documents.get_by_source_id("10")
    assert doc["ingestion_status"] == "COMPLETED" and doc["retry_count"] == 1 and doc["error_message"] is None


def test_ingestion_by_department(tmp_path, source_db_file):
    c, _ = make_container(tmp_path, source_db_file)
    job = c.ingestion.submit("bulk", {"department": "Finance", "incremental": True}, "t", run_inline=True)
    j = c.repos.logs.get_job(job)
    assert j["total_documents"] == 2 and j["succeeded"] == 2
    assert {d["department"] for d in c.documents.list()[0]} == {"Finance"}


def test_auto_extracted_terms_stored(indexed):
    doc = indexed.documents.get_by_source_id("2")
    rows, _ = indexed.repos.terms.list(document_id=doc["document_id"])
    assert any(r["original_term"] == "ESS" and r["expanded_term"] == "Enterprise Scheduler Service"
               and r["source"] == "AUTO" and r["status"] == "APPROVED" for r in rows)


# ----------------------------------------------------------------------------- search
def test_acronym_to_full_form_search(indexed):
    names, res = top_names(indexed, "API")
    assert names[0] == "api_integration_guide.pdf"        # document only contains the full form
    assert any("API → Application Programming Interface" in r for r in res["results"][0]["match_reasons"])
    assert top_names(indexed, "RAG")[0][0] == "grounded_answers.pptx"
    assert top_names(indexed, "ESS")[0][0] == "ess_job_monitoring.docx"


def test_full_form_to_acronym_search(indexed):
    names, res = top_names(indexed, "optical character recognition")
    assert names[0] == "ocr_engine_notes.txt"             # document only contains "OCR"
    assert res["interpretation"]["full_forms"][0]["acronym"] == "OCR"


def test_context_supported_abbreviation(indexed):
    names, _ = top_names(indexed, "DB maintenance")
    assert names[0] == "oracle_admin_notes.txt"


def test_ambiguous_abbreviation_not_blindly_expanded(indexed):
    res = indexed.terminology.expand("PO")
    po = res.acronyms[0]
    assert po.ambiguous and not any(m["chosen"] for m in po.meanings)
    res2 = indexed.terminology.expand("PO supplier approval")
    chosen = [m["expansion"] for m in res2.acronyms[0].meanings if m["chosen"]]
    assert chosen == ["Purchase Order"]


def test_semantic_and_synonym_search(indexed):
    names, res = top_names(indexed, "Find the document explaining jobs taking too much time")
    assert names[0] == "ess_job_monitoring.docx"
    assert res["results"][0]["score_breakdown"]["semantic"] > 0


def test_keyword_search(indexed):
    names, res = top_names(indexed, "forklift maintenance")
    assert names[0] == "budget_2026.xlsx"
    assert res["results"][0]["score_breakdown"]["keyword"] == 1.0


def test_hybrid_scoring_uses_all_signals_and_filters(indexed):
    _, res = top_names(indexed, "ESS scheduled job monitoring")
    top = res["results"][0]
    b = top["score_breakdown"]
    assert b["semantic"] > 0 and b["keyword"] > 0 and b["acronym"] > 0 and b["metadata"] > 0
    assert top["snippet"] and top["page_number"] == 1 and top["match_reasons"]
    names, _ = top_names(indexed, "refund", department="Finance")
    assert "returns_policy.html" not in names
    assert top_names(indexed, "refund", department="Sales")[0][0] == "returns_policy.html"


def test_weights_are_configurable(indexed):
    indexed.repos.settings.set("search_weights", {"semantic": 0, "keyword": 1, "acronym": 0, "metadata": 0}, "t")
    try:
        _, res = top_names(indexed, "forklift")
        assert res["results"][0]["relevance_score"] == pytest.approx(1.0, abs=0.12)
    finally:
        indexed.repos.settings.set("search_weights", None, "t")


def test_search_results_respect_permissions(indexed):
    from app.core.security import CurrentUser
    finance = CurrentUser(99, "fin", "USER", departments=["Finance"])
    res = indexed.search.search_documents("Oracle database tablespace", None, finance, top_k=5)
    assert all(r["department"] == "Finance" for r in res["results"])
