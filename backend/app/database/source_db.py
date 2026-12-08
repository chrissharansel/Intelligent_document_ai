"""
READ-ONLY access to the source document repository.

Read-only is enforced in four independent layers:
  1. Every statement passes `assert_read_only_sql` (single SELECT/WITH statement,
     no DML/DDL/PLSQL keywords, no FOR UPDATE) - checked again by an engine-level
     `before_cursor_execute` hook, so nothing else can reach the driver.
  2. Oracle transactions start with `SET TRANSACTION READ ONLY` (the database itself
     rejects any write with ORA-01456). SQLite connections use `PRAGMA query_only`.
  3. This module never calls commit; every connection is rolled back on release.
  4. Deploy with a database user that only has SELECT grants (see README).
"""
from __future__ import annotations

import logging
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

import yaml
from sqlalchemy import event, text
from sqlalchemy.engine import Engine

from app.core.config import Settings
from app.core.exceptions import NotFoundError, ReadOnlyViolationError, SourceDatabaseError
from app.database.engine_factory import DbParams, create_db_engine, safe_identifier

log = logging.getLogger(__name__)

_FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|MERGE|UPSERT|CREATE|ALTER|DROP|TRUNCATE|RENAME|GRANT|REVOKE|"
    r"COMMIT|SAVEPOINT|CALL|EXEC|EXECUTE|BEGIN|DECLARE|LOCK|COMMENT|PURGE|FLASHBACK|ANALYZE|AUDIT|"
    r"ATTACH|DETACH|VACUUM|REINDEX|DBMS_LOB\.(?:WRITE|APPEND|ERASE|TRIM|COPY|LOADFROMFILE)|"
    r"UTL_FILE|DBMS_SQL|EXECUTE\s+IMMEDIATE)\b", re.I)
_FOR_UPDATE = re.compile(r"\bFOR\s+UPDATE\b", re.I)
_ALLOWED_CONTROL = {"SET TRANSACTION READ ONLY", "PRAGMA QUERY_ONLY = ON", "PRAGMA QUERY_ONLY=ON"}

DOCUMENT_FIELDS = [
    "source_document_id", "document_name", "document_title", "document_description", "document_type",
    "file_extension", "mime_type", "file_size", "source_location", "uploaded_date", "last_modified_date",
    "department", "category", "version",
]


def _strip_literals_and_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    sql = re.sub(r"--[^\n]*", " ", sql)
    sql = re.sub(r"'(?:[^']|'')*'", "''", sql)
    sql = re.sub(r'"(?:[^"])*"', '""', sql)
    return sql


def assert_read_only_sql(sql: str) -> None:
    """Raise ReadOnlyViolationError unless `sql` is a single read-only query."""
    stripped = " ".join(sql.split())
    if stripped.upper().rstrip(";") in _ALLOWED_CONTROL:
        return
    body = _strip_literals_and_comments(sql).strip().rstrip(";").strip()
    if ";" in body:
        raise ReadOnlyViolationError("Multiple statements are not allowed on the source database")
    first = body.split(None, 1)[0].upper() if body else ""
    if first not in ("SELECT", "WITH", "(SELECT"):
        raise ReadOnlyViolationError(f"Only SELECT statements are allowed on the source database (got {first or 'empty'})")
    m = _FORBIDDEN.search(body)
    if m:
        raise ReadOnlyViolationError(f"Keyword '{m.group(0)}' is not allowed on the read-only source database")
    if _FOR_UPDATE.search(body):
        raise ReadOnlyViolationError("SELECT ... FOR UPDATE is not allowed on the read-only source database")


def _assert_expression(expr: str, label: str) -> None:
    if ";" in expr or "--" in expr or "/*" in expr:
        raise ValueError(f"Invalid characters in source mapping expression for {label}")
    m = _FORBIDDEN.search(_strip_literals_and_comments(expr))
    if m:
        raise ValueError(f"Forbidden keyword '{m.group(0)}' in source mapping for {label}")


