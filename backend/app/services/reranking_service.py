"""
Second-stage reranking of the top hybrid results.

* Optional cross-encoder (RERANKER_ENABLED=true, local Sentence Transformers model)
  that scores (query, passage) pairs directly.
* Always-on lexical signals: exact query phrase, coverage of the query's content
  words, and title hits, which correct cases where vectors alone over-rank.
"""
from __future__ import annotations

import logging
import threading

import numpy as np

from app.utils.text import tokenize

log = logging.getLogger(__name__)


class RerankingService:
    def __init__(self, enabled: bool = False, model_name: str = "cross-encoder/ms-marco-MiniLM-L-6-v2",
                 device: str = "cpu"):
        self.enabled = enabled
        self.model_name = model_name
        self.device = device
        self._model = None
        self._lock = threading.Lock()
        self._failed = False

    def _load(self):
        if not self.enabled or self._failed:
            return None
        if self._model is None:
            with self._lock:
                if self._model is None:
                    try:
                        from sentence_transformers import CrossEncoder
                        self._model = CrossEncoder(self.model_name, device=self.device)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("Cross-encoder unavailable (%s); using lexical reranking only", exc)
                        self._failed = True
        return self._model

    @staticmethod
    def lexical_boost(query: str, text: str, title: str | None) -> tuple[float, list[str]]:
        reasons = []
        boost = 0.0
        q = " ".join(tokenize(query, keep_stopwords=True))
        t = " " + " ".join(tokenize(text, keep_stopwords=True)) + " "
        if len(q.split()) >= 2 and f" {q} " in t:
            boost += 0.06
            reasons.append("Exact phrase match")
        content = set(tokenize(query))
        if content:
            cover = len(content & set(t.split())) / len(content)
            if cover == 1.0 and len(content) > 1:
                boost += 0.03
                reasons.append("All query terms present")
        if title and content and content <= set(tokenize(title)):
            boost += 0.04
            reasons.append("Title contains all query terms")
        return boost, reasons

    def rerank(self, query: str, items: list[dict]) -> list[dict]:
        """items: [{score, text, title, ...}] -> same items re-scored and sorted."""
        if not items:
            return items
        model = self._load()
        ce = None
        if model is not None:
            try:
                raw = np.asarray(model.predict([(query, it["text"][:2000]) for it in items]), dtype=np.float32)
                ce = 1 / (1 + np.exp(-raw))       # logits -> 0..1
            except Exception as exc:  # noqa: BLE001
                log.warning("Cross-encoder scoring failed: %s", exc)
        for i, it in enumerate(items):
            boost, reasons = self.lexical_boost(query, it["text"], it.get("title"))
            base = it["score"]
            if ce is not None:
                base = 0.6 * base + 0.4 * float(ce[i])
                it.setdefault("breakdown", {})["rerank"] = round(float(ce[i]), 4)
            it["score"] = min(1.0, base + boost)
            it.setdefault("reasons", []).extend(reasons)
        return sorted(items, key=lambda x: -x["score"])
