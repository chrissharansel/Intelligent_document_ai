"""
Performance-path tests: pagination merge, caches, single-flight index build,
LOB-free index scan conversion, Range downloads, inline follow-ups, dashboard isolation.

MongoDB is simulated with mongomock against the real MongoStateStore (single
`copilot_state` collection). Oracle UVS is a fake exposing the same catalogue
methods as UniversalVectorStore, so these tests need no database.
"""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta

import numpy as np
import pytest

from app.core.perf import TTLCache
from app.database.universal_vector_store import IndexRow, UniversalVectorStore
from app.services.llm_service import LLMService
from app.services.search_index import IndexNotReadyError, SearchIndex

mongomock = pytest.importorskip("mongomock")

from app.database.mongo_store import MongoStateStore  # noqa: E402
from app.repositories.mongo_document_repository import MongoDocumentRepository  # noqa: E402

BASE = datetime(2025, 1, 1)
DIM = 8


def _vec(seed: int) -> bytes:
    v = np.random.default_rng(seed).random(DIM).astype("<f4")
    return (v / np.linalg.norm(v)).astype("<f4").tobytes()


class FakeUVS:
    """Mimics UniversalVectorStore's read API (filtering/sorting like the Oracle SQL)."""

    def __init__(self, n_docs: int = 60, processing: tuple[int, ...] = (), build_delay: float = 0.0):
        self.rows = []
        for i in range(1, n_docs + 1):
            self.rows.append({
                "uvs_doc_id": 1000 + i, "source_key": f"K{i}", "source_document_id": f"S{i}",
                "document_name": f"uvs-{i:03d}.pdf", "document_title": f"UVS {i}", "document_description": None,
                "document_type": "pdf" if i % 3 else "docx", "file_extension": "pdf" if i % 3 else "docx",
                "department": "Finance" if i % 2 else "IT", "category": None, "metadata": {},
                "source_modified_date": (BASE + timedelta(hours=2 * i)).strftime("%Y-%m-%dT%H:%M:%S"),
                "total_chunks": 2, "embedding_model": "m", "embedding_dimension": DIM,
                "status": "PROCESSING" if (1000 + i) in processing else "COMPLETED",
            })
        self.calls: dict[str, int] = {}
        self.build_delay = build_delay

    def _hit(self, name):
        self.calls[name] = self.calls.get(name, 0) + 1

    def _eligible(self, f):
        f = f or {}
        include = set(f.get("include_ids") or [])
        out = []
        for r in self.rows:
            if r["status"] != "COMPLETED" and r["uvs_doc_id"] not in include:
                continue
            q = (f.get("search") or "").upper()
            if q and q not in r["document_name"].upper() and q not in (r["document_title"] or "").upper():
                continue
            if any(f.get(k) and r.get(k) != f[k] for k in ("document_type", "department", "category",
                                                            "file_extension")):
                continue
            if f.get("allowed_departments") is not None and r["department"] not in f["allowed_departments"]:
                continue
            out.append(r)
        return out

    def catalog_count(self, filters=None):
        self._hit("catalog_count")
        return len(self._eligible(filters))

    def catalog_page(self, filters=None, order="updated", offset=0, limit=50):
        self._hit("catalog_page")
        rows = self._eligible(filters)
        if order == "name":
            rows.sort(key=lambda r: (r["document_name"], r["uvs_doc_id"]))
        else:
            rows.sort(key=lambda r: (r["source_modified_date"], r["uvs_doc_id"]), reverse=True)
        return [dict(r) for r in rows[offset:offset + limit]]

    def catalog_distinct(self, field, limit=500):
        return sorted({r[field] for r in self._eligible({}) if r.get(field)})

    def catalog_type_counts(self, exclude_ids=()):
        out = {}
        for r in self._eligible({}):
            out[r["file_extension"]] = out.get(r["file_extension"], 0) + 1
        return out

    def get_documents(self, ids):
        self._hit("get_documents")
        ids = set(ids)
        return {r["uvs_doc_id"]: dict(r) for r in self.rows if r["uvs_doc_id"] in ids}

    def completed_documents(self):
        self._hit("completed_documents")
        return [dict(r) for r in self.rows if r["status"] == "COMPLETED"]

    def index_stamp(self, model):
        return (len(self.rows) * 2, 0, 0, len(self.rows), None)

    def iter_index_rows(self, model, batch_size=5000):
        self._hit("iter_index_rows")
        time.sleep(self.build_delay)
        part = []
        for r in self.rows:
            if r["status"] != "COMPLETED":
                continue
            for k in range(2):
                cid = r["uvs_doc_id"] * 10 + k
                part.append(IndexRow(cid, r["uvs_doc_id"], f"invoice approval text {cid}", 1, "Intro", _vec(cid)))
        yield part

    def get_chunks_for_doc(self, uvs_id, page_number=None):
        return [{"chunk_id": uvs_id * 10, "section_heading": "Intro", "chunk_text": "x"}]

    def section_headings(self, uvs_id, limit=200):
        self._hit("section_headings")
        return ["Intro"]

    def chunk_counts(self, ids):
        return {i: 2 for i in ids}

    def totals(self):
        return {"documents": len(self.rows), "chunks": 0, "embeddings": 0}


