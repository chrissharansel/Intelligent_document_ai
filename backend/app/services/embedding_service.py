"""
Local embeddings with Sentence Transformers (CPU by default). No paid APIs and
no dependency on the LLM. `hash` is a deterministic offline provider used only by
the automated tests (it is not semantic).
"""
from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from collections import OrderedDict

import numpy as np

from app.core.config import Settings
from app.core.perf import log_timing

log = logging.getLogger(__name__)


class EmbeddingError(Exception):
    pass


class EmbeddingService:
    def __init__(self, settings: Settings):
        self.provider = settings.embedding_provider.lower()
        self.model_path = settings.embedding_model
        self.model_name = settings.effective_uvs_embedding_model_name
        self.device = settings.embedding_device
        self.expected_dim = settings.embedding_dimension
        self.batch_size = settings.embedding_batch_size
        self.cache_dir = settings.embedding_cache_dir
        self.local_files_first = getattr(settings, "embedding_local_files_first", True)
        self._model = None
        self._lock = threading.Lock()
        self._query_cache: OrderedDict[str, np.ndarray] = OrderedDict()
        self._query_cache_size = getattr(settings, "query_embedding_cache_size", 512)
        self._cache_lock = threading.Lock()
        if self.provider not in ("sentence_transformers", "hash"):
            raise EmbeddingError(f"Unsupported EMBEDDING_PROVIDER '{self.provider}' "
                                 f"(use sentence_transformers; 'hash' is for tests)")

    # ------------------------------------------------------------------
    def _load(self):
        if self._model is not None or self.provider == "hash":
            return self._model
        with self._lock:
            if self._model is None:
                try:
                    from sentence_transformers import SentenceTransformer
                except ImportError as exc:
                    raise EmbeddingError("sentence-transformers is not installed") from exc
                started = time.perf_counter()
                log.info("[EMBEDDING] Loading local model %s on %s", self.model_path, self.device)
                kwargs = {"device": self.device, "cache_folder": self.cache_dir}
                model = None
                if self.local_files_first:
                    # Use the already-downloaded model without Hugging Face network checks
                    # (those checks were most of the ~70 s start-up time behind a proxy).
                    try:
                        model = SentenceTransformer(self.model_path, local_files_only=True, **kwargs)
                        log.info("[EMBEDDING] Loaded from the local model cache (no network)")
                    except Exception as exc:  # noqa: BLE001 - not cached yet / older library
                        log.info("[EMBEDDING] Local-only load unavailable (%s); loading normally once",
                                 type(exc).__name__)
                self._model = model or SentenceTransformer(self.model_path, **kwargs)
                get_dim = getattr(self._model, "get_embedding_dimension", None)
                if get_dim is None:
                    get_dim = self._model.get_sentence_embedding_dimension
                dim = get_dim()
                log.info("[EMBEDDING] Model loaded: dimension=%s duration=%.2fs",
                         dim, time.perf_counter() - started)
                if dim != self.expected_dim:
                    log.warning("EMBEDDING_DIMENSION=%s but %s produces %s dims; using %s",
                                self.expected_dim, self.model_name, dim, dim)
                    self.expected_dim = dim
        return self._model

    @property
    def dimension(self) -> int:
        self._load()
        return self.expected_dim

    @property
    def is_loaded(self) -> bool:
        return self.provider == "hash" or self._model is not None

    def count_tokens(self, text: str) -> int:
        model = self._model
        if model is not None and hasattr(model, "tokenizer"):
            return len(model.tokenizer.encode(text, add_special_tokens=False))
        return max(1, int(len(re.findall(r"\w+", text)) * 1.3))

    # ------------------------------------------------------------------
    def _hash_embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.expected_dim), dtype=np.float32)
        for i, t in enumerate(texts):
            for tok in re.findall(r"\w+", t.lower()):
                h = int.from_bytes(hashlib.md5(tok.encode()).digest()[:8], "little")
                out[i, h % self.expected_dim] += 1.0 if (h >> 63) & 1 else -1.0
        return out

    def embed(self, texts: list[str]) -> np.ndarray:
        """Return L2-normalised float32 vectors, shape (n, dim)."""
        if not texts:
            return np.zeros((0, self.expected_dim), dtype=np.float32)
        texts = [(t or " ").replace("\x00", " ") for t in texts]
        if self.provider == "hash":
            vecs = self._hash_embed(texts)
        else:
            model = self._load()
            try:
                vecs = model.encode(texts, batch_size=self.batch_size, convert_to_numpy=True,
                                    normalize_embeddings=False, show_progress_bar=False)
            except Exception as exc:  # noqa: BLE001
                raise EmbeddingError(f"Embedding failed: {exc}") from exc
        vecs = np.asarray(vecs, dtype=np.float32)
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return vecs / norms

    def embed_query(self, text: str) -> np.ndarray:
        return self.embed_queries([text])[0]

    def embed_queries(self, texts: list[str]) -> np.ndarray:
        """Query embeddings with a small LRU cache (repeated searches skip the model entirely)."""
        out: list[np.ndarray | None] = []
        missing: list[str] = []
        with self._cache_lock:
            for t in texts:
                vec = self._query_cache.get(t)
                if vec is not None:
                    self._query_cache.move_to_end(t)
                else:
                    missing.append(t)
                out.append(vec)
        if missing:
            started = time.perf_counter()
            unique = list(dict.fromkeys(missing))
            vectors = self.embed(unique)
            log_timing("embedding.query", time.perf_counter() - started, texts=len(unique), cache="miss")
            fresh = dict(zip(unique, vectors))
            with self._cache_lock:
                for t, v in fresh.items():
                    v.setflags(write=False)
                    self._query_cache[t] = v
                    while len(self._query_cache) > self._query_cache_size:
                        self._query_cache.popitem(last=False)
            out = [fresh.get(t) if v is None else v for t, v in zip(texts, out)]
        else:
            log_timing("embedding.query", 0.0, texts=len(texts), cache="hit")
        return np.vstack(out) if out else np.zeros((0, self.expected_dim), dtype=np.float32)

    def warm_up(self) -> None:
        """Load the model and run one inference (called in the background at start-up)."""
        started = time.perf_counter()
        self.embed(["warm up"])
        log_timing("embedding.warmup", time.perf_counter() - started, model=self.model_path)

    def health(self) -> dict:
        vec = self.embed_query("health check")
        return {"status": "ok", "provider": self.provider, "model": self.model_path,
                "stored_model_name": self.model_name, "device": self.device,
                "dimension": int(vec.shape[0])}
