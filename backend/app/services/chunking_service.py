"""
Semantic, boundary-aware chunking.

Segments (paragraphs, table blocks, slides...) are packed into chunks of up to
CHUNK_SIZE characters with CHUNK_OVERLAP characters of overlap taken from whole
sentences. A chunk never crosses a page/slide/sheet boundary, so every citation
points at exactly one page. A new chunk is also started at a section change once
the current chunk is reasonably full, so chunks follow the document structure.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Iterator

from app.services.parsers.base import Segment
from app.utils.text import clean_text, estimate_tokens, sha256_text

_SENT = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[\"'(\[]?[A-Z0-9])")


@dataclass
class _Unit:
    text: str
    page: int | None
    heading: str | None
    paragraph: int | None
    meta: dict = field(default_factory=dict)


class ChunkingService:
    def __init__(self, chunk_size: int = 800, chunk_overlap: int = 120, min_chunk_chars: int = 25,
                 token_counter: Callable[[str], int] | None = None):
        if chunk_size < 100:
            raise ValueError("CHUNK_SIZE must be at least 100 characters")
        if not 0 <= chunk_overlap < chunk_size // 2:
            raise ValueError("CHUNK_OVERLAP must be between 0 and half of CHUNK_SIZE")
        self.size = chunk_size
        self.overlap = chunk_overlap
        self.min_chars = min_chunk_chars
        self.count_tokens = token_counter or estimate_tokens

    # ------------------------------------------------------------------ splitting
    def _split(self, text: str) -> list[str]:
        """Split text into pieces <= size on the strongest boundary available."""
        if len(text) <= self.size:
            return [text]
        for splitter in (lambda t: t.split("\n\n"), lambda t: t.split("\n"), _SENT.split, lambda t: t.split(" ")):
            parts = [p for p in splitter(text) if p.strip()]
            if len(parts) > 1:
                out: list[str] = []
                for p in parts:
                    out.extend(self._split(p) if len(p) > self.size else [p])
                return out
        return [text[i:i + self.size] for i in range(0, len(text), self.size)]

    def _units(self, segments: list[Segment]) -> Iterator[_Unit]:
        for seg in segments:
            text = clean_text(seg.text)
            if not text:
                continue
            for piece in self._split(text):
                # sentence-level units give clean overlap boundaries
                sentences = _SENT.split(piece) if len(piece) > self.overlap else [piece]
                for s in sentences:
                    if s.strip():
                        yield _Unit(s.strip(), seg.page_number, seg.section_heading, seg.paragraph_number,
                                    seg.metadata)

    # ------------------------------------------------------------------ packing
    def chunk(self, segments: list[Segment]) -> Iterator[dict]:
        """Yield chunk rows ready for DOCUMENT_CHUNKS (without document_id)."""
        seen: set[str] = set()
        index = 0
        current: list[_Unit] = []
        length = 0

        def emit(units: list[_Unit]):
            nonlocal index
            parts = []
            for i, u in enumerate(units):
                if i:
                    prev = units[i - 1]
                    parts.append("\n" if (u.paragraph != prev.paragraph or u.heading != prev.heading) else " ")
                parts.append(u.text)
            text = "".join(parts).strip()
            h = sha256_text(text)
            if h in seen or len(text) < self.min_chars:
                return None
            seen.add(h)
            first = units[0]
            heading = next((u.heading for u in units if u.heading), None)
            meta = {k: v for k, v in first.meta.items() if k in ("sheet_name", "row_start", "row_end", "slide_number",
                                                                 "ocr", "table")}
            row = {"chunk_index": index, "chunk_text": text, "chunk_hash": h, "page_number": first.page,
                   "section_heading": heading[:1000] if heading else None, "paragraph_number": first.paragraph,
                   "token_count": self.count_tokens(text), "character_count": len(text), "metadata": meta or None}
            index += 1
            return row

        for unit in self._units(segments):
            boundary = bool(current) and (
                unit.page != current[-1].page or
                (unit.heading != current[-1].heading and length >= self.size * 0.5))
            if boundary:
                row = emit(current)
                if row:
                    yield row
                current, length = [], 0
            elif current and length + 1 + len(unit.text) > self.size:
                row = emit(current)
                if row:
                    yield row
                carry: list[_Unit] = []
                clen = 0
                for u in reversed(current):
                    if clen + len(u.text) + 1 > self.overlap:
                        break
                    carry.insert(0, u)
                    clen += len(u.text) + 1
                if clen + len(unit.text) > self.size:
                    carry, clen = [], 0
                current, length = carry, clen
            current.append(unit)
            length += len(unit.text) + (1 if length else 0)
        if current:
            row = emit(current)
            if row:
                yield row
