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

import numpy as np

from app.core.config import Settings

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
        self._model = None
        self._lock = threading.Lock()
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
                self._model = SentenceTransformer(
                    self.model_path,
                    device=self.device,
                    cache_folder=self.cache_dir,
                )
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
        return self.embed([text])[0]

    def health(self) -> dict:
        vec = self.embed_query("health check")
        return {"status": "ok", "provider": self.provider, "model": self.model_path,
                "stored_model_name": self.model_name, "device": self.device,
                "dimension": int(vec.shape[0])}
