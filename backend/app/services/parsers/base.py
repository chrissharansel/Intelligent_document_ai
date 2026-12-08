"""Parser contract and registry. Add a format by subclassing BaseParser and registering it."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path


class ParserError(Exception):
    pass


class UnsupportedFormatError(ParserError):
    pass


@dataclass
class Segment:
    text: str
    page_number: int | None = None          # page / slide number; sheet index for spreadsheets
    section_heading: str | None = None
    paragraph_number: int | None = None
    metadata: dict = field(default_factory=dict)


@dataclass
class ParsedDocument:
    segments: list[Segment]
    total_pages: int | None = None
    ocr_used: bool = False
    metadata: dict = field(default_factory=dict)

    @property
    def total_chars(self) -> int:
        return sum(len(s.text) for s in self.segments)


@dataclass
class ParserOptions:
    ocr_enabled: bool = True
    ocr_language: str = "eng"
    ocr_dpi: int = 250
    ocr_min_page_chars: int = 30
    tesseract_cmd: str | None = None
    libreoffice_cmd: str = "soffice"
    rows_per_segment: int = 40


class BaseParser(ABC):
    extensions: tuple[str, ...] = ()

    def __init__(self, options: ParserOptions):
        self.options = options

    @abstractmethod
    def parse(self, path: Path) -> ParsedDocument:
        ...


def convert_with_libreoffice(path: Path, target_ext: str, libreoffice_cmd: str = "soffice") -> Path:
    """Convert a legacy Office file (doc/ppt/xls) into a temporary OOXML copy."""
    exe = shutil.which(libreoffice_cmd) or shutil.which("soffice") or shutil.which("libreoffice")
    if not exe:
        raise ParserError(f"LibreOffice is required to read .{path.suffix.lstrip('.')} files (set LIBREOFFICE_CMD)")
    outdir = Path(tempfile.mkdtemp(prefix="idc_conv_"))
    proc = subprocess.run([exe, "--headless", "--convert-to", target_ext, "--outdir", str(outdir), str(path)],
                          capture_output=True, timeout=300)
    out = outdir / f"{path.stem}.{target_ext}"
    if proc.returncode != 0 or not out.exists():
        shutil.rmtree(outdir, ignore_errors=True)
        raise ParserError(f"LibreOffice conversion failed: {proc.stderr.decode(errors='replace')[:300]}")
    return out


def fmt_cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        if value != value:  # NaN
            return ""
        if value.is_integer():
            return str(int(value))
    return str(value).strip()


def looks_like_header(row: list[str]) -> bool:
    filled = [c for c in row if c]
    if not filled or len(filled) < max(1, len(row) // 2):
        return False
    numeric = sum(1 for c in filled if c.replace(".", "", 1).replace("-", "", 1).isdigit())
    return numeric == 0 and len(set(filled)) == len(filled)


def rows_to_text(header: list[str] | None, rows: list[list[str]]) -> str:
    lines = []
    for row in rows:
        if not any(row):
            continue
        if header:
            parts = [f"{h}: {v}" if h else v for h, v in zip(header, row) if v]
            parts += [v for v in row[len(header):] if v]
        else:
            parts = [v for v in row if v]
        lines.append(" | ".join(parts))
    return "\n".join(lines)
