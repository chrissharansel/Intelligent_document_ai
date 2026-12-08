"""Shared Universal Vector Store adapter.

Document chunks and embeddings are stored only in the existing UVS Oracle tables.
The Copilot's own database keeps application metadata, access control, terminology,
chat sessions and ingestion logs; its legacy chunk/embedding tables are not written.
"""
from __future__ import annotations

import json
import logging
import re
import time
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Iterable

import numpy as np
try:
    import oracledb
except ImportError:  # Allows SQLite-only unit tests; Oracle deployments install python-oracledb.
    oracledb = None

from app.core.config import Settings

log = logging.getLogger(__name__)
_IDENT = re.compile(r"^[A-Za-z][A-Za-z0-9_$#]{0,127}$")


def _identifier(value: str | None) -> str:
    if not value:
        return ""
    value = value.strip().upper()
    if not _IDENT.fullmatch(value):
        raise ValueError(f"Invalid Oracle schema identifier: {value!r}")
    return value


def _json(value):
    if not value:
        return {}
    if isinstance(value, dict):
        return value
    if hasattr(value, "read"):
        value = value.read()
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return {}


def _blob_bytes(value) -> bytes:
    if value is None:
        return b""
    return value.read() if hasattr(value, "read") else bytes(value)


def _text_value(value) -> str:
    if value is None:
        return ""
    return value.read() if hasattr(value, "read") else str(value)


def _vector_blob(vector: np.ndarray) -> bytes:
    vec = np.asarray(vector, dtype="<f4")
    norm = float(np.linalg.norm(vec))
    if norm:
        vec = vec / norm
    return vec.tobytes()