@dataclass
class SourceMapping:
    profile: str
    from_clause: str
    where: str | None
    columns: dict[str, str | None]
    extra_columns: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path, profile: str | None, schema: str | None) -> "SourceMapping":
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        name = profile or data.get("active_profile")
        prof = (data.get("profiles") or {}).get(name)
        if not prof:
            raise ValueError(f"Source mapping profile '{name}' not found in {path}")
        schema = safe_identifier(schema)

        def sub(s: str | None) -> str | None:
            if s is None:
                return None
            s = str(s).replace("{schema}.", f"{schema}." if schema else "")
            return s.replace("{schema}", schema or "")

        cols = {k: sub(v) for k, v in (prof.get("columns") or {}).items()}
        for req in ("source_document_id", "document_name", "blob"):
            if not cols.get(req):
                raise ValueError(f"Source mapping '{name}' must define column '{req}'")
        extra = {safe_identifier(k): sub(v) for k, v in (prof.get("extra_columns") or {}).items() if v}
        mapping = cls(name, sub(prof["from"]).strip(), sub(prof.get("where")), cols, extra)
        for label, expr in [("from", mapping.from_clause), ("where", mapping.where or "")] + \
                [(k, v) for k, v in {**cols, **extra}.items() if v]:
            _assert_expression(expr, label)
        return mapping


@dataclass
class SourceDocument:
    source_document_id: str
    document_name: str
    document_title: str | None = None
    document_description: str | None = None
    document_type: str | None = None
    file_extension: str | None = None
    mime_type: str | None = None
    file_size: int | None = None
    source_location: str | None = None
    uploaded_date: datetime | None = None
    last_modified_date: datetime | None = None
    department: str | None = None
    category: str | None = None
    version: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not self.file_extension and self.document_name and "." in self.document_name:
            self.file_extension = self.document_name.rsplit(".", 1)[-1].lower()
        if self.file_extension:
            self.file_extension = self.file_extension.lower().lstrip(".")


def _to_dt(v):
    if v is None or isinstance(v, datetime):
        return v
    try:
        return datetime.fromisoformat(str(v))
    except ValueError:
        return None