def make_repo(uvs: FakeUVS, mongo_docs: list[dict] | None = None):
    store = MongoStateStore("mongodb://fake", "intelligent_document_copilot", "copilot_state",
                            client=mongomock.MongoClient())
    for d in mongo_docs or []:
        store.insert("document", d, "document_id")
    return MongoDocumentRepository(store, uvs), store


def _mongo_docs():
    docs = []
    # Copilot-only documents (pending / failed / completed-without-UVS), interleaved in time.
    for i in range(1, 16):
        docs.append({"document_id": i, "source_document_id": f"M{i}", "document_name": f"mongo-{i:03d}.pdf",
                     "document_title": f"Mongo {i}", "file_extension": "pdf", "document_type": "pdf",
                     "department": "Finance" if i % 2 else "IT",
                     "ingestion_status": ["PENDING", "FAILED", "COMPLETED"][i % 3], "uvs_doc_id": None,
                     "updated_date": BASE + timedelta(hours=2 * i * 4 + 1)})
    # Linked: Mongo doc 100 overlays UVS 1005 (completed) and doc 101 overlays UVS 1007 (UVS still PROCESSING).
    docs.append({"document_id": 100, "source_document_id": "S5", "document_name": "linked-5.pdf",
                 "file_extension": "pdf", "department": "Finance", "ingestion_status": "COMPLETED",
                 "uvs_doc_id": 1005, "updated_date": BASE})
    docs.append({"document_id": 101, "source_document_id": "S7", "document_name": "linked-7.pdf",
                 "file_extension": "pdf", "department": "Finance", "ingestion_status": "COMPLETED",
                 "uvs_doc_id": 1007, "updated_date": BASE})
    return docs


def _brute_force(repo: MongoDocumentRepository, uvs: FakeUVS, order: str, **filters):
    """Reference result: everything loaded and sorted in Python (the old behaviour)."""
    store = repo.store
    linked = {d["uvs_doc_id"]: d for d in store.find("document", {"ingestion_status": "COMPLETED",
                                                                  "uvs_doc_id": {"$ne": None}})}
    mongo = [d for d in store.find("document") if not (d.get("ingestion_status") == "COMPLETED"
                                                       and d.get("uvs_doc_id"))]
    if filters.get("department"):
        mongo = [d for d in mongo if d.get("department") == filters["department"]]
    items = [(repo._normalise_uvs_document(r), linked.get(r["uvs_doc_id"]))
             for r in uvs._eligible({**filters, "include_ids": list(linked)})]
    if order == "name":
        key = lambda name, dt: (name is None, name or "")                     # noqa: E731
        uvs_keys = [(key(n["document_name"], None), o or n) for n, o in items]
        mongo_keys = [(key(d.get("document_name"), None), d) for d in mongo]
        rev = False
    else:
        def key(v):
            v = v.strftime("%Y-%m-%dT%H:%M:%S") if isinstance(v, datetime) else v
            return (v is not None, v or "")
        uvs_keys = [(key(n["updated_date"]), o or n) for n, o in items]
        mongo_keys = [(key(d.get("updated_date")), d) for d in mongo]
        rev = True
    allrows = sorted(uvs_keys + mongo_keys, key=lambda kv: kv[0], reverse=rev)
    return [d["document_id"] for _, d in allrows]


@pytest.mark.parametrize("order", ["updated", "name"])
def test_list_pagination_matches_full_sort(order):
    uvs = FakeUVS(n_docs=60, processing=(1007, 1011))
    repo, _ = make_repo(uvs, _mongo_docs())
    expected = _brute_force(repo, uvs, order)
    total_expected = len(expected)
    for offset in (0, 7, 15, 25, 40, 70, len(expected) - 3):
        page, total = repo.list(offset=offset, limit=10, order=order)
        assert total == total_expected
        assert [d["document_id"] for d in page] == expected[offset:offset + 10], (order, offset)
    # Linked Copilot record replaces its UVS row (even when the UVS row is not COMPLETED yet).
    ids = set(expected)
    assert 100 in ids and -1005 not in ids and 101 in ids and -1007 not in ids
    assert -1011 not in ids                       # unlinked, still processing in UVS
    # The listing never loads the whole catalogue or the index.
    assert "completed_documents" not in uvs.calls and "iter_index_rows" not in uvs.calls


