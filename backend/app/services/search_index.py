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
            stamp = self.repo.index_fingerprint(self.embedding_model)
            self._checked = time.time()
            if self._snap is None or stamp != self._stamp:
                t0 = time.time()
                self._snap = self._build()
                self._stamp = stamp
                log.info("Search index loaded: %d chunks in %.2fs", self._snap.size, time.time() - t0)
        return self._snap

    def _build(self) -> IndexSnapshot:
        build_started = time.perf_counter()
        log.info("[INDEX-BUILD] Step 1/5: starting in-memory index build")

        chunk_ids, doc_ids, pages, headings, vecs, norm_text = [], [], [], [], [], []
        postings_raw: dict[str, list[tuple[int, int]]] = defaultdict(list)
        lengths = []
        dim = None
        total_source_rows = 0
        skipped_vectors = 0

        log.info("[INDEX-BUILD] Step 2/5: streaming existing UVS chunks and vectors")
        for batch_number, part in enumerate(
            self.repo.iter_index_rows(self.embedding_model), start=1
        ):
            batch_started = time.perf_counter()
            batch_added = 0
            for r in part:
                total_source_rows += 1
                try:
                    v = blob_to_vector(r.embedding_vector)
                except Exception:
                    skipped_vectors += 1
                    log.exception(
                        "[INDEX-BUILD] Invalid vector conversion for chunk_id=%s",
                        getattr(r, "chunk_id", None),
                    )
                    continue

                if v.size == 0:
                    skipped_vectors += 1
                    continue
                if dim is None:
                    dim = int(v.shape[0])
                    log.info("[INDEX-BUILD] Detected stored embedding dimension: %d", dim)
                if v.shape[0] != dim:
                    skipped_vectors += 1
                    log.warning(
                        "[INDEX-BUILD] Skipping chunk_id=%s: vector dimension=%d expected=%d",
                        r.chunk_id, v.shape[0], dim,
                    )
                    continue

                text = r.chunk_text if isinstance(r.chunk_text, str) else str(r.chunk_text or "")
                toks = tokenize(text, keep_stopwords=True)
                content = list(toks)
                row = len(chunk_ids)

                chunk_ids.append(int(r.chunk_id))
                doc_ids.append(int(r.document_id))
                pages.append(r.page_number)
                headings.append(r.section_heading)
                vecs.append(v)
                norm_text.append(" " + " ".join(toks) + " ")

                if r.section_heading:
                    content.extend(tokenize(r.section_heading))
                lengths.append(len(content))

                for term, tf in Counter(content).items():
                    postings_raw[term].append((row, tf))
                batch_added += 1

            log.info(
                "[INDEX-BUILD] Batch %d processed: source_rows=%d indexed=%d cumulative_indexed=%d "
                "skipped_vectors=%d duration=%.2fs",
                batch_number, len(part), batch_added, len(chunk_ids), skipped_vectors,
                time.perf_counter() - batch_started,
            )

        log.info(
            "[INDEX-BUILD] UVS streaming complete: source_rows=%d indexed_chunks=%d skipped_vectors=%d",
            total_source_rows, len(chunk_ids), skipped_vectors,
        )

        log.info("[INDEX-BUILD] Step 3/5: converting keyword postings")
        posting_started = time.perf_counter()
        postings = {
            term: (
                np.fromiter((item[0] for item in items), dtype=np.int64, count=len(items)),
                np.fromiter((item[1] for item in items), dtype=np.float32, count=len(items)),
            )
            for term, items in postings_raw.items()
        }
        doc_len = np.asarray(lengths, dtype=np.float32) if lengths else np.zeros(0, dtype=np.float32)
        log.info(
            "[INDEX-BUILD] Postings ready: terms=%d duration=%.2fs",
            len(postings), time.perf_counter() - posting_started,
        )

        log.info("[INDEX-BUILD] Step 4/5: loading document metadata")
        metadata_started = time.perf_counter()
        docs = {}
        completed_docs = self.repo.completed_documents()
        for d in completed_docs:
            title = d.get("document_title") or d.get("document_name") or ""
            meta = d.get("metadata") or {}
            meta_text = " ".join(
                str(value) for value in [
                    d.get("document_name"),
                    d.get("document_description"),
                    d.get("document_type"),
                    d.get("department"),
                    d.get("category"),
                    meta.get("keywords") if isinstance(meta, dict) else None,
                ] if value
            )
            docs[int(d["document_id"])] = DocMeta(
                int(d["document_id"]),
                set(tokenize(title)),
                set(tokenize(meta_text)),
                " ".join(tokenize(title, keep_stopwords=True)),
                d.get("department"),
                d.get("category"),
                d.get("document_type"),
                d.get("file_extension"),
                d.get("source_modified_date"),
                title,
            )
        log.info(
            "[INDEX-BUILD] Document metadata ready: %d documents in %.2fs",
            len(docs), time.perf_counter() - metadata_started,
        )

        log.info("[INDEX-BUILD] Step 5/5: assembling embedding matrix")
        matrix_started = time.perf_counter()
        matrix = (
            np.vstack(vecs).astype(np.float32, copy=False)
            if vecs else np.zeros((0, dim or 1), dtype=np.float32)
        )
        snapshot = IndexSnapshot(
            np.asarray(chunk_ids, dtype=np.int64),
            np.asarray(doc_ids, dtype=np.int64),
            pages,
            headings,
            matrix,
            norm_text,
            postings,
            doc_len,
            float(doc_len.mean()) if len(doc_len) else 1.0,
            docs,
            {cid: i for i, cid in enumerate(chunk_ids)},
        )
        log.info(
            "[INDEX-BUILD] Matrix ready: shape=%s duration=%.2fs",
            matrix.shape, time.perf_counter() - matrix_started,
        )
        log.info(
            "[INDEX-BUILD] COMPLETE: chunks=%d docs=%d dimension=%d total_duration=%.2fs",
            snapshot.size, len(docs), matrix.shape[1], time.perf_counter() - build_started,
        )
        if snapshot.size == 0:
            log.error(
                "[INDEX-BUILD] No searchable chunks were loaded. Check UVS model_name, "
                "UVS document status, and the UVS chunk/embedding join."
            )
        return snapshot
