"""PDF text extraction with PyMuPDF; scanned pages are OCR'd with Tesseract."""
from __future__ import annotations

import io
import logging
import statistics
from pathlib import Path

from app.services.parsers.base import BaseParser, ParsedDocument, ParserError, Segment

log = logging.getLogger(__name__)


class PdfParser(BaseParser):
    extensions = ("pdf",)

    def _ocr_page(self, page) -> str:
        if not self.options.ocr_enabled:
            return ""
        try:
            import pytesseract
            from PIL import Image
        except ImportError:
            log.warning("pytesseract/Pillow not installed: OCR skipped")
            return ""
        if self.options.tesseract_cmd:
            pytesseract.pytesseract.tesseract_cmd = self.options.tesseract_cmd
        pix = page.get_pixmap(dpi=self.options.ocr_dpi)
        img = Image.open(io.BytesIO(pix.tobytes("png")))
        try:
            return pytesseract.image_to_string(img, lang=self.options.ocr_language)
        except pytesseract.TesseractNotFoundError:
            log.warning("Tesseract binary not found: OCR skipped (set TESSERACT_CMD)")
            return ""

    def parse(self, path: Path) -> ParsedDocument:
        import pymupdf

        try:
            doc = pymupdf.open(str(path))
        except Exception as exc:  # noqa: BLE001
            raise ParserError(f"Cannot open PDF: {exc}") from exc
        if doc.needs_pass:
            raise ParserError("PDF is password protected")

        # body font size from a sample of pages, used to spot headings
        sizes = []
        for page in doc.pages(0, min(len(doc), 5)):
            for b in page.get_text("dict").get("blocks", []):
                for line in b.get("lines", []):
                    for span in line.get("spans", []):
                        if span.get("text", "").strip():
                            sizes.append(round(span["size"], 1))
        body = statistics.median(sizes) if sizes else 10.0

        segments: list[Segment] = []
        ocr_used = False
        heading = None
        for pno, page in enumerate(doc, start=1):
            blocks = page.get_text("dict").get("blocks", [])
            page_chars = 0
            para = 0
            for b in blocks:
                lines = b.get("lines", [])
                if not lines:
                    continue
                text_lines, max_size, bold = [], 0.0, True
                for line in lines:
                    t = "".join(s.get("text", "") for s in line.get("spans", []))
                    if t.strip():
                        text_lines.append(t)
                        for s in line.get("spans", []):
                            max_size = max(max_size, s.get("size", 0))
                            bold = bold and bool(s.get("flags", 0) & 16)
                text = "\n".join(text_lines).strip()
                if not text:
                    continue
                page_chars += len(text)
                is_heading = (len(text) < 150 and "\n" not in text and
                              (max_size >= body * 1.18 or (bold and max_size >= body and len(text) < 90)))
                if is_heading:
                    heading = text
                para += 1
                segments.append(Segment(text=text, page_number=pno, section_heading=heading, paragraph_number=para))
            if page_chars < self.options.ocr_min_page_chars:
                ocr_text = self._ocr_page(page).strip()
                if len(ocr_text) > page_chars:
                    segments = [s for s in segments if s.page_number != pno]
                    ocr_used = True
                    for i, block in enumerate([p for p in ocr_text.split("\n\n") if p.strip()], start=1):
                        segments.append(Segment(text=block, page_number=pno, section_heading=heading,
                                                paragraph_number=i, metadata={"ocr": True}))
        meta = {k: v for k, v in (doc.metadata or {}).items() if v and k in ("title", "author", "subject")}
        total = len(doc)
        doc.close()
        return ParsedDocument(segments=segments, total_pages=total, ocr_used=ocr_used, metadata=meta)
