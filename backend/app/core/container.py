"""Wires services together once per process (or per test)."""
from __future__ import annotations

import logging
from functools import cached_property

from app.core.config import BACKEND_DIR, Settings
from app.core.security import hash_password

log = logging.getLogger(__name__)


class Container:
    def __init__(self, settings: Settings, source_engine=None, vector_engine=None, gemini_client=None,
                 source_mapping=None, uvs_client=None):
        self.settings = settings
        self._source_engine = source_engine
        self._vector_engine = vector_engine
        self._gemini_raw = gemini_client
        self._source_mapping = source_mapping
        self._uvs_client = uvs_client

    # databases ---------------------------------------------------------
    @cached_property
    def source_db(self):
        from app.database.source_db import SourceDatabase
        return SourceDatabase(self.settings, engine=self._source_engine, mapping=self._source_mapping)

    @cached_property
    def mongo_store(self):
        if self.settings.app_store_backend.lower() != "mongodb":
            return None
        from app.database.mongo_store import MongoStateStore
        return MongoStateStore(self.settings.mongo_uri, self.settings.mongo_database,
                               self.settings.mongo_collection)

    @cached_property
    def vector_db(self):
        # SQL persistence exists only for isolated SQLite unit tests / legacy development.
        if self.settings.app_store_backend.lower() == "mongodb":
            return None
        from app.database.vector_db import VectorDatabase
        return VectorDatabase(self.settings, engine=self._vector_engine)

    @cached_property
    def uvs(self):
        if self._uvs_client is not None:
            return self._uvs_client
        # The production app always connects to the shared UVS Oracle store.
        if self.settings.app_store_backend.lower() != "mongodb" and self.settings.vector_db_type.lower() == "sqlite":
            return None
        from app.database.universal_vector_store import UniversalVectorStore
        return UniversalVectorStore(self.settings)

    # repositories ------------------------------------------------------
    @cached_property
    def documents(self):
        if self.settings.app_store_backend.lower() == "mongodb":
            from app.repositories.mongo_document_repository import MongoDocumentRepository
            return MongoDocumentRepository(self.mongo_store, self.uvs, self.settings.document_cache_seconds)
        from app.repositories.document_repository import DocumentRepository
        return DocumentRepository(self.vector_db, uvs=self.uvs)

    @cached_property
    def repos(self):
        if self.settings.app_store_backend.lower() == "mongodb":
            from app.repositories import mongo_misc_repositories as m
            store = self.mongo_store
            documents = self.documents
            class R:
                terms = m.MongoTermRepository(store)
                logs = m.MongoIngestionLogRepository(store)
                access = m.MongoAccessLogRepository(store, documents)
                chats = m.MongoChatRepository(store)
                users = m.MongoUserRepository(store)
                history = m.MongoSearchHistoryRepository(store)
                settings = m.MongoSettingsRepository(store)
            return R
        from app.repositories import misc_repositories as m
        db = self.vector_db
        class R:
            terms = m.TermRepository(db)
            logs = m.IngestionLogRepository(db)
            access = m.AccessLogRepository(db)
            chats = m.ChatRepository(db)
            users = m.UserRepository(db)
            history = m.SearchHistoryRepository(db)
            settings = m.SettingsRepository(db)
        return R

    # services ----------------------------------------------------------
    @cached_property
    def embedder(self):
        from app.services.embedding_service import EmbeddingService
        return EmbeddingService(self.settings)

    @cached_property
    def terminology(self):
        from app.services.terminology_service import TerminologyService
        return TerminologyService(self.repos.terms, BACKEND_DIR / "config" / "terminology_seed.yaml",
                                  auto_approve_confidence=self.settings.term_auto_approve_confidence)

    @cached_property
    def search_index(self):
        from app.services.search_index import SearchIndex
        s = self.settings
        return SearchIndex(self.documents, self.embedder.model_name, check_interval=s.search_index_check_seconds,
                           wait_seconds=s.search_index_wait_seconds,
                           refresh_wait_seconds=s.search_index_refresh_wait_seconds,
                           fetch_batch=s.uvs_index_fetch_batch, debounce_seconds=s.search_index_debounce_seconds)

    @cached_property
    def caches(self):
        """Short-lived in-process caches for dashboard/facets (never for document content)."""
        from app.core.perf import TTLCache
        s = self.settings

        class Caches:
            dashboard = TTLCache("dashboard", s.dashboard_cache_seconds)
            facets = TTLCache("facets", s.facets_cache_seconds)
        return Caches

    def invalidate_caches(self) -> None:
        self.caches.dashboard.invalidate()
        self.caches.facets.invalidate()

    def on_data_changed(self) -> None:
        """Ingestion finished a document/job: refresh caches and the index in the background."""
        self.invalidate_caches()
        self.search_index.invalidate()

    def warm_up_background(self) -> None:
        """Start-up warm-up that never blocks: embedding model, then the search index, in one thread."""
        import threading

        def run():
            if self.settings.embedding_warmup_on_startup:
                try:
                    self.embedder.warm_up()
                except Exception:  # noqa: BLE001
                    log.exception("[WARMUP] Embedding model warm-up failed (it will load on first search)")
            if self.settings.search_index_warmup_on_startup and self.uvs is not None:
                self.search_index.warm_up()

        threading.Thread(target=run, name="warm-up", daemon=True).start()

    @cached_property
    def reranker(self):
        from app.services.reranking_service import RerankingService
        return RerankingService(self.settings.reranker_enabled, self.settings.reranker_model,
                                self.settings.embedding_device)

    def search_weights(self) -> dict:
        stored = self.repos.settings.get("search_weights")
        weights = dict(self.settings.search_weights)
        if isinstance(stored, dict):
            weights.update({k: float(v) for k, v in stored.items() if k in weights})
        return weights

    @cached_property
    def search(self):
        from app.services.search_service import SearchService
        return SearchService(self.search_index, self.embedder, self.terminology, self.reranker, self.documents,
                             self.search_weights, self.settings.search_candidate_pool, self.settings.search_min_score,
                             self.settings.hybrid_search_enabled)

    @cached_property
    def gemini(self):
        from app.integrations.gemini_client import GeminiClient
        return GeminiClient(self.settings, client=self._gemini_raw)

    @cached_property
    def llm(self):
        from app.services.llm_service import LLMService
        return LLMService(self.gemini)

    @cached_property
    def rag(self):
        from app.services.rag_service import RagService
        s = self.settings
        return RagService(self.search, self.llm, self.documents, self.repos.chats, s.rag_top_k_chunks,
                          s.rag_max_context_chars, s.rag_history_turns, s.rag_query_rewrite, s.rag_suggest_followups,
                          s.rag_inline_followups)

    @cached_property
    def parser(self):
        from app.services.document_parser import DocumentParser
        return DocumentParser(self.settings)

    @cached_property
    def chunker(self):
        from app.services.chunking_service import ChunkingService
        return ChunkingService(self.settings.chunk_size, self.settings.chunk_overlap, self.settings.min_chunk_chars,
                               token_counter=self.embedder.count_tokens)

    @cached_property
    def ingestion(self):
        from app.services.ingestion_service import IngestionService
        return IngestionService(self.settings, self.source_db, self.documents, self.repos.logs, self.parser,
                                self.chunker, self.embedder, self.terminology, uvs=self.uvs,
                                on_change=self.on_data_changed,
                                source_count_cache_seconds=self.settings.source_count_cache_seconds)

    @cached_property
    def viewer(self):
        from app.services.document_viewer_service import DocumentViewerService
        return DocumentViewerService(self.source_db, self.documents, self.settings.libreoffice_cmd,
                                     self.settings.max_file_size_mb)

    @cached_property
    def downloads(self):
        from app.services.download_service import DownloadService
        return DownloadService(self.source_db, self.documents)

    # start-up ----------------------------------------------------------
    def startup(self, create_schema: bool = True) -> None:
        # MongoDB is the only store for Copilot-owned state. Never create Copilot
        # tables/sequences in Oracle. Existing UVS tables are validated, not created.
        if self.settings.app_store_backend.lower() == "mongodb":
            self.mongo_store.health()
        elif self.settings.environment.lower() != "test":
            raise RuntimeError("SQL application storage is disabled outside tests. Set APP_STORE_BACKEND=mongodb.")
        elif create_schema and self.vector_db is not None:
            self.vector_db.create_schema()
        if self.uvs is not None:
            uvs_health = self.uvs.health()
            if uvs_health.get("status") != "ok":
                raise RuntimeError(f"Universal Vector Store is unavailable: {uvs_health.get('detail', uvs_health)}")
            available_models = {m["model"] for m in uvs_health.get("models", [])}
            if available_models and self.settings.effective_uvs_embedding_model_name not in available_models:
                log.warning("Configured embedding model '%s' is not yet present in UVS. Existing vectors will not be "
                            "searchable until documents are indexed with this exact model identifier.",
                            self.settings.effective_uvs_embedding_model_name)
        self.repos.logs.mark_stale_jobs()
        if not self.repos.terms.list(source="SEED", limit=1)[1]:
            n = self.terminology.load_seed()
            log.info("Loaded %d seed terminology rows", n)
        if self.repos.users.count() == 0:
            if self.settings.bootstrap_admin_password:
                self.repos.users.create(self.settings.bootstrap_admin_username,
                                        hash_password(self.settings.bootstrap_admin_password), "ADMIN", "Administrator")
                log.warning("Created bootstrap admin user '%s' - change its password",
                            self.settings.bootstrap_admin_username)
            else:
                log.warning("No users exist. Set BOOTSTRAP_ADMIN_PASSWORD or run scripts/manage_users.py")