def test_list_filters_and_department_scoping():
    uvs = FakeUVS(n_docs=30)
    repo, _ = make_repo(uvs, _mongo_docs())
    page, total = repo.list(department="IT", offset=0, limit=100)
    assert total == len(_brute_force(repo, uvs, "updated", department="IT"))
    assert all(d.get("department") == "IT" for d in page)
    page, total = repo.list(allowed_departments=["Finance"], offset=0, limit=500)
    assert all(d.get("department") == "Finance" for d in page) and total == len(page)
    page, total = repo.list(search="uvs-01", limit=50)
    assert {d["document_name"] for d in page} == {f"uvs-{i:03d}.pdf" for i in range(10, 20)}


def test_counts_facets_and_type_distribution_use_aggregates():
    uvs = FakeUVS(n_docs=30)
    repo, _ = make_repo(uvs, _mongo_docs())
    counts = repo.status_counts()
    # 30 UVS completed (1005/1007 are overlaid, not double counted) + 5 Mongo completed without UVS.
    assert counts["COMPLETED"] == 30 + 5 and counts["PENDING"] == 5 and counts["FAILED"] == 5
    dist = {r["file_extension"]: r["count"] for r in repo.type_distribution()}
    assert dist == {"pdf": 20 + 5, "docx": 10}
    assert set(repo.distinct("department")) == {"Finance", "IT"}
    assert "completed_documents" not in uvs.calls


def test_uvs_document_lookup_is_cached():
    uvs = FakeUVS(n_docs=10)
    repo, _ = make_repo(uvs)
    assert repo.get(-1003)["document_name"] == "uvs-003.pdf"
    assert repo.get(-1003)["uvs_only"] is True
    many = repo.get_many([-1003, -1004, -9999])
    assert set(many) == {-1003, -1004}
    assert uvs.calls["get_documents"] == 2         # 1003 once, then only the misses (1004, 9999)
    repo.get_many([-1003, -1004, -9999])
    assert uvs.calls["get_documents"] == 2         # all served from cache (including the miss)
    assert repo.section_headings(-1003) == ["Intro"]


def test_index_rows_keep_unmapped_uvs_documents_and_use_mapping():
    uvs = FakeUVS(n_docs=6)
    repo, _ = make_repo(uvs, _mongo_docs())
    rows = [r for part in repo.iter_index_rows("m") for r in part]
    by_doc = {r.document_id for r in rows}
    assert 100 in by_doc and -1005 not in by_doc                 # mapped to the Copilot document
    assert {-1001, -1002, -1003, -1004, -1006} <= by_doc         # unmapped UVS documents kept


def test_search_index_single_flight_under_concurrency():
    uvs = FakeUVS(n_docs=20, build_delay=0.5)
    repo, _ = make_repo(uvs)
    index = SearchIndex(repo, "m", check_interval=0, wait_seconds=10)
    results, errors = [], []

    def search():
        try:
            results.append(index.get().size)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=search) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and results == [40] * 10
    assert uvs.calls["iter_index_rows"] == 1 and index.builds == 1
    index.get()
    assert uvs.calls["iter_index_rows"] == 1                     # cached snapshot reused


def test_search_index_bounded_wait_returns_503_and_peek_never_builds():
    uvs = FakeUVS(n_docs=5, build_delay=1.0)
    repo, _ = make_repo(uvs)
    index = SearchIndex(repo, "m", check_interval=0, wait_seconds=0.05)
    assert index.peek() is None and "iter_index_rows" not in uvs.calls
    with pytest.raises(IndexNotReadyError) as err:
        index.get()
    assert err.value.status_code == 503
    assert index.status()["building"] is True
    time.sleep(1.5)
    assert index.get(wait_seconds=0).size == 10                  # the same background build finished


def test_ttl_cache_single_flight_and_disable():
    cache = TTLCache("t", 60)
    calls = []

    def loader():
        calls.append(1)
        time.sleep(0.2)
        return 42

    threads = [threading.Thread(target=lambda: cache.get_or_compute("k", loader)) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(calls) == 1 and cache.get_or_compute("k", loader) == 42 and len(calls) == 1
    off = TTLCache("off", 0)
    off.get_or_compute("k", loader)
    off.get_or_compute("k", loader)
    assert len(calls) == 3


class _FakeCursor:
    def __init__(self, rows):
        self.rows, self.sql, self.arraysize, self.prefetchrows = rows, None, 100, 2

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None, **kw):
        self.sql = sql

    def fetchmany(self, n):
        out, self.rows = self.rows[:n], self.rows[n:]
        return out


