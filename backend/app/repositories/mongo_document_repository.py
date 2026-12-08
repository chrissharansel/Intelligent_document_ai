"""Copilot metadata repository backed by the single MongoDB collection.

The Universal Vector Store remains the source of truth for document content:
UVS_DOCUMENTS, UVS_CHUNKS and UVS_EMBEDDINGS. Existing UVS documents can be
searched even when they have no corresponding Copilot MongoDB metadata row.

For UVS documents not linked to a Copilot metadata row, this repository exposes
an in-memory synthetic document ID of -UVS_DOC_ID. No MongoDB record is created.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime
from types import SimpleNamespace
from typing import Iterable

log = logging.getLogger(__name__)


class MongoDocumentRepository:
    def __init__(self, store, uvs):
        self.store, self.uvs = store, uvs
        self._uvs_catalog_cache: dict[int, dict] | None = None

    # ------------------------------------------------------------------ UVS catalogue
    def _uvs_catalog(self, refresh: bool = False) -> dict[int, dict]:
        """Return completed UVS documents keyed by UVS DOC_ID, cached in memory."""
        if self._uvs_catalog_cache is None or refresh:
            if self.uvs is None:
                self._uvs_catalog_cache = {}
            else:
                started = time.perf_counter()
                rows = self.uvs.completed_documents()
                self._uvs_catalog_cache = {
                    int(row["uvs_doc_id"]): self._normalise_uvs_document(row)
                    for row in rows
                }
                log.info("[MONGO-DOCS] Loaded %d completed UVS document records in %.2fs",
                         len(self._uvs_catalog_cache), time.perf_counter() - started)
        return self._uvs_catalog_cache

    @staticmethod
    def _normalise_uvs_document(row: dict) -> dict:
        """Convert a UVS document row into the Copilot document response shape."""
        uvs_id = int(row["uvs_doc_id"])
        metadata = row.get("metadata") or {}
        return {
            "document_id": -uvs_id,
            "uvs_doc_id": uvs_id,
            "source_document_id": row.get("source_document_id"),
            "source_key": row.get("source_key"),
            "document_name": row.get("document_name") or f"UVS document {uvs_id}",
            "document_title": row.get("document_title") or row.get("document_name") or f"UVS document {uvs_id}",
            "document_description": row.get("document_description"),
            "document_type": row.get("document_type"),
            "file_extension": row.get("file_extension"),
            "mime_type": row.get("mime_type"),
            "file_size": row.get("file_size"),
            "department": row.get("department"),
            "category": row.get("category"),
            "version": metadata.get("version"),
            "revision": metadata.get("revision"),
            "ingestion_status": "COMPLETED",
            "processing_status": "COMPLETED",
            "total_chunks": int(row.get("total_chunks") or 0),
            "total_pages": row.get("total_pages"),
            "embedding_model": row.get("embedding_model"),
            "embedding_dimension": row.get("embedding_dimension"),
            "ocr_used": row.get("ocr_used"),
            "created_date": None,
            "updated_date": row.get("source_modified_date"),
            "last_ingested_date": row.get("source_modified_date"),
            "source_modified_date": row.get("source_modified_date"),
            "error_message": None,
            "retry_count": 0,
            "metadata": metadata,
            "uvs_only": True,
        }

    def _linked_uvs_ids(self) -> set[int]:
        linked = set()
        for doc in self.store.find(
            "document",
            {"uvs_doc_id": {"$ne": None}, "ingestion_status": "COMPLETED"},
        ):
            try:
                if doc.get("uvs_doc_id") is not None:
                    linked.add(int(doc["uvs_doc_id"]))
            except (TypeError, ValueError):
                log.warning("[MONGO-DOCS] Ignoring invalid uvs_doc_id in Copilot metadata")
        return linked

    def _all_documents(self) -> list[dict]:
        """Mongo documents plus UVS-only documents not yet linked in Mongo."""
        mongo_docs = self.store.find("document")
        linked = self._linked_uvs_ids()
        uvs_only = [
            doc for uvs_id, doc in self._uvs_catalog().items()
            if uvs_id not in linked
        ]
        return mongo_docs + uvs_only

    # ------------------------------------------------------------------ basic lookup
    def get(self, document_id):
        document_id = int(document_id)
        if document_id < 0:
            return self._uvs_catalog().get(abs(document_id))
        return self.store.get("document", document_id, "document_id")

    def get_by_source_id(self, source_document_id):
        rows = self.store.find("document", {"source_document_id": str(source_document_id)}, limit=1)
        return rows[0] if rows else None

    def get_by_uvs_id(self, uvs_doc_id):
        rows = self.store.find(
            "document",
            {"uvs_doc_id": int(uvs_doc_id), "ingestion_status": "COMPLETED"},
            sort=[("document_id", 1)],
            limit=1,
        )
        if rows:
            return rows[0]
        return self._uvs_catalog().get(int(uvs_doc_id))

    def find_completed_by_hash(self, content_hash, exclude_source_id):
        rows = self.store.find("document", {
            "content_hash": content_hash,
            "ingestion_status": "COMPLETED",
            "source_document_id": {"$ne": str(exclude_source_id)},
        }, limit=1)
        return rows[0] if rows else None

    def get_many(self, ids):
        ids = list({int(x) for x in ids})
        positive = [x for x in ids if x >= 0]
        out = {
            int(r["document_id"]): r
            for r in self.store.find("document", {"document_id": {"$in": positive}})
        } if positive else {}
        catalog = self._uvs_catalog()
        for ident in ids:
            if ident < 0:
                doc = catalog.get(abs(ident))
                if doc:
                    out[ident] = doc
        return out

    # ------------------------------------------------------------------ metadata writes
    def upsert_from_source(self, values):
        sid = str(values["source_document_id"])
        old = self.get_by_source_id(sid)
        now = datetime.now()
        if old:
            self.store.update("document", old["document_id"], "document_id",
                              {**values, "updated_date": now})
            self._uvs_catalog_cache = None
            return int(old["document_id"])
        values = {**values, "created_date": now, "updated_date": now}
        result = int(self.store.insert("document", values, "document_id"))
        self._uvs_catalog_cache = None
        return result

    def update(self, document_id, **values):
        if int(document_id) < 0:
            raise ValueError("UVS-only document metadata is read-only in the Copilot")
        if values.get("error_message"):
            values["error_message"] = str(values["error_message"])[:4000]
        values["updated_date"] = datetime.now()
        self.store.update("document", int(document_id), "document_id", values)
        self._uvs_catalog_cache = None

    # ------------------------------------------------------------------ listing / facets
    def list(self, *, search=None, document_type=None, department=None, category=None, status=None,
             allowed_departments=None, offset=0, limit=50, order="updated"):
        rows = self._all_documents()
        if search:
            term = search.casefold()
            rows = [r for r in rows if any(
                term in str(r.get(k) or "").casefold()
                for k in ("document_name", "document_title", "document_description")
            )]
        for key, value in (
            ("document_type", document_type),
            ("department", department),
            ("category", category),
            ("ingestion_status", status),
        ):
            if value:
                rows = [r for r in rows if r.get(key) == value]
        if allowed_departments is not None:
            allowed = set(allowed_departments)
            rows = [r for r in rows if r.get("department") in allowed]
        sort_key = {
            "name": "document_name",
            "modified": "source_modified_date",
        }.get(order, "updated_date")
        rows.sort(
            key=lambda r: (r.get(sort_key) is not None, str(r.get(sort_key) or "")),
            reverse=(order != "name"),
        )
        return rows[offset:offset + limit], len(rows)

    def distinct(self, column):
        return sorted({
            r.get(column) for r in self._all_documents()
            if r.get(column) is not None
        }, key=str)

    def status_counts(self):
        out = {}
        for row in self._all_documents():
            status = row.get("ingestion_status", "PENDING")
            out[status] = out.get(status, 0) + 1
        return out

    def type_distribution(self):
        out = {}
        for row in self._all_documents():
            if row.get("ingestion_status") != "COMPLETED":
                continue
            ext = row.get("file_extension") or "unknown"
            out[ext] = out.get(ext, 0) + 1
        return [{"file_extension": key, "count": value}
                for key, value in sorted(out.items(), key=lambda item: -item[1])]

    def failed(self, limit=100):
        return self.list(status="FAILED", limit=limit)[0]

    def totals(self):
        return self.uvs.totals()

    # ------------------------------------------------------------------ chunks / vectors
    def replace_content(self, *args, **kwargs):
        raise RuntimeError(
            "Copilot does not store chunks or embeddings locally; use the existing Universal Vector Store"
        )

    def get_chunks(self, document_id, page_number=None):
        doc = self.get(int(document_id))
        if not doc:
            return []
        uvs_id = doc.get("uvs_doc_id")
        if not uvs_id and int(document_id) < 0:
            uvs_id = abs(int(document_id))
        if not uvs_id:
            return []
        return self.uvs.get_chunks_for_doc(int(uvs_id), page_number)

    def get_chunks_by_ids(self, chunk_ids):
        return self.uvs.get_chunks_by_ids(chunk_ids)

    def index_fingerprint(self, embedding_model):
        stamp = self.uvs.embedding_stamp(embedding_model)
        docs = self.store.find("document", {"ingestion_status": "COMPLETED"})
        latest = max(
            (d.get("updated_date") for d in docs if d.get("updated_date")),
            default=None,
        )
        catalog = self._uvs_catalog()
        return tuple(stamp) + (latest, len(docs), len(catalog))

    def iter_index_rows(self, embedding_model, batch_size=2000):
        """
        Read every matching UVS chunk/vector. A Mongo mapping is used when it
        exists; otherwise use a negative synthetic document ID (-UVS_DOC_ID).
        Missing Mongo metadata never causes an existing UVS chunk to be dropped.
        """
        mapping = {}
        for doc in self.store.find(
            "document",
            {"uvs_doc_id": {"$ne": None}, "ingestion_status": "COMPLETED"},
        ):
            try:
                mapping.setdefault(int(doc["uvs_doc_id"]), []).append(int(doc["document_id"]))
            except (KeyError, TypeError, ValueError):
                log.warning("[MONGO-INDEX] Skipping invalid Mongo-to-UVS document mapping")

        log.info("[MONGO-INDEX] Existing Copilot mappings: %d UVS document IDs",
                 len(mapping))
        total = 0
        for batch_number, part in enumerate(
            self.uvs.iter_index_rows(embedding_model, batch_size), start=1
        ):
            expanded = []
            for row in part:
                uvs_doc_id = int(row.document_id)
                local_ids = mapping.get(uvs_doc_id)
                target_ids = local_ids if local_ids else [-uvs_doc_id]
                for target_id in target_ids:
                    expanded.append(SimpleNamespace(
                        chunk_id=row.chunk_id,
                        document_id=target_id,
                        chunk_text=row.chunk_text,
                        page_number=row.page_number,
                        section_heading=row.section_heading,
                        embedding_vector=row.embedding_vector,
                    ))
            total += len(expanded)
            log.info(
                "[MONGO-INDEX] Batch %d: passed through %d UVS rows as %d index rows; cumulative=%d",
                batch_number, len(part), len(expanded), total,
            )
            if expanded:
                yield expanded
        log.info("[MONGO-INDEX] Finished UVS-to-search-index stream: %d index rows", total)

    def completed_documents(self):
        mongo_docs = self.store.find(
            "document",
            {"ingestion_status": "COMPLETED", "uvs_doc_id": {"$ne": None}},
        )
        linked_ids = set()
        for doc in mongo_docs:
            try:
                linked_ids.add(int(doc["uvs_doc_id"]))
            except (KeyError, TypeError, ValueError):
                continue
        uvs_only = [
            doc for uvs_id, doc in self._uvs_catalog().items()
            if uvs_id not in linked_ids
        ]
        log.info(
            "[MONGO-INDEX] Completed metadata: %d Mongo-linked docs + %d UVS-only docs",
            len(mongo_docs), len(uvs_only),
        )
        return mongo_docs + uvs_only

    def complete_from_uvs(self, document_id, uvs_doc_id, auto_terms, doc_values,
                          total_chunks, embedding_model, embedding_dimension):
        self.update(
            document_id,
            **doc_values,
            uvs_doc_id=int(uvs_doc_id),
            total_chunks=int(total_chunks),
            embedding_model=embedding_model,
            embedding_dimension=int(embedding_dimension),
        )
        terms = self.store.find("term", {
            "document_id": int(document_id),
            "source": "AUTO",
        })
        for term in terms:
            self.store.delete("term", term["term_id"], "term_id")
        for term in auto_terms:
            self.store.insert("term", {
                "document_id": int(document_id),
                **term,
                "created_date": datetime.now(),
                "updated_date": datetime.now(),
            }, "term_id")
        self._uvs_catalog_cache = None

    def chunk_count_by_doc(self, document_ids: Iterable[int]):
        out = {}
        for document_id in document_ids:
            doc = self.get(int(document_id))
            uvs_id = doc.get("uvs_doc_id") if doc else None
            if not uvs_id and int(document_id) < 0:
                uvs_id = abs(int(document_id))
            out[int(document_id)] = (
                len(self.uvs.get_chunks_for_doc(int(uvs_id))) if uvs_id else 0
            )
        return out

    def delete(self, document_id):
        if int(document_id) < 0:
            return False
        self._uvs_catalog_cache = None
        return self.store.delete("document", int(document_id), "document_id")
