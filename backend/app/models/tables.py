"""
Legacy SQL schema retained only for isolated SQLite unit tests.

Production Copilot application state is stored in one MongoDB collection.
Production document chunks and embeddings live only in the pre-existing Universal
Vector Store Oracle tables. This metadata is never used to create production Oracle tables.
"""
from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import (Column, DateTime, Float, ForeignKey, Index, Integer, LargeBinary, MetaData, Sequence,
                        String, Table, Text, UniqueConstraint)
from sqlalchemy.types import TypeDecorator


def local_now() -> datetime:
    """Server-local naive timestamp (matches Oracle SYSDATE semantics and source DATE columns)."""
    return datetime.now()


class JSONText(TypeDecorator):
    """JSON serialised into a CLOB/TEXT column."""
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return json.dumps(value, default=str, ensure_ascii=False)

    def process_result_value(self, value, dialect):
        if value in (None, ""):
            return None
        if not isinstance(value, str):
            value = value.read() if hasattr(value, "read") else str(value)
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return None


metadata = MetaData()


def _pk(name: str) -> Column:
    return Column(name, Integer, Sequence(f"{name.replace('_id', '')}_seq"), primary_key=True)


documents = Table(
    "documents", metadata,
    _pk("document_id"),
    Column("source_document_id", String(200), nullable=False, unique=True),
    Column("uvs_doc_id", Integer),
    Column("source_key", String(500), nullable=False),
    Column("document_name", String(500), nullable=False),
    Column("document_title", String(1000)),
    Column("document_description", String(4000)),
    Column("document_type", String(100)),
    Column("file_extension", String(20)),
    Column("mime_type", String(200)),
    Column("file_size", Integer),
    Column("source_location", String(2000)),
    Column("content_hash", String(64)),
    Column("department", String(200)),
    Column("category", String(200)),
    Column("version", String(100)),
    Column("revision", Integer, nullable=False, default=0),
    Column("source_modified_date", DateTime),
    Column("ingestion_status", String(20), nullable=False, default="PENDING"),
    Column("processing_status", String(30)),
    Column("error_message", String(4000)),
    Column("retry_count", Integer, nullable=False, default=0),
    Column("total_chunks", Integer, nullable=False, default=0),
    Column("total_pages", Integer),
    Column("embedding_model", String(200)),
    Column("embedding_dimension", Integer),
    Column("ocr_used", String(1), nullable=False, default="N"),
    Column("created_date", DateTime, nullable=False, default=local_now),
    Column("updated_date", DateTime, nullable=False, default=local_now, onupdate=local_now),
    Column("last_ingested_date", DateTime),
    Column("metadata", JSONText),
)
Index("documents_status_ix", documents.c.ingestion_status)
Index("documents_hash_ix", documents.c.content_hash)
Index("documents_dept_ix", documents.c.department, documents.c.category)

document_chunks = Table(
    "document_chunks", metadata,
    _pk("chunk_id"),
    Column("document_id", Integer, ForeignKey("documents.document_id", ondelete="CASCADE"), nullable=False),
    Column("chunk_index", Integer, nullable=False),
    Column("chunk_text", Text, nullable=False),
    Column("chunk_hash", String(64), nullable=False),
    Column("page_number", Integer),
    Column("section_heading", String(1000)),
    Column("paragraph_number", Integer),
    Column("token_count", Integer),
    Column("character_count", Integer),
    Column("metadata", JSONText),
    UniqueConstraint("document_id", "chunk_index", name="document_chunks_idx_uk"),
)
Index("document_chunks_doc_page_ix", document_chunks.c.document_id, document_chunks.c.page_number)

document_embeddings = Table(
    "document_embeddings", metadata,
    _pk("embedding_id"),
    Column("document_id", Integer, ForeignKey("documents.document_id", ondelete="CASCADE"), nullable=False),
    Column("chunk_id", Integer, ForeignKey("document_chunks.chunk_id", ondelete="CASCADE"), nullable=False),
    Column("embedding_model", String(200), nullable=False),
    Column("embedding_dimension", Integer, nullable=False),
    Column("embedding_vector", LargeBinary, nullable=False),
    Column("created_date", DateTime, nullable=False, default=local_now),
    UniqueConstraint("chunk_id", "embedding_model", name="document_embeddings_uk"),
)
Index("document_embeddings_model_ix", document_embeddings.c.embedding_model, document_embeddings.c.document_id,
      document_embeddings.c.embedding_id)

