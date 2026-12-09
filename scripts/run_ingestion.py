"""
Run ingestion from the command line (e.g. Windows Task Scheduler / cron) instead of the UI.

    python scripts/run_ingestion.py                       # incremental, all documents
    python scripts/run_ingestion.py --full                # re-check content of every document
    python scripts/run_ingestion.py --department IT --category Operations
    python scripts/run_ingestion.py --document 1234 --force
    python scripts/run_ingestion.py --retry-failed
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.config import get_settings  # noqa: E402
from app.core.container import Container  # noqa: E402
from app.core.logging_config import configure_logging  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true", help="not incremental: compare content hashes of every document")
    ap.add_argument("--force", action="store_true", help="re-process even unchanged documents")
    ap.add_argument("--document-type")
    ap.add_argument("--department")
    ap.add_argument("--category")
    ap.add_argument("--document", action="append", help="source document id (repeatable)")
    ap.add_argument("--retry-failed", action="store_true")
    args = ap.parse_args()

    settings = get_settings()
    configure_logging(settings.log_level, settings.log_dir)
    c = Container(settings)
    c.startup()
    if args.retry_failed:
        kind, scope = "retry_failed", {"force": True}
    elif args.document:
        kind, scope = "document", {"source_document_ids": args.document, "force": args.force,
                                   "incremental": not args.full}
    else:
        kind = "bulk"
        scope = {"document_type": args.document_type, "department": args.department, "category": args.category,
                 "force": args.force, "incremental": not args.full and not args.force}
    job_id = c.ingestion.submit(kind, scope, "cli", run_inline=True)
    job = c.repos.logs.get_job(job_id)
    print(f"Job {job_id}: {job['status']}  total={job['total_documents']} completed={job['succeeded']} "
          f"skipped={job['skipped']} failed={job['failed']}")
    return 1 if job["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
