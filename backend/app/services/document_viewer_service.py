"""
In-application previews. The original file is read from the read-only source DB
(never modified) and turned into a safe, generated representation:

  pdf          -> rendered client-side by PDF.js from the original bytes
  docx / doc   -> generated HTML (headings, paragraphs, lists, tables, bold/italic)
  pptx / ppt   -> slide-by-slide structured preview
  xlsx/xls/csv -> worksheet tables
  txt          -> text
  html / other -> generated preview from the extracted text (no original markup is rendered)
"""
from __future__ import annotations

import html
import os
import re
import shutil
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path

from app.database.source_db import SourceDatabase
from app.repositories.document_repository import DocumentRepository
from app.services.parsers.base import convert_with_libreoffice, fmt_cell

MAX_ROWS = 500
MAX_SHEETS = 25
MAX_TEXT = 2_000_000


class DocumentViewerService:
    def __init__(self, source: SourceDatabase, docs: DocumentRepository, libreoffice_cmd: str = "soffice",
                 max_file_mb: int = 250, cache_size: int = 24):
        self.source = source
        self.docs = docs
        self.libreoffice_cmd = libreoffice_cmd
        self.max_bytes = max_file_mb * 1024 * 1024
        self._cache: OrderedDict = OrderedDict()
        self._cache_size = cache_size
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    def _to_temp(self, doc: dict) -> Path:
        fd, name = tempfile.mkstemp(prefix="idc_view_", suffix=f".{doc.get('file_extension') or 'bin'}")
        size = 0
        with os.fdopen(fd, "wb") as fh:
            for part in self.source.stream_blob(doc["source_document_id"]):
                size += len(part)
                if size > self.max_bytes:
                    raise ValueError("File is too large to preview; use Download")
                fh.write(part)
        return Path(name)

    def preview(self, doc: dict) -> dict:
        key = (doc["document_id"], doc.get("content_hash"))
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        ext = (doc.get("file_extension") or "").lower()
        base = {"document_id": doc["document_id"], "document_name": doc["document_name"], "file_extension": ext,
                "total_pages": doc.get("total_pages")}
        # UVS-only documents have extracted chunks but may not have an original
        # file reference in the read-only source DB. Show the stored text instead.
        if not doc.get("source_document_id"):
            result = {**base, **self._from_chunks(doc)}
        elif ext == "pdf":
            result = {**base, "kind": "pdf", "content_url": f"/api/documents/{doc['document_id']}/download?inline=true"}
        elif ext in ("docx", "doc", "pptx", "ppt", "xlsx", "xls", "csv", "txt"):
            tmp = self._to_temp(doc)
            try:
                result = {**base, **self._render(tmp, ext)}
            finally:
                tmp.unlink(missing_ok=True)
        else:
            result = {**base, **self._from_chunks(doc)}
        with self._lock:
            self._cache[key] = result
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return result

    def _render(self, path: Path, ext: str) -> dict:
        if ext in ("doc", "ppt", "xls"):
            target = {"doc": "docx", "ppt": "pptx", "xls": "xlsx"}[ext]
            converted = convert_with_libreoffice(path, target, self.libreoffice_cmd)
            try:
                return self._render(converted, target)
            finally:
                shutil.rmtree(converted.parent, ignore_errors=True)
        if ext == "docx":
            return {"kind": "html", "html": docx_to_html(path)}
        if ext == "pptx":
            return {"kind": "slides", "slides": pptx_slides(path)}
        if ext in ("xlsx",):
            return {"kind": "sheets", "sheets": xlsx_sheets(path)}
        if ext == "csv":
            return {"kind": "sheets", "sheets": csv_sheet(path)}
        if ext == "txt":
            from app.services.parsers.text_parsers import read_text
            text = read_text(path)
            return {"kind": "text", "text": text[:MAX_TEXT], "truncated": len(text) > MAX_TEXT}
        raise ValueError(f"No renderer for {ext}")

    def _from_chunks(self, doc: dict) -> dict:
        pages: dict = {}
        for c in self.docs.get_chunks(doc["document_id"]):
            pages.setdefault(c.get("page_number") or 1, []).append(
                {"section_heading": c.get("section_heading"), "text": c["chunk_text"]})
        return {"kind": "extracted", "pages": [{"page_number": p, "blocks": b} for p, b in sorted(pages.items())],
                "note": "Generated preview of the extracted text. Download the original file for exact formatting."}


