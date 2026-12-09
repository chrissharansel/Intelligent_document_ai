"""PDF/DOCX/PPTX/XLSX parsing (5-8), OCR, chunking (9), embeddings (10), terminology extraction."""
from pathlib import Path

import numpy as np
import pytest

from app.services.chunking_service import ChunkingService
from app.services.document_parser import DocumentParser, UnsupportedFormatError
from app.services.embedding_service import EmbeddingService
from app.services.parsers.base import Segment
from app.services.terminology_service import extract_abbreviations, initials_confidence
from conftest import has_tesseract, make_settings
from sample_factory import docx_bytes, pdf_bytes, pptx_bytes, scanned_pdf_bytes, xlsx_bytes


@pytest.fixture(scope="module")
def parser():
    return DocumentParser()


def write(tmp_path: Path, name: str, data: bytes) -> Path:
    p = tmp_path / name
    p.write_bytes(data)
    return p


def test_pdf_parsing(parser, tmp_path):
    p = write(tmp_path, "a.pdf", pdf_bytes([("Intro", ["First page text about invoices."]),
                                            ("Second", ["Second page text about receipts."])]))
    doc = parser.parse(p, parser.resolve_extension(p, "pdf", None))
    assert doc.total_pages == 2
    assert {s.page_number for s in doc.segments} == {1, 2}
    assert any("receipts" in s.text and s.page_number == 2 for s in doc.segments)
    assert any(s.section_heading == "Second" for s in doc.segments if s.page_number == 2)


def test_docx_parsing(parser, tmp_path):
    p = write(tmp_path, "a.docx", docx_bytes())
    doc = parser.parse(p, "docx")
    headings = {s.section_heading for s in doc.segments}
    assert {"Overview", "Monitoring steps", "SQL query"} <= headings
    text = "\n".join(s.text for s in doc.segments)
    assert "ess_request_history" in text and "State: RUNNING | Meaning: Job is executing" in text


def test_pptx_parsing(parser, tmp_path):
    p = write(tmp_path, "a.pptx", pptx_bytes())
    doc = parser.parse(p, "pptx")
    assert doc.total_pages == 3
    assert {s.page_number for s in doc.segments} == {1, 2, 3}
    assert doc.segments[0].section_heading == "Retrieval Augmented Generation"


def test_xlsx_parsing(parser, tmp_path):
    p = write(tmp_path, "a.xlsx", xlsx_bytes())
    doc = parser.parse(p, "xlsx")
    budget = [s for s in doc.segments if s.section_heading == "Budget"]
    assert "Cost Centre: CC-200 | Description: Freight and shipping charges | Amount: 48200" in budget[0].text


def test_content_beats_wrong_extension(parser, tmp_path):
    p = write(tmp_path, "mislabelled.txt", pdf_bytes([("X", ["hello world"])]))
    assert parser.resolve_extension(p, "txt", None) == "pdf"
    p2 = write(tmp_path, "blob", b"\x00\x01\x02\xff" * 50)
    with pytest.raises(UnsupportedFormatError):
        parser.resolve_extension(p2, None, None)


@pytest.mark.skipif(not has_tesseract(), reason="Tesseract not installed")
def test_ocr_scanned_pdf(parser, tmp_path):
    p = write(tmp_path, "scan.pdf", scanned_pdf_bytes(["Scanned purchase order", "Total amount due"]))
    doc = parser.parse(p, "pdf")
    assert doc.ocr_used
    assert "purchase" in " ".join(s.text for s in doc.segments).lower()


# ----------------------------------------------------------------------------- chunking
SENT = " ".join(f"Sentence {i} explains warehouse topic {i % 5}." for i in range(120))


def test_chunk_sizes_and_overlap():
    ch = ChunkingService(400, 80, 10)
    rows = list(ch.chunk([Segment(SENT, 1, "Intro", 1)]))
    assert len(rows) > 5
    assert all(r["character_count"] <= 400 for r in rows)
    for a, b in zip(rows, rows[1:]):
        first_sentence = b["chunk_text"].split(". ")[0]
        assert first_sentence in a["chunk_text"]           # overlap carried as whole sentences
    assert all(r["token_count"] > 0 and r["chunk_hash"] for r in rows)


def test_chunks_never_cross_pages_and_keep_metadata():
    segs = [Segment("Page one paragraph. " * 5, 1, "Alpha", 1), Segment("Page two paragraph. " * 5, 2, "Beta", 1)]
    rows = list(ChunkingService(400, 60, 10).chunk(segs))
    assert [r["page_number"] for r in rows] == [1, 2]
    assert rows[0]["section_heading"] == "Alpha" and rows[1]["section_heading"] == "Beta"


def test_no_duplicate_or_empty_chunks():
    segs = [Segment("Same text repeated here.", 1, None, i) for i in range(1, 5)] + [Segment("   ", 1, None, 9)]
    rows = list(ChunkingService(100, 0, 5).chunk([Segment("Same text repeated here.", p, None, 1) for p in (1, 2)] + segs))
    assert len({r["chunk_hash"] for r in rows}) == len(rows)
    assert all(r["chunk_text"].strip() for r in rows)


def test_invalid_chunk_settings():
    with pytest.raises(ValueError):
        ChunkingService(800, 500)


# ----------------------------------------------------------------------------- embeddings
def test_embedding_generation_dimensions(tmp_path):
    svc = EmbeddingService(make_settings(tmp_path, tmp_path / "x.db"))
    v = svc.embed(["Application Programming Interface", "Purchase order approval"])
    assert v.shape == (2, 384) and v.dtype == np.float32
    assert np.allclose(np.linalg.norm(v, axis=1), 1.0)
    assert np.allclose(svc.embed_query("Purchase order approval"), v[1])


def test_sentence_transformers_model_if_available(tmp_path):
    """Runs the real local model (all-MiniLM-L6-v2) when it is installed and cached."""
    pytest.importorskip("sentence_transformers")
    svc = EmbeddingService(make_settings(tmp_path, tmp_path / "x.db", embedding_provider="sentence_transformers",
                                         embedding_model="sentence-transformers/all-MiniLM-L6-v2"))
    try:
        v = svc.embed(["long running scheduled jobs", "jobs taking too much time", "refund policy"])
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"model not available offline: {exc}")
    assert v.shape == (3, 384)
    assert v[0] @ v[1] > v[0] @ v[2]


# ----------------------------------------------------------------------------- abbreviation extraction
@pytest.mark.parametrize("text,acr,exp", [
    ("The Enterprise Scheduler Service (ESS) runs jobs.", "ESS", "Enterprise Scheduler Service"),
    ("We call the API (Application Programming Interface) daily.", "API", "Application Programming Interface"),
    ("Use Optical Character Recognition (OCR) for scans.", "OCR", "Optical Character Recognition"),
    ("KPI stands for Key Performance Indicator in this report.", "KPI", "Key Performance Indicator"),
    ("Each Bill of Materials (BOM) lists components.", "BOM", "Bill of Materials"),
])
def test_extract_abbreviations(text, acr, exp):
    found = {(f["acronym"], f["expansion"]) for f in extract_abbreviations(text)}
    assert (acr, exp) in found


def test_no_false_abbreviation():
    assert extract_abbreviations("Please see the attached file (Final version) for details.") == []
    assert initials_confidence("ESS", "Purchase Order Approval") == 0.0
