"""
Hybrid intelligent search.

  query -> normalisation -> acronym / full-form / synonym expansion (TerminologyService)
        -> semantic retrieval (local embeddings, cosine)  +  BM25 keyword retrieval
        -> metadata filtering (filters + user permissions)
        -> hybrid scoring: semantic, keyword, acronym, title/metadata (configurable weights)
        -> reranking -> document aggregation -> snippets and "why it matched"
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

import numpy as np

from app.core.perf import log_timing, timed
from app.core.security import CurrentUser
from app.repositories.document_repository import DocumentRepository
from app.services.embedding_service import EmbeddingService
from app.services.reranking_service import RerankingService
from app.services.search_index import IndexSnapshot, SearchIndex
from app.services.terminology_service import QueryExpansion, TerminologyService
from app.utils.text import STOPWORDS, raw_words, stem, tokenize

log = logging.getLogger(__name__)


@dataclass
class SearchFilters:
    document_type: str | None = None
    department: str | None = None
    category: str | None = None
    file_extension: str | None = None
    modified_from: datetime | None = None
    modified_to: datetime | None = None
    document_ids: list[int] | None = None


@dataclass
class ChunkHit:
    row: int
    chunk_id: int
    document_id: int
    score: float
    breakdown: dict
    reasons: list[str] = field(default_factory=list)


def _clip01(x: np.ndarray) -> np.ndarray:
    return np.clip(x, 0.0, 1.0)


def make_snippet(text: str, terms: list[str], width: int = 320) -> str:
    text = " ".join(text.split())
    if len(text) <= width:
        return text
    low = text.lower()
    pos = -1
    for t in sorted(terms, key=len, reverse=True):
        m = re.search(r"\b" + re.escape(t.lower()), low)
        if m:
            pos = m.start()
            break
    if pos < 0:
        return text[:width].rsplit(" ", 1)[0] + " …"
    start = max(0, pos - width // 3)
    if start > 0:
        sp = text.find(" ", start)
        start = sp + 1 if 0 <= sp < pos else start
    end = min(len(text), start + width)
    snippet = text[start:end]
    if end < len(text):
        snippet = snippet.rsplit(" ", 1)[0]
    return ("… " if start > 0 else "") + snippet + (" …" if end < len(text) else "")


class SearchService:
    def __init__(self, index: SearchIndex, embedder: EmbeddingService, terminology: TerminologyService,
                 reranker: RerankingService, repo: DocumentRepository, weights_provider: Callable[[], dict],
                 candidate_pool: int = 300, min_score: float = 0.1, hybrid_enabled: bool = True):
        self.index = index
        self.embedder = embedder
        self.terms = terminology
        self.reranker = reranker
        self.repo = repo
        self.weights_provider = weights_provider
        self.pool = candidate_pool
        self.min_score = min_score
        self.hybrid_enabled = hybrid_enabled

    # ------------------------------------------------------------------ helpers
    def _mask(self, snap: IndexSnapshot, filters: SearchFilters | None, user: CurrentUser | None) -> np.ndarray:
        mask = np.ones(snap.size, dtype=bool)
        f = filters or SearchFilters()
        allowed: set[int] | None = None
        if f.document_ids:
            allowed = set(int(d) for d in f.document_ids)
        checks = []
        if f.document_type:
            checks.append(lambda m: (m.document_type or "").lower() == f.document_type.lower())
        if f.department:
            checks.append(lambda m: (m.department or "").lower() == f.department.lower())
        if f.category:
            checks.append(lambda m: (m.category or "").lower() == f.category.lower())
        if f.file_extension:
            checks.append(lambda m: (m.file_extension or "").lower() == f.file_extension.lower().lstrip("."))
        if f.modified_from:
            checks.append(lambda m: m.modified is not None and m.modified >= f.modified_from)
        if f.modified_to:
            checks.append(lambda m: m.modified is not None and m.modified <= f.modified_to)
        if user is not None and not user.is_admin and user.departments is not None:
            checks.append(lambda m: user.can_access_department(m.department))
        if checks or allowed is not None:
            ok_docs = {d for d, m in snap.docs.items()
                       if (allowed is None or d in allowed) and all(c(m) for c in checks)}
            mask &= np.isin(snap.doc_ids, np.fromiter(ok_docs, dtype=np.int64, count=len(ok_docs)))
        return mask

    def _acronym_scores(self, snap: IndexSnapshot, exp: QueryExpansion, rows: np.ndarray
                        ) -> tuple[np.ndarray, dict[int, list[str]]]:
        """Score each candidate row for abbreviation / full-form matches."""
        items = len(exp.acronyms) + len(exp.full_forms)
        scores = np.zeros(len(rows), dtype=np.float32)
        reasons: dict[int, list[str]] = {}
        if not items:
            return scores, reasons
        pos = {int(r): i for i, r in enumerate(rows)}
        rowset = set(pos)

        def doc_has_token(doc_id: int, token: str) -> bool:
            post = snap.postings.get(token)
            return post is not None and bool(np.any(snap.doc_ids[post[0]] == doc_id))

        for a in exp.acronyms:
            acr_tok = tokenize(a.acronym, keep_stopwords=True)
            acr_rows = set(snap.rows_with_all(acr_tok).tolist()) & rowset if acr_tok else set()
            for r in acr_rows:
                scores[pos[r]] += 1.0
                reasons.setdefault(r, []).append(f"Contains abbreviation {a.acronym}")
            for m in a.meanings:
                if not m["chosen"] and not a.ambiguous:
                    continue
                phrase_rows = set(snap.rows_with_phrase(m["normalized"]).tolist()) & rowset
                for r in phrase_rows:
                    doc_id = int(snap.doc_ids[r])
                    if a.ambiguous:
                        # credit an ambiguous meaning only where the document itself supports it
                        supported = (self.terms.document_supports(doc_id, a.acronym, m["normalized"])
                                     or (acr_tok and doc_has_token(doc_id, acr_tok[0])))
                        if not supported:
                            continue
                        credit = 0.9
                    else:
                        credit = 1.0
                    if r not in acr_rows:
                        scores[pos[r]] += credit
                    reasons.setdefault(r, []).append(f"{a.acronym} → {m['expansion']}")
        for f in exp.full_forms:
            acr_tok = tokenize(f["acronym"], keep_stopwords=True)
            for r in set(snap.rows_with_all(acr_tok).tolist()) & rowset if acr_tok else []:
                scores[pos[r]] += 1.0
                reasons.setdefault(r, []).append(f"{f['phrase']} → {f['acronym']}")
        return np.minimum(scores / items, 1.0), reasons

    def _metadata_scores(self, snap: IndexSnapshot, exp: QueryExpansion, rows: np.ndarray) -> tuple[np.ndarray, dict]:
        q_terms = {t for t, w in exp.weighted_terms.items() if w >= 0.45 and t not in STOPWORDS}
        q_norm = " ".join(tokenize(exp.original, keep_stopwords=True))
        per_doc: dict[int, tuple[float, str | None]] = {}
        for d in set(int(x) for x in snap.doc_ids[rows]):
            m = snap.docs.get(d)
            if m is None or not q_terms:
                per_doc[d] = (0.0, None)
                continue
            if m.title_norm and (m.title_norm == q_norm or (len(m.title_norm) > 3 and f" {m.title_norm} " in f" {q_norm} ")):
                per_doc[d] = (1.0, "Exact title match")
                continue
            title_hit = len(q_terms & m.title_tokens) / len(q_terms)
            meta_hit = len(q_terms & m.meta_tokens) / len(q_terms)
            score = min(1.0, 0.75 * title_hit + 0.35 * meta_hit)
            per_doc[d] = (score, "Title matches query terms" if title_hit >= 0.5 else
                          "Metadata matches query terms" if meta_hit >= 0.5 else None)
        scores = np.array([per_doc[int(snap.doc_ids[r])][0] for r in rows], dtype=np.float32)
        return scores, per_doc

    # ------------------------------------------------------------------ core
    def score_chunks(self, query: str, filters: SearchFilters | None = None, user: CurrentUser | None = None,
                     limit: int = 50) -> tuple[list[ChunkHit], QueryExpansion, IndexSnapshot]:
        started = time.perf_counter()
        snap = self.index.get()
        exp = self.terms.expand(query, filters.document_ids if filters else None)
        if snap.size == 0:
            return [], exp, snap
        mask = self._mask(snap, filters, user)
        if not mask.any():
            return [], exp, snap
        w = self.weights_provider()
        if not self.hybrid_enabled:
            w = {"semantic": 1.0, "keyword": 0.0, "acronym": 0.0, "metadata": 0.0}

        # semantic: best of the raw query and the expanded query
        texts = [query] if exp.expanded_text == query else [query, exp.expanded_text]
        t_embed = time.perf_counter()
        qv = self.embedder.embed_queries(texts)
        embed_seconds = time.perf_counter() - t_embed
        t_sim = time.perf_counter()
        sem_all = (snap.matrix @ qv.T).max(axis=1) if snap.matrix.shape[1] == qv.shape[1] else np.zeros(snap.size)
        kw_all = snap.bm25(exp.weighted_terms)       # always computed: it also feeds candidate generation
        similarity_seconds = time.perf_counter() - t_sim
        sem_all = np.where(mask, sem_all, -1.0)
        kw_all = np.where(mask, kw_all, 0.0)

        pool = min(self.pool, int(mask.sum()))
        cand = set(np.argpartition(-sem_all, pool - 1)[:pool].tolist()) if pool else set()
        nz = np.nonzero(kw_all > 0)[0]
        if len(nz):
            top_kw = nz[np.argsort(-kw_all[nz])[:pool]]
            cand |= set(top_kw.tolist())
        for a in exp.acronyms:
            toks = tokenize(a.acronym, keep_stopwords=True)
            cand |= {int(r) for r in snap.rows_with_all(toks) if mask[r]} if toks else set()
        rows = np.array(sorted(cand), dtype=np.int64)
        if len(rows) == 0:
            return [], exp, snap

        sem = _clip01(sem_all[rows])
        kw_raw = kw_all[rows]
        kw = kw_raw / kw_raw.max() if kw_raw.max() > 0 else kw_raw
        acr, acr_reasons = self._acronym_scores(snap, exp, rows)
        meta, meta_info = self._metadata_scores(snap, exp, rows)
        hybrid = w["semantic"] * sem + w["keyword"] * kw + w["acronym"] * acr + w["metadata"] * meta
        total_w = sum(w.values()) or 1.0
        hybrid = hybrid / total_w

        order = np.argsort(-hybrid)[: max(limit, 1)]
        display = {}
        for word in raw_words(exp.expanded_text):
            display.setdefault(stem(word.lower()), word)
        hits = []
        for i in order:
            r = int(rows[i])
            reasons = []
            if sem[i] >= 0.35:
                reasons.append(f"Semantic similarity {sem[i]:.2f}")
            matched_kw = [t for t, wt in exp.weighted_terms.items()
                          if wt >= 0.45 and t not in STOPWORDS and f" {t} " in snap.norm_text[r]]
            if matched_kw and kw[i] > 0:
                reasons.append("Keywords: " + ", ".join(display.get(t, t) for t in matched_kw[:6]))
            reasons += acr_reasons.get(r, [])
            info = meta_info.get(int(snap.doc_ids[r]))
            if info and info[1]:
                reasons.append(info[1])
            for s in exp.synonyms:
                if f" {s['normalized']} " in snap.norm_text[r]:
                    reasons.append(f"Synonym: {s['matched']} ≈ {s['phrase']}")
                    break
            hits.append(ChunkHit(r, int(snap.chunk_ids[r]), int(snap.doc_ids[r]), float(hybrid[i]),
                                 {"semantic": round(float(sem[i]), 4), "keyword": round(float(kw[i]), 4),
                                  "acronym": round(float(acr[i]), 4), "metadata": round(float(meta[i]), 4)},
                                 list(dict.fromkeys(reasons))))
        log_timing("search.score_chunks", time.perf_counter() - started, chunks=snap.size, candidates=len(rows),
                   embed_ms=round(embed_seconds * 1000, 1), similarity_ms=round(similarity_seconds * 1000, 1),
                   index="hit")
        return hits, exp, snap

    # ------------------------------------------------------------------ public API
    def search_documents(self, query: str, filters: SearchFilters | None = None, user: CurrentUser | None = None,
                         top_k: int = 10) -> dict:
        t0 = time.time()
        hits, exp, snap = self.score_chunks(query, filters, user, limit=max(200, top_k * 20))
        by_doc: dict[int, list[ChunkHit]] = {}
        for h in hits:
            by_doc.setdefault(h.document_id, []).append(h)
        docs_scored = []
        for doc_id, lst in by_doc.items():
            lst.sort(key=lambda h: -h.score)
            extra = sum(h.score for h in lst[1:3]) / 2 if len(lst) > 1 else 0.0
            docs_scored.append((min(1.0, lst[0].score + 0.08 * extra), doc_id, lst))
        docs_scored.sort(key=lambda x: -x[0])
        docs_scored = docs_scored[: top_k * 3]

        with timed("search.metadata_lookup", docs=len(docs_scored)):
            chunk_rows = self.repo.get_chunks_by_ids([lst[0].chunk_id for _, _, lst in docs_scored])
            doc_rows = self.repo.get_many([d for _, d, _ in docs_scored])
        items = []
        for score, doc_id, lst in docs_scored:
            best = lst[0]
            ch = chunk_rows.get(best.chunk_id)
            doc = doc_rows.get(doc_id)
            if not ch or not doc:
                continue
            items.append({"score": score, "text": ch["chunk_text"], "title": doc.get("document_title") or
                          doc.get("document_name"), "doc": doc, "chunk": ch, "hits": lst,
                          "breakdown": dict(best.breakdown), "reasons": list(best.reasons)})
        items = self.reranker.rerank(query, items)
        terms = exp.highlight_terms()
        results = []
        for it in items:
            if it["score"] < self.min_score:
                continue
            doc, ch = it["doc"], it["chunk"]
            pages = sorted({snap.pages[h.row] for h in it["hits"][:10] if snap.pages[h.row] is not None})
            results.append({
                "document_id": doc["document_id"], "source_document_id": doc["source_document_id"],
                "document_name": doc["document_name"], "document_title": doc.get("document_title"),
                "document_description": doc.get("document_description"), "document_type": doc.get("document_type"),
                "department": doc.get("department"), "category": doc.get("category"),
                "file_extension": doc.get("file_extension"), "last_modified_date": doc.get("source_modified_date"),
                "relevance_score": round(it["score"], 4), "score_breakdown": it["breakdown"],
                "snippet": make_snippet(ch["chunk_text"], terms), "page_number": ch.get("page_number"),
                "section_heading": ch.get("section_heading"), "chunk_id": ch["chunk_id"], "matched_pages": pages,
                "match_reasons": list(dict.fromkeys(it["reasons"])) or ["Related content"],
                "highlight_terms": terms,
            })
            if len(results) >= top_k:
                break
        log_timing("search.total", time.time() - t0, results=len(results))
        return {"query": query, "interpretation": exp.to_dict(), "results": results, "total": len(results),
                "took_ms": int((time.time() - t0) * 1000)}

    def retrieve_chunks(self, query: str, document_ids: list[int] | None, user: CurrentUser | None,
                        top_k: int = 8) -> tuple[list[dict], QueryExpansion]:
        """Chunk-level retrieval for RAG, with chunk text and document info."""
        hits, exp, _ = self.score_chunks(query, SearchFilters(document_ids=document_ids), user, limit=top_k * 4)
        with timed("chat.chunk_lookup", chunks=len(hits)):
            chunks = self.repo.get_chunks_by_ids([h.chunk_id for h in hits])
            docs = self.repo.get_many({h.document_id for h in hits})
        items = []
        for h in hits:
            ch, doc = chunks.get(h.chunk_id), docs.get(h.document_id)
            if ch and doc:
                items.append({"score": h.score, "text": ch["chunk_text"], "title": doc.get("document_title"),
                              "chunk": ch, "doc": doc, "reasons": h.reasons, "breakdown": h.breakdown})
        items = self.reranker.rerank(query, items)[:top_k]
        return items, exp

    def suggestions(self, prefix: str, limit: int = 8) -> list[dict]:
        prefix = (prefix or "").strip()
        out: list[dict] = []
        self.terms.refresh()
        if prefix:
            up = prefix.upper()
            for acr, meanings in self.terms.acronyms.items():
                if acr.startswith(up):
                    for m in meanings[:2]:
                        out.append({"text": acr, "type": "acronym", "detail": m.expansion})
            low = prefix.lower()
            for acr, meanings in self.terms.acronyms.items():
                for m in meanings:
                    if m.expansion.lower().startswith(low):
                        out.append({"text": m.expansion, "type": "full_form", "detail": acr})
            snap = self.index.peek()           # never start or wait for an index build while typing
            for d in (snap.docs.values() if snap is not None else ()):
                if d.title_norm.startswith(" ".join(tokenize(prefix, keep_stopwords=True))):
                    out.append({"text": d.title, "type": "title", "detail": None})
        seen, uniq = set(), []
        for s in out:
            k = (s["text"].lower(), s["type"])
            if k not in seen:
                seen.add(k)
                uniq.append(s)
        return uniq[:limit]
