"""Copilot metadata repository backed by the single MongoDB collection.

The Universal Vector Store remains the source of truth for document content:
UVS_DOCUMENTS, UVS_CHUNKS and UVS_EMBEDDINGS. Existing UVS documents can be
searched and listed even when they have no corresponding Copilot MongoDB row;
they are exposed with the synthetic document ID -UVS_DOC_ID. No MongoDB record
is created for them.

Performance notes
* Listing, counting and facets run in Oracle (COUNT / GROUP BY / OFFSET-FETCH on
  UVS_DOCUMENTS, scalar JSON_VALUE columns, never the metadata CLOB) and in MongoDB
  (indexed queries on copilot_state). The repository never loads all ~9k documents
  into Python to filter, sort or count them.
* Single-document lookups for UVS documents are one indexed query, cached briefly.
"""
from __future__ import annotations

import heapq
import logging
import re
from datetime import datetime
from typing import Iterable

from app.core.perf import TTLCache, timed
from app.database.universal_vector_store import IndexRow

log = logging.getLogger(__name__)

# Copilot documents that are NOT represented by a completed UVS document row.
_UNLINKED = {"$or": [{"ingestion_status": {"$ne": "COMPLETED"}}, {"uvs_doc_id": None}]}
_LINKED = {"ingestion_status": "COMPLETED", "uvs_doc_id": {"$ne": None}}


def _sort_value(value) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%dT%H:%M:%S")
    return str(value)


