"""Source read-only enforcement (1), destination writes (2), metadata (3), BLOB retrieval (4), vectors (11)."""
import sqlite3

import numpy as np
import pytest
from sqlalchemy import text

from app.core.exceptions import ReadOnlyViolationError
from app.database.source_db import SourceMapping, assert_read_only_sql
from app.repositories.document_repository import blob_to_vector


# ----------------------------------------------------------------------------- 1. read-only
@pytest.mark.parametrize("sql", [
    "INSERT INTO DOCUMENT_REPOSITORY (DOCUMENT_ID) VALUES (99)",
    "UPDATE DOCUMENT_REPOSITORY SET DOCUMENT_NAME = 'x'",
    "DELETE FROM DOCUMENT_REPOSITORY",
    "MERGE INTO t USING s ON (1=1) WHEN MATCHED THEN UPDATE SET a = 1",
    "CREATE TABLE hack (a NUMBER)",
    "DROP TABLE DOCUMENT_REPOSITORY",
    "TRUNCATE TABLE DOCUMENT_REPOSITORY",
    "BEGIN DELETE FROM t; END;",
    "SELECT * FROM DOCUMENT_REPOSITORY FOR UPDATE",
    "SELECT 1 FROM dual; DELETE FROM DOCUMENT_REPOSITORY",
    "GRANT SELECT ON t TO PUBLIC",
    "WITH x AS (SELECT 1 FROM dual) SELECT * FROM x FOR UPDATE",
])
def test_validator_rejects_writes(sql):
    with pytest.raises(ReadOnlyViolationError):
        assert_read_only_sql(sql)


@pytest.mark.parametrize("sql", [
    "SELECT DOCUMENT_ID FROM DOCUMENT_REPOSITORY WHERE DOCUMENT_NAME = 'delete me; update'",
    "WITH a AS (SELECT 1 AS x FROM dual) SELECT x FROM a",
    "SELECT REPLACE(name, 'a', 'b') FROM t -- trailing comment with DELETE",
    "SET TRANSACTION READ ONLY",
])
def test_validator_allows_reads(sql):
    assert_read_only_sql(sql)


def test_engine_level_guard_blocks_writes(container):
    """Even code that bypasses the helper methods cannot write through the source engine."""
    with pytest.raises(ReadOnlyViolationError):
        with container.source_db.engine.connect() as conn:
            conn.execute(text("UPDATE DOCUMENT_REPOSITORY SET DOCUMENT_NAME = 'hacked'"))
    with pytest.raises(Exception):
        # SQLite connections are also opened with PRAGMA query_only = ON
        with container.source_db.engine.connect() as conn:
            conn.connection.driver_connection.execute("DELETE FROM DOCUMENT_REPOSITORY")
    with container.source_db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM DOCUMENT_REPOSITORY")).scalar() >= 10


def test_source_unchanged_after_full_ingestion(indexed, source_db_file):
    con = sqlite3.connect(source_db_file)
    names = [r[0] for r in con.execute("SELECT DOCUMENT_NAME FROM DOCUMENT_REPOSITORY ORDER BY 1")]
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    con.close()
    assert tables == ["DOCUMENT_REPOSITORY"]               # no tables created in the source
    assert "hacked" not in names


def test_read_only_setting_cannot_be_disabled(tmp_path, source_db_file):
    from conftest import make_settings
    with pytest.raises(ValueError):
        make_settings(tmp_path, source_db_file, source_db_read_only=False)


def test_mapping_rejects_dml_expressions(tmp_path):
    bad = tmp_path / "map.yaml"
    bad.write_text("active_profile: p\nprofiles:\n  p:\n    from: t\n    columns:\n"
                   "      source_document_id: id\n      document_name: (DELETE FROM t)\n      blob: b\n")
    with pytest.raises(ValueError):
        SourceMapping.load(bad, None, None)


# ----------------------------------------------------------------------------- 3 + 4. metadata and BLOBs
def test_metadata_extraction(container):
    docs = {d.source_document_id: d for d in container.source_db.list_documents(limit=50)}
    d = docs["2"]
    assert d.document_name == "ess_job_monitoring.docx"
    assert d.file_extension == "docx"
    assert d.document_title == "Scheduled Job Monitoring Guide"
    assert d.department == "IT" and d.category == "Operations" and d.version == "1.0"
    assert d.last_modified_date.year == 2026
    assert container.source_db.count_documents({"department": "Finance"}) == 2
    assert container.source_db.distinct_values("department") == sorted(
        container.source_db.distinct_values("department"))


def test_blob_retrieval_streams_exact_bytes(container, source_db_file):
    con = sqlite3.connect(source_db_file)
    original = con.execute("SELECT DOCUMENT_BLOB FROM DOCUMENT_REPOSITORY WHERE DOCUMENT_ID = 1").fetchone()[0]
    con.close()
    parts = list(container.source_db.stream_blob("1", chunk_size=1000))
    assert len(parts) > 1 and all(len(p) <= 1000 for p in parts)
    assert b"".join(parts) == original


# ----------------------------------------------------------------------------- 2 + 11. destination writes / vectors
def test_destination_writes_and_vector_storage(indexed):
    doc = indexed.documents.get_by_source_id("1")
    assert doc["ingestion_status"] == "COMPLETED" and doc["total_chunks"] > 0
    assert doc["embedding_model"] == "hash-test-model" and doc["embedding_dimension"] == 384
    chunks = indexed.documents.get_chunks(doc["document_id"])
    assert [c["chunk_index"] for c in chunks] == list(range(len(chunks)))
    with indexed.vector_db.connect() as conn:
        rows = conn.execute(text("SELECT chunk_id, embedding_dimension, embedding_vector FROM document_embeddings "
                                 "WHERE document_id = :d"), {"d": doc["document_id"]}).all()
    assert len(rows) == len(chunks)
    for _, dim, blob in rows:
        v = blob_to_vector(blob)
        assert v.dtype == np.float32 and v.shape == (dim,) == (384,)
        assert np.isclose(np.linalg.norm(v), 1.0, atol=1e-5)
    stored = blob_to_vector(rows[0][2])
    fresh = indexed.embedder.embed([chunks[0]["chunk_text"]])[0]
    assert np.allclose(stored, fresh, atol=1e-6)