class UniversalVectorStore:
    """Oracle 19c client for the UVS tables; writes only UVS content, never source DB."""

    def __init__(self, settings: Settings):
        if oracledb is None:
            raise RuntimeError("python-oracledb is required to connect to the Universal Vector Store")
        self.settings = settings
        s = settings
        self.schema = _identifier(s.uvs_db_schema)
        self.prefix = f"{self.schema}." if self.schema else ""
        self.docs = self.prefix + "UVS_DOCUMENTS"
        self.chunks = self.prefix + "UVS_CHUNKS"
        self.embeddings = self.prefix + "UVS_EMBEDDINGS"
        self.doc_seq = self.prefix + "UVS_DOC_SEQ"
        self.chunk_seq = self.prefix + "UVS_CHUNK_SEQ"

        host = s.uvs_db_host
        port = s.uvs_db_port
        service = s.uvs_db_service
        user = s.uvs_db_user
        password = s.uvs_db_password
        dsn = s.uvs_db_dsn
        if not user or not password or not (dsn or (host and service)):
            raise ValueError("Configure UVS_DB credentials and either UVS_DB_DSN or UVS_DB_HOST/UVS_DB_SERVICE")
        self.dsn = dsn or f"{host}:{port}/{service}"
        self.pool = oracledb.create_pool(user=user, password=password, dsn=self.dsn,
                                         min=1, max=max(2, s.db_pool_size), increment=1)

    @contextmanager
    def connection(self):
        conn = self.pool.acquire()
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        finally:
            self.pool.release(conn)

    def close(self):
        try:
            self.pool.close(force=True)
        except Exception:
            pass

    def health(self) -> dict:
        with self.connection() as conn, conn.cursor() as cur:
            owner_clause = "owner = :owner" if self.schema else "owner = SYS_CONTEXT('USERENV','CURRENT_SCHEMA')"
            params = {"owner": self.schema} if self.schema else {}
            cur.execute(f"SELECT COUNT(*) FROM all_tables WHERE {owner_clause} "
                        "AND table_name IN ('UVS_DOCUMENTS','UVS_CHUNKS','UVS_EMBEDDINGS')", params)
            present = int(cur.fetchone()[0])
            if present != 3:
                return {"status": "error", "detail": "Universal Vector Store tables are missing or inaccessible",
                        "tables_found": present, "schema": self.schema or "(current schema)"}
            cur.execute(f"SELECT COUNT(*) FROM {self.docs} WHERE status = 'COMPLETED'")
            docs = int(cur.fetchone()[0])
            cur.execute(f"SELECT COUNT(*) FROM {self.chunks}")
            chunks = int(cur.fetchone()[0])
            cur.execute(f"SELECT COUNT(*) FROM {self.embeddings}")
            embeddings = int(cur.fetchone()[0])
            cur.execute(f"SELECT model_name, embedding_dim, COUNT(*) FROM {self.embeddings} "
                        "GROUP BY model_name, embedding_dim ORDER BY 3 DESC")
            models = [{"model": r[0], "dimension": int(r[1]), "vectors": int(r[2])} for r in cur.fetchall()]
        return {"status": "ok", "schema": self.schema or "(current schema)", "documents": docs,
                "chunks": chunks, "embeddings": embeddings, "models": models}

    def model_name_exists(self, model_name: str) -> bool:
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) FROM {self.embeddings} WHERE model_name = :m", m=model_name)
            return cur.fetchone()[0] > 0

    def prepare_document(self, *, source_key: str, file_name: str, file_path: str | None, file_type: str,
                         mime_type: str | None, file_size: int, content_hash: str, metadata: dict,
                         expected_model: str, source_type: str = "FILE", component_id: int | None = None,
                         component_detail_id: int | None = None) -> tuple[int, bool, bool]:
        """Return (UVS doc id, reused, reembed_existing_chunks)."""
        meta = json.dumps(metadata or {}, ensure_ascii=False, default=str)
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"""SELECT d.doc_id, d.content_hash, d.status,
                (SELECT COUNT(*) FROM {self.embeddings} e WHERE e.doc_id=d.doc_id AND e.model_name=:m)
                FROM {self.docs} d WHERE d.source_key=:k""", k=source_key[:1000], m=expected_model)
            by_key = cur.fetchone()
            if by_key and by_key[1] == content_hash and by_key[2] == "COMPLETED" and int(by_key[3] or 0) > 0:
                cur.setinputsizes(meta=oracledb.DB_TYPE_CLOB)
                cur.execute(f"UPDATE {self.docs} SET file_name=:fn, file_path=:fp, file_type=:ft, "
                            "mime_type=:mt, file_size=:fs, metadata=:meta, updated_date=SYSDATE WHERE doc_id=:id",
                            fn=file_name[:500], fp=(file_path or "")[:2000] or None, ft=(file_type or "unknown")[:30],
                            mt=mime_type, fs=file_size, meta=meta, id=by_key[0])
                conn.commit()
                return int(by_key[0]), True, False

            # A byte-identical document already indexed under another source key is reused.
            cur.execute(f"""SELECT d.doc_id, d.status,
                (SELECT COUNT(*) FROM {self.embeddings} e WHERE e.doc_id=d.doc_id AND e.model_name=:m)
                FROM {self.docs} d WHERE d.content_hash=:h""", h=content_hash, m=expected_model)
            by_hash = cur.fetchone()
            if by_hash and by_hash[1] == "COMPLETED" and int(by_hash[2] or 0) > 0:
                conn.commit()
                return int(by_hash[0]), True, False
            if by_hash:
                # Reuse the same chunks when only the embedding model differs.
                doc_id = int(by_hash[0])
                if by_hash[1] == "COMPLETED":
                    cur.execute(f"UPDATE {self.docs} SET status='PROCESSING', error_message=NULL, "
                                "updated_date=SYSDATE WHERE doc_id=:id", id=doc_id)
                    conn.commit()
                    return doc_id, False, True
                cur.execute(f"UPDATE {self.docs} SET status='PROCESSING', error_message=NULL, "
                            "updated_date=SYSDATE WHERE doc_id=:id", id=doc_id)
                conn.commit()
                return doc_id, False, False

            if by_key:
                doc_id = int(by_key[0])
                cur.setinputsizes(meta=oracledb.DB_TYPE_CLOB)
                cur.execute(f"UPDATE {self.docs} SET file_name=:fn, file_path=:fp, file_type=:ft, mime_type=:mt, "
                            "file_size=:fs, content_hash=:h, source_type=:st, component_id=:cid, "
                            "component_detail_id=:cdid, status='PROCESSING', error_message=NULL, "
                            "metadata=:meta, updated_date=SYSDATE WHERE doc_id=:id",
                            fn=file_name[:500], fp=(file_path or "")[:2000] or None, ft=(file_type or "unknown")[:30],
                            mt=mime_type, fs=file_size, h=content_hash, st=source_type, cid=component_id,
                            cdid=component_detail_id, meta=meta, id=doc_id)
            else:
                cur.execute(f"SELECT {self.doc_seq}.NEXTVAL FROM dual")
                doc_id = int(cur.fetchone()[0])
                cur.setinputsizes(meta=oracledb.DB_TYPE_CLOB)
                cur.execute(f"""INSERT INTO {self.docs}
                    (doc_id, source_key, source_type, file_name, file_path, file_type, mime_type, file_size,
                     content_hash, component_id, component_detail_id, status, metadata)
                    VALUES (:id, :sk, :st, :fn, :fp, :ft, :mt, :fs, :h, :cid, :cdid, 'PROCESSING', :meta)""",
                    id=doc_id, sk=source_key[:1000], st=source_type, fn=file_name[:500],
                    fp=(file_path or "")[:2000] or None, ft=(file_type or "unknown")[:30],
                    mt=mime_type, fs=file_size, h=content_hash, cid=component_id,
                    cdid=component_detail_id, meta=meta)
            conn.commit()
            return doc_id, False, False

    def add_model_embeddings(self, doc_id: int, model_name: str, embedder, batch_size: int = 64) -> tuple[int, int]:
        """Add vectors for an additional model without replacing shared chunks or other model vectors."""
        total = 0
        dimension = 0
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT chunk_id, chunk_text FROM {self.chunks} WHERE doc_id=:id ORDER BY chunk_index",
                        id=int(doc_id))
            while True:
                rows = cur.fetchmany(batch_size)
                if not rows:
                    break
                vectors = np.asarray(embedder.embed([_text_value(r[1]) for r in rows]), dtype=np.float32)
                if vectors.ndim != 2 or vectors.shape[0] != len(rows):
                    raise ValueError("Chunk/vector count mismatch while adding a model to Universal Vector Store")
                dimension = int(vectors.shape[1])
                cur.executemany(f"DELETE FROM {self.embeddings} WHERE chunk_id=:cid AND model_name=:m",
                                [{"cid": int(r[0]), "m": model_name} for r in rows])
                emb_rows = [{"cid": int(r[0]), "did": int(doc_id), "m": model_name, "d": dimension,
                             "e": _vector_blob(vectors[i]), "n": float(np.linalg.norm(vectors[i]))}
                            for i, r in enumerate(rows)]
                cur.setinputsizes(e=oracledb.DB_TYPE_BLOB)
                cur.executemany(f"""INSERT INTO {self.embeddings}
                    (chunk_id, model_name, doc_id, embedding_dim, embedding, vector_norm)
                    VALUES (:cid,:m,:did,:d,:e,:n)""", emb_rows)
                total += len(rows)
            cur.execute(f"UPDATE {self.docs} SET embedding_model=:m, embedding_dim=:d, status='COMPLETED', "
                        "error_message=NULL, processed_date=SYSDATE, updated_date=SYSDATE WHERE doc_id=:id",
                        m=model_name, d=dimension, id=int(doc_id))
            conn.commit()
        return total, dimension

    def write_content(self, doc_id: int, batches: Iterable[tuple[list[dict], np.ndarray]], model_name: str,
                      total_chars: int, ocr_used: bool, metadata: dict) -> tuple[int, int]:
        total = 0
        dimension = None
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"DELETE FROM {self.chunks} WHERE doc_id=:id", id=doc_id)
            for chunks, vectors in batches:
                if not chunks:
                    continue
                vectors = np.asarray(vectors, dtype=np.float32)
                if vectors.ndim != 2 or vectors.shape[0] != len(chunks):
                    raise ValueError("Chunk/vector count mismatch while writing to Universal Vector Store")
                dimension = int(vectors.shape[1])
                cur.execute(f"SELECT {self.chunk_seq}.NEXTVAL FROM dual CONNECT BY LEVEL <= :n", n=len(chunks))
                chunk_ids = [int(r[0]) for r in cur.fetchall()]
                chunk_rows = []
                for cid, ch in zip(chunk_ids, chunks):
                    m = ch.get("metadata") or {}
                    chunk_rows.append({
                        "cid": cid, "did": doc_id, "idx": int(ch["chunk_index"]),
                        "txt": ch["chunk_text"], "h": ch["chunk_hash"],
                        "cc": len(ch["chunk_text"]), "pg": m.get("page_number"),
                        "sl": m.get("slide_number"), "sh": (str(m["sheet_name"])[:255] if m.get("sheet_name") else None),
                        "sec": (str(ch.get("section_heading") or m.get("section_heading"))[:1000]
                                if ch.get("section_heading") or m.get("section_heading") else None),
                        "meta": json.dumps(m, ensure_ascii=False, default=str),
                    })
                cur.setinputsizes(txt=oracledb.DB_TYPE_CLOB, meta=oracledb.DB_TYPE_CLOB)
                cur.executemany(f"""INSERT INTO {self.chunks}
                    (chunk_id, doc_id, chunk_index, chunk_text, chunk_hash, char_count,
                     page_number, slide_number, sheet_name, section_heading, metadata)
                    VALUES (:cid,:did,:idx,:txt,:h,:cc,:pg,:sl,:sh,:sec,:meta)""", chunk_rows)
                norms = np.linalg.norm(vectors, axis=1)
                emb_rows = [{"cid": cid, "did": doc_id, "m": model_name, "d": dimension,
                             "e": _vector_blob(vectors[i]), "n": float(norms[i])}
                            for i, cid in enumerate(chunk_ids)]
                cur.setinputsizes(e=oracledb.DB_TYPE_BLOB)
                cur.executemany(f"""INSERT INTO {self.embeddings}
                    (chunk_id, model_name, doc_id, embedding_dim, embedding, vector_norm)
                    VALUES (:cid,:m,:did,:d,:e,:n)""", emb_rows)
                total += len(chunks)
            meta = json.dumps(metadata or {}, ensure_ascii=False, default=str)
            cur.setinputsizes(meta=oracledb.DB_TYPE_CLOB)
            cur.execute(f"""UPDATE {self.docs} SET status='COMPLETED', chunk_count=:cc,
                embedding_model=:m, embedding_dim=:d, total_chars=:tc, ocr_used=:ocr,
                error_message=NULL, metadata=:meta, processed_date=SYSDATE, updated_date=SYSDATE
                WHERE doc_id=:id""",
                cc=total, m=model_name, d=dimension, tc=total_chars, ocr="Y" if ocr_used else "N",
                meta=meta, id=doc_id)
            conn.commit()
        return total, int(dimension or 0)

    def get_document_info(self, doc_id: int, model_name: str | None = None) -> dict | None:
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT chunk_count, embedding_model, embedding_dim, status FROM {self.docs} WHERE doc_id=:id",
                        id=int(doc_id))
            r = cur.fetchone()
            if not r:
                return None
            model = model_name or r[1]
            dimension = int(r[2] or 0)
            if model:
                cur.execute(f"SELECT MAX(embedding_dim) FROM {self.embeddings} WHERE doc_id=:id AND model_name=:m",
                            id=int(doc_id), m=model)
                dim_row = cur.fetchone()
                if dim_row and dim_row[0]:
                    dimension = int(dim_row[0])
            return {"chunk_count": int(r[0] or 0), "embedding_model": model or r[1],
                    "embedding_dimension": dimension, "status": r[3]}

    def mark_failed(self, doc_id: int, message: str):
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"UPDATE {self.docs} SET status='FAILED', error_message=:e, updated_date=SYSDATE "
                        "WHERE doc_id=:id", e=str(message)[:4000], id=doc_id)
            conn.commit()

    def restore_completed(self, doc_id: int):
        """Restore visibility after an additive-model transaction rolls back."""
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"UPDATE {self.docs} SET status='COMPLETED', error_message=NULL, updated_date=SYSDATE "
                        "WHERE doc_id=:id", id=int(doc_id))
            conn.commit()

    def embedding_stamp(self, model_name: str) -> tuple:
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*), NVL(MAX(chunk_id),0), NVL(SUM(chunk_id),0) FROM {self.embeddings} "
                        "WHERE model_name=:m", m=model_name)
            return tuple(cur.fetchone())

    def iter_index_rows(self, model_name: str, batch_size: int = 2000):
        sql = f"""SELECT c.chunk_id, c.doc_id, c.chunk_text, c.page_number, c.section_heading, e.embedding
            FROM {self.chunks} c JOIN {self.embeddings} e ON e.chunk_id=c.chunk_id
            JOIN {self.docs} d ON d.doc_id=c.doc_id
            WHERE e.model_name=:m AND d.status='COMPLETED' ORDER BY c.chunk_id"""
        started = time.perf_counter()
        log.info("[UVS-INDEX] Opening Oracle connection for index scan (batch_size=%d, model=%s)",
                 batch_size, model_name)
        with self.connection() as conn, conn.cursor() as cur:
            cur.arraysize = batch_size
            log.info("[UVS-INDEX] Oracle connection ready; executing chunk/vector join")
            query_started = time.perf_counter()
            # Fetch CLOB columns as str and BLOB columns as bytes directly.
            # This avoids creating a LOB locator for every row and calling
            # .read() separately, which can cause thousands of extra round trips.
            # This is appropriate for normal-sized chunks and embedding vectors.
            cur.execute(sql, m=model_name, fetch_lobs=False)
            log.info(
                "[UVS-INDEX] Query execution completed in %.2fs; "
                "LOB direct-fetch enabled; beginning fetchmany()",
                time.perf_counter() - query_started,
            )
            batch_no = 0
            total = 0
            while True:
                fetch_started = time.perf_counter()
                rows = cur.fetchmany(batch_size)
                fetch_elapsed = time.perf_counter() - fetch_started
                if not rows:
                    log.info("[UVS-INDEX] No more rows. Total fetched=%d in %.2fs",
                             total, time.perf_counter() - started)
                    break
                batch_no += 1
                convert_started = time.perf_counter()
                converted = [SimpleNamespace(chunk_id=int(r[0]), document_id=int(r[1]), chunk_text=_text_value(r[2]),
                                              page_number=r[3], section_heading=r[4],
                                              embedding_vector=_blob_bytes(r[5])) for r in rows]
                total += len(converted)
                log.info("[UVS-INDEX] Batch %d: fetched %d rows in %.2fs; converted text/BLOBs in %.2fs; total=%d",
                         batch_no, len(rows), fetch_elapsed, time.perf_counter() - convert_started, total)
                yield converted

    def completed_documents(self) -> list[dict]:
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"""SELECT doc_id, file_name, file_type, file_path, file_size, mime_type,
                chunk_count, embedding_model, embedding_dim, metadata, processed_date
                FROM {self.docs} WHERE status='COMPLETED'""")
            rows = cur.fetchall()
        out = []
        for r in rows:
            meta = _json(r[9])
            out.append({"uvs_doc_id": int(r[0]), "document_name": r[1], "document_title": meta.get("document_title") or r[1],
                        "document_description": meta.get("document_description"), "document_type": meta.get("document_type") or r[2],
                        "file_extension": r[2], "department": meta.get("department"), "category": meta.get("category"),
                        "metadata": meta, "source_modified_date": meta.get("source_modified_date") or r[10],
                        "total_chunks": int(r[6] or 0), "file_path": r[3], "file_size": r[4], "mime_type": r[5]})
        return out

    def get_chunks_for_doc(self, uvs_doc_id: int, page_number: int | None = None) -> list[dict]:
        sql = f"""SELECT chunk_id, doc_id, chunk_index, chunk_text, page_number, slide_number,
            sheet_name, section_heading, metadata FROM {self.chunks} WHERE doc_id=:id"""
        params = {"id": int(uvs_doc_id)}
        if page_number is not None:
            sql += " AND page_number=:pg"
            params["pg"] = int(page_number)
        sql += " ORDER BY chunk_index"
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(sql, params)
            return [{"chunk_id": int(r[0]), "uvs_doc_id": int(r[1]), "chunk_index": int(r[2]),
                     "chunk_text": _text_value(r[3]), "page_number": r[4], "slide_number": r[5], "sheet_name": r[6],
                     "section_heading": r[7], "metadata": _json(r[8])} for r in cur.fetchall()]

    def get_chunks_by_ids(self, chunk_ids: Iterable[int]) -> dict[int, dict]:
        ids = list(dict.fromkeys(int(x) for x in chunk_ids))
        out = {}
        for start in range(0, len(ids), 500):
            part = ids[start:start + 500]
            binds = {f"c{i}": v for i, v in enumerate(part)}
            placeholders = ",".join(f":c{i}" for i in range(len(part)))
            sql = f"""SELECT chunk_id, doc_id, chunk_index, chunk_text, page_number, slide_number,
                sheet_name, section_heading, metadata FROM {self.chunks} WHERE chunk_id IN ({placeholders})"""
            with self.connection() as conn, conn.cursor() as cur:
                cur.execute(sql, binds)
                for r in cur.fetchall():
                    out[int(r[0])] = {"chunk_id": int(r[0]), "uvs_doc_id": int(r[1]), "chunk_index": int(r[2]),
                        "chunk_text": _text_value(r[3]), "page_number": r[4], "slide_number": r[5], "sheet_name": r[6],
                        "section_heading": r[7], "metadata": _json(r[8])}
        return out

    def totals(self) -> dict:
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) FROM {self.chunks}")
            chunks = int(cur.fetchone()[0])
            cur.execute(f"SELECT COUNT(*) FROM {self.embeddings}")
            embeddings = int(cur.fetchone()[0])
        return {"chunks": chunks, "embeddings": embeddings}