document_terms = Table(
    "document_terms", metadata,
    _pk("term_id"),
    Column("document_id", Integer, ForeignKey("documents.document_id", ondelete="CASCADE")),  # NULL = global
    Column("original_term", String(200), nullable=False),
    Column("expanded_term", String(500), nullable=False),
    Column("normalized_term", String(500), nullable=False),
    Column("term_type", String(20), nullable=False),        # ACRONYM | SYNONYM | TERM
    Column("confidence", Float, nullable=False, default=1.0),
    Column("status", String(20), nullable=False, default="APPROVED"),   # APPROVED | SUGGESTED | REJECTED
    Column("source", String(20), nullable=False, default="ADMIN"),      # ADMIN | AUTO | SEED
    Column("context_keywords", String(1000)),
    Column("example_context", String(1000)),
    Column("created_by", String(100)),
    Column("created_date", DateTime, nullable=False, default=local_now),
    Column("updated_date", DateTime, nullable=False, default=local_now, onupdate=local_now),
)
Index("document_terms_norm_ix", document_terms.c.normalized_term)
Index("document_terms_doc_ix", document_terms.c.document_id)

ingestion_jobs = Table(
    "ingestion_jobs", metadata,
    _pk("job_id"),
    Column("job_type", String(30), nullable=False),
    Column("scope", JSONText),
    Column("status", String(20), nullable=False, default="PENDING"),
    Column("total_documents", Integer, nullable=False, default=0),
    Column("processed_documents", Integer, nullable=False, default=0),
    Column("succeeded", Integer, nullable=False, default=0),
    Column("failed", Integer, nullable=False, default=0),
    Column("skipped", Integer, nullable=False, default=0),
    Column("current_document", String(500)),
    Column("error_message", String(4000)),
    Column("started_by", String(100)),
    Column("started_at", DateTime, nullable=False, default=local_now),
    Column("completed_at", DateTime),
)

ingestion_logs = Table(
    "ingestion_logs", metadata,
    _pk("log_id"),
    Column("job_id", Integer),
    Column("source_document_id", String(200)),
    Column("document_id", Integer),
    Column("processing_stage", String(30), nullable=False),
    Column("status", String(20), nullable=False),
    Column("error_message", String(4000)),
    Column("started_at", DateTime, nullable=False, default=local_now),
    Column("completed_at", DateTime),
)
Index("ingestion_logs_doc_ix", ingestion_logs.c.source_document_id)
Index("ingestion_logs_job_ix", ingestion_logs.c.job_id)

document_access_logs = Table(
    "document_access_logs", metadata,
    _pk("access_id"),
    Column("document_id", Integer, nullable=False),
    Column("user_id", Integer),
    Column("username", String(100)),
    Column("action", String(20), nullable=False),        # VIEW | PREVIEW | DOWNLOAD | CHAT
    Column("client_ip", String(64)),
    Column("accessed_at", DateTime, nullable=False, default=local_now),
)
Index("document_access_logs_ix", document_access_logs.c.accessed_at)

chat_sessions = Table(
    "chat_sessions", metadata,
    Column("session_id", String(36), primary_key=True),
    Column("user_id", Integer, nullable=False),
    Column("document_id", Integer),
    Column("document_ids", JSONText),
    Column("session_title", String(500)),
    Column("created_date", DateTime, nullable=False, default=local_now),
    Column("updated_date", DateTime, nullable=False, default=local_now, onupdate=local_now),
)
Index("chat_sessions_user_ix", chat_sessions.c.user_id)

chat_messages = Table(
    "chat_messages", metadata,
    _pk("message_id"),
    Column("session_id", String(36), ForeignKey("chat_sessions.session_id", ondelete="CASCADE"), nullable=False),
    Column("role", String(20), nullable=False),          # user | assistant
    Column("message_content", Text, nullable=False),
    Column("citations", JSONText),
    Column("created_date", DateTime, nullable=False, default=local_now),
)
Index("chat_messages_session_ix", chat_messages.c.session_id)

app_users = Table(
    "app_users", metadata,
    _pk("user_id"),
    Column("username", String(100), nullable=False, unique=True),
    Column("password_hash", String(300), nullable=False),
    Column("full_name", String(200)),
    Column("role", String(20), nullable=False, default="USER"),          # ADMIN | USER
    Column("departments", String(2000)),   # comma separated; NULL = all departments
    Column("active", String(1), nullable=False, default="Y"),
    Column("created_date", DateTime, nullable=False, default=local_now),
)

search_history = Table(
    "search_history", metadata,
    _pk("search_id"),
    Column("user_id", Integer),
    Column("query_text", String(1000), nullable=False),
    Column("expanded_query", String(4000)),
    Column("filters", JSONText),
    Column("result_count", Integer, nullable=False, default=0),
    Column("duration_ms", Integer),
    Column("created_date", DateTime, nullable=False, default=local_now),
)
Index("search_history_user_ix", search_history.c.user_id, search_history.c.created_date)

app_settings = Table(
    "app_settings", metadata,
    Column("setting_key", String(100), primary_key=True),
    Column("setting_value", JSONText),
    Column("updated_by", String(100)),
    Column("updated_date", DateTime, nullable=False, default=local_now, onupdate=local_now),
)
