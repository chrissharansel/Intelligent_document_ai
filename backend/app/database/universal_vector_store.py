"""Shared Universal Vector Store adapter.

Document chunks and embeddings are stored only in the existing UVS Oracle tables.
The Copilot's own database keeps application metadata, access control, terminology,
chat sessions and ingestion logs; its legacy chunk/embedding tables are not written.
"""
from __future__ import annotations

import inspect
import json
import logging
import re
import time
from collections import namedtuple
from contextlib import contextmanager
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
    """Convert an Oracle BLOB (or already-fetched bytes) without per-row LOB reads."""
    if value is None:
        return b""
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    if isinstance(value, memoryview):
        return value.tobytes()
    # Fallback for drivers/configurations that still return LOB objects.
    return value.read() if hasattr(value, "read") else bytes(value)


def _text_value(value) -> str:
    """Convert an Oracle CLOB (or already-fetched text) to Python text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", "replace")
    # Fallback for drivers/configurations that still return LOB objects.
    return value.read() if hasattr(value, "read") else str(value)


# One row of the in-memory search index. A namedtuple is ~10x cheaper to create than
# SimpleNamespace and keeps attribute access for the index builder.
IndexRow = namedtuple("IndexRow", "chunk_id document_id chunk_text page_number section_heading embedding_vector")

# Largest chunk text fetched inline as VARCHAR2: 1000 characters is at most 4000 bytes even
# in AL32UTF8, the SQL VARCHAR2 limit when MAX_STRING_SIZE=STANDARD. Longer texts are read
# in a second, small pass. 2000 bytes is the SQL RAW limit (a 384-dim float32 vector is 1536).
INLINE_TEXT_CHARS = 1000      # characters per VARCHAR2 slice (<= 4000 bytes in AL32UTF8)
INLINE_TEXT_PARTS = 4         # slices per row: chunks up to 4000 characters are read without LOBs
INLINE_VECTOR_BYTES = 2000


def _execute_supports_fetch_lobs() -> bool:
    if oracledb is None:
        return False
    try:
        return "fetch_lobs" in inspect.signature(oracledb.Cursor.execute).parameters
    except (TypeError, ValueError):
        return False


_FETCH_LOBS_KW = _execute_supports_fetch_lobs()


def _inline_lob_handler(cursor, metadata):
    """Fetch CLOB/BLOB values directly as str/bytes (no per-row LOB locator round trips)."""
    if metadata.type_code is oracledb.DB_TYPE_CLOB:
        return cursor.var(oracledb.DB_TYPE_LONG, arraysize=cursor.arraysize)
    if metadata.type_code is oracledb.DB_TYPE_NCLOB:
        return cursor.var(oracledb.DB_TYPE_LONG_NVARCHAR, arraysize=cursor.arraysize)
    if metadata.type_code is oracledb.DB_TYPE_BLOB:
        return cursor.var(oracledb.DB_TYPE_LONG_RAW, arraysize=cursor.arraysize)
    return None


def _execute_inline_lobs(cur, sql: str, params: dict | None = None) -> None:
    """
    Execute a SELECT so LOB columns arrive as str/bytes.

    fetch_lobs is an execute() option (never a cursor attribute). It exists in newer
    python-oracledb releases; on older ones the keyword would be treated as a bind
    variable, so the equivalent output type handler is used instead. Both work in
    thin and thick mode.
    """
    if _FETCH_LOBS_KW:
        cur.execute(sql, params or {}, fetch_lobs=False)
    else:
        cur.outputtypehandler = _inline_lob_handler
        cur.execute(sql, params or {})


def _meta_value(name: str, size: int) -> str:
    """JSON_VALUE on the UVS metadata CLOB, returned as a short VARCHAR2 (no CLOB transfer)."""
    return f"JSON_VALUE(d.metadata, '$.{name}' RETURNING VARCHAR2({size}) NULL ON ERROR)"


# Catalogue columns for document listings: scalar values only, no metadata CLOB.
_CATALOG_COLUMNS = [
    ("uvs_doc_id", "d.doc_id"), ("source_key", "d.source_key"), ("document_name", "d.file_name"),
    ("file_type", "d.file_type"), ("file_path", "d.file_path"), ("file_size", "d.file_size"),
    ("mime_type", "d.mime_type"), ("total_chunks", "d.chunk_count"), ("embedding_model", "d.embedding_model"),
    ("embedding_dimension", "d.embedding_dim"), ("processed_date", "d.processed_date"),
    ("updated_date", "d.updated_date"),
    ("m_source_document_id", _meta_value("source_document_id", 400)),
    ("m_document_title", _meta_value("document_title", 1000)),
    ("m_document_description", _meta_value("document_description", 4000)),
    ("m_document_type", _meta_value("document_type", 200)),
    ("m_department", _meta_value("department", 200)),
    ("m_category", _meta_value("category", 200)),
    ("m_source_modified_date", _meta_value("source_modified_date", 64)),
    ("m_total_pages", _meta_value("total_pages", 20)),
    ("m_ocr_used", _meta_value("ocr_used", 10)),
    ("m_version", _meta_value("version", 100)),
    ("m_revision", _meta_value("revision", 20)),
    ("m_keywords", _meta_value("keywords", 1000)),
]
_CATALOG_SELECT = ", ".join(expr for _, expr in _CATALOG_COLUMNS)
_CATALOG_NAMES = [name for name, _ in _CATALOG_COLUMNS]

# Expressions shared by filtering and sorting (same values the UI shows).
_EXPR = {
    "document_type": f"NVL({_meta_value('document_type', 200)}, d.file_type)",
    "department": _meta_value("department", 200),
    "category": _meta_value("category", 200),
    "file_extension": "d.file_type",
    "title": f"NVL({_meta_value('document_title', 1000)}, d.file_name)",
    "description": _meta_value("document_description", 4000),
    "modified": f"NVL({_meta_value('source_modified_date', 64)}, "
                "TO_CHAR(d.processed_date, 'YYYY-MM-DD\"T\"HH24:MI:SS'))",
}
_ORDER_BY = {
    "name": "d.file_name ASC NULLS LAST, d.doc_id ASC",
    "modified": f"{_EXPR['modified']} DESC NULLS LAST, d.doc_id DESC",
    "updated": f"{_EXPR['modified']} DESC NULLS LAST, d.doc_id DESC",
}


def _bind_list(prefix: str, values: list, params: dict) -> str:
    names = []
    for i, v in enumerate(values):
        params[f"{prefix}{i}"] = v
        names.append(f":{prefix}{i}")
    return ", ".join(names)


def _in_clause(column: str, prefix: str, values: list, params: dict, negate: bool = False) -> str:
    """column IN (...) split into groups of 1000 binds (Oracle's IN-list limit)."""
    groups = []
    for start in range(0, len(values), 1000):
        names = _bind_list(f"{prefix}{start // 1000}_", values[start:start + 1000], params)
        groups.append(f"{column} {'NOT IN' if negate else 'IN'} ({names})")
    joiner = " AND " if negate else " OR "
    return "(" + joiner.join(groups) + ")"


def _to_int(value):
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _catalog_row(values) -> dict:
    """UVS_DOCUMENTS catalogue row -> the dict shape completed_documents() always returned."""
    r = dict(zip(_CATALOG_NAMES, values))
    meta = {}
    for key in ("version", "revision", "keywords", "total_pages", "ocr_used", "source_modified_date",
                "document_title", "document_description", "document_type", "department", "category",
                "source_document_id"):
        if r.get(f"m_{key}") not in (None, ""):
            meta[key] = r[f"m_{key}"]
    ocr = r.get("m_ocr_used")
    return {
        "uvs_doc_id": int(r["uvs_doc_id"]), "source_key": r["source_key"],
        "source_document_id": r.get("m_source_document_id") or r["source_key"],
        "document_name": r["document_name"], "document_title": r.get("m_document_title") or r["document_name"],
        "document_description": r.get("m_document_description"),
        "document_type": r.get("m_document_type") or r["file_type"], "file_extension": r["file_type"],
        "department": r.get("m_department"), "category": r.get("m_category"), "metadata": meta,
        "source_modified_date": r.get("m_source_modified_date") or r.get("processed_date"),
        "total_chunks": int(r.get("total_chunks") or 0), "embedding_model": r.get("embedding_model"),
        "embedding_dimension": int(r.get("embedding_dimension") or 0), "file_path": r.get("file_path"),
        "file_size": r.get("file_size"), "mime_type": r.get("mime_type"), "ingestion_status": "COMPLETED",
        "processing_status": "COMPLETED", "total_pages": _to_int(r.get("m_total_pages")),
        "ocr_used": (ocr.lower() in ("true", "y", "yes", "1")) if isinstance(ocr, str) else ocr,
        "version": r.get("m_version"), "revision": _to_int(r.get("m_revision")),
        "updated_date": r.get("updated_date"),
    }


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
            _execute_inline_lobs(cur, f"SELECT chunk_id, chunk_text FROM {self.chunks} WHERE doc_id=:id "
                                      "ORDER BY chunk_index", {"id": int(doc_id)})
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

    # ------------------------------------------------------------------ fingerprints (cheap)
    def embedding_stamp(self, model_name: str) -> tuple:
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*), NVL(MAX(chunk_id),0), NVL(SUM(chunk_id),0) FROM {self.embeddings} "
                        "WHERE model_name=:m", m=model_name)
            return tuple(cur.fetchone())

    def index_stamp(self, model_name: str) -> tuple:
        """Embedding + completed-document fingerprint in one round trip (aggregates only)."""
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"""SELECT
                (SELECT COUNT(*) FROM {self.embeddings} WHERE model_name=:m),
                (SELECT NVL(MAX(chunk_id),0) FROM {self.embeddings} WHERE model_name=:m),
                (SELECT NVL(SUM(chunk_id),0) FROM {self.embeddings} WHERE model_name=:m),
                (SELECT COUNT(*) FROM {self.docs} WHERE status='COMPLETED'),
                (SELECT MAX(updated_date) FROM {self.docs} WHERE status='COMPLETED')
                FROM dual""", m=model_name)
            return tuple(cur.fetchone())

    # ------------------------------------------------------------------ search index scan
    def iter_index_rows(self, model_name: str, batch_size: int = 5000):
        """
        Stream existing UVS chunks and vectors for the in-memory search index.

        Read-only. The hot query returns only scalar columns: the chunk text as
        VARCHAR2 (DBMS_LOB.SUBSTR) and the vector as RAW, so python-oracledb array-fetches
        whole batches with no LOB locators and no per-row LOB reads. Values are byte-for-
        byte the stored ones. Rows whose text or vector is too long to inline (rare) are
        read afterwards in a small second pass. No ORDER BY: index order does not matter,
        and sorting ~36k rows with their payloads forced a large temp sort before the
        first row could be returned.
        """
        # Text is returned as INLINE_TEXT_PARTS VARCHAR2 slices of INLINE_TEXT_CHARS characters
        # (each slice <= 4000 bytes even in AL32UTF8), so chunks up to parts x chars need no LOB.
        tmax = INLINE_TEXT_CHARS
        parts = INLINE_TEXT_PARTS
        slices = ",\n                ".join(
            f"CASE WHEN DBMS_LOB.GETLENGTH(c.chunk_text) <= {tmax * parts} "
            f"THEN DBMS_LOB.SUBSTR(c.chunk_text, {tmax}, {i * tmax + 1}) END" for i in range(parts))
        sql = f"""SELECT c.chunk_id, c.doc_id, c.page_number, c.section_heading,
                NVL(DBMS_LOB.GETLENGTH(c.chunk_text), 0),
                CASE WHEN DBMS_LOB.GETLENGTH(e.embedding) <= {INLINE_VECTOR_BYTES}
                     THEN DBMS_LOB.SUBSTR(e.embedding, {INLINE_VECTOR_BYTES}, 1) END,
                {slices}
            FROM {self.chunks} c
            JOIN {self.embeddings} e ON e.chunk_id = c.chunk_id AND e.model_name = :m
            JOIN {self.docs} d ON d.doc_id = c.doc_id
            WHERE d.status = 'COMPLETED'"""

        total_rows = 0
        batch_number = 0
        overflow: list[int] = []
        fetch_total = convert_total = 0.0
        scan_started = time.perf_counter()
        log.info("[UVS-INDEX] Starting read-only scan (inline VARCHAR2/RAW, no LOB locators): model=%s "
                 "batch_size=%d", model_name, batch_size)
        with self.connection() as conn, conn.cursor() as cur:
            cur.arraysize = batch_size
            cur.prefetchrows = batch_size + 1
            execute_started = time.perf_counter()
            cur.execute(sql, m=model_name)
            log.info("[UVS-INDEX] Query executed in %.2fs", time.perf_counter() - execute_started)
            while True:
                fetch_started = time.perf_counter()
                rows = cur.fetchmany(batch_size)
                fetch_seconds = time.perf_counter() - fetch_started
                if not rows:
                    break
                convert_started = time.perf_counter()
                part = []
                for chunk_id, doc_id, page, heading, text_len, vec, *pieces in rows:
                    if vec is None or (text_len and pieces[0] is None):
                        overflow.append(chunk_id)
                        continue
                    text = pieces[0] or "" if pieces[1] is None else "".join(p for p in pieces if p)
                    part.append(IndexRow(chunk_id, doc_id, text, page, heading, vec))
                convert_seconds = time.perf_counter() - convert_started
                fetch_total += fetch_seconds
                convert_total += convert_seconds
                batch_number += 1
                total_rows += len(rows)
                log.info("[UVS-INDEX] Batch %d: rows=%d fetched=%.2fs converted=%.3fs total_rows=%d "
                         "overflow=%d elapsed=%.2fs", batch_number, len(rows), fetch_seconds, convert_seconds,
                         total_rows, len(overflow), time.perf_counter() - scan_started)
                if part:
                    yield part

        if overflow:
            started = time.perf_counter()
            for start in range(0, len(overflow), 500):
                ids = overflow[start:start + 500]
                params = {"m": model_name}
                in_ids = _in_clause("c.chunk_id", "c", ids, params)
                with self.connection() as conn, conn.cursor() as cur:
                    cur.arraysize = 500
                    _execute_inline_lobs(cur, f"""SELECT c.chunk_id, c.doc_id, c.chunk_text, c.page_number,
                            c.section_heading, e.embedding
                        FROM {self.chunks} c JOIN {self.embeddings} e
                          ON e.chunk_id = c.chunk_id AND e.model_name = :m
                        WHERE {in_ids}""", params)
                    part = [IndexRow(int(r[0]), int(r[1]), _text_value(r[2]), r[3], r[4], _blob_bytes(r[5]))
                            for r in cur.fetchall()]
                if part:
                    yield part
            log.info("[UVS-INDEX] Overflow pass: %d long rows in %.2fs", len(overflow),
                     time.perf_counter() - started)

        log.info("[UVS-INDEX] Finished scan: batches=%d rows=%d fetch=%.2fs convert=%.2fs total=%.2fs",
                 batch_number, total_rows, fetch_total, convert_total, time.perf_counter() - scan_started)

    # ------------------------------------------------------------------ document catalogue (no CLOBs)
    def completed_documents(self) -> list[dict]:
        """All completed UVS documents, lightweight (JSON_VALUE scalars instead of the metadata CLOB)."""
        started = time.perf_counter()
        with self.connection() as conn, conn.cursor() as cur:
            cur.arraysize = 2000
            cur.prefetchrows = 2001
            cur.execute(f"SELECT {_CATALOG_SELECT} FROM {self.docs} d WHERE d.status='COMPLETED'")
            rows = [_catalog_row(r) for r in cur.fetchall()]
        log.info("[UVS-CATALOG] completed_documents rows=%d in %.2fs", len(rows), time.perf_counter() - started)
        return rows

    def _catalog_where(self, filters: dict, params: dict) -> str:
        """WHERE clause for the catalogue: completed UVS documents plus explicitly included ids."""
        base = "d.status = 'COMPLETED'"
        include = [int(x) for x in (filters.get("include_ids") or [])]
        if include:
            base = f"({base} OR {_in_clause('d.doc_id', 'inc', include, params)})"
        clauses = [base]
        if filters.get("search"):
            term = str(filters["search"]).upper().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params["q"] = f"%{term}%"
            clauses.append(f"(UPPER(d.file_name) LIKE :q ESCAPE '\\' OR UPPER({_EXPR['title']}) LIKE :q ESCAPE '\\' "
                           f"OR UPPER({_EXPR['description']}) LIKE :q ESCAPE '\\')")
        for key in ("document_type", "department", "category", "file_extension"):
            if filters.get(key):
                params[f"f_{key}"] = filters[key]
                clauses.append(f"{_EXPR[key]} = :f_{key}")
        if filters.get("allowed_departments") is not None:
            allowed = [str(x) for x in filters["allowed_departments"]] or ["__none__"]
            clauses.append(_in_clause(_EXPR["department"], "dep", allowed, params))
        return " AND ".join(clauses)

    def catalog_count(self, filters: dict | None = None) -> int:
        params: dict = {}
        where = self._catalog_where(filters or {}, params)
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) FROM {self.docs} d WHERE {where}", params)
            return int(cur.fetchone()[0])

    def catalog_page(self, filters: dict | None = None, order: str = "updated", offset: int = 0,
                     limit: int = 25) -> list[dict]:
        """One page of the catalogue, filtered and sorted in Oracle; scalar columns only."""
        params: dict = {"off": int(offset), "lim": int(limit)}
        where = self._catalog_where(filters or {}, params)
        sql = (f"SELECT {_CATALOG_SELECT} FROM {self.docs} d WHERE {where} "
               f"ORDER BY {_ORDER_BY.get(order, _ORDER_BY['updated'])} "
               "OFFSET :off ROWS FETCH NEXT :lim ROWS ONLY")
        with self.connection() as conn, conn.cursor() as cur:
            cur.arraysize = max(25, min(int(offset) + int(limit), 2000))
            cur.execute(sql, params)
            return [_catalog_row(r) for r in cur.fetchall()]

    def catalog_distinct(self, field: str, limit: int = 500) -> list[str]:
        expr = _EXPR.get(field)
        if expr is None:
            return []
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT DISTINCT {expr} FROM {self.docs} d WHERE d.status='COMPLETED' "
                        f"AND {expr} IS NOT NULL ORDER BY 1 FETCH FIRST {int(limit)} ROWS ONLY")
            return [str(r[0]) for r in cur.fetchall()]

    def catalog_type_counts(self, exclude_ids: Iterable[int] = ()) -> dict[str, int]:
        params: dict = {}
        where = "d.status='COMPLETED'"
        exclude = [int(x) for x in exclude_ids]
        if exclude:
            where += " AND " + _in_clause("d.doc_id", "ex", exclude, params, negate=True)
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT NVL(d.file_type, 'unknown'), COUNT(*) FROM {self.docs} d WHERE {where} "
                        "GROUP BY NVL(d.file_type, 'unknown')", params)
            return {str(r[0]): int(r[1]) for r in cur.fetchall()}

    def get_documents(self, doc_ids: Iterable[int]) -> dict[int, dict]:
        """Full catalogue rows (metadata CLOB included) for a few documents."""
        ids = list(dict.fromkeys(int(x) for x in doc_ids))
        out: dict[int, dict] = {}
        for start in range(0, len(ids), 500):
            part = ids[start:start + 500]
            params: dict = {}
            where = _in_clause("d.doc_id", "d", part, params)
            with self.connection() as conn, conn.cursor() as cur:
                _execute_inline_lobs(cur, f"SELECT {_CATALOG_SELECT}, d.metadata FROM {self.docs} d WHERE {where}",
                                     params)
                for r in cur.fetchall():
                    row = _catalog_row(r[:-1])
                    full = _json(r[-1])
                    if full:
                        row["metadata"] = full
                    out[row["uvs_doc_id"]] = row
        return out

    def section_headings(self, uvs_doc_id: int, limit: int = 200) -> list[str]:
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"""SELECT section_heading FROM {self.chunks} WHERE doc_id=:id AND section_heading IS NOT NULL
                GROUP BY section_heading ORDER BY MIN(chunk_index) FETCH FIRST {int(limit)} ROWS ONLY""",
                        id=int(uvs_doc_id))
            return [r[0] for r in cur.fetchall()]

    def chunk_counts(self, uvs_doc_ids: Iterable[int]) -> dict[int, int]:
        ids = list(dict.fromkeys(int(x) for x in uvs_doc_ids))
        if not ids:
            return {}
        params: dict = {}
        where = _in_clause("doc_id", "d", ids, params)
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT doc_id, COUNT(*) FROM {self.chunks} WHERE {where} GROUP BY doc_id", params)
            return {int(r[0]): int(r[1]) for r in cur.fetchall()}

    # ------------------------------------------------------------------ chunks
    def get_chunks_for_doc(self, uvs_doc_id: int, page_number: int | None = None) -> list[dict]:
        sql = f"""SELECT chunk_id, doc_id, chunk_index, chunk_text, page_number, slide_number,
            sheet_name, section_heading, metadata FROM {self.chunks} WHERE doc_id=:id"""
        params = {"id": int(uvs_doc_id)}
        if page_number is not None:
            sql += " AND page_number=:pg"
            params["pg"] = int(page_number)
        sql += " ORDER BY chunk_index"
        with self.connection() as conn, conn.cursor() as cur:
            cur.arraysize = 500
            _execute_inline_lobs(cur, sql, params)
            return [{"chunk_id": int(r[0]), "uvs_doc_id": int(r[1]), "chunk_index": int(r[2]),
                     "chunk_text": _text_value(r[3]), "page_number": r[4], "slide_number": r[5], "sheet_name": r[6],
                     "section_heading": r[7], "metadata": _json(r[8])} for r in cur.fetchall()]

    def get_chunks_by_ids(self, chunk_ids: Iterable[int]) -> dict[int, dict]:
        ids = list(dict.fromkeys(int(x) for x in chunk_ids))
        out = {}
        if not ids:
            return out
        with self.connection() as conn:
            for start in range(0, len(ids), 500):
                part = ids[start:start + 500]
                binds = {f"c{i}": v for i, v in enumerate(part)}
                placeholders = ",".join(f":c{i}" for i in range(len(part)))
                sql = f"""SELECT chunk_id, doc_id, chunk_index, chunk_text, page_number, slide_number,
                    sheet_name, section_heading, metadata FROM {self.chunks} WHERE chunk_id IN ({placeholders})"""
                with conn.cursor() as cur:
                    cur.arraysize = 500
                    _execute_inline_lobs(cur, sql, binds)
                    for r in cur.fetchall():
                        out[int(r[0])] = {"chunk_id": int(r[0]), "uvs_doc_id": int(r[1]), "chunk_index": int(r[2]),
                            "chunk_text": _text_value(r[3]), "page_number": r[4], "slide_number": r[5],
                            "sheet_name": r[6], "section_heading": r[7], "metadata": _json(r[8])}
        return out

    def totals(self) -> dict:
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT (SELECT COUNT(*) FROM {self.chunks}), (SELECT COUNT(*) FROM {self.embeddings}) FROM dual")
            chunks, embeddings = cur.fetchone()
        return {"chunks": int(chunks), "embeddings": int(embeddings)}
