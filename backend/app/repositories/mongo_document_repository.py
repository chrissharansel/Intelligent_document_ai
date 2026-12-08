"""Copilot document metadata in MongoDB; all chunks/vectors remain in existing UVS."""
from __future__ import annotations
from datetime import datetime
import logging
import time
from types import SimpleNamespace
from typing import Iterable

log = logging.getLogger(__name__)


class MongoDocumentRepository:
    def __init__(self, store, uvs):
        self.store, self.uvs = store, uvs

    def get(self, document_id): return self.store.get("document", int(document_id), "document_id")
    def get_by_source_id(self, source_document_id):
        rows = self.store.find("document", {"source_document_id": str(source_document_id)}, limit=1)
        return rows[0] if rows else None
    def get_by_uvs_id(self, uvs_doc_id):
        rows = self.store.find("document", {"uvs_doc_id": int(uvs_doc_id), "ingestion_status": "COMPLETED"}, sort=[("document_id", 1)], limit=1)
        return rows[0] if rows else None
    def find_completed_by_hash(self, content_hash, exclude_source_id):
        rows = self.store.find("document", {"content_hash": content_hash, "ingestion_status": "COMPLETED", "source_document_id": {"$ne": str(exclude_source_id)}}, limit=1)
        return rows[0] if rows else None
    def get_many(self, ids):
        ids = list({int(x) for x in ids})
        return {r["document_id"]: r for r in self.store.find("document", {"document_id": {"$in": ids}})}
    def upsert_from_source(self, values):
        sid = str(values["source_document_id"]); old = self.get_by_source_id(sid); now = datetime.now()
        if old:
            self.store.update("document", old["document_id"], "document_id", {**values, "updated_date": now})
            return int(old["document_id"])
        values = {**values, "created_date": now, "updated_date": now}
        return int(self.store.insert("document", values, "document_id"))
    def update(self, document_id, **values):
        if values.get("error_message"): values["error_message"] = str(values["error_message"])[:4000]
        values["updated_date"] = datetime.now()
        self.store.update("document", int(document_id), "document_id", values)
    def list(self, *, search=None, document_type=None, department=None, category=None, status=None,
             allowed_departments=None, offset=0, limit=50, order="updated"):
        q = {}
        for k, v in (("document_type", document_type), ("department", department), ("category", category), ("ingestion_status", status)):
            if v: q[k] = v
        if allowed_departments is not None: q["department"] = {"$in": allowed_departments or ["__none__"]}
        rows = self.store.find("document", q)
        if search:
            term = search.casefold()
            rows = [r for r in rows if any(term in str(r.get(k) or "").casefold() for k in ("document_name", "document_title", "document_description"))]
        key = {"name": "document_name", "modified": "source_modified_date"}.get(order, "updated_date")
        rows.sort(key=lambda r: (r.get(key) is not None, r.get(key)), reverse=(order != "name"))
        return rows[offset:offset+limit], len(rows)
    def distinct(self, column):
        return sorted({r.get(column) for r in self.store.find("document") if r.get(column) is not None}, key=str)
    def status_counts(self):
        out = {}
        for r in self.store.find("document"): out[r.get("ingestion_status", "PENDING")] = out.get(r.get("ingestion_status", "PENDING"), 0) + 1
        return out
    def type_distribution(self):
        out = {}
        for r in self.store.find("document", {"ingestion_status": "COMPLETED"}):
            ext = r.get("file_extension") or "unknown"; out[ext] = out.get(ext, 0) + 1
        return [{"file_extension": k, "count": v} for k, v in sorted(out.items(), key=lambda x: -x[1])]
    def failed(self, limit=100): return self.list(status="FAILED", limit=limit)[0]
    def totals(self): return self.uvs.totals()
    def replace_content(self, *args, **kwargs):
        raise RuntimeError("Copilot never stores chunks or embeddings locally; use the existing Universal Vector Store")
    def get_chunks(self, document_id, page_number=None):
        doc = self.get(document_id)
        if not doc or not doc.get("uvs_doc_id"): return []
        return self.uvs.get_chunks_for_doc(int(doc["uvs_doc_id"]), page_number)
    def get_chunks_by_ids(self, chunk_ids): return self.uvs.get_chunks_by_ids(chunk_ids)
    def index_fingerprint(self, embedding_model):
        started = time.perf_counter()
        log.info("[MONGO-INDEX] Calculating fingerprint: querying UVS embedding stamp")
        stamp = self.uvs.embedding_stamp(embedding_model)
        log.info("[MONGO-INDEX] UVS embedding stamp returned: %s (%.2fs)",
                 stamp, time.perf_counter() - started)
        mongo_started = time.perf_counter()
        log.info("[MONGO-INDEX] Reading completed document metadata from MongoDB")
        docs = self.store.find("document", {"ingestion_status": "COMPLETED"})
        latest = max((d.get("updated_date") for d in docs if d.get("updated_date")), default=None)
        log.info("[MONGO-INDEX] Mongo fingerprint complete: %d docs (%.2fs; total %.2fs)",
                 len(docs), time.perf_counter() - mongo_started, time.perf_counter() - started)
        return tuple(stamp) + (latest, len(docs))

    def iter_index_rows(self, embedding_model, batch_size=2000):
        started = time.perf_counter()
        log.info("[MONGO-INDEX] Loading UVS-to-Copilot document ID mapping from MongoDB")
        mapping = {}
        mapped_docs = self.store.find("document", {"uvs_doc_id": {"$ne": None}, "ingestion_status": "COMPLETED"})
        for d in mapped_docs:
            mapping.setdefault(int(d["uvs_doc_id"]), []).append(int(d["document_id"]))
        log.info("[MONGO-INDEX] Mapping ready: %d Mongo docs across %d UVS IDs (%.2fs)",
                 len(mapped_docs), len(mapping), time.perf_counter() - started)
        batch_no = 0
        for part in self.uvs.iter_index_rows(embedding_model, batch_size):
            batch_no += 1
            expand_started = time.perf_counter()
            expanded = []
            for r in part:
                for local_id in mapping.get(int(r.document_id), []):
                    expanded.append(SimpleNamespace(chunk_id=r.chunk_id, document_id=local_id,
                        chunk_text=r.chunk_text, page_number=r.page_number, section_heading=r.section_heading,
                        embedding_vector=r.embedding_vector))
            log.info("[MONGO-INDEX] Batch %d mapped %d UVS rows to %d Copilot rows in %.2fs",
                     batch_no, len(part), len(expanded), time.perf_counter() - expand_started)
            if expanded:
                yield expanded
        log.info("[MONGO-INDEX] UVS row iteration finished after %.2fs", time.perf_counter() - started)

    def completed_documents(self):
        fields = ("document_id", "document_name", "document_title", "document_description", "document_type",
                  "file_extension", "department", "category", "metadata", "source_modified_date", "total_pages")
        return [{k: d.get(k) for k in fields} for d in self.store.find("document", {"ingestion_status": "COMPLETED", "uvs_doc_id": {"$ne": None}})]
    def complete_from_uvs(self, document_id, uvs_doc_id, auto_terms, doc_values, total_chunks, embedding_model, embedding_dimension):
        self.update(document_id, **doc_values, uvs_doc_id=int(uvs_doc_id), total_chunks=int(total_chunks),
                    embedding_model=embedding_model, embedding_dimension=int(embedding_dimension))
        terms = self.store.find("term", {"document_id": int(document_id), "source": "AUTO"})
        for t in terms: self.store.delete("term", t["term_id"], "term_id")
        for t in auto_terms: self.store.insert("term", {"document_id": int(document_id), **t, "created_date": datetime.now(), "updated_date": datetime.now()}, "term_id")
    def chunk_count_by_doc(self, document_ids):
        out = {}
        for did in document_ids:
            d = self.get(int(did)); out[int(did)] = len(self.uvs.get_chunks_for_doc(int(d["uvs_doc_id"]))) if d and d.get("uvs_doc_id") else 0
        return out
    def delete(self, document_id): return self.store.delete("document", int(document_id), "document_id")
