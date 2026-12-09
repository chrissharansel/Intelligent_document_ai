"""
RAG orchestration:

  question -> (follow-up rewrite) -> normalisation + abbreviation expansion
           -> hybrid retrieval (scoped to the chat's documents) -> rerank
           -> context assembly within a character budget -> Gemini -> citations
"""
from __future__ import annotations

import logging
import re
import time

from app.core.exceptions import LLMError, NotFoundError, PermissionDeniedError
from app.core.perf import log_timing, timed
from app.core.security import CurrentUser
from app.integrations.gemini_client import ChatTurn
from app.repositories.document_repository import DocumentRepository
from app.repositories.misc_repositories import ChatRepository
from app.services.llm_service import NOT_FOUND, LLMService
from app.services.search_service import SearchService

log = logging.getLogger(__name__)

_SUMMARY = re.compile(r"\b(summar\w*|overview|tl;?dr|(this|the)\s+(document|file|doc|presentation|deck)\s+(is\s+)?about|"
                      r"about\s+(this|the)\s+(document|file|doc)|what('?s| is)\s+(this|it)\s+about|"
                      r"key\s+points|main\s+points|gist)\b", re.I)
_COMPARE = re.compile(r"\b(compar\w*|differen\w*|versus|vs\.?|contrast|similarit\w*|in common)\b", re.I)
_EXPLAIN = re.compile(r"\b(explain|how\s+does|how\s+do|what\s+does\s+.+\s+mean|walk\s+me\s+through)\b", re.I)
_CITE = re.compile(r"\[(\d{1,3}(?:\s*[,;]\s*\d{1,3})*)\]")


def page_label(ext: str | None) -> str:
    ext = (ext or "").lower()
    if ext in ("ppt", "pptx"):
        return "Slide"
    if ext in ("xls", "xlsx", "csv"):
        return "Sheet"
    return "Page"


def extract_citations(answer: str, sources: list[dict]) -> tuple[str, list[dict]]:
    """Validate [n] markers against the sources; drop unknown numbers; list cited sources in order."""
    by_index = {s["index"]: s for s in sources}
    order: list[int] = []

    def repl(m):
        nums = [int(n) for n in re.split(r"\s*[,;]\s*", m.group(1))]
        valid = [n for n in nums if n in by_index]
        for n in valid:
            if n not in order:
                order.append(n)
        return "".join(f"[{n}]" for n in valid)

    cleaned = _CITE.sub(repl, answer)
    citations = []
    for n in order:
        s = by_index[n]
        citations.append({
            "index": n, "document_id": s["document_id"], "document_name": s["document_name"],
            "page_number": s.get("page_number"), "page_label": s.get("page_label", "Page"),
            "section_heading": s.get("section_heading"), "chunk_id": s["chunk_id"],
            "snippet": " ".join(s["text"].split())[:280],
        })
    return cleaned, citations


_REFERRING = re.compile(
    r"\b(it|its|this|that|these|those|they|them|their|he|she|above|previous|earlier|same|"
    r"step \d+|the (first|second|last|other) one|more|else|also)\b", re.I)


def _refers_back(question: str) -> bool:
    """True when a question probably depends on the conversation (needs a standalone rewrite)."""
    return len(question.split()) <= 4 or bool(_REFERRING.search(question))


