"""
All LLM operations, implemented with Google Gemini only.

The model receives retrieved document excerpts (never database access, credentials
or whole large documents) and must cite them as [n].
"""
from __future__ import annotations

import json
import logging
import re

from app.integrations.gemini_client import ChatTurn, GeminiClient

log = logging.getLogger(__name__)

FOLLOW_UP_INSTRUCTION = (
    "\n\nAfter the answer, on a new final line, write FOLLOW_UPS: followed by a JSON array of 3 short "
    "follow-up questions (each under 15 words) that the SOURCES are likely to answer."
)
_FOLLOW_UP_RE = re.compile(r"\n?\s*\**FOLLOW[_ ]UPS\**\s*:\s*(\[.*?\])\s*$", re.S | re.I)

NOT_FOUND = "I could not find this information in the retrieved document content."

GROUNDING_RULES = f"""You are the document assistant of an enterprise document repository.

Rules:
1. Use ONLY the numbered SOURCES supplied in the latest user message. Do not use outside knowledge for facts about the documents.
2. Cite every factual statement with the source number(s) in square brackets, e.g. [1] or [2][4]. Place the citation right after the statement it supports. Only cite numbers that exist in SOURCES.
3. If the SOURCES do not contain the answer, reply: "{NOT_FOUND}" and, if useful, say which related information was found (with citations).
4. Never invent page numbers, figures, names, SQL, steps or document facts.
5. Interpret abbreviations using the SOURCES and the TERMINOLOGY notes; if an abbreviation is ambiguous and the sources do not settle it, say so.
6. Format with concise Markdown. Use numbered lists for steps. Reproduce SQL or code exactly as it appears in the sources, inside fenced code blocks, with a citation after the block.
7. Use the conversation history only to understand follow-up questions; the facts must still come from SOURCES."""


def format_sources(sources: list[dict]) -> str:
    blocks = []
    for s in sources:
        loc = [f"Document: {s['document_name']}"]
        if s.get("page_number") is not None:
            loc.append(f"{s.get('page_label', 'Page')} {s['page_number']}")
        if s.get("section_heading"):
            loc.append(f"Section: {s['section_heading']}")
        blocks.append(f"[{s['index']}] {' | '.join(loc)}\n{s['text'].strip()}")
    return "\n\n".join(blocks)


def _terminology_notes(notes: list[str]) -> str:
    return ("TERMINOLOGY:\n" + "\n".join(f"- {n}" for n in notes) + "\n\n") if notes else ""


