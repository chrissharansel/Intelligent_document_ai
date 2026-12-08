"""Copilot document metadata; chunk/vector reads are delegated to the shared UVS."""
from __future__ import annotations

from typing import Iterable, Sequence

import numpy as np
from sqlalchemy import and_, delete, func, insert, or_, select, update

from app.database.vector_db import VectorDatabase
from app.models.tables import document_chunks, document_embeddings, document_terms, documents, local_now


def vector_to_blob(vec: np.ndarray) -> bytes:
    return np.asarray(vec, dtype="<f4").tobytes()


def blob_to_vector(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype="<f4")


def _row(r) -> dict | None:
    return dict(r._mapping) if r is not None else None


class DocumentRepository:
    def __init__(self, db: VectorDatabase, uvs=None):
        self.db = db
        self.uvs = uvs

    # ---------------------------------------------------------------- documents
    def get(self, document_id: int) -> dict | None:
        with self.db.connect() as c:
            return _row(c.execute(select(documents).where(documents.c.document_id == document_id)).first())

    def get_by_source_id(self, source_document_id: str) -> dict | None:
        with self.db.connect() as c:
            return _row(c.execute(select(documents).where(
                documents.c.source_document_id == str(source_document_id))).first())

    def get_by_uvs_id(self, uvs_doc_id: int) -> dict | None:
        with self.db.connect() as c:
            return _row(c.execute(select(documents).where(
                documents.c.uvs_doc_id == int(uvs_doc_id),
                documents.c.ingestion_status == "COMPLETED").order_by(documents.c.document_id).limit(1)).first())

    def find_completed_by_hash(self, content_hash: str, exclude_source_id: str) -> dict | None:
        with self.db.connect() as c:
            return _row(c.execute(select(documents).where(and_(
                documents.c.content_hash == content_hash, documents.c.ingestion_status == "COMPLETED",
                documents.c.source_document_id != str(exclude_source_id))).limit(1)).first())

    def get_many(self, ids: Iterable[int]) -> dict[int, dict]:
        ids = list({int(i) for i in ids})
        out: dict[int, dict] = {}
        with self.db.connect() as c:
            for i in range(0, len(ids), 500):
                for r in c.execute(select(documents).where(documents.c.document_id.in_(ids[i:i + 500]))):
                    out[r.document_id] = dict(r._mapping)
        return out

    def upsert_from_source(self, values: dict) -> int:
        """Insert or update the document row for a source document; returns document_id."""
        sid = str(values["source_document_id"])
        with self.db.begin() as c:
            existing = c.execute(select(documents.c.document_id).where(
                documents.c.source_document_id == sid)).scalar()
            if existing is None:
                res = c.execute(insert(documents).values(**values))
                return int(res.inserted_primary_key[0])
            c.execute(update(documents).where(documents.c.document_id == existing).values(
                **values, updated_date=local_now()))
            return int(existing)

    def update(self, document_id: int, **values) -> None:
        if not values:
            return
        if "error_message" in values and values["error_message"]:
            values["error_message"] = str(values["error_message"])[:4000]
        with self.db.begin() as c:
            c.execute(update(documents).where(documents.c.document_id == document_id).values(
                **values, updated_date=local_now()))

    def list(self, *, search: str | None = None, document_type: str | None = None, department: str | None = None,
             category: str | None = None, status: str | None = None, allowed_departments: list[str] | None = None,
             offset: int = 0, limit: int = 50, order: str = "updated") -> tuple[list[dict], int]:
        conds = []
        if search:
            like = f"%{search.lower()}%"
            conds.append(or_(func.lower(documents.c.document_name).like(like),
                             func.lower(documents.c.document_title).like(like),
                             func.lower(documents.c.document_description).like(like)))
        for col, val in ((documents.c.document_type, document_type), (documents.c.department, department),
                         (documents.c.category, category), (documents.c.ingestion_status, status)):
            if val:
                conds.append(col == val)
        if allowed_departments is not None:
            conds.append(documents.c.department.in_(allowed_departments or ["__none__"]))
        where = and_(*conds) if conds else None
        order_col = {"name": documents.c.document_name, "updated": documents.c.updated_date.desc(),
                     "modified": documents.c.source_modified_date.desc()}.get(order, documents.c.updated_date.desc())
        q = select(documents)
        cq = select(func.count()).select_from(documents)
        if where is not None:
            q, cq = q.where(where), cq.where(where)
        with self.db.connect() as c:
            total = c.execute(cq).scalar_one()
            rows = [dict(r._mapping) for r in c.execute(q.order_by(order_col, documents.c.document_id)
                                                         .offset(offset).limit(limit))]
        return rows, total

    def distinct(self, column: str) -> list[str]:
        col = documents.c[column]
        with self.db.connect() as c:
            return [r[0] for r in c.execute(select(col).where(col.is_not(None)).distinct().order_by(col))]

    def status_counts(self) -> dict[str, int]:
        with self.db.connect() as c:
            return {r[0]: r[1] for r in c.execute(select(documents.c.ingestion_status, func.count())
                                                   .group_by(documents.c.ingestion_status))}

    def type_distribution(self) -> list[dict]:
        with self.db.connect() as c:
            return [{"file_extension": r[0] or "unknown", "count": r[1]} for r in c.execute(
                select(documents.c.file_extension, func.count()).where(documents.c.ingestion_status == "COMPLETED")
                .group_by(documents.c.file_extension).order_by(func.count().desc()))]

    def failed(self, limit: int = 100) -> list[dict]:
        rows, _ = self.list(status="FAILED", limit=limit)
        return rows

    def totals(self) -> dict:
        if self.uvs is not None:
            return self.uvs.totals()
        with self.db.connect() as c:
            chunks = c.execute(select(func.count()).select_from(document_chunks)).scalar_one()
            embs = c.execute(select(func.count()).select_from(document_embeddings)).scalar_one()
        return {"chunks": chunks, "embeddings": embs}

    # ---------------------------------------------------------------- content
    def replace_content(self, document_id: int, batches: Iterable[tuple[Sequence[dict], np.ndarray]],
                        embedding_model: str, auto_terms: list[dict], doc_values: dict) -> int:
        """
        Replace all chunks, embeddings and auto-extracted terms of a document in ONE
        transaction. `batches` is consumed lazily (embedding happens as we go).
        """
        if self.uvs is not None:
            raise RuntimeError("Local chunk/embedding writes are disabled; use the shared Universal Vector Store")
        total = 0
        dim = None
        with self.db.begin() as c:
            c.execute(delete(document_embeddings).where(document_embeddings.c.document_id == document_id))
            c.execute(delete(document_chunks).where(document_chunks.c.document_id == document_id))
            c.execute(delete(document_terms).where(and_(document_terms.c.document_id == document_id,
                                                        document_terms.c.source == "AUTO")))
            for chunks, vectors in batches:
                if not chunks:
                    continue
                vectors = np.asarray(vectors, dtype=np.float32)
                dim = vectors.shape[1]
                # bulk insert (sequence values are generated inline), then read the ids back
                c.execute(insert(document_chunks), [{"document_id": document_id, **ch} for ch in chunks])
                indexes = [ch["chunk_index"] for ch in chunks]
                id_by_index = dict(c.execute(
                    select(document_chunks.c.chunk_index, document_chunks.c.chunk_id).where(and_(
                        document_chunks.c.document_id == document_id,
                        document_chunks.c.chunk_index.between(min(indexes), max(indexes))))).all())
                norms = np.linalg.norm(vectors, axis=1, keepdims=True)
                norms[norms == 0] = 1.0
                unit = vectors / norms
                c.execute(insert(document_embeddings), [
                    {"document_id": document_id, "chunk_id": id_by_index[ch["chunk_index"]],
                     "embedding_model": embedding_model, "embedding_dimension": dim,
                     "embedding_vector": vector_to_blob(unit[i])}
                    for i, ch in enumerate(chunks)])
                total += len(chunks)
            for t in auto_terms:
                c.execute(insert(document_terms).values(document_id=document_id, **t))
            c.execute(update(documents).where(documents.c.document_id == document_id).values(
                **doc_values, total_chunks=total, embedding_model=embedding_model, embedding_dimension=dim,
                updated_date=local_now()))
        return total

    def get_chunks(self, document_id: int, page_number: int | None = None) -> list[dict]:
        if self.uvs is not None:
            doc = self.get(document_id)
            if not doc or not doc.get("uvs_doc_id"):
                return []
            return self.uvs.get_chunks_for_doc(int(doc["uvs_doc_id"]), page_number)
        q = select(document_chunks).where(document_chunks.c.document_id == document_id)
        if page_number is not None:
            q = q.where(document_chunks.c.page_number == page_number)
        with self.db.connect() as c:
            return [dict(r._mapping) for r in c.execute(q.order_by(document_chunks.c.chunk_index))]

    def get_chunks_by_ids(self, chunk_ids: Iterable[int]) -> dict[int, dict]:
        ids = list({int(i) for i in chunk_ids})
        if self.uvs is not None:
            return self.uvs.get_chunks_by_ids(ids)
        out = {}
        with self.db.connect() as c:
            for i in range(0, len(ids), 500):
                for r in c.execute(select(document_chunks).where(document_chunks.c.chunk_id.in_(ids[i:i + 500]))):
                    out[r.chunk_id] = dict(r._mapping)
        return out

    def index_fingerprint(self, embedding_model: str) -> tuple:
        if self.uvs is not None:
            stamp = self.uvs.embedding_stamp(embedding_model)
            with self.db.connect() as c:
                d = c.execute(select(func.max(documents.c.updated_date), func.count())
                              .select_from(documents).where(documents.c.ingestion_status == "COMPLETED")).first()
            return tuple(stamp) + tuple(d)
        with self.db.connect() as c:
            e = c.execute(select(func.count(), func.max(document_embeddings.c.embedding_id),
                                 func.sum(document_embeddings.c.embedding_id))
                          .where(document_embeddings.c.embedding_model == embedding_model)).first()
            d = c.execute(select(func.max(documents.c.updated_date), func.count())
                          .select_from(documents)).first()
        return (tuple(e), tuple(d))

    def iter_index_rows(self, embedding_model: str, batch_size: int = 2000):
        if self.uvs is not None:
            mapping = {}
            with self.db.connect() as c:
                for r in c.execute(select(documents.c.uvs_doc_id, documents.c.document_id).where(
                        documents.c.uvs_doc_id.is_not(None), documents.c.ingestion_status == "COMPLETED")
                        .order_by(documents.c.document_id)):
                    mapping.setdefault(int(r.uvs_doc_id), []).append(int(r.document_id))
            for part in self.uvs.iter_index_rows(embedding_model, batch_size):
                expanded = []
                for r in part:
                    for local_doc_id in mapping.get(r.document_id, []):
                        expanded.append(type(r)(chunk_id=r.chunk_id, document_id=local_doc_id,
                                                 chunk_text=r.chunk_text, page_number=r.page_number,
                                                 section_heading=r.section_heading,
                                                 embedding_vector=r.embedding_vector))
                yield expanded
            return
        q = (select(document_chunks.c.chunk_id, document_chunks.c.document_id, document_chunks.c.chunk_text,
                    document_chunks.c.page_number, document_chunks.c.section_heading,
                    document_embeddings.c.embedding_vector)
             .join(document_embeddings, and_(document_embeddings.c.chunk_id == document_chunks.c.chunk_id,
                                             document_embeddings.c.embedding_model == embedding_model))
             .join(documents, documents.c.document_id == document_chunks.c.document_id)
             .where(documents.c.ingestion_status == "COMPLETED")
             .order_by(document_chunks.c.chunk_id))
        with self.db.connect() as c:
            result = c.execution_options(stream_results=True, yield_per=batch_size).execute(q)
            for part in result.partitions(batch_size):
                yield part

    def completed_documents(self) -> list[dict]:
        if self.uvs is not None:
            with self.db.connect() as c:
                return [dict(r._mapping) for r in c.execute(select(
                    documents.c.document_id, documents.c.document_name, documents.c.document_title,
                    documents.c.document_description, documents.c.document_type, documents.c.file_extension,
                    documents.c.department, documents.c.category, documents.c.metadata,
                    documents.c.source_modified_date, documents.c.total_pages)
                    .where(documents.c.ingestion_status == "COMPLETED",
                           documents.c.uvs_doc_id.is_not(None)))]
        with self.db.connect() as c:
            return [dict(r._mapping) for r in c.execute(select(
                documents.c.document_id, documents.c.document_name, documents.c.document_title,
                documents.c.document_description, documents.c.document_type, documents.c.file_extension,
                documents.c.department, documents.c.category, documents.c.metadata,
                documents.c.source_modified_date, documents.c.total_pages)
                .where(documents.c.ingestion_status == "COMPLETED"))]

    def complete_from_uvs(self, document_id: int, uvs_doc_id: int, auto_terms: list[dict],
                          doc_values: dict, total_chunks: int, embedding_model: str, embedding_dimension: int):
        """Update Copilot metadata and terminology; chunks/vectors are already committed in UVS."""
        with self.db.begin() as c:
            c.execute(delete(document_terms).where(and_(document_terms.c.document_id == document_id,
                                                        document_terms.c.source == "AUTO")))
            for term in auto_terms:
                c.execute(insert(document_terms).values(document_id=document_id, **term))
            c.execute(update(documents).where(documents.c.document_id == document_id).values(
                **doc_values, uvs_doc_id=int(uvs_doc_id), total_chunks=int(total_chunks),
                embedding_model=embedding_model, embedding_dimension=int(embedding_dimension),
                updated_date=local_now()))

    def chunk_count_by_doc(self, document_ids: Iterable[int]) -> dict[int, int]:
        ids = list(document_ids)
        if not ids:
            return {}
        with self.db.connect() as c:
            return {r[0]: r[1] for r in c.execute(
                select(document_chunks.c.document_id, func.count()).where(document_chunks.c.document_id.in_(ids))
                .group_by(document_chunks.c.document_id))}

    def delete(self, document_id: int) -> bool:
        with self.db.begin() as c:
            return c.execute(delete(documents).where(documents.c.document_id == document_id)).rowcount > 0

    # ---------------------------------------------------------------- index loading
    def index_fingerprint(self, embedding_model: str) -> tuple:
        with self.db.connect() as c:
            e = c.execute(select(func.count(), func.max(document_embeddings.c.embedding_id),
                                 func.sum(document_embeddings.c.embedding_id))
                          .where(document_embeddings.c.embedding_model == embedding_model)).first()
            d = c.execute(select(func.max(documents.c.updated_date), func.count())
                          .select_from(documents)).first()
        return (tuple(e), tuple(d))

    def iter_index_rows(self, embedding_model: str, batch_size: int = 2000):
        """Stream (chunk, document, vector) rows of COMPLETED documents for the in-memory search index."""
        q = (select(document_chunks.c.chunk_id, document_chunks.c.document_id, document_chunks.c.chunk_text,
                    document_chunks.c.page_number, document_chunks.c.section_heading,
                    document_embeddings.c.embedding_vector)
             .join(document_embeddings, and_(document_embeddings.c.chunk_id == document_chunks.c.chunk_id,
                                             document_embeddings.c.embedding_model == embedding_model))
             .join(documents, documents.c.document_id == document_chunks.c.document_id)
             .where(documents.c.ingestion_status == "COMPLETED")
             .order_by(document_chunks.c.chunk_id))
        with self.db.connect() as c:
            result = c.execution_options(stream_results=True, yield_per=batch_size).execute(q)
            for part in result.partitions(batch_size):
                yield part

    def completed_documents(self) -> list[dict]:
        with self.db.connect() as c:
            return [dict(r._mapping) for r in c.execute(select(
                documents.c.document_id, documents.c.document_name, documents.c.document_title,
                documents.c.document_description, documents.c.document_type, documents.c.file_extension,
                documents.c.department, documents.c.category, documents.c.metadata,
                documents.c.source_modified_date, documents.c.total_pages)
                .where(documents.c.ingestion_status == "COMPLETED"))]