class MongoDocumentRepository:
    def __init__(self, store, uvs, doc_cache_seconds: float = 300.0):
        self.store, self.uvs = store, uvs
        self._docs = TTLCache("uvs-documents", doc_cache_seconds, max_entries=5000)

    # ------------------------------------------------------------------ helpers
    def _invalidate(self) -> None:
        self._docs.invalidate()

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
            "version": row.get("version", metadata.get("version")),
            "revision": row.get("revision", metadata.get("revision")),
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

    def _linked_uvs_ids(self) -> list[int]:
        ids = []
        for value in self.store.distinct("document", "uvs_doc_id", _LINKED):
            try:
                ids.append(int(value))
            except (TypeError, ValueError):
                log.warning("[MONGO-DOCS] Ignoring invalid uvs_doc_id in Copilot metadata")
        return ids

    def _linked_docs_for(self, uvs_ids: list[int]) -> dict[int, dict]:
        if not uvs_ids:
            return {}
        out = {}
        for doc in self.store.find("document", {**_LINKED, "uvs_doc_id": {"$in": uvs_ids}},
                                   sort=[("document_id", 1)]):
            out.setdefault(int(doc["uvs_doc_id"]), doc)
        return out

    def _uvs_documents(self, uvs_ids: Iterable[int]) -> dict[int, dict]:
        """Normalised UVS-only documents by UVS id: one IN query for the cache misses."""
        ids = list(dict.fromkeys(int(x) for x in uvs_ids))
        out: dict[int, dict] = {}
        missing = []
        for uvs_id in ids:
            hit, value = self._docs.get(uvs_id)
            if hit:
                if value is not None:
                    out[uvs_id] = value
            else:
                missing.append(uvs_id)
        if missing and self.uvs is not None:
            with timed("uvs.get_documents", rows=len(missing)):
                rows = self.uvs.get_documents(missing)
            for uvs_id in missing:
                row = rows.get(uvs_id)
                doc = self._normalise_uvs_document(row) if row else None
                self._docs.put(uvs_id, doc)
                if doc is not None:
                    out[uvs_id] = doc
        return out

    # ------------------------------------------------------------------ basic lookup
    def get(self, document_id):
        document_id = int(document_id)
        if document_id < 0:
            return self._uvs_documents([abs(document_id)]).get(abs(document_id))
        return self.store.get("document", document_id, "document_id")

    def get_by_source_id(self, source_document_id):
        rows = self.store.find("document", {"source_document_id": str(source_document_id)}, limit=1)
        return rows[0] if rows else None

    def get_by_uvs_id(self, uvs_doc_id):
        rows = self.store.find("document", {"uvs_doc_id": int(uvs_doc_id), "ingestion_status": "COMPLETED"},
                               sort=[("document_id", 1)], limit=1)
        if rows:
            return rows[0]
        return self._uvs_documents([int(uvs_doc_id)]).get(int(uvs_doc_id))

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
        negative = [abs(x) for x in ids if x < 0]
        for uvs_id, doc in self._uvs_documents(negative).items():
            out[-uvs_id] = doc
        return out

    # ------------------------------------------------------------------ metadata writes
    def upsert_from_source(self, values):
        sid = str(values["source_document_id"])
        old = self.get_by_source_id(sid)
        now = datetime.now()
        self._invalidate()
        if old:
            self.store.update("document", old["document_id"], "document_id", {**values, "updated_date": now})
            return int(old["document_id"])
        values = {**values, "created_date": now, "updated_date": now}
        return int(self.store.insert("document", values, "document_id"))

    def update(self, document_id, **values):
        if int(document_id) < 0:
            raise ValueError("UVS-only document metadata is read-only in the Copilot")
        if values.get("error_message"):
            values["error_message"] = str(values["error_message"])[:4000]
        values["updated_date"] = datetime.now()
        self.store.update("document", int(document_id), "document_id", values)
        self._invalidate()

    # ------------------------------------------------------------------ listing / facets
    @staticmethod
    def _mongo_filter(search, document_type, department, category, status, allowed_departments) -> dict:
        clauses: list[dict] = [_UNLINKED]
        if search:
            rx = {"$regex": re.escape(search), "$options": "i"}
            clauses.append({"$or": [{"document_name": rx}, {"document_title": rx}, {"document_description": rx}]})
        for key, value in (("document_type", document_type), ("department", department), ("category", category),
                           ("ingestion_status", status)):
            if value:
                clauses.append({key: value})
        if allowed_departments is not None:
            clauses.append({"department": {"$in": list(allowed_departments)}})
        return {"$and": clauses}

    def list(self, *, search=None, document_type=None, department=None, category=None, status=None,
             allowed_departments=None, offset=0, limit=50, order="updated"):
        """
        One page of documents: Copilot (Mongo) documents merged with UVS documents.

        Oracle sorts/filters/pages the UVS catalogue; MongoDB does the same for Copilot
        documents that are not represented by a completed UVS row. Only `limit` plus the
        number of such Mongo documents are read from Oracle for any page, so deep pages
        stay cheap and nothing is filtered or sorted over the whole catalogue in Python.
        """
        offset, limit = max(0, int(offset)), max(1, int(limit))
        n = offset + limit
        field = {"name": "document_name", "modified": "source_modified_date"}.get(order, "updated_date")
        descending = order != "name"

        def key(row: dict):
            value = _sort_value(row.get(field) if field != "document_name" else row.get("document_name"))
            if order == "name":
                return (value is None, value or "")
            return (value is not None, value or "")

        with timed("documents.list.mongo") as t:
            mongo_q = self._mongo_filter(search, document_type, department, category, status, allowed_departments)
            mongo_total = self.store.count("document", mongo_q)
            mongo_rows = self.store.find("document", mongo_q, sort=[(field, -1 if descending else 1)], limit=n)
            mongo_rows.sort(key=key, reverse=descending)
            t["rows"] = len(mongo_rows)
            t["total"] = mongo_total

        uvs_total, uvs_rows, window_start = 0, [], 0
        if self.uvs is not None and (not status or status == "COMPLETED"):
            linked = self._linked_uvs_ids()
            filters = {"search": search, "document_type": document_type, "department": department,
                       "category": category, "allowed_departments": allowed_departments, "include_ids": linked}
            window_start = max(0, offset - mongo_total)
            with timed("documents.list.oracle") as t:
                uvs_total = self.uvs.catalog_count(filters)
                raw = self.uvs.catalog_page(filters, order, window_start, n - window_start)
                t["rows"] = len(raw)
                t["total"] = uvs_total
            overlay = self._linked_docs_for([r["uvs_doc_id"] for r in raw])
            # Sort keys come from the UVS row (the order Oracle returned), even when a linked
            # Copilot record is shown instead. List rows carry only listing fields; full
            # metadata is read when a document is opened.
            for r in raw:
                normalised = self._normalise_uvs_document(r)
                uvs_rows.append((key(normalised), overlay.get(r["uvs_doc_id"]) or normalised))
        mongo_items = [(key(m), m) for m in mongo_rows]

        # Exact merge: Mongo rows that sort before the first fetched UVS row lie before this page.
        if window_start > 0 and uvs_rows:
            first = uvs_rows[0][0]
            is_before = [(k > first) if descending else (k < first) for k, _ in mongo_items]
            rest = [item for item, b in zip(mongo_items, is_before) if not b]
            start_position = window_start + sum(is_before)
        else:
            rest, start_position = mongo_items, 0
        merged = list(heapq.merge(uvs_rows, rest, key=lambda item: item[0], reverse=descending))
        page = [doc for _, doc in merged[offset - start_position: offset - start_position + limit]]
        return page, mongo_total + uvs_total

    def distinct(self, column):
        values = {v for v in self.store.distinct("document", column) if v not in (None, "")}
        if self.uvs is not None:
            values.update(self.uvs.catalog_distinct(column))
        return sorted(values, key=str)

    def status_counts(self):
        out: dict[str, int] = {}
        for row in self.store.aggregate("document", [
                {"$match": _UNLINKED}, {"$group": {"_id": "$ingestion_status", "n": {"$sum": 1}}}]):
            out[row["_id"] or "PENDING"] = out.get(row["_id"] or "PENDING", 0) + int(row["n"])
        if self.uvs is not None:
            completed = self.uvs.catalog_count({"include_ids": self._linked_uvs_ids()})
            out["COMPLETED"] = out.get("COMPLETED", 0) + completed
        return out

    def type_distribution(self):
        out: dict[str, int] = {}
        for row in self.store.aggregate("document", [
                {"$match": {"$and": [_UNLINKED, {"ingestion_status": "COMPLETED"}]}},
                {"$group": {"_id": "$file_extension", "n": {"$sum": 1}}}]):
            ext = row["_id"] or "unknown"
            out[ext] = out.get(ext, 0) + int(row["n"])
        if self.uvs is not None:
            for ext, n in self.uvs.catalog_type_counts().items():
                out[ext] = out.get(ext, 0) + n
        return [{"file_extension": k, "count": v} for k, v in sorted(out.items(), key=lambda kv: -kv[1])]

    def failed(self, limit=100):
        return self.store.find("document", {"ingestion_status": "FAILED"},
                               sort=[("updated_date", -1)], limit=int(limit))

    def totals(self):
        return self.uvs.totals()

    # ------------------------------------------------------------------ chunks / vectors
    def replace_content(self, *args, **kwargs):
        raise RuntimeError(
            "Copilot does not store chunks or embeddings locally; use the existing Universal Vector Store"
        )

    def _uvs_id_for(self, document_id) -> int | None:
        document_id = int(document_id)
        if document_id < 0:
            return abs(document_id)
        doc = self.store.get("document", document_id, "document_id")
        uvs_id = doc.get("uvs_doc_id") if doc else None
        return int(uvs_id) if uvs_id else None

    def get_chunks(self, document_id, page_number=None):
        uvs_id = self._uvs_id_for(document_id)
        if not uvs_id:
            return []
        return self.uvs.get_chunks_for_doc(int(uvs_id), page_number)

    def section_headings(self, document_id, limit: int = 200) -> list[str]:
        uvs_id = self._uvs_id_for(document_id)
        if not uvs_id:
            return []
        if hasattr(self.uvs, "section_headings"):
            return self.uvs.section_headings(uvs_id, limit)
        return list(dict.fromkeys(c["section_heading"] for c in self.uvs.get_chunks_for_doc(uvs_id)
                                  if c.get("section_heading")))[:limit]

    def get_chunks_by_ids(self, chunk_ids):
        return self.uvs.get_chunks_by_ids(chunk_ids)

    def index_fingerprint(self, embedding_model):
        """Aggregates only: UVS vector/document stamps + linked Copilot document stamp."""
        if hasattr(self.uvs, "index_stamp"):
            uvs_stamp = tuple(self.uvs.index_stamp(embedding_model))
        else:
            uvs_stamp = tuple(self.uvs.embedding_stamp(embedding_model))
        mongo = self.store.aggregate("document", [
            {"$match": _LINKED},
            {"$group": {"_id": None, "n": {"$sum": 1}, "latest": {"$max": "$updated_date"}}}])
        m = mongo[0] if mongo else {}
        return uvs_stamp + (m.get("n", 0), m.get("latest"))

    def iter_index_rows(self, embedding_model, batch_size=5000):
        """
        Every matching UVS chunk/vector. A Mongo mapping is used when it exists;
        otherwise the synthetic document ID -UVS_DOC_ID. Missing Mongo metadata never
        causes an existing UVS chunk to be dropped.
        """
        mapping: dict[int, list[int]] = {}
        for doc in self.store.find("document", _LINKED, projection={"uvs_doc_id": 1, "document_id": 1}):
            try:
                mapping.setdefault(int(doc["uvs_doc_id"]), []).append(int(doc["document_id"]))
            except (KeyError, TypeError, ValueError):
                log.warning("[MONGO-INDEX] Skipping invalid Mongo-to-UVS document mapping")
        log.info("[MONGO-INDEX] Existing Copilot mappings: %d UVS document IDs", len(mapping))
        total = 0
        for part in self.uvs.iter_index_rows(embedding_model, batch_size):
            expanded = []
            for row in part:
                uvs_doc_id = int(row.document_id)
                targets = mapping.get(uvs_doc_id)
                if targets is None and isinstance(row, IndexRow):
                    expanded.append(row._replace(document_id=-uvs_doc_id))
                    continue
                for target in targets or [-uvs_doc_id]:
                    expanded.append(IndexRow(row.chunk_id, target, row.chunk_text, row.page_number,
                                             row.section_heading, row.embedding_vector))
            total += len(expanded)
            if expanded:
                yield expanded
        log.info("[MONGO-INDEX] Finished UVS-to-search-index stream: %d index rows", total)

    def completed_documents(self):
        mongo_docs = self.store.find("document", _LINKED)
        linked_ids = set()
        for doc in mongo_docs:
            try:
                linked_ids.add(int(doc["uvs_doc_id"]))
            except (KeyError, TypeError, ValueError):
                continue
        uvs_only = []
        if self.uvs is not None:
            for row in self.uvs.completed_documents():
                if int(row["uvs_doc_id"]) not in linked_ids:
                    uvs_only.append(self._normalise_uvs_document(row))
        log.info("[MONGO-INDEX] Completed metadata: %d Mongo-linked docs + %d UVS-only docs",
                 len(mongo_docs), len(uvs_only))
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
        terms = self.store.find("term", {"document_id": int(document_id), "source": "AUTO"})
        for term in terms:
            self.store.delete("term", term["term_id"], "term_id")
        for term in auto_terms:
            self.store.insert("term", {
                "document_id": int(document_id),
                **term,
                "created_date": datetime.now(),
                "updated_date": datetime.now(),
            }, "term_id")
        self._invalidate()

    def chunk_count_by_doc(self, document_ids: Iterable[int]):
        resolved = {int(d): self._uvs_id_for(d) for d in document_ids}
        uvs_ids = [u for u in resolved.values() if u]
        if hasattr(self.uvs, "chunk_counts"):
            counts = self.uvs.chunk_counts(uvs_ids)
        else:
            counts = {u: len(self.uvs.get_chunks_for_doc(u)) for u in uvs_ids}
        return {d: counts.get(u, 0) if u else 0 for d, u in resolved.items()}

    def delete(self, document_id):
        if int(document_id) < 0:
            return False
        self._invalidate()
        return self.store.delete("document", int(document_id), "document_id")
