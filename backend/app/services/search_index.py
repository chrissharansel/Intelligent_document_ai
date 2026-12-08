"""
In-process search index rebuilt from the destination database.

Oracle stays the system of record (chunks + float32 BLOB vectors). This module keeps
a read-optimised copy in memory - an embedding matrix and a BM25 inverted index -
and reloads it whenever the database fingerprint changes. Nothing is persisted
outside Oracle.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import numpy as np

from app.repositories.document_repository import DocumentRepository, blob_to_vector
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


class SearchIndex:
    def __init__(self, repo: DocumentRepository, embedding_model: str, check_interval: float = 3.0):
        self.repo = repo
        self.embedding_model = embedding_model
        self.check_interval = check_interval
        self._snap: IndexSnapshot | None = None
        self._stamp = None
        self._checked = 0.0
        self._lock = threading.Lock()

    def invalidate(self) -> None:
        self._checked = 0.0
        self._stamp = None

    def get(self) -> IndexSnapshot:
        now = time.time()
        if self._snap is not None and now - self._checked < self.check_interval:
            return self._snap
        with self._lock:
            request_started = time.perf_counter()
            log.info("[SEARCH-INDEX] Step 1/3: checking database fingerprint (model=%s)", self.embedding_model)
            fp_started = time.perf_counter()
            stamp = self.repo.index_fingerprint(self.embedding_model)
            log.info("[SEARCH-INDEX] Step 1/3 complete: fingerprint=%s (%.2fs)",
                     stamp, time.perf_counter() - fp_started)
            self._checked = time.time()
            if self._snap is None or stamp != self._stamp:
                log.info("[SEARCH-INDEX] Step 2/3: rebuilding in-memory index (cached=%s, changed=%s)",
                         self._snap is not None, stamp != self._stamp)
                build_started = time.perf_counter()
                self._snap = self._build()
                self._stamp = stamp
                log.info("[SEARCH-INDEX] Step 2/3 complete: %d chunks indexed in %.2fs",
                         self._snap.size, time.perf_counter() - build_started)
            else:
                log.info("[SEARCH-INDEX] Step 2/3 skipped: cached index is current")
            log.info("[SEARCH-INDEX] Step 3/3 complete: get() finished in %.2fs",
                     time.perf_counter() - request_started)
        return self._snap

    def _build(self) -> IndexSnapshot:
        build_started = time.perf_counter()
        log.info("[INDEX-BUILD] 1/7: initializing index buffers")
        chunk_ids, doc_ids, pages, headings, vecs, norm_text = [], [], [], [], [], []
        postings_raw: dict[str, list[tuple[int, int]]] = defaultdict(list)
        lengths = []
        dim = None
        total_rows = 0
        batch_no = 0
        fetch_started = time.perf_counter()
        log.info("[INDEX-BUILD] 2/7: requesting chunk/vector batches from repository")
        for part in self.repo.iter_index_rows(self.embedding_model):
            batch_no += 1
            batch_started = time.perf_counter()
            log.info("[INDEX-BUILD] Batch %d received: %d rows (elapsed since fetch start %.2fs)",
                     batch_no, len(part), time.perf_counter() - fetch_started)
            for r in part:
                row_started = time.perf_counter()
                row = len(chunk_ids)
                try:
                    v = blob_to_vector(r.embedding_vector)
                    if dim is None:
                        dim = v.shape[0]
                        log.info("[INDEX-BUILD] Vector dimension detected: %d", dim)
                    if v.shape[0] != dim:
                        log.warning("[INDEX-BUILD] Skipping chunk_id=%s: vector dimension %d != %d",
                                    r.chunk_id, v.shape[0], dim)
                        continue
                    text = r.chunk_text if isinstance(r.chunk_text, str) else str(r.chunk_text)
                    toks = tokenize(text, keep_stopwords=True)
                    content = list(toks)
                    chunk_ids.append(r.chunk_id)
                    doc_ids.append(r.document_id)
                    pages.append(r.page_number)
                    headings.append(r.section_heading)
                    vecs.append(v)
                    norm_text.append(" " + " ".join(toks) + " ")
                    if r.section_heading:
                        content = content + tokenize(r.section_heading)
                    lengths.append(len(content))
                    for term, tf in Counter(content).items():
                        postings_raw[term].append((row, tf))
                    total_rows += 1
                    if total_rows % 250 == 0:
                        log.info("[INDEX-BUILD] Processed %d rows across %d batches; unique terms=%d; last row %.3fs; total %.2fs",
                                 total_rows, batch_no, len(postings_raw),
                                 time.perf_counter() - row_started, time.perf_counter() - build_started)
                except Exception:
                    log.exception("[INDEX-BUILD] Failed processing chunk_id=%s at row=%d", 
                                  getattr(r, "chunk_id", "?"), total_rows + 1)
                    raise
            log.info("[INDEX-BUILD] Batch %d processed: %d rows; batch processing %.2fs; total rows=%d",
                     batch_no, len(part), time.perf_counter() - batch_started, total_rows)
            fetch_started = time.perf_counter()

        log.info("[INDEX-BUILD] 3/7: converting %d term posting lists (%d unique terms)",
                 sum(len(v) for v in postings_raw.values()), len(postings_raw))
        stage_started = time.perf_counter()
        postings = {t: (np.fromiter((p[0] for p in lst), dtype=np.int64, count=len(lst)),
                        np.fromiter((p[1] for p in lst), dtype=np.float32, count=len(lst)))
                    for t, lst in postings_raw.items()}
        log.info("[INDEX-BUILD] 3/7 complete: postings built in %.2fs", time.perf_counter() - stage_started)

        log.info("[INDEX-BUILD] 4/7: creating document-length array")
        doc_len = np.asarray(lengths, dtype=np.float32) if lengths else np.zeros(0, dtype=np.float32)

        log.info("[INDEX-BUILD] 5/7: loading completed document metadata")
        stage_started = time.perf_counter()
        docs = {}
        completed_docs = self.repo.completed_documents()
        log.info("[INDEX-BUILD] Retrieved %d completed document metadata rows in %.2fs",
                 len(completed_docs), time.perf_counter() - stage_started)
        for i, d in enumerate(completed_docs, 1):
            title = d.get("document_title") or d.get("document_name") or ""
            meta = d.get("metadata") or {}
            meta_text = " ".join(str(x) for x in [d.get("document_name"), d.get("document_description"),
                                                   d.get("document_type"), d.get("department"), d.get("category"),
                                                   meta.get("keywords") if isinstance(meta, dict) else None] if x)
            docs[d["document_id"]] = DocMeta(
                d["document_id"], set(tokenize(title)), set(tokenize(meta_text)),
                " ".join(tokenize(title, keep_stopwords=True)), d.get("department"), d.get("category"),
                d.get("document_type"), d.get("file_extension"), d.get("source_modified_date"), title)
            if i % 500 == 0:
                log.info("[INDEX-BUILD] Processed metadata for %d/%d documents", i, len(completed_docs))
        log.info("[INDEX-BUILD] 5/7 complete: %d documents indexed in %.2fs",
                 len(docs), time.perf_counter() - stage_started)

        log.info("[INDEX-BUILD] 6/7: stacking %d embedding vectors into matrix", len(vecs))
        stage_started = time.perf_counter()
        matrix = np.vstack(vecs).astype(np.float32) if vecs else np.zeros((0, 1), dtype=np.float32)
        log.info("[INDEX-BUILD] 6/7 complete: matrix shape=%s in %.2fs", matrix.shape,
                 time.perf_counter() - stage_started)

        log.info("[INDEX-BUILD] 7/7: creating chunk lookup map and final snapshot")
        stage_started = time.perf_counter()
        snapshot = IndexSnapshot(np.asarray(chunk_ids, dtype=np.int64), np.asarray(doc_ids, dtype=np.int64), pages,
                                 headings, matrix, norm_text, postings, doc_len,
                                 float(doc_len.mean()) if len(doc_len) else 1.0, docs,
                                 {cid: i for i, cid in enumerate(chunk_ids)})
        log.info("[INDEX-BUILD] 7/7 complete: snapshot created in %.2fs; total build %.2fs",
                 time.perf_counter() - stage_started, time.perf_counter() - build_started)
        return snapshot