def test_lob_free_index_scan_rows_convert_without_lob_reads():
    vec = _vec(1)
    long_text = "a" * 1000 + "b" * 1000 + "c" * 500
    rows = [
        # chunk_id, doc_id, page, heading, text_len, vector RAW, 4 VARCHAR2 slices
        (1, 10, 1, "H", 5, vec, "hello", None, None, None),
        (2, 10, 2, None, len(long_text), vec, "a" * 1000, "b" * 1000, "c" * 500, None),
        (3, 11, 1, None, 0, vec, None, None, None, None),       # empty text
        (4, 11, 1, None, 9000, vec, None, None, None, None),    # > 4000 chars: overflow pass
    ]
    cur = _FakeCursor(rows)
    uvs = UniversalVectorStore.__new__(UniversalVectorStore)
    uvs.chunks, uvs.embeddings, uvs.docs = "UVS_CHUNKS", "UVS_EMBEDDINGS", "UVS_DOCUMENTS"

    class Conn:
        def cursor(self):
            return cur

    @contextmanager
    def connection():
        yield Conn()

    uvs.connection = connection
    seen_overflow = []
    import app.database.universal_vector_store as mod
    original = mod._execute_inline_lobs
    mod._execute_inline_lobs = lambda c, sql, params: seen_overflow.append(params)
    try:
        cur.fetchall = lambda: [(4, 11, "x" * 9000, 1, None, vec)]
        parts = list(uvs.iter_index_rows("m", batch_size=2))
    finally:
        mod._execute_inline_lobs = original
    flat = [r for p in parts for r in p]
    assert [r.chunk_id for r in flat] == [1, 2, 3, 4]
    assert flat[0].chunk_text == "hello" and flat[1].chunk_text == long_text and flat[2].chunk_text == ""
    assert flat[3].chunk_text == "x" * 9000 and seen_overflow     # only the long row used the LOB path
    assert all(r.embedding_vector == vec for r in flat)
    assert "ORDER BY" not in cur.sql and "DBMS_LOB.SUBSTR" in cur.sql


def test_inline_follow_up_parsing():
    answer, items = LLMService.split_follow_ups('The answer [1].\nFOLLOW_UPS: ["What is A?", "What is B?"]')
    assert answer == "The answer [1]." and items == ["What is A?", "What is B?"]
    answer, items = LLMService.split_follow_ups("Plain answer [1].")
    assert answer == "Plain answer [1]." and items is None


# ------------------------------------------------------------------ API-level (SQLite fixtures)
def _ingest(client):
    client.post("/api/ingestion/start", json={"mode": "incremental"})
    for _ in range(300):
        if not client.container.ingestion.busy:
            break
        time.sleep(0.1)


def test_dashboard_never_touches_search_index(client):
    c = client.container
    c.__dict__.pop("search_index", None)
    r = client.get("/api/dashboard/statistics")
    assert r.status_code == 200
    body = r.json()
    for key in ("total_documents", "indexed_documents", "search_activity", "recent_documents", "document_types",
                "ingestion_status", "current_job", "total_chunks", "total_embeddings"):
        assert key in body
    for part in ("summary", "activity", "recent-documents", "document-types"):
        assert client.get(f"/api/dashboard/{part}").status_code == 200
    assert "search_index" not in c.__dict__
    assert client.get("/api/health/search-index").json()["ready"] is False
    assert r.headers.get("x-request-id")


def test_download_supports_byte_ranges(client, source_db_file):
    _ingest(client)
    did = client.container.documents.get_by_source_id("2")["document_id"]
    full = client.get(f"/api/documents/{did}/download")
    assert full.status_code == 200 and full.headers["accept-ranges"] == "bytes"
    data = full.content
    assert int(full.headers["content-length"]) == len(data)
    part = client.get(f"/api/documents/{did}/download?inline=true", headers={"Range": "bytes=10-49"})
    assert part.status_code == 206
    assert part.content == data[10:50]
    assert part.headers["content-range"] == f"bytes 10-49/{len(data)}"
    tail = client.get(f"/api/documents/{did}/download", headers={"Range": f"bytes={len(data) - 5}-"})
    assert tail.status_code == 206 and tail.content == data[-5:]
    beyond = client.get(f"/api/documents/{did}/download", headers={"Range": f"bytes={len(data) + 10}-"})
    assert beyond.status_code == 416
