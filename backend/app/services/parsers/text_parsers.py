"""Plain text, CSV and HTML parsers."""
from __future__ import annotations

from pathlib import Path

from app.services.parsers.base import BaseParser, ParsedDocument, Segment, fmt_cell


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


class TxtParser(BaseParser):
    extensions = ("txt", "text", "log", "md")

    def parse(self, path: Path) -> ParsedDocument:
        text = read_text(path)
        segments = []
        heading = None
        for i, para in enumerate([p for p in text.replace("\r\n", "\n").split("\n\n") if p.strip()], start=1):
            first = para.strip().split("\n", 1)[0]
            if len(first) < 80 and (first.isupper() or first.startswith("#") or first.endswith(":")):
                heading = first.strip("#: ").strip() or heading
            segments.append(Segment(para, None, heading, i))
        return ParsedDocument(segments, total_pages=None)


class CsvParser(BaseParser):
    extensions = ("csv", "tsv")

    def parse(self, path: Path) -> ParsedDocument:
        import pandas as pd

        sep = "\t" if path.suffix.lower() == ".tsv" else None
        segments: list[Segment] = []
        row_start = 1
        reader = pd.read_csv(path, sep=sep, engine="python", dtype=str, keep_default_na=False,
                             chunksize=self.options.rows_per_segment, encoding_errors="replace", on_bad_lines="skip")
        for i, frame in enumerate(reader, start=1):
            cols = [str(c) for c in frame.columns]
            lines = []
            for row in frame.itertuples(index=False):
                parts = [f"{c}: {fmt_cell(v)}" for c, v in zip(cols, row) if fmt_cell(v)]
                if parts:
                    lines.append(" | ".join(parts))
            if lines:
                segments.append(Segment("\n".join(lines), None, path.stem, i,
                                        {"row_start": row_start, "row_end": row_start + len(frame) - 1,
                                         "columns": cols[:50]}))
            row_start += len(frame)
        return ParsedDocument(segments, total_pages=None)


class HtmlParser(BaseParser):
    extensions = ("html", "htm")

    def parse(self, path: Path) -> ParsedDocument:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(read_text(path), "html.parser")
        title = soup.title.get_text(strip=True) if soup.title else None
        for tag in soup(["script", "style", "noscript", "svg", "iframe", "head"]):
            tag.decompose()
        blocks = ["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "pre", "td", "th", "blockquote", "dd", "dt"]
        segments: list[Segment] = []
        heading = title
        for el in soup.find_all(blocks):
            if el.find_parent(blocks):
                continue
            text = el.get_text(" ", strip=True)
            if not text:
                continue
            if el.name.startswith("h"):
                heading = text
            segments.append(Segment(text, None, heading, len(segments) + 1))
        if not segments:
            body = soup.get_text("\n", strip=True)
            if body:
                segments.append(Segment(body, None, title, 1))
        return ParsedDocument(segments, metadata={"title": title} if title else {})
