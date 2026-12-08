"""
Builds realistic sample documents and a SQLite "source repository" shaped like the
`generic` mapping profile (DOCUMENT_REPOSITORY table with a BLOB column).

    python tests/sample_factory.py ./sample_source.db     # create a demo source DB
"""
from __future__ import annotations

import io
import sqlite3
import sys
from datetime import datetime
from pathlib import Path


def pdf_bytes(pages: list[tuple[str, list[str]]]) -> bytes:
    import pymupdf
    doc = pymupdf.open()
    for title, paras in pages:
        page = doc.new_page()
        page.insert_text((72, 80), title, fontsize=18)
        y = 120
        for p in paras:
            rect = pymupdf.Rect(72, y, 540, y + 120)
            page.insert_textbox(rect, p, fontsize=11)
            y += 130
    out = doc.tobytes()
    doc.close()
    return out


def scanned_pdf_bytes(lines: list[str]) -> bytes:
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", (1700, 1000), "white")
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 44)
    except OSError:
        font = ImageFont.load_default()
    for i, line in enumerate(lines):
        d.text((60, 60 + i * 80), line, fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, "PDF", resolution=150)
    return buf.getvalue()


def docx_bytes() -> bytes:
    import docx
    d = docx.Document()
    d.add_heading("Scheduled Job Monitoring Guide", 0)
    d.add_heading("Overview", level=1)
    d.add_paragraph("The Enterprise Scheduler Service (ESS) runs scheduled processes in Oracle Fusion. "
                    "This guide explains how to monitor long-running scheduled jobs and what to do when they stall.")
    d.add_heading("Monitoring steps", level=1)
    for step in ("Open the Scheduled Processes work area.",
                 "Filter requests by status Running and sort by elapsed time.",
                 "Compare the elapsed time with the average run time of the job.",
                 "Cancel or escalate jobs that exceed the agreed threshold."):
        d.add_paragraph(step, style="List Number")
    d.add_heading("SQL query", level=1)
    d.add_paragraph("Use the following SQL query to list long-running requests: "
                    "SELECT request_id, name, elapsed_minutes FROM ess_request_history WHERE state = 'RUNNING' "
                    "AND elapsed_minutes > 60 ORDER BY elapsed_minutes DESC;")
    t = d.add_table(rows=3, cols=2)
    for r, (a, b) in enumerate([("State", "Meaning"), ("RUNNING", "Job is executing"), ("ERROR", "Job failed")]):
        t.cell(r, 0).text, t.cell(r, 1).text = a, b
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def pptx_bytes() -> bytes:
    from pptx import Presentation
    prs = Presentation()
    for title, body in [("Retrieval Augmented Generation", "Grounds large language model answers in retrieved document chunks."),
                        ("Architecture", "Embeddings are stored in Oracle and searched with cosine similarity."),
                        ("Benefits", "Answers include citations and page references.")]:
        s = prs.slides.add_slide(prs.slide_layouts[1])
        s.shapes.title.text = title
        s.placeholders[1].text = body
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def xlsx_bytes() -> bytes:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Budget"
    ws.append(["Cost Centre", "Description", "Amount"])
    ws.append(["CC-100", "Warehouse forklift maintenance", 12500])
    ws.append(["CC-200", "Freight and shipping charges", 48200])
    wb.create_sheet("Owners").append(["Owner", "Region"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


SAMPLES = [
    # id, name, title, description, type, dept, category, bytes-factory
    (1, "api_integration_guide.pdf", "Supplier Integration Guide", "How suppliers connect to our systems",
     "Guide", "IT", "Integration",
     lambda: pdf_bytes([("Supplier Integration", [
         "This guide describes the Application Programming Interface used for supplier integration. "
         "Each request must include an authentication token and a JSON payload.",
         "Rate limits apply per supplier. Errors are returned with standard HTTP status codes."]),
         ("Error handling", ["Retry failed calls with exponential backoff. Contact support after three failures."])])),
    (2, "ess_job_monitoring.docx", "Scheduled Job Monitoring Guide", "Operations runbook for scheduled jobs",
     "Runbook", "IT", "Operations", docx_bytes),
    (3, "grounded_answers.pptx", "Grounded AI Answers", "Introduction to grounded AI answers", "Presentation", "IT",
     "AI", pptx_bytes),
    (4, "oracle_admin_notes.txt", "Oracle Database Administration Notes", "DBA notes", "Notes", "IT", "Database",
     lambda: ("ORACLE DATABASE ADMINISTRATION\n\nThe Oracle Database stores application data in tablespaces. "
              "Monitor tablespace growth weekly and add datafiles before usage exceeds eighty five percent.\n\n"
              "BACKUPS:\n\nRMAN backups run nightly. Verify the backup logs every morning.").encode()),
    (5, "budget_2026.xlsx", "Operations Budget 2026", "Cost centre budget", "Spreadsheet", "Finance", "Budget",
     xlsx_bytes),
    (6, "purchase_orders.csv", "Open Purchase Orders", "Export of open orders", "Export", "Finance", "Purchasing",
     lambda: b"po_number,supplier,amount,status\nPO-1001,Acme Plastics,2500,Open\nPO-1002,Globex Steel,9800,Approved\n"),
    (7, "returns_policy.html", "Returns Policy", "Customer returns policy", "Policy", "Sales", "Policy",
     lambda: b"<html><head><title>Returns Policy</title><script>alert(1)</script></head><body>"
             b"<h1>Returns Policy</h1><p>Customers may return items within thirty days with the receipt.</p>"
             b"<h2>Refunds</h2><p>Refunds are issued to the original payment method.</p></body></html>"),
    (8, "ocr_engine_notes.txt", "Scanning Notes", "Notes about the scanning engine", "Notes", "IT", "Scanning",
     lambda: b"SCANNING\n\nThe OCR engine converts scanned invoices into text before indexing. "
             b"Accuracy improves at 300 dpi."),
    (9, "api_integration_guide_copy.pdf", "Supplier Integration Guide (copy)", "Duplicate upload", "Guide", "IT",
     "Integration", None),   # same bytes as #1 -> duplicate
    (10, "broken_file.docx", "Broken Upload", "Corrupt file", "Guide", "HR", "Policies",
     lambda: b"PK\x03\x04 this is not a real docx"),
]


def build_source_db(path: Path, include_scanned: bool = True) -> dict[int, bytes]:
    if path.exists():
        path.unlink()
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE DOCUMENT_REPOSITORY (
        DOCUMENT_ID INTEGER PRIMARY KEY, DOCUMENT_NAME TEXT, DOCUMENT_TITLE TEXT, DOCUMENT_DESCRIPTION TEXT,
        DOCUMENT_TYPE TEXT, FILE_EXTENSION TEXT, MIME_TYPE TEXT, FILE_SIZE INTEGER, FILE_LOCATION TEXT,
        UPLOADED_DATE TIMESTAMP, LAST_MODIFIED_DATE TIMESTAMP, DEPARTMENT TEXT, CATEGORY TEXT, VERSION_LABEL TEXT,
        DOCUMENT_BLOB BLOB)""")
    blobs: dict[int, bytes] = {}
    rows = list(SAMPLES)
    if include_scanned:
        rows.append((11, "scanned_warranty.pdf", "Warranty Certificate", "Scanned paper certificate", "Certificate",
                     "Sales", "Warranty", lambda: scanned_pdf_bytes(["Warranty certificate", "The pump assembly is",
                                                                     "covered for twenty four months."])))
    for doc_id, name, title, desc, typ, dept, cat, factory in rows:
        data = blobs[1] if factory is None else factory()
        blobs[doc_id] = data
        ts = datetime(2026, 11, 1, 9, 0, 0).isoformat(sep=" ")
        con.execute("INSERT INTO DOCUMENT_REPOSITORY VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (doc_id, name, title, desc, typ, name.rsplit(".", 1)[-1], None, len(data), f"/repo/{name}",
                     ts, ts, dept, cat, "1.0", data))
    con.commit()
    con.close()
    return blobs


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "sample_source.db")
    build_source_db(target)
    print(f"Sample source repository written to {target.resolve()}")