# --------------------------------------------------------------------------- renderers
def _runs_html(paragraph) -> str:
    out = []
    for run in paragraph.runs:
        t = html.escape(run.text)
        if not t:
            continue
        if run.bold:
            t = f"<strong>{t}</strong>"
        if run.italic:
            t = f"<em>{t}</em>"
        if run.underline:
            t = f"<u>{t}</u>"
        out.append(t)
    return "".join(out) or html.escape(paragraph.text)


def docx_to_html(path: Path) -> str:
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    d = docx.Document(str(path))
    parts = ['<div class="page-marker" id="page-1" data-page="1">Page 1</div>']
    page = 1
    in_list = False
    sec = 0
    for child in d.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(child, d)
            breaks = child.xml.count('w:type="page"') + child.xml.count("lastRenderedPageBreak")
            for _ in range(breaks):
                page += 1
                parts.append(f'<div class="page-marker" id="page-{page}" data-page="{page}">Page {page}</div>')
            if not p.text.strip():
                continue
            style = (p.style.name if p.style is not None else "") or ""
            m = re.match(r"(?i)heading\s*(\d)", style)
            is_list = "list" in style.lower()
            if is_list and not in_list:
                parts.append("<ul>")
                in_list = True
            elif not is_list and in_list:
                parts.append("</ul>")
                in_list = False
            if m or style.lower() == "title":
                level = min(int(m.group(1)) if m else 1, 4)
                sec += 1
                parts.append(f'<h{level} id="sec-{sec}" data-page="{page}">{html.escape(p.text)}</h{level}>')
            elif is_list:
                parts.append(f"<li>{_runs_html(p)}</li>")
            else:
                parts.append(f'<p data-page="{page}">{_runs_html(p)}</p>')
        elif tag == "tbl":
            if in_list:
                parts.append("</ul>")
                in_list = False
            rows = Table(child, d).rows
            body = []
            for i, r in enumerate(rows):
                cell = "th" if i == 0 else "td"
                body.append("<tr>" + "".join(f"<{cell}>{html.escape(c.text)}</{cell}>" for c in r.cells) + "</tr>")
            parts.append(f'<table data-page="{page}">' + "".join(body) + "</table>")
    if in_list:
        parts.append("</ul>")
    return "\n".join(parts)


def pptx_slides(path: Path) -> list[dict]:
    from pptx import Presentation
    prs = Presentation(str(path))
    slides = []
    for no, s in enumerate(prs.slides, start=1):
        title = s.shapes.title.text_frame.text.strip() if s.shapes.title is not None and s.shapes.title.has_text_frame else None
        blocks = []
        for shape in s.shapes:
            if s.shapes.title is not None and shape.shape_id == s.shapes.title.shape_id:
                continue
            if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                paras = [p.text.strip() for p in shape.text_frame.paragraphs if p.text.strip()]
                if paras:
                    blocks.append({"type": "bullets" if len(paras) > 1 else "text", "items": paras})
            elif getattr(shape, "has_table", False) and shape.has_table:
                blocks.append({"type": "table", "rows": [[fmt_cell(c.text) for c in r.cells] for r in shape.table.rows]})
        notes = None
        if s.has_notes_slide and s.notes_slide.notes_text_frame is not None:
            notes = s.notes_slide.notes_text_frame.text.strip() or None
        slides.append({"number": no, "title": title, "blocks": blocks, "notes": notes})
    return slides


def xlsx_sheets(path: Path) -> list[dict]:
    import openpyxl
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    out = []
    try:
        for i, ws in enumerate(wb.worksheets[:MAX_SHEETS], start=1):
            rows, truncated = [], False
            for r in ws.iter_rows(values_only=True):
                if len(rows) >= MAX_ROWS:
                    truncated = True
                    break
                rows.append([fmt_cell(c) for c in r])
            while rows and not any(rows[-1]):
                rows.pop()
            width = max((len(r) for r in rows), default=0)
            out.append({"index": i, "name": ws.title, "rows": [r + [""] * (width - len(r)) for r in rows],
                        "truncated": truncated})
    finally:
        wb.close()
    return out


def csv_sheet(path: Path) -> list[dict]:
    import pandas as pd
    frame = pd.read_csv(path, sep=None, engine="python", dtype=str, keep_default_na=False, nrows=MAX_ROWS + 1,
                        encoding_errors="replace", on_bad_lines="skip")
    rows = [list(map(str, frame.columns))] + [[fmt_cell(v) for v in r] for r in frame.head(MAX_ROWS).itertuples(index=False)]
    return [{"index": 1, "name": path.stem, "rows": rows, "truncated": len(frame) > MAX_ROWS}]
