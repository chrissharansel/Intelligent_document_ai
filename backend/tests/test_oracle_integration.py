"""
Live Oracle 19c integration tests - skipped unless RUN_ORACLE_TESTS=1.

They use the SOURCE_DB_* / VECTOR_DB_* settings in backend/.env:

    set RUN_ORACLE_TESTS=1        (Windows)   |   export RUN_ORACLE_TESTS=1
    pytest tests/test_oracle_integration.py -v

The source database is only read. In the destination database the tests ingest
one source document, search it and then delete what they created.
"""
import os

import numpy as np
import pytest
from sqlalchemy import text

pytestmark = pytest.mark.skipif(os.environ.get("RUN_ORACLE_TESTS") != "1",
                                reason="set RUN_ORACLE_TESTS=1 to run against real Oracle databases")


@pytest.fixture(scope="module")
def live():
    from app.core.config import Settings
    from app.core.container import Container
    settings = Settings(embedding_provider=os.environ.get("TEST_EMBEDDING_PROVIDER", "sentence_transformers"))
    c = Container(settings)
    c.startup()
    return c


def test_source_is_19c_and_read_only(live):
    from app.core.exceptions import ReadOnlyViolationError
    h = live.source_db.health()
    assert h["dialect"] == "oracle" and h["read_only"]
    with live.source_db.engine.connect() as conn:
        version = conn.execute(text("SELECT version FROM product_component_version WHERE ROWNUM = 1")).scalar()
        assert int(str(version).split(".")[0]) >= 19
        # the transaction is READ ONLY at the database level
        tx = conn.execute(text("SELECT DBMS_TRANSACTION.LOCAL_TRANSACTION_ID FROM DUAL")).scalar()
        assert tx is not None
        with pytest.raises(ReadOnlyViolationError):
            conn.execute(text("UPDATE DUAL SET DUMMY = 'Y'"))


def test_blob_streaming_from_source(live):
    doc = live.source_db.list_documents(limit=1)[0]
    total = sum(len(p) for p in live.source_db.stream_blob(doc.source_document_id, chunk_size=64 * 1024))
    assert total > 0
    if doc.file_size:
        assert total == doc.file_size


def test_ingest_search_and_cleanup(live):
    doc = live.source_db.list_documents(limit=1)[0]
    res = live.ingestion.ingest_by_source_id(doc.source_document_id, force=True)
    assert res.status in ("COMPLETED", "SKIPPED"), res.message
    row = live.documents.get_by_source_id(doc.source_document_id)
    if res.status == "COMPLETED":
        chunks = live.documents.get_chunks(row["document_id"])
        assert len(chunks) == row["total_chunks"] > 0
        with live.vector_db.connect() as conn:
            blob = conn.execute(text("SELECT embedding_vector FROM document_embeddings WHERE document_id = :d "
                                     "AND ROWNUM = 1"), {"d": row["document_id"]}).scalar()
        v = np.frombuffer(blob, dtype="<f4")
        assert v.shape[0] == row["embedding_dimension"]
        hits = live.search.search_documents(chunks[0]["chunk_text"][:200], top_k=5)["results"]
        assert any(h["document_id"] == row["document_id"] for h in hits)
    assert live.documents.delete(row["document_id"])
