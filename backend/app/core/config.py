"""Application settings, loaded from environment variables / backend/.env."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BACKEND_DIR / ".env", env_file_encoding="utf-8",
                                      extra="ignore", case_sensitive=False)

    # ------------------------------------------------------------------ app
    app_name: str = "Intelligent Document Copilot"
    environment: str = "development"
    log_level: str = "INFO"
    log_dir: Path = BACKEND_DIR / "logs"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # ------------------------------------------------------------------ auth
    jwt_secret: str = Field(default="change-me", min_length=8)
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 480
    # Created on first start if no users exist (change the password after first login)
    bootstrap_admin_username: str = "admin"
    bootstrap_admin_password: str | None = None

    # ------------------------------------------------------------------ source DB (READ ONLY)
    source_db_type: str = "oracle"          # oracle | sqlite
    source_db_host: str | None = None
    source_db_port: int = 1521
    source_db_service: str | None = None
    source_db_user: str | None = None
    source_db_password: str | None = None
    source_db_schema: str | None = None
    source_db_dsn: str | None = None        # optional full DSN / TNS alias
    source_db_path: str | None = None       # sqlite file (development / tests)
    source_db_read_only: bool = True
    source_mapping_file: Path = BACKEND_DIR / "config" / "source_mapping.yaml"
    source_mapping_profile: str | None = None  # overrides active_profile in the mapping file

    # ------------------------------------------------------------------ Copilot-owned state (MongoDB, one collection only)
    app_store_backend: str = "mongodb"  # SQL backend is retained only for isolated tests
    mongo_uri: str | None = None
    mongo_database: str = "intelligent_document_copilot"
    mongo_collection: str = "copilot_state"

    # ------------------------------------------------------------------ destination DB (legacy SQLite test backend only)
    vector_db_type: str = "oracle"
    vector_db_host: str | None = None
    vector_db_port: int = 1521
    vector_db_service: str | None = None
    vector_db_user: str | None = None
    vector_db_password: str | None = None
    vector_db_schema: str | None = None
    vector_db_dsn: str | None = None
    vector_db_path: str | None = None

    # ------------------------------------------------------------------ shared Universal Vector Store (Oracle 19c)
    # Defaults to the destination DB credentials; override these when UVS uses
    # a separate schema or database account.
    uvs_db_host: str | None = None
    uvs_db_port: int = 1521
    uvs_db_service: str | None = None
    uvs_db_user: str | None = None
    uvs_db_password: str | None = None
    uvs_db_schema: str | None = None
    uvs_db_dsn: str | None = None
    # Must exactly match UVS_EMBEDDING_MODEL_NAME in the Universal Vector Store.
    uvs_embedding_model_name: str | None = None

    db_pool_size: int = 5
    db_max_overflow: int = 5

    # ------------------------------------------------------------------ embeddings (local only)
    embedding_provider: str = "sentence_transformers"   # sentence_transformers | hash (tests only)
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_device: str = "cpu"
    embedding_dimension: int = 384
    embedding_batch_size: int = 32
    embedding_cache_dir: str | None = None

    # ------------------------------------------------------------------ Gemini (only LLM)
    llm_provider: str = "gemini"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.8-flash"
    gemini_thinking_level: str | None = "low"   # low | medium | high | empty = model default
    gemini_temperature: float = 0.2
    gemini_max_output_tokens: int = 4096
    gemini_timeout_seconds: int = 90
    gemini_max_retries: int = 3

    # ------------------------------------------------------------------ processing
    chunk_size: int = 800
    chunk_overlap: int = 120
    min_chunk_chars: int = 25
    max_file_size_mb: int = 250
    ocr_enabled: bool = True
    ocr_language: str = "eng"
    ocr_dpi: int = 250
    ocr_min_page_chars: int = 30
    tesseract_cmd: str | None = None
    libreoffice_cmd: str = "soffice"
    term_auto_approve_confidence: float = 0.95
    ingestion_page_size: int = 200

    # ------------------------------------------------------------------ search
    search_top_k: int = 10
    hybrid_search_enabled: bool = True
    weight_semantic: float = 0.45
    weight_keyword: float = 0.25
    weight_acronym: float = 0.15
    weight_metadata: float = 0.15
    search_min_score: float = 0.10
    search_candidate_pool: int = 300
    reranker_enabled: bool = False
    reranker_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"

    # ------------------------------------------------------------------ performance
    # Search index: built once in the background (start-up warm-up), refreshed in the background.
    search_index_warmup_on_startup: bool = True
    search_index_wait_seconds: float = 25.0          # first search waits at most this long, then HTTP 503
    search_index_refresh_wait_seconds: float = 0.0   # after local ingestion: wait for the rebuild (tests use >0)
    search_index_check_seconds: float = 300.0        # how often to look for external UVS changes (aggregates)
    search_index_debounce_seconds: float = 5.0
    uvs_index_fetch_batch: int = 5000
    embedding_warmup_on_startup: bool = True
    embedding_local_files_first: bool = True         # use the cached Hugging Face model, no network checks
    query_embedding_cache_size: int = 512
    dashboard_cache_seconds: float = 30.0
    facets_cache_seconds: float = 300.0
    source_count_cache_seconds: float = 120.0
    document_cache_seconds: float = 300.0
    gemini_deadline_seconds: float = 75.0            # total budget for one Gemini call including retries
    rag_inline_followups: bool = True                # follow-up questions come back in the answer call

    # ------------------------------------------------------------------ RAG
    rag_top_k_chunks: int = 8
    rag_max_context_chars: int = 24000
    rag_history_turns: int = 6
    rag_query_rewrite: bool = True
    rag_suggest_followups: bool = True

    @field_validator("app_store_backend")
    @classmethod
    def _app_store_backend(cls, v: str) -> str:
        value = v.lower().strip()
        if value not in {"mongodb", "sql"}:
            raise ValueError("APP_STORE_BACKEND must be 'mongodb'")
        return value

    @field_validator("source_db_read_only")
    @classmethod
    def _source_must_be_read_only(cls, v: bool) -> bool:
        if not v:
            raise ValueError("SOURCE_DB_READ_ONLY must be true: the source database is never written to")
        return v

    @field_validator("llm_provider")
    @classmethod
    def _gemini_only(cls, v: str) -> str:
        if v.lower() != "gemini":
            raise ValueError("LLM_PROVIDER must be 'gemini' (the only supported LLM provider)")
        return v.lower()

    @property
    def effective_uvs_embedding_model_name(self) -> str:
        if self.uvs_embedding_model_name:
            return self.uvs_embedding_model_name
        if self.embedding_provider.lower() == "hash":
            return self.embedding_model
        return f"{self.embedding_provider}/{self.embedding_model}"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def search_weights(self) -> dict[str, float]:
        return {"semantic": self.weight_semantic, "keyword": self.weight_keyword,
                "acronym": self.weight_acronym, "metadata": self.weight_metadata}


@lru_cache
def get_settings() -> Settings:
    return Settings()
