"""Word, PowerPoint and Excel parsers (OOXML natively, legacy formats via LibreOffice)."""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from app.services.parsers.base import (BaseParser, ParsedDocument, Segment, convert_with_libreoffice, fmt_cell,
                                       looks_like_header, rows_to_text)


class DocxParser(BaseParser):
    extensions = ("docx",)

    def parse(self, path: Path) -> ParsedDocument:
        import docx
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        document = docx.Document(str(path))
        segments: list[Segment] = []
        heading = None
        para_no = 0
        page = 1
        for child in document.element.body.iterchildren():
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "p":
                p = Paragraph(child, document)
                # explicit page breaks give an approximate page number
                if 'w:br w:type="page"' in child.xml or "lastRenderedPageBreak" in child.xml:
                    page += child.xml.count('w:type="page"') + child.xml.count("lastRenderedPageBreak")
                text = p.text.strip()
                if not text:
                    continue
                style = p.style.name if p.style is not None else ""
                if re.match(r"(?i)^(heading\s*\d|title)", style or ""):
                    heading = text
                para_no += 1
                segments.append(Segment(text, page, heading, para_no))
            elif tag == "tbl":
                rows = [[fmt_cell(c.text) for c in r.cells] for r in Table(child, document).rows]
                if rows:
                    header = rows[0] if looks_like_header(rows[0]) else None
                    para_no += 1
                    segments.append(Segment(rows_to_text(header, rows[1:] if header else rows), page, heading,
                                            para_no, {"table": True}))
        props = document.core_properties
        return ParsedDocument(segments, total_pages=page,
                              metadata={k: v for k, v in {"title": props.title, "author": props.author}.items() if v})


class DocParser(BaseParser):
    extensions = ("doc",)

    def parse(self, path: Path) -> ParsedDocument:
        converted = convert_with_libreoffice(path, "docx", self.options.libreoffice_cmd)
        try:
            return DocxParser(self.options).parse(converted)
        finally:
            shutil.rmtree(converted.parent, ignore_errors=True)


class PptxParser(BaseParser):
    extensions = ("pptx",)

    def parse(self, path: Path) -> ParsedDocument:
        from pptx import Presentation

        prs = Presentation(str(path))
        segments: list[Segment] = []

        def texts(shape) -> list[str]:
            out = []
            if getattr(shape, "has_text_frame", False) and shape.has_text_frame and shape.text_frame.text.strip():
                out.append(shape.text_frame.text.strip())
            if getattr(shape, "has_table", False) and shape.has_table:
                rows = [[fmt_cell(c.text) for c in r.cells] for r in shape.table.rows]
                header = rows[0] if rows and looks_like_header(rows[0]) else None
                out.append(rows_to_text(header, rows[1:] if header else rows))
            if getattr(shape, "shape_type", None) == 6:  # group
                for s in shape.shapes:
                    out.extend(texts(s))
            return out

        for no, slide in enumerate(prs.slides, start=1):
            title = None
            if slide.shapes.title is not None and slide.shapes.title.has_text_frame:
                title = slide.shapes.title.text_frame.text.strip() or None
            parts = []
            for shape in slide.shapes:
                parts.extend(texts(shape))
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
                notes = slide.notes_slide.notes_text_frame.text.strip()
                if notes:
                    parts.append(f"Speaker notes: {notes}")
            for i, part in enumerate(parts, start=1):
                segments.append(Segment(part, no, title or f"Slide {no}", i, {"slide_number": no}))
        return ParsedDocument(segments, total_pages=len(prs.slides))


class PptParser(BaseParser):
    extensions = ("ppt",)

    def parse(self, path: Path) -> ParsedDocument:
        converted = convert_with_libreoffice(path, "pptx", self.options.libreoffice_cmd)
        try:
            return PptxParser(self.options).parse(converted)
        finally:
            shutil.rmtree(converted.parent, ignore_errors=True)


class _SheetMixin:
    def sheet_segments(self, sheet_no: int, sheet_name: str, rows) -> list[Segment]:
        segments, block, header, start, n = [], [], None, 1, 0
        per = self.options.rows_per_segment
        for row in rows:
            n += 1
            if header is None and not block and any(row) and looks_like_header(row):
                header, start = row, n + 1
                continue
            if not any(row):
                continue
            block.append(row)
            if len(block) >= per:
                segments.append(Segment(rows_to_text(header, block), sheet_no, sheet_name, len(segments) + 1,
                                        {"sheet_name": sheet_name, "row_start": start, "row_end": n}))
                block, start = [], n + 1
        if block:
            segments.append(Segment(rows_to_text(header, block), sheet_no, sheet_name, len(segments) + 1,
                                    {"sheet_name": sheet_name, "row_start": start, "row_end": n}))
        return segments


class XlsxParser(_SheetMixin, BaseParser):
    extensions = ("xlsx", "xlsm")

    def parse(self, path: Path) -> ParsedDocument:
        import openpyxl
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        segments: list[Segment] = []
        try:
            for i, ws in enumerate(wb.worksheets, start=1):
                rows = ([fmt_cell(c) for c in r] for r in ws.iter_rows(values_only=True))
                segments.extend(self.sheet_segments(i, ws.title, rows))
            sheets = len(wb.worksheets)
        finally:
            wb.close()
        return ParsedDocument(segments, total_pages=sheets)


class XlsParser(_SheetMixin, BaseParser):
    extensions = ("xls",)

    def parse(self, path: Path) -> ParsedDocument:
        import xlrd
        book = xlrd.open_workbook(str(path), on_demand=True)
        segments: list[Segment] = []
        try:
            for i, sh in enumerate(book.sheets(), start=1):
                rows = ([fmt_cell(v) for v in sh.row_values(r)] for r in range(sh.nrows))
                segments.extend(self.sheet_segments(i, sh.name, rows))
            n = book.nsheets
        finally:
            book.release_resources()
        return ParsedDocument(segments, total_pages=n)