class RagService:
    def __init__(self, search: SearchService, llm: LLMService, docs: DocumentRepository, chats: ChatRepository,
                 top_k: int = 8, max_context_chars: int = 24000, history_turns: int = 6,
                 query_rewrite: bool = True, suggest_followups: bool = True, inline_followups: bool = True):
        self.search = search
        self.llm = llm
        self.docs = docs
        self.chats = chats
        self.top_k = top_k
        self.budget = max_context_chars
        self.history_turns = history_turns
        self.query_rewrite = query_rewrite
        self.suggest_followups = suggest_followups
        self.inline_followups = inline_followups

    # ------------------------------------------------------------------ helpers
    def _check_documents(self, document_ids: list[int], user: CurrentUser) -> dict[int, dict]:
        rows = self.docs.get_many(document_ids)
        for d in document_ids:
            doc = rows.get(d)
            if doc is None:
                raise NotFoundError(f"Document {d} not found")
            if not user.can_access_department(doc.get("department")):
                raise PermissionDeniedError(f"You do not have access to document {d}")
            if doc.get("ingestion_status") != "COMPLETED":
                raise NotFoundError(f"Document {d} is not indexed yet (status {doc.get('ingestion_status')})")
        return rows

    def _source(self, idx: int, chunk: dict, doc: dict) -> dict:
        return {"index": idx, "document_id": doc["document_id"],
                "document_name": doc.get("document_title") or doc["document_name"],
                "file_name": doc["document_name"], "page_number": chunk.get("page_number"),
                "page_label": page_label(doc.get("file_extension")), "section_heading": chunk.get("section_heading"),
                "chunk_id": chunk["chunk_id"], "text": chunk["chunk_text"]}

    def _fit(self, pairs: list[tuple[dict, dict]]) -> list[dict]:
        sources, used, seen = [], 0, set()
        for chunk, doc in pairs:
            if chunk["chunk_id"] in seen:
                continue
            length = len(chunk["chunk_text"]) + 120
            if sources and used + length > self.budget:
                break
            seen.add(chunk["chunk_id"])
            used += length
            sources.append(self._source(len(sources) + 1, chunk, doc))
        return sources

    def _sample_document(self, doc: dict, budget_chars: int) -> list[tuple[dict, dict]]:
        """Representative chunks across a document (for summaries): section starts plus even spread."""
        chunks = self.docs.get_chunks(doc["document_id"])
        if not chunks:
            return []
        avg = max(1, sum(len(c["chunk_text"]) for c in chunks) // len(chunks))
        n = max(3, min(len(chunks), budget_chars // (avg + 120)))
        picked = {0}
        last_heading = None
        for i, c in enumerate(chunks):
            if c.get("section_heading") and c["section_heading"] != last_heading:
                picked.add(i)
                last_heading = c["section_heading"]
            if len(picked) >= n // 2:
                break
        step = len(chunks) / max(1, n - len(picked))
        k = 0.0
        while len(picked) < n and k < len(chunks):
            picked.add(int(k))
            k += step
        return [(chunks[i], doc) for i in sorted(picked)]

    def _history(self, session_id: str) -> list[ChatTurn]:
        msgs = self.chats.messages(session_id, limit=self.history_turns * 2)
        return [ChatTurn("user" if m["role"] == "user" else "model", m["message_content"]) for m in msgs]

    @staticmethod
    def detect_mode(question: str, n_docs: int) -> str:
        if n_docs > 1 and _COMPARE.search(question):
            return "compare"
        if _SUMMARY.search(question):
            return "summary"
        if _EXPLAIN.search(question):
            return "explain"
        return "answer"

    # ------------------------------------------------------------------ main entry
    def chat(self, user: CurrentUser, question: str, document_ids: list[int] | None = None,
             session_id: str | None = None) -> dict:
        question = (question or "").strip()
        if not question:
            raise ValueError("Question is empty")

        if session_id:
            session = self.chats.get_session(session_id)
            if session is None:
                raise NotFoundError("Chat session not found")
            if session["user_id"] != user.user_id:
                raise PermissionDeniedError("This chat session belongs to another user")
            if not document_ids:
                document_ids = session.get("document_ids") or ([session["document_id"]] if session["document_id"] else [])
        document_ids = [int(d) for d in (document_ids or [])]
        doc_rows = self._check_documents(document_ids, user) if document_ids else {}
        if not session_id:
            session_id = self.chats.create_session(user.user_id, document_ids, question[:80])
        history = self._history(session_id)

        mode = self.detect_mode(question, len(document_ids))
        retrieval_query = question
        t_total = time.perf_counter()
        # The rewrite is a full Gemini round trip: only spend it on questions that refer back
        # to the conversation ("what about step 3?", "explain that"), not on standalone ones.
        if history and self.query_rewrite and mode in ("answer", "explain") and _refers_back(question):
            with timed("chat.query_rewrite"):
                retrieval_query = self.llm.rewrite_query(question, history)
        elif history and len(question.split()) <= 6:
            last_user = next((t.text for t in reversed(history) if t.role == "user"), "")
            retrieval_query = f"{last_user} {question}"

        interpretation = None
        if mode == "summary" and document_ids:
            per_doc = self.budget // max(1, len(document_ids))
            pairs = [p for d in document_ids for p in self._sample_document(doc_rows[d], per_doc)]
        elif mode == "compare" and document_ids:
            pairs = []
            per = max(3, self.top_k // len(document_ids) + 1)
            for d in document_ids:
                items, exp = self.search.retrieve_chunks(retrieval_query, [d], user, top_k=per)
                interpretation = exp.to_dict()
                pairs += [(it["chunk"], it["doc"]) for it in items] or self._sample_document(doc_rows[d], 4000)[:per]
        else:
            items, exp = self.search.retrieve_chunks(retrieval_query, document_ids or None, user, top_k=self.top_k)
            interpretation = exp.to_dict()
            pairs = [(it["chunk"], it["doc"]) for it in items]
        sources = self._fit(pairs)
        log_timing("chat.retrieval", time.perf_counter() - t_total, mode=mode, sources=len(sources))

        notes = []
        if interpretation:
            for a in interpretation["acronyms"]:
                chosen = [m["expansion"] for m in a["meanings"] if m["chosen"]]
                if chosen:
                    notes.append(f"{a['acronym']} = {chosen[0]}")
                elif a["ambiguous"]:
                    notes.append(f"{a['acronym']} may mean: " + " / ".join(m["expansion"] for m in a["meanings"]))
            notes += [f"{f['phrase']} = {f['acronym']}" for f in interpretation["full_forms"]]

        self.chats.add_message(session_id, "user", question)
        follow_ups: list[str] = []
        error = None
        if not sources:
            answer, citations = NOT_FOUND, []
        else:
            try:
                inline = self.suggest_followups and self.inline_followups
                t_llm = time.perf_counter()
                if mode == "summary":
                    raw = self.llm.summarize_document(list({s["document_name"] for s in sources}), sources,
                                                      history, instruction=question, follow_ups=inline)
                elif mode == "compare":
                    raw = self.llm.compare_documents(question, sources, history, follow_ups=inline)
                elif mode == "explain":
                    raw = self.llm.explain_document_content(question, sources, history, follow_ups=inline)
                else:
                    raw = self.llm.generate_answer(question, sources, history, notes, follow_ups=inline)
                log_timing("chat.gemini_answer", time.perf_counter() - t_llm, mode=mode, sources=len(sources))
                inline_items = None
                if inline:
                    raw, inline_items = self.llm.split_follow_ups(raw)
                answer, citations = extract_citations(raw, sources)
                if self.suggest_followups and citations:
                    if inline_items is not None:
                        follow_ups = inline_items
                    else:            # model ignored the inline format: fall back to the separate call
                        with timed("chat.gemini_followups"):
                            follow_ups = self.llm.generate_follow_up_questions(
                                question, answer, list({s["document_name"] for s in sources}))
            except LLMError as exc:
                log.warning("Gemini failure: %s", exc.message)
                error = exc.message
                answer = (f"The AI assistant is unavailable right now ({exc.message}). "
                          "The most relevant passages found in the documents are listed as sources.")
                citations = []
        log_timing("chat.total", time.perf_counter() - t_total, mode=mode, error=bool(error))
        grounded = bool(citations) or answer.strip().startswith(NOT_FOUND[:30])
        message_id = self.chats.add_message(session_id, "assistant", answer, citations)
        return {
            "session_id": session_id, "message_id": message_id, "answer": answer, "citations": citations,
            "sources": [{k: v for k, v in s.items() if k != "text"} | {"snippet": " ".join(s["text"].split())[:280]}
                        for s in sources],
            "follow_up_questions": follow_ups, "mode": mode, "grounded": grounded, "error": error,
            "retrieval_query": retrieval_query, "interpretation": interpretation,
        }

    def suggested_questions(self, document_ids: list[int], user: CurrentUser) -> list[str]:
        rows = self._check_documents(document_ids, user) if document_ids else {}
        out = ["Explain what this document is about.", "What are the important steps?",
               "List the key terms and abbreviations used."]
        if len(document_ids) > 1:
            out.insert(0, "Compare these documents.")
        for d in document_ids[:2]:
            headings = []
            for c in self.docs.get_chunks(d):
                h = c.get("section_heading")
                if h and h not in headings and 3 < len(h) < 80:
                    headings.append(h)
                if len(headings) >= 3:
                    break
            out += [f"What does the section \"{h}\" cover?" for h in headings]
        _ = rows
        return out[:8]
