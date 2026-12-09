"""
Terminology intelligence: abbreviation extraction, acronym <-> full-form expansion,
synonym matching and context-based disambiguation.

Knowledge comes from DOCUMENT_TERMS:
  * SEED / ADMIN rows (global, document_id NULL) - curated mappings and synonyms
  * AUTO rows (per document) - definitions found inside documents, e.g.
    "Enterprise Scheduler Service (ESS)". High-confidence ones are approved
    automatically, the rest wait for review in the Terminology Manager.

Ambiguous abbreviations (several known meanings) are never expanded blindly. A
meaning is chosen only when the other query words, the documents in scope and the
corpus statistics clearly favour it; otherwise every meaning is kept as
"ambiguous" and search only credits a document for a meaning that the document
itself supports (see SearchService).
"""
from __future__ import annotations

import logging
import math
import re
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.repositories.misc_repositories import TermRepository
from app.utils.text import STOPWORDS, normalize_term, raw_words, tokenize

log = logging.getLogger(__name__)

MINOR_WORDS = {"of", "and", "the", "for", "to", "in", "on", "a", "an", "by", "with", "&", "or", "at"}
_ACRONYM_TOKEN = re.compile(r"^[A-Z][A-Z0-9&/\-]{1,9}$")
_COMMON_WORDS = {"IT", "AS", "AT", "IN", "ON", "IS", "OR", "TO", "BE", "NO", "OK", "US", "IF", "OF", "AN", "BY",
                 "WE", "DO", "SO", "UP", "GO", "ME", "MY", "HE", "THE", "AND", "FOR", "ALL", "NEW", "NOT"}


