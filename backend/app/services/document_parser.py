"""File-type detection and dispatch to the format parsers."""
from __future__ import annotations

import zipfile
from pathlib import Path

from app.core.config import Settings
from app.services.parsers.base import (BaseParser, ParsedDocument, ParserOptions, Segment,  # noqa: F401
                                       UnsupportedFormatError)
from app.services.parsers.office_parsers import (DocParser, DocxParser, PptParser, PptxParser, XlsParser,
                                                 XlsxParser)
from app.services.parsers.pdf_parser import PdfParser
from app.services.parsers.text_parsers import CsvParser, HtmlParser, TxtParser

PARSER_CLASSES: list[type[BaseParser]] = [PdfParser, DocxParser, DocParser, PptxParser, PptParser, XlsxParser,
                                          XlsParser, TxtParser, CsvParser, HtmlParser]

MIME_TO_EXT = {
    "application/pdf": "pdf", "application/msword": "doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.ms-powerpoint": "ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.ms-excel": "xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "text/plain": "txt", "text/csv": "csv", "text/html": "html",
}
EXT_TO_MIME = {v: k for k, v in MIME_TO_EXT.items()}


def sniff_extension(path: Path) -> str | None:
    """Detect the real format from the leading bytes."""
    with open(path, "rb") as fh:
        head = fh.read(2048)
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(path) as zf:
                names = set(zf.namelist())
        except zipfile.BadZipFile:
            return None
        if "word/document.xml" in names:
            return "docx"
        if "ppt/presentation.xml" in names:
            return "pptx"
        if "xl/workbook.xml" in names:
            return "xlsx"
        return None
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "ole"   # legacy Office; the declared extension decides doc/xls/ppt
    low = head.lstrip().lower()
    if low.startswith((b"<!doctype html", b"<html")):
        return "html"
    try:
        head.decode("utf-8")
        return "txt"
    except UnicodeDecodeError:
        return None


class DocumentParser:
    def __init__(self, settings: Settings | None = None, options: ParserOptions | None = None):
        if options is None and settings is not None:
            options = ParserOptions(ocr_enabled=settings.ocr_enabled, ocr_language=settings.ocr_language,
                                    ocr_dpi=settings.ocr_dpi, ocr_min_page_chars=settings.ocr_min_page_chars,
                                    tesseract_cmd=settings.tesseract_cmd, libreoffice_cmd=settings.libreoffice_cmd)
        self.options = options or ParserOptions()
        self._by_ext: dict[str, BaseParser] = {}
        for cls in PARSER_CLASSES:
            self.register(cls(self.options))

    def register(self, parser: BaseParser) -> None:
        for ext in parser.extensions:
            self._by_ext[ext] = parser

    @property
    def supported_extensions(self) -> list[str]:
        return sorted(self._by_ext)

    def resolve_extension(self, path: Path, declared_ext: str | None, mime_type: str | None) -> str:
        declared = (declared_ext or "").lower().lstrip(".") or None
        if not declared and mime_type:
            declared = MIME_TO_EXT.get(mime_type.split(";")[0].strip().lower())
        sniffed = sniff_extension(path)
        if sniffed == "ole":
            if declared in ("doc", "xls", "ppt"):
                return declared
            raise UnsupportedFormatError("Legacy Office file without a doc/xls/ppt extension")
        if sniffed in ("pdf", "docx", "pptx", "xlsx"):
            return sniffed           # content wins over a wrong extension
        if declared in self._by_ext:
            return declared
        if sniffed in self._by_ext:
            return sniffed
        raise UnsupportedFormatError(f"Unsupported file type: {declared or sniffed or 'unknown'}")

    def parse(self, path: Path, extension: str) -> ParsedDocument:
        parser = self._by_ext.get(extension)
        if parser is None:
            raise UnsupportedFormatError(f"No parser for .{extension}")
        return parser.parse(path)
