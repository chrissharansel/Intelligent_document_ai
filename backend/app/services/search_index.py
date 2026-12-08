"""
In-process search index over the existing Universal Vector Store.

Oracle UVS stays the system of record (chunks + float32 BLOB vectors). This module keeps
a read-optimised copy in memory - an embedding matrix and a BM25 inverted index. It is
built once in the background and refreshed in the background when the data changes.
Nothing is persisted anywhere else (no duplicate vector storage).
"""
from __future__ import annotations

import logging
import math
import threading
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import numpy as np

from app.core.exceptions import CopilotError
from app.core.perf import log_timing, timed
from app.repositories.document_repository import DocumentRepository
from app.utils.text import tokenize

log = logging.getLogger(__name__)


@dataclass
class DocMeta:
    document_id: int
    title_tokens: set[str]
    meta_tokens: set[str]
    title_norm: str
    department: str | None
    category: str | None
    document_type: str | None
    file_extension: str | None
    modified: object = None
    title: str = ""


@dataclass
class IndexSnapshot:
    chunk_ids: np.ndarray
    doc_ids: np.ndarray
    pages: list
    headings: list
    matrix: np.ndarray
    norm_text: list[str]                         # " token token ... " for phrase checks
    postings: dict[str, tuple[np.ndarray, np.ndarray]]
    doc_len: np.ndarray
    avgdl: float
    docs: dict[int, DocMeta] = field(default_factory=dict)
    position: dict[int, int] = field(default_factory=dict)  # chunk_id -> row

    @property
    def size(self) -> int:
        return len(self.chunk_ids)

    def bm25(self, weighted_terms: dict[str, float], k1: float = 1.2, b: float = 0.75) -> np.ndarray:
        scores = np.zeros(self.size, dtype=np.float32)
        n = max(self.size, 1)
        for term, w in weighted_terms.items():
            post = self.postings.get(term)
            if post is None or w <= 0:
                continue
            rows, tf = post
            idf = math.log(1 + (n - len(rows) + 0.5) / (len(rows) + 0.5))
            dl = self.doc_len[rows]
            scores[rows] += w * idf * (tf * (k1 + 1)) / (tf + k1 * (1 - b + b * dl / self.avgdl))
        return scores

    def rows_with_all(self, terms: list[str]) -> np.ndarray:
        sets = [self.postings.get(t) for t in terms]
        if not terms or any(s is None for s in sets):
            return np.empty(0, dtype=np.int64)
        rows = sets[0][0]
        for s in sets[1:]:
            rows = np.intersect1d(rows, s[0], assume_unique=True)
        return rows

    def rows_with_phrase(self, phrase_norm: str) -> np.ndarray:
        words = phrase_norm.split()
        cand = self.rows_with_all(words)
        needle = f" {phrase_norm} "
        return np.array([r for r in cand if needle in self.norm_text[r]], dtype=np.int64)


class IndexNotReadyError(CopilotError):
    """Raised when the first index build is still running after the bounded wait."""
    status_code = 503
    retry_after = 10