# --------------------------------------------------------------------------- extraction
def _letters(acronym: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", acronym).upper()


def initials_confidence(acronym: str, phrase: str) -> float:
    """How well `phrase` explains `acronym` (0 = not at all, ~1 = exact initials)."""
    letters = _letters(acronym)
    words = [w for w in re.findall(r"[A-Za-z0-9]+", phrase)]
    if not letters or not words or len(words) > len(letters) + 3:
        return 0.0
    significant = [w for w in words if w.lower() not in MINOR_WORDS]
    if "".join(w[0] for w in significant).upper() == letters:
        return 0.98
    if "".join(w[0] for w in words).upper() == letters:
        return 0.95
    # every significant word starts a letter run; extra letters may come from inside words (e.g. "PL/SQL")
    li = 0
    for w in significant:
        wu = w.upper()
        if li >= len(letters) or wu[0] != letters[li]:
            return 0.0
        li += 1
        pos = 1
        while li < len(letters) and pos < len(wu):
            nxt = wu.find(letters[li], pos)
            nxt_word_starts = significant.index(w) + 1 < len(significant) and \
                significant[significant.index(w) + 1][0].upper() == letters[li]
            if nxt == -1 or nxt_word_starts:
                break
            li += 1
            pos = nxt + 1
    return 0.8 if li == len(letters) else 0.0


def _context_keywords(sentence: str, exclude: str) -> str:
    skip = set(tokenize(exclude, keep_stopwords=True))
    seen: list[str] = []
    for t in tokenize(sentence):
        if t not in skip and t not in seen and len(t) > 2 and not t.isdigit():
            seen.append(t)
        if len(seen) >= 10:
            break
    return ",".join(seen)


_P_FULL_THEN_ACR = re.compile(r"((?:[A-Za-z][\w\-/&]*[ \t]+){0,9}[A-Za-z][\w\-/&]*)[ \t]*\([ \t]*"
                              r"([A-Z][A-Za-z0-9&/\-]{1,9})[ \t]*\)")
_P_ACR_THEN_FULL = re.compile(r"\b([A-Z][A-Z0-9&/\-]{1,9})[ \t]*\([ \t]*([A-Za-z][^()\n]{3,90}?)[ \t]*\)")
_P_ACR_DEFINED = re.compile(r"\b([A-Z][A-Z0-9&/\-]{1,9})[ \t]*(?:=|:|–|—| - |\bstands for\b|\bmeans\b)[ \t]*"
                            r"([A-Za-z][A-Za-z\-]+(?:[ \t]+[A-Za-z][A-Za-z\-]+){1,7})")


def extract_abbreviations(text: str) -> list[dict]:
    """Find acronym definitions in text. Returns [{acronym, expansion, confidence, context}]."""
    found: dict[tuple[str, str], dict] = {}

    def add(acr: str, exp: str, conf: float, start: int):
        acr = acr.strip().rstrip("-/")
        exp = " ".join(exp.split()).strip(" ,.;:-")
        if conf <= 0 or len(_letters(acr)) < 2 or acr.upper() in _COMMON_WORDS:
            return
        if exp.lower() == acr.lower() or len(exp) < 4:
            return
        sent_start = max(text.rfind(".", 0, start), text.rfind("\n", 0, start)) + 1
        sent_end_candidates = [i for i in (text.find(".", start), text.find("\n", start)) if i != -1]
        sent_end = min(sent_end_candidates) if sent_end_candidates else len(text)
        sentence = text[sent_start:min(sent_end, sent_start + 400)].strip()
        key = (acr.upper(), exp.lower())
        if key not in found or found[key]["confidence"] < conf:
            found[key] = {"acronym": acr, "expansion": exp, "confidence": round(conf, 3), "context": sentence}

    for m in _P_FULL_THEN_ACR.finditer(text):
        acr = m.group(2)
        if not re.search(r"[A-Z].*[A-Z]|^[A-Z][a-z]?[A-Z]", acr) and not acr.isupper():
            continue
        words = m.group(1).split()
        n = len(_letters(acr))
        best = (0.0, "")
        for k in range(max(1, n - 1), min(len(words), n + 3) + 1):
            phrase = " ".join(words[-k:])
            conf = initials_confidence(acr, phrase)
            if conf > best[0]:
                best = (conf, phrase)
            if conf >= 0.95:
                break
        add(acr, best[1], best[0], m.start(2))
    for m in _P_ACR_THEN_FULL.finditer(text):
        add(m.group(1), m.group(2), initials_confidence(m.group(1), m.group(2)), m.start())
    for m in _P_ACR_DEFINED.finditer(text):
        words = m.group(2).split()
        n = len(_letters(m.group(1)))
        for k in range(max(1, n - 1), min(len(words), n + 2) + 1):
            sel = words[:k]
            while sel and sel[-1].lower() in MINOR_WORDS:
                sel = sel[:-1]
            phrase = " ".join(sel)
            conf = initials_confidence(m.group(1), phrase)
            if conf >= 0.8:
                add(m.group(1), phrase, conf - 0.03, m.start())
                break
    return list(found.values())


# --------------------------------------------------------------------------- query expansion model
@dataclass
class Meaning:
    expansion: str
    normalized: str
    confidence: float
    keywords: set[str] = field(default_factory=set)
    doc_ids: set[int] = field(default_factory=set)
    curated: bool = False


@dataclass
class AcronymInterpretation:
    acronym: str
    meanings: list[dict]           # [{expansion, normalized, weight, chosen}]
    ambiguous: bool
    resolved_by: str               # single | context | documents | corpus | ambiguous


@dataclass
class QueryExpansion:
    original: str
    normalized: str
    tokens: list[str]
    acronyms: list[AcronymInterpretation] = field(default_factory=list)
    full_forms: list[dict] = field(default_factory=list)     # [{phrase, normalized, acronym}]
    synonyms: list[dict] = field(default_factory=list)       # [{phrase, normalized, matched}]
    weighted_terms: dict[str, float] = field(default_factory=dict)

    @property
    def expanded_text(self) -> str:
        extra = []
        for a in self.acronyms:
            chosen = [m["expansion"] for m in a.meanings if m["chosen"]]
            if chosen:
                extra.append(f"{a.acronym} ({' / '.join(chosen)})")
        for f in self.full_forms:
            extra.append(f"{f['phrase']} ({f['acronym']})")
        for s in self.synonyms[:6]:
            extra.append(s["phrase"])
        return self.original if not extra else f"{self.original}; {'; '.join(extra)}"

    def highlight_terms(self) -> list[str]:
        terms = [w for w in raw_words(self.original) if w.lower() not in STOPWORDS and len(w) > 1]
        for a in self.acronyms:
            terms.append(a.acronym)
            terms += [m["expansion"] for m in a.meanings if m["chosen"] or a.ambiguous]
        for f in self.full_forms:
            terms += [f["phrase"], f["acronym"]]
        terms += [s["phrase"] for s in self.synonyms]
        out, seen = [], set()
        for t in terms:
            if t.lower() not in seen:
                seen.add(t.lower())
                out.append(t)
        return out

    def to_dict(self) -> dict:
        return {
            "original": self.original, "expanded_query": self.expanded_text,
            "acronyms": [{"acronym": a.acronym, "ambiguous": a.ambiguous, "resolved_by": a.resolved_by,
                          "meanings": a.meanings} for a in self.acronyms],
            "full_forms": self.full_forms, "synonyms": self.synonyms,
        }


class TerminologyService:
    def __init__(self, repo: TermRepository, seed_file: Path | None = None, refresh_seconds: float = 5.0,
                 auto_approve_confidence: float = 0.95):
        self.repo = repo
        self.seed_file = seed_file
        self.refresh_seconds = refresh_seconds
        self.auto_approve = auto_approve_confidence
        self._lock = threading.Lock()
        self._stamp = None
        self._checked = 0.0
        self.acronyms: dict[str, list[Meaning]] = {}
        self.expansions: dict[str, set[str]] = {}
        self.synonym_groups: dict[str, set[str]] = {}
        self.synonym_display: dict[str, str] = {}
        self.doc_terms: dict[int, dict[str, set[str]]] = {}
        self.max_phrase_words = 1

    # ------------------------------------------------------------------ seed
    def seed_rows(self) -> list[dict]:
        if not self.seed_file or not Path(self.seed_file).exists():
            return []
        data = yaml.safe_load(Path(self.seed_file).read_text(encoding="utf-8")) or {}
        rows = []
        for a in data.get("acronyms", []):
            rows.append({"document_id": None, "original_term": a["term"], "expanded_term": a["expansion"],
                         "normalized_term": normalize_term(a["expansion"]), "term_type": "ACRONYM",
                         "confidence": 1.0, "status": "APPROVED", "source": "SEED",
                         "context_keywords": ",".join(str(x) for x in a.get("context", []))})
        for group in data.get("synonyms", []):
            head = group[0]
            for other in group[1:]:
                rows.append({"document_id": None, "original_term": head, "expanded_term": other,
                             "normalized_term": normalize_term(other), "term_type": "SYNONYM", "confidence": 1.0,
                             "status": "APPROVED", "source": "SEED"})
        return rows

    def load_seed(self) -> int:
        n = 0
        for row in self.seed_rows():
            if not self.repo.find(row["original_term"], row["expanded_term"], None):
                self.repo.create(**row, created_by="seed")
                n += 1
        self.invalidate()
        return n

    # ------------------------------------------------------------------ in-memory model
    def invalidate(self) -> None:
        self._stamp = None
        self._checked = 0.0

    def refresh(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._checked < self.refresh_seconds and self._stamp is not None:
            return
        with self._lock:
            stamp = self.repo.fingerprint()
            self._checked = now
            if stamp == self._stamp and not force:
                return
            self._build(self.repo.active_terms())
            self._stamp = stamp

    def _build(self, rows: list[dict]) -> None:
        acronyms: dict[str, dict[str, Meaning]] = defaultdict(dict)
        doc_terms: dict[int, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        parent: dict[str, str] = {}

        def find(x):
            while parent.setdefault(x, x) != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        display: dict[str, str] = {}
        for r in rows:
            if r["term_type"] == "ACRONYM":
                acr = r["original_term"].upper()
                norm = r["normalized_term"] or normalize_term(r["expanded_term"])
                m = acronyms[acr].get(norm)
                if m is None:
                    m = acronyms[acr][norm] = Meaning(r["expanded_term"], norm, float(r["confidence"] or 1.0))
                m.confidence = max(m.confidence, float(r["confidence"] or 0))
                if r.get("context_keywords"):
                    m.keywords |= {tokenize(k)[0] for k in r["context_keywords"].split(",") if tokenize(k)}
                if r.get("document_id") is not None:
                    m.doc_ids.add(int(r["document_id"]))
                    doc_terms[int(r["document_id"])][acr].add(norm)
                else:
                    m.curated = True
            elif r["term_type"] in ("SYNONYM", "TERM"):
                a, b = normalize_term(r["original_term"]), r["normalized_term"] or normalize_term(r["expanded_term"])
                if a and b:
                    display.setdefault(a, r["original_term"])
                    display.setdefault(b, r["expanded_term"])
                    parent[find(a)] = find(b)
        groups: dict[str, set[str]] = defaultdict(set)
        for x in list(parent):
            groups[find(x)].add(x)
        self.synonym_groups = {x: groups[find(x)] - {x} for x in parent}
        self.synonym_display = display
        self.acronyms = {k: list(v.values()) for k, v in acronyms.items()}
        self.expansions = defaultdict(set)
        for acr, meanings in self.acronyms.items():
            for m in meanings:
                self.expansions[m.normalized].add(acr)
        self.expansions = dict(self.expansions)
        self.doc_terms = {d: dict(v) for d, v in doc_terms.items()}
        phrases = list(self.expansions) + list(self.synonym_groups)
        self.max_phrase_words = max([len(p.split()) for p in phrases] + [1])
        log.info("Terminology loaded: %d acronyms, %d synonym phrases", len(self.acronyms), len(self.synonym_groups))

    # ------------------------------------------------------------------ query expansion
    def _detect_acronyms(self, query: str) -> list[str]:
        out = []
        for w in re.findall(r"[A-Za-z][A-Za-z0-9&/\-]*", query):
            up = w.upper()
            if up in out:
                continue
            if up in self.acronyms:
                is_caps = bool(_ACRONYM_TOKEN.match(w)) and w.upper() == w
                if is_caps or (w.lower() not in STOPWORDS and up not in _COMMON_WORDS and len(w) <= 6):
                    out.append(up)
        return out

    def _choose(self, acr: str, query_tokens: set[str], scope_doc_ids: set[int] | None) -> AcronymInterpretation:
        meanings = self.acronyms.get(acr, [])
        if len(meanings) == 1:
            m = meanings[0]
            return AcronymInterpretation(acr, [{"expansion": m.expansion, "normalized": m.normalized,
                                                "weight": 1.0, "chosen": True}], False, "single")
        scored = []
        for m in meanings:
            context = len(query_tokens & (m.keywords | set(m.normalized.split())))
            docs = len(m.doc_ids & scope_doc_ids) if scope_doc_ids else 0
            corpus = math.log1p(len(m.doc_ids))
            scored.append((1.0 * context + 2.0 * min(docs, 3) + 0.3 * corpus + 0.1 * m.confidence, context, docs, m))
        scored.sort(key=lambda s: -s[0])
        best, second = scored[0], scored[1]
        margin = best[0] - second[0]
        if margin >= 0.5:
            how = "documents" if best[2] > second[2] else "context" if best[1] > second[1] else "corpus"
            meanings_out = [{"expansion": s[3].expansion, "normalized": s[3].normalized,
                             "weight": 1.0 if s is best else 0.0, "chosen": s is best} for s in scored]
            return AcronymInterpretation(acr, meanings_out, False, how)
        total = sum(max(s[0], 0.1) for s in scored)
        meanings_out = [{"expansion": s[3].expansion, "normalized": s[3].normalized,
                         "weight": round(max(s[0], 0.1) / total, 3), "chosen": False} for s in scored]
        return AcronymInterpretation(acr, meanings_out, True, "ambiguous")

    def expand(self, query: str, scope_doc_ids: list[int] | None = None) -> QueryExpansion:
        self.refresh()
        normalized = " ".join(query.split()).strip()
        tokens = tokenize(normalized)
        exp = QueryExpansion(query, normalized.lower(), tokens)
        token_set = set(tokens)
        scope = set(scope_doc_ids) if scope_doc_ids else None
        weights: dict[str, float] = {t: 1.0 for t in tokens}

        for acr in self._detect_acronyms(normalized):
            interp = self._choose(acr, token_set - set(tokenize(acr)), scope)
            exp.acronyms.append(interp)
            for m in interp.meanings:
                w = 0.8 if m["chosen"] else (0.5 * m["weight"] if interp.ambiguous else 0.0)
                for t in m["normalized"].split():
                    if t not in STOPWORDS and w > 0:
                        weights[t] = max(weights.get(t, 0), w)

        # full forms and synonyms: n-gram scan over the normalised query
        words = tokenize(normalized, keep_stopwords=True)
        used: set[str] = set()
        for n in range(min(self.max_phrase_words, len(words)), 0, -1):
            for i in range(0, len(words) - n + 1):
                phrase = " ".join(words[i:i + n])
                if phrase in used:
                    continue
                if n >= 2 and phrase in self.expansions:
                    for acr in sorted(self.expansions[phrase]):
                        if acr not in [a.acronym for a in exp.acronyms]:
                            exp.full_forms.append({"phrase": " ".join(raw_words(normalized)[i:i + n]) or phrase,
                                                   "normalized": phrase, "acronym": acr})
                            weights[tokenize(acr, keep_stopwords=True)[0] if tokenize(acr, True) else acr.lower()] = 0.9
                    used.add(phrase)
                if phrase in self.synonym_groups and (n >= 2 or phrase not in STOPWORDS):
                    for other in sorted(self.synonym_groups[phrase]):
                        if other in used or other == phrase:
                            continue
                        exp.synonyms.append({"phrase": self.synonym_display.get(other, other), "normalized": other,
                                             "matched": self.synonym_display.get(phrase, phrase)})
                        for t in other.split():
                            if t not in STOPWORDS:
                                weights[t] = max(weights.get(t, 0), 0.45)
                    used.add(phrase)
        exp.weighted_terms = weights
        return exp

    def document_supports(self, document_id: int, acronym: str, normalized_expansion: str) -> bool:
        return normalized_expansion in self.doc_terms.get(document_id, {}).get(acronym, set())

    # ------------------------------------------------------------------ document extraction
    def extract_document_terms(self, text: str, max_terms: int = 300) -> list[dict]:
        """Term rows (without document_id) for DOCUMENT_TERMS, from one document's full text."""
        rows = []
        for item in extract_abbreviations(text)[:max_terms]:
            conf = item["confidence"]
            rows.append({
                "original_term": item["acronym"][:200], "expanded_term": item["expansion"][:500],
                "normalized_term": normalize_term(item["expansion"])[:500], "term_type": "ACRONYM",
                "confidence": conf, "status": "APPROVED" if conf >= self.auto_approve else "SUGGESTED",
                "source": "AUTO", "example_context": item["context"][:1000],
                "context_keywords": _context_keywords(item["context"], item["expansion"] + " " + item["acronym"])[:1000],
                "created_by": "ingestion",
            })
        return rows