class LLMService:
    def __init__(self, client: GeminiClient):
        self.client = client

    def _ask(self, history: list[ChatTurn], prompt: str, system: str = GROUNDING_RULES, follow_ups: bool = False,
             **kw) -> str:
        if follow_ups:
            # One Gemini call returns the answer AND the follow-up questions (previously a second call).
            prompt += FOLLOW_UP_INSTRUCTION
        return self.client.generate(history + [ChatTurn("user", prompt)], system_instruction=system, **kw)

    # ------------------------------------------------------------------ public operations
    def generate_answer(self, question: str, sources: list[dict], history: list[ChatTurn] | None = None,
                        terminology_notes: list[str] | None = None, follow_ups: bool = False) -> str:
        prompt = (f"{_terminology_notes(terminology_notes or [])}SOURCES:\n{format_sources(sources)}\n\n"
                  f"QUESTION: {question}\n\nAnswer the question using only the SOURCES, with [n] citations.")
        return self._ask(history or [], prompt, follow_ups=follow_ups)

    def summarize_document(self, document_names: list[str], sources: list[dict],
                           history: list[ChatTurn] | None = None, instruction: str | None = None,
                           follow_ups: bool = False) -> str:
        what = ", ".join(document_names)
        prompt = (f"SOURCES (excerpts taken across {what}, in document order):\n{format_sources(sources)}\n\n"
                  f"TASK: {instruction or 'Explain what this document is about.'}\n"
                  "Write a structured summary: a 2-3 sentence overview, then the key points / main sections, "
                  "then any important steps, decisions or figures. Cite every point with [n]. "
                  "Say when the excerpts look incomplete.")
        return self._ask(history or [], prompt, follow_ups=follow_ups)

    def compare_documents(self, question: str, sources: list[dict], history: list[ChatTurn] | None = None,
                          follow_ups: bool = False) -> str:
        names = list(dict.fromkeys(s["document_name"] for s in sources))
        prompt = (f"SOURCES from {len(names)} documents ({'; '.join(names)}):\n{format_sources(sources)}\n\n"
                  f"TASK: {question}\nCompare the documents: similarities, differences and anything present in "
                  "only one of them. A Markdown table is welcome when it helps. Cite every statement with [n].")
        return self._ask(history or [], prompt, follow_ups=follow_ups)

    def explain_document_content(self, question: str, sources: list[dict],
                                 history: list[ChatTurn] | None = None, follow_ups: bool = False) -> str:
        prompt = (f"SOURCES:\n{format_sources(sources)}\n\nTASK: {question}\n"
                  "Explain the relevant content clearly for a technical reader: what it does, how it works, "
                  "and why it matters, quoting key terms, code or SQL exactly. Cite with [n].")
        return self._ask(history or [], prompt, follow_ups=follow_ups)

    def generate_follow_up_questions(self, question: str, answer: str, document_names: list[str],
                                     count: int = 3) -> list[str]:
        system = ("You suggest follow-up questions for a user reading enterprise documents. "
                  "Return JSON only: an array of short questions.")
        prompt = (f"Documents: {', '.join(document_names)}\nUser question: {question}\nAnswer given:\n{answer[:3000]}\n\n"
                  f"Suggest {count} natural follow-up questions the documents are likely to answer. "
                  "Each under 15 words. JSON array of strings only.")
        try:
            raw = self.client.generate([ChatTurn("user", prompt)], system_instruction=system, json_output=True,
                                       max_tokens=1024, temperature=0.4)
            data = json.loads(raw)
            if isinstance(data, dict):
                data = next((v for v in data.values() if isinstance(v, list)), [])
            return [str(q).strip() for q in data if str(q).strip()][:count]
        except Exception as exc:  # noqa: BLE001 - suggestions are optional
            log.info("Follow-up suggestions skipped: %s", exc)
            return []

    @staticmethod
    def split_follow_ups(raw: str, count: int = 3) -> tuple[str, list[str] | None]:
        """Separate the inline FOLLOW_UPS block from the answer. None = the block was missing."""
        m = _FOLLOW_UP_RE.search(raw or "")
        if not m:
            return raw, None
        answer = raw[:m.start()].rstrip()
        try:
            data = json.loads(m.group(1))
            items = [str(q).strip() for q in data if str(q).strip()][:count] if isinstance(data, list) else []
        except ValueError:
            items = []
        return answer, items

    def rewrite_query(self, question: str, history: list[ChatTurn]) -> str:
        """Turn a follow-up ("what about step 3?") into a standalone search query."""
        if not history:
            return question
        convo = "\n".join(f"{t.role.upper()}: {t.text[:600]}" for t in history[-4:])
        system = ("Rewrite the user's latest question as a standalone search query for a document search engine. "
                  "Resolve pronouns and references using the conversation. Keep abbreviations as written. "
                  "Return only the query text.")
        try:
            out = self.client.generate([ChatTurn("user", f"Conversation:\n{convo}\n\nLatest question: {question}")],
                                       system_instruction=system, max_tokens=512, temperature=0.0)
            out = re.sub(r"\s+", " ", out).strip().strip('"')
            return out if 3 <= len(out) <= 500 else question
        except Exception as exc:  # noqa: BLE001
            log.info("Query rewrite skipped: %s", exc)
            return question