class SourceDatabase:
    """The only gateway to the source repository. Exposes read methods only."""

    def __init__(self, settings: Settings, engine: Engine | None = None, mapping: SourceMapping | None = None):
        self.settings = settings
        self.mapping = mapping or SourceMapping.load(settings.source_mapping_file, settings.source_mapping_profile,
                                                     settings.source_db_schema)
        self.engine = engine or create_db_engine(DbParams(
            db_type=settings.source_db_type, host=settings.source_db_host, port=settings.source_db_port,
            service=settings.source_db_service, user=settings.source_db_user,
            password=settings.source_db_password, dsn=settings.source_db_dsn, path=settings.source_db_path,
            schema=settings.source_db_schema, pool_size=3, max_overflow=2))
        self.dialect = self.engine.dialect.name
        self._install_guards()

    # ------------------------------------------------------------------ guards
    def _install_guards(self) -> None:
        @event.listens_for(self.engine, "before_cursor_execute", retval=False)
        def _guard(conn, cursor, statement, parameters, context, executemany):
            if executemany:
                raise ReadOnlyViolationError("Bulk execution is not allowed on the read-only source database")
            assert_read_only_sql(statement)

        if self.dialect == "oracle":
            @event.listens_for(self.engine, "begin")
            def _read_only_txn(conn):
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        elif self.dialect == "sqlite":
            @event.listens_for(self.engine, "connect")
            def _query_only(dbapi_conn, _):
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA query_only = ON")
                cur.close()

    @contextmanager
    def _connect(self):
        try:
            conn = self.engine.connect()
        except Exception as exc:  # noqa: BLE001
            raise SourceDatabaseError(f"Source database unavailable: {exc}") from exc
        try:
            yield conn
        finally:
            try:
                conn.rollback()
            finally:
                conn.close()

    def _query(self, sql: str, params: dict | None = None) -> list:
        assert_read_only_sql(sql)
        with self._connect() as conn:
            try:
                return list(conn.execute(text(sql), params or {}))
            except ReadOnlyViolationError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise SourceDatabaseError(f"Source query failed: {exc}") from exc

    # ------------------------------------------------------------------ SQL building
    def _select_list(self, include_blob: bool = False) -> tuple[str, list[str]]:
        names, exprs = [], []
        for f in DOCUMENT_FIELDS:
            expr = self.mapping.columns.get(f)
            if expr:
                names.append(f)
                exprs.append(f"{expr} AS c{len(exprs)}")
        for k, expr in self.mapping.extra_columns.items():
            names.append(f"extra:{k}")
            exprs.append(f"{expr} AS c{len(exprs)}")
        if include_blob:
            names.append("blob")
            exprs.append(f"{self.mapping.columns['blob']} AS c{len(exprs)}")
        return ", ".join(exprs), names

    def _where(self, filters: dict | None) -> tuple[str, dict]:
        clauses, params = [], {}
        if self.mapping.where:
            clauses.append(f"({self.mapping.where})")
        f = filters or {}
        for key in ("document_type", "department", "category"):
            if f.get(key) and self.mapping.columns.get(key):
                clauses.append(f"{self.mapping.columns[key]} = :f_{key}")
                params[f"f_{key}"] = f[key]
        if f.get("modified_since") and self.mapping.columns.get("last_modified_date"):
            clauses.append(f"{self.mapping.columns['last_modified_date']} > :f_since")
            params["f_since"] = f["modified_since"]
        ids = f.get("source_document_ids")
        if ids:
            ids = list(ids)[:1000]
            names = [f":f_id{i}" for i in range(len(ids))]
            clauses.append(f"{self.mapping.columns['source_document_id']} IN ({', '.join(names)})")
            params.update({n[1:]: self._coerce_id(v) for n, v in zip(names, ids)})
        return (" WHERE " + " AND ".join(clauses)) if clauses else "", params

    @staticmethod
    def _coerce_id(v):
        s = str(v)
        return int(s) if s.isdigit() else s

    def _paginate(self, sql: str, offset: int, limit: int) -> str:
        if self.dialect == "oracle":
            return f"{sql} OFFSET {int(offset)} ROWS FETCH NEXT {int(limit)} ROWS ONLY"
        return f"{sql} LIMIT {int(limit)} OFFSET {int(offset)}"

    def _row_to_doc(self, row, names) -> SourceDocument:
        values, extra = {}, {}
        for name, val in zip(names, row):
            if name == "blob":
                continue
            if name.startswith("extra:"):
                extra[name[6:]] = val.isoformat() if isinstance(val, datetime) else val
            else:
                values[name] = val
        values["source_document_id"] = str(values["source_document_id"])
        values["document_name"] = str(values.get("document_name") or f"document_{values['source_document_id']}")
        for k in ("uploaded_date", "last_modified_date"):
            values[k] = _to_dt(values.get(k))
        if values.get("file_size") is not None:
            try:
                values["file_size"] = int(values["file_size"])
            except (TypeError, ValueError):
                values["file_size"] = None
        for k in ("version",):
            if values.get(k) is not None:
                values[k] = str(values[k])
        return SourceDocument(**values, extra=extra)

    # ------------------------------------------------------------------ public read API
    def health(self) -> dict:
        probe = "SELECT 1 FROM DUAL" if self.dialect == "oracle" else "SELECT 1"
        self._query(probe)
        count = self.count_documents()
        return {"status": "ok", "dialect": self.dialect, "profile": self.mapping.profile,
                "documents": count, "read_only": True}

    def count_documents(self, filters: dict | None = None) -> int:
        where, params = self._where(filters)
        return int(self._query(f"SELECT COUNT(*) FROM {self.mapping.from_clause}{where}", params)[0][0])

    def list_documents(self, filters: dict | None = None, offset: int = 0, limit: int = 200) -> list[SourceDocument]:
        cols, names = self._select_list()
        where, params = self._where(filters)
        sql = self._paginate(f"SELECT {cols} FROM {self.mapping.from_clause}{where} "
                             f"ORDER BY {self.mapping.columns['source_document_id']}", offset, limit)
        return [self._row_to_doc(r, names) for r in self._query(sql, params)]

    def iter_documents(self, filters: dict | None = None, page_size: int = 200) -> Iterator[SourceDocument]:
        offset = 0
        while True:
            page = self.list_documents(filters, offset, page_size)
            yield from page
            if len(page) < page_size:
                return
            offset += page_size

    def get_document(self, source_document_id: str) -> SourceDocument:
        docs = self.list_documents({"source_document_ids": [source_document_id]}, 0, 1)
        if not docs:
            raise NotFoundError(f"Source document {source_document_id} not found")
        return docs[0]

    def distinct_values(self, field_name: str, limit: int = 200) -> list[str]:
        expr = self.mapping.columns.get(field_name)
        if field_name not in ("document_type", "department", "category") or not expr:
            return []
        where, params = self._where(None)
        sql = self._paginate(f"SELECT DISTINCT {expr} FROM {self.mapping.from_clause}{where} ORDER BY 1", 0, limit)
        return [str(r[0]) for r in self._query(sql, params) if r[0] is not None]

    def stream_blob(self, source_document_id: str, chunk_size: int = 1024 * 1024, start: int = 0,
                    length: int | None = None, size_hook=None) -> Iterator[bytes]:
        """
        Yield the original document bytes in chunks without loading the whole BLOB
        (Oracle: LOB locator reads). The source is never modified.

        `start`/`length` select a byte range (HTTP Range requests: PDF.js loads the pages it
        shows instead of the whole file). `size_hook(total_bytes)` is called once, before
        the first chunk, with the full BLOB size.
        """
        start = max(0, int(start))
        blob_expr = self.mapping.columns["blob"]
        id_expr = self.mapping.columns["source_document_id"]
        where, params = self._where({"source_document_ids": [source_document_id]})
        sql = f"SELECT {blob_expr} FROM {self.mapping.from_clause}{where}"
        assert_read_only_sql(sql)
        _ = id_expr
        with self._connect() as conn:
            if self.dialect == "oracle":
                conn.exec_driver_sql("SELECT 1 FROM DUAL")          # opens the READ ONLY transaction
                raw = conn.connection.driver_connection
                cur = raw.cursor()
                cur.outputtypehandler = lambda *_a, **_k: None      # keep LOB locators for chunked reads
                try:
                    cur.execute(sql, params)
                    row = cur.fetchone()
                    if row is None:
                        raise NotFoundError(f"Source document {source_document_id} not found")
                    lob = row[0]
                    if lob is None:
                        if size_hook:
                            size_hook(0)
                        return
                    if isinstance(lob, (bytes, bytearray)):
                        if size_hook:
                            size_hook(len(lob))
                        stop = len(lob) if length is None else min(len(lob), start + length)
                        for i in range(start, stop, chunk_size):
                            yield bytes(lob[i:min(i + chunk_size, stop)])
                        return
                    size = lob.size()
                    if size_hook:
                        size_hook(size)
                    stop = size if length is None else min(size, start + length)
                    offset = start + 1                                   # LOB offsets are 1-based
                    while offset <= stop:
                        data = lob.read(offset, min(chunk_size, stop - offset + 1))
                        if not data:
                            break
                        yield data
                        offset += len(data)
                finally:
                    cur.close()
            else:
                row = conn.execute(text(sql), params).first()
                if row is None:
                    raise NotFoundError(f"Source document {source_document_id} not found")
                data = row[0] or b""
                if isinstance(data, str):
                    data = data.encode("utf-8")
                if size_hook:
                    size_hook(len(data))
                stop = len(data) if length is None else min(len(data), start + length)
                for i in range(start, stop, chunk_size):
                    yield bytes(data[i:min(i + chunk_size, stop)])

    def read_blob(self, source_document_id: str, max_bytes: int | None = None) -> bytes:
        buf = bytearray()
        for part in self.stream_blob(source_document_id):
            buf.extend(part)
            if max_bytes and len(buf) > max_bytes:
                raise SourceDatabaseError(f"Document exceeds the {max_bytes // (1024 * 1024)} MB limit")
        return bytes(buf)
