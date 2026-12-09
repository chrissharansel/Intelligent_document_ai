"""Copilot application database for metadata, users, chat, terminology and logs."""
from __future__ import annotations

import logging
from contextlib import contextmanager

from sqlalchemy import func, inspect, select, text
from sqlalchemy.engine import Engine

from app.core.config import Settings
from app.database.engine_factory import DbParams, create_db_engine, safe_identifier
from app.models.tables import metadata

log = logging.getLogger(__name__)


class VectorDatabase:
    def __init__(self, settings: Settings, engine: Engine | None = None):
        self.settings = settings
        base = engine or create_db_engine(DbParams(
            db_type=settings.vector_db_type, host=settings.vector_db_host, port=settings.vector_db_port,
            service=settings.vector_db_service, user=settings.vector_db_user, password=settings.vector_db_password,
            dsn=settings.vector_db_dsn, path=settings.vector_db_path, schema=settings.vector_db_schema,
            pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow))
        schema = safe_identifier(settings.vector_db_schema)
        self.engine = base.execution_options(schema_translate_map={None: schema}) if schema else base
        self.dialect = self.engine.dialect.name

    @contextmanager
    def begin(self):
        """Transactional connection (commit on success, rollback on error)."""
        with self.engine.begin() as conn:
            yield conn

    @contextmanager
    def connect(self):
        with self.engine.connect() as conn:
            yield conn

    def create_schema(self) -> None:
        """Create missing app tables and apply additive, non-destructive migrations."""
        # UVS owns chunk/vector persistence. Keep the legacy table definitions for
        # backwards compatibility, but do not create new local chunk/vector tables.
        app_tables = metadata.sorted_tables
        if self.dialect == "oracle":
            app_tables = [t for t in app_tables if t.name not in ("document_chunks", "document_embeddings")]
        metadata.create_all(self.engine, tables=app_tables, checkfirst=True)
        # Existing installations predate the shared UVS integration.
        schema = safe_identifier(self.settings.vector_db_schema) or None
        cols = {c["name"].lower() for c in inspect(self.engine).get_columns("documents", schema=schema)}
        if "uvs_doc_id" not in cols:
            sql_type = "NUMBER(19)" if self.dialect == "oracle" else "INTEGER"
            table_name = f"{schema}.documents" if schema else "documents"
            with self.engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table_name} ADD uvs_doc_id {sql_type}"))

    def health(self) -> dict:
        from app.models.tables import documents
        with self.connect() as conn:
            conn.execute(text("SELECT 1 FROM DUAL" if self.dialect == "oracle" else "SELECT 1"))
            docs = conn.execute(select(func.count()).select_from(documents)).scalar_one()
        return {"status": "ok", "dialect": self.dialect, "application_documents": docs,
                "purpose": "application metadata, users, chat history and terminology"}