class SearchIndex:
    """
    In-memory vector + BM25 index over the existing UVS chunks.

    * Built once, in the background (start-up warm-up or first use); never inside a
      dashboard or document request.
    * Single-flight: concurrent requests share one build (lock + event), so 10
      simultaneous searches never trigger 10 scans.
    * Requests never rebuild synchronously. When the data changes, the next build
      runs in the background while the current snapshot keeps serving searches.
    * The change check (aggregates only) runs at most every `refresh_seconds`.
    """

    def __init__(self, repo: DocumentRepository, embedding_model: str, check_interval: float = 300.0,
                 wait_seconds: float = 25.0, refresh_wait_seconds: float = 0.0, fetch_batch: int = 5000,
                 debounce_seconds: float = 5.0):
        self.repo = repo
        self.embedding_model = embedding_model
        self.check_interval = check_interval
        self.wait_seconds = wait_seconds
        self.refresh_wait_seconds = refresh_wait_seconds
        self.fetch_batch = fetch_batch
        self.debounce_seconds = debounce_seconds
        self._snap: IndexSnapshot | None = None
        self._stamp = None
        self._checked = 0.0
        self._lock = threading.Lock()
        self._building = False
        self._build_done = threading.Event()
        self._dirty = False
        self._debounce_timer: threading.Timer | None = None
        self._progress = {"rows": 0, "started": None, "phase": "idle"}
        self._last_build: dict | None = None
        self._last_error: str | None = None
        self.builds = 0

    # ------------------------------------------------------------------ state
    @property
    def ready(self) -> bool:
        return self._snap is not None

    def peek(self) -> IndexSnapshot | None:
        """Current snapshot without waiting or triggering anything (for suggestions, health)."""
        return self._snap

    def status(self) -> dict:
        progress = dict(self._progress)
        if progress.get("started"):
            progress["elapsed_seconds"] = round(time.time() - progress.pop("started"), 1)
        else:
            progress.pop("started", None)
        return {"ready": self.ready, "building": self._building, "chunks": self._snap.size if self._snap else 0,
                "documents": len(self._snap.docs) if self._snap else 0, "builds": self.builds,
                "last_build": self._last_build, "last_error": self._last_error, "progress": progress,
                "stale": self._dirty}

    # ------------------------------------------------------------------ build orchestration
    def start_background_build(self, reason: str) -> bool:
        """Start a build unless one is already running. Returns True when a new build started."""
        with self._lock:
            if self._building:
                return False
            self._building = True
            self._dirty = False
            self._build_done.clear()
        log.info("[INDEX] Background build started (reason=%s)", reason)
        threading.Thread(target=self._run_build, args=(reason,), name="search-index-build", daemon=True).start()
        return True

    def _run_build(self, reason: str) -> None:
        started = time.perf_counter()
        try:
            self._progress = {"rows": 0, "started": time.time(), "phase": "fingerprint"}
            stamp = self.repo.index_fingerprint(self.embedding_model)
            snap = self._build()
            with self._lock:
                self._snap = snap
                self._stamp = stamp
                self._checked = time.time()
                self._last_error = None
            self.builds += 1
            self._last_build = {"reason": reason, "seconds": round(time.perf_counter() - started, 2),
                                "chunks": snap.size, "documents": len(snap.docs),
                                "finished_at": time.strftime("%Y-%m-%d %H:%M:%S")}
            log_timing("index.build", time.perf_counter() - started, reason=reason, chunks=snap.size,
                       docs=len(snap.docs))
        except Exception as exc:  # noqa: BLE001 - keep serving the previous snapshot
            self._last_error = f"{type(exc).__name__}: {exc}"[:500]
            log.exception("[INDEX] Build failed (reason=%s); previous snapshot kept", reason)
        finally:
            with self._lock:
                self._building = False
                self._progress = {"rows": 0, "started": None, "phase": "idle"}
            self._build_done.set()

    def warm_up(self) -> None:
        """Called at application start-up: begins the first build in the background and returns."""
        if self._snap is None:
            self.start_background_build("startup warm-up")

    def invalidate(self) -> None:
        """Data changed in this process (ingestion). Rebuild soon, in the background, debounced."""
        self._dirty = True
        self._checked = 0.0
        if self._snap is None:
            return
        if self._debounce_timer is not None:
            self._debounce_timer.cancel()
        if self.debounce_seconds <= 0:
            self.start_background_build("data changed")
            return
        timer = threading.Timer(self.debounce_seconds, self.start_background_build, args=("data changed",))
        timer.daemon = True
        self._debounce_timer = timer
        timer.start()

    def _check_for_changes(self) -> None:
        try:
            with timed("index.fingerprint"):
                stamp = self.repo.index_fingerprint(self.embedding_model)
            if stamp != self._stamp:
                log.info("[INDEX] Data fingerprint changed; rebuilding in the background")
                self.start_background_build("fingerprint changed")
        except Exception:  # noqa: BLE001
            log.exception("[INDEX] Fingerprint check failed")

    def get(self, wait_seconds: float | None = None) -> IndexSnapshot:
        """
        Return the current snapshot. Never rebuilds synchronously:
        * first use: starts the background build and waits up to `wait_seconds`
          (then raises IndexNotReadyError -> HTTP 503 with progress);
        * stale data: serves the current snapshot while a background rebuild runs.
        """
        snap = self._snap
        if snap is not None:
            log.debug("[INDEX] cache hit (%d chunks)", snap.size)
            if self._dirty and not self._building and (self._debounce_timer is None or not self._debounce_timer.is_alive()):
                self.start_background_build("stale on access")
            if self._building and self.refresh_wait_seconds > 0:
                self._build_done.wait(self.refresh_wait_seconds)
                snap = self._snap or snap
            now = time.time()
            if self.check_interval > 0 and now - self._checked >= self.check_interval and not self._building:
                self._checked = now
                threading.Thread(target=self._check_for_changes, name="search-index-check", daemon=True).start()
            return snap

        log.info("[INDEX] cache miss: index not loaded yet")
        self.start_background_build("first search")
        wait = self.wait_seconds if wait_seconds is None else wait_seconds
        self._build_done.wait(wait)
        if self._snap is not None:
            return self._snap
        if self._last_error and not self._building:
            raise IndexNotReadyError(f"The search index could not be loaded: {self._last_error}")
        rows = self._progress.get("rows", 0)
        raise IndexNotReadyError(
            f"The search index is still loading ({rows:,} chunks read so far). Please retry in a few seconds.")

    # ------------------------------------------------------------------ build
    def _build(self) -> IndexSnapshot:
        build_started = time.perf_counter()
        log.info("[INDEX-BUILD] Step 1/4: streaming existing UVS chunks and vectors")
        self._progress["phase"] = "reading UVS chunks"

        chunk_ids: list[int] = []
        doc_ids: list[int] = []
        pages: list = []
        headings: list = []
        norm_text: list[str] = []
        matrices: list[np.ndarray] = []
        postings_raw: dict[str, list[tuple[int, int]]] = defaultdict(list)
        lengths: list[int] = []
        dim_bytes: int | None = None
        total_source_rows = skipped_vectors = 0
        decode_seconds = tokenize_seconds = 0.0

        for part in self.repo.iter_index_rows(self.embedding_model, self.fetch_batch):
            total_source_rows += len(part)
            # -- vectors: one frombuffer per batch (exact stored float32 values, no per-row arrays)
            t0 = time.perf_counter()
            good = []
            for r in part:
                vec = r.embedding_vector
                n = len(vec) if vec is not None else 0
                if n == 0 or n % 4:
                    skipped_vectors += 1
                    continue
                if dim_bytes is None:
                    dim_bytes = n
                    log.info("[INDEX-BUILD] Detected stored embedding dimension: %d", n // 4)
                if n != dim_bytes:
                    skipped_vectors += 1
                    continue
                good.append(r)
            if not good:
                continue
            buf = b"".join(bytes(r.embedding_vector) for r in good)
            matrices.append(np.frombuffer(buf, dtype="<f4").reshape(len(good), dim_bytes // 4))
            decode_seconds += time.perf_counter() - t0

            # -- text: BM25 postings and phrase-match strings
            t0 = time.perf_counter()
            for r in good:
                text = r.chunk_text if isinstance(r.chunk_text, str) else str(r.chunk_text or "")
                toks = tokenize(text, keep_stopwords=True)
                row = len(chunk_ids)
                chunk_ids.append(int(r.chunk_id))
                doc_ids.append(int(r.document_id))
                pages.append(r.page_number)
                headings.append(r.section_heading)
                norm_text.append(" " + " ".join(toks) + " ")
                if r.section_heading:
                    toks = toks + tokenize(r.section_heading)
                lengths.append(len(toks))
                for term, tf in Counter(toks).items():
                    postings_raw[term].append((row, tf))
            tokenize_seconds += time.perf_counter() - t0
            self._progress["rows"] = total_source_rows

        log.info("[INDEX-BUILD] UVS streaming complete: source_rows=%d indexed=%d skipped_vectors=%d "
                 "decode=%.2fs tokenize=%.2fs", total_source_rows, len(chunk_ids), skipped_vectors,
                 decode_seconds, tokenize_seconds)

        self._progress["phase"] = "building keyword postings"
        posting_started = time.perf_counter()
        postings = {}
        for term, items in postings_raw.items():
            arr = np.asarray(items, dtype=np.int64)
            postings[term] = (arr[:, 0].copy(), arr[:, 1].astype(np.float32))
        doc_len = np.asarray(lengths, dtype=np.float32) if lengths else np.zeros(0, dtype=np.float32)
        log.info("[INDEX-BUILD] Step 2/4: postings ready: terms=%d in %.2fs", len(postings),
                 time.perf_counter() - posting_started)

        self._progress["phase"] = "loading document metadata"
        metadata_started = time.perf_counter()
        docs = {}
        for d in self.repo.completed_documents():
            title = d.get("document_title") or d.get("document_name") or ""
            meta = d.get("metadata") or {}
            meta_text = " ".join(
                str(value) for value in [
                    d.get("document_name"), d.get("document_description"), d.get("document_type"),
                    d.get("department"), d.get("category"),
                    meta.get("keywords") if isinstance(meta, dict) else None,
                ] if value
            )
            docs[int(d["document_id"])] = DocMeta(
                int(d["document_id"]), set(tokenize(title)), set(tokenize(meta_text)),
                " ".join(tokenize(title, keep_stopwords=True)), d.get("department"), d.get("category"),
                d.get("document_type"), d.get("file_extension"), d.get("source_modified_date"), title)
        log.info("[INDEX-BUILD] Step 3/4: document metadata ready: %d documents in %.2fs", len(docs),
                 time.perf_counter() - metadata_started)

        matrix_started = time.perf_counter()
        if matrices:
            matrix = np.ascontiguousarray(np.concatenate(matrices, axis=0), dtype=np.float32)
        else:
            matrix = np.zeros((0, (dim_bytes or 4) // 4), dtype=np.float32)
        snapshot = IndexSnapshot(
            np.asarray(chunk_ids, dtype=np.int64), np.asarray(doc_ids, dtype=np.int64), pages, headings, matrix,
            norm_text, postings, doc_len, float(doc_len.mean()) if len(doc_len) else 1.0, docs,
            {cid: i for i, cid in enumerate(chunk_ids)})
        log.info("[INDEX-BUILD] Step 4/4: matrix ready: shape=%s in %.2fs", matrix.shape,
                 time.perf_counter() - matrix_started)
        log.info("[INDEX-BUILD] COMPLETE: chunks=%d docs=%d dimension=%d total=%.2fs", snapshot.size, len(docs),
                 matrix.shape[1], time.perf_counter() - build_started)
        if snapshot.size == 0:
            log.error("[INDEX-BUILD] No searchable chunks were loaded. Check UVS model_name, "
                      "UVS document status, and the UVS chunk/embedding join.")
        return snapshot
