"""
Ingestion engine: source DB (read-only) -> destination DB.

Per document
  metadata -> skip check (incremental: unchanged modified date) -> stream BLOB to a
  temp file while hashing (bounded memory) -> duplicate / unchanged-content check
  -> detect type -> extract -> clean -> abbreviations -> chunk -> embed (batched)
  -> one transaction replacing chunks, embeddings and auto terms.

Every stage is written to INGESTION_LOGS; documents carry ingestion_status
(PENDING/PROCESSING/COMPLETED/FAILED/SKIPPED) and processing_status (current stage).
Jobs run one at a time on a background worker thread.
"""
from __future__ import annotations

import hashlib
import logging
import os
import queue
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from app.core.config import Settings
from app.core.exceptions import IngestionBusyError, NotFoundError
from app.database.source_db import SourceDatabase, SourceDocument
from app.models.tables import local_now
from app.repositories.document_repository import DocumentRepository
from app.repositories.misc_repositories import IngestionLogRepository
from app.services.chunking_service import ChunkingService
from app.services.document_parser import EXT_TO_MIME, DocumentParser
from app.services.embedding_service import EmbeddingService
from app.services.terminology_service import TerminologyService

log = logging.getLogger(__name__)


@dataclass
class DocResult:
    source_document_id: str
    status: str                 # COMPLETED | SKIPPED | FAILED
    document_id: int | None = None
    chunks: int = 0
    message: str = ""


class IngestionService:
    def __init__(self, settings: Settings, source: SourceDatabase, docs: DocumentRepository,
                 logs: IngestionLogRepository, parser: DocumentParser, chunker: ChunkingService,
                 embedder: EmbeddingService, terminology: TerminologyService, on_change=None, uvs=None,
                 source_count_cache_seconds: float = 120.0):
        self.settings = settings
        self.source = source
        self.docs = docs
        self.logs = logs
        self.parser = parser
        self.chunker = chunker
        self.embedder = embedder
        self.terms = terminology
        self.uvs = uvs
        from app.core.perf import TTLCache
        self._source_count = TTLCache("source-count", source_count_cache_seconds, max_entries=4)
        self.on_change = on_change or (lambda: None)
        self._queue: queue.Queue = queue.Queue()
        self._worker: threading.Thread | None = None
        self._current_job: int | None = None
        self._cancel = threading.Event()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ job control
    def _ensure_worker(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._run_worker, name="ingestion-worker", daemon=True)
            self._worker.start()

    def _run_worker(self) -> None:
        while True:
            job_id, kind, scope = self._queue.get()
            try:
                self._run_job(job_id, kind, scope)
            except Exception as exc:  # noqa: BLE001
                log.exception("Ingestion job %s crashed", job_id)
                self.logs.update_job(job_id, status="FAILED", error_message=str(exc)[:4000], completed_at=local_now())
            finally:
                self._current_job = None
                self._queue.task_done()

    @property
    def busy(self) -> bool:
        return self._current_job is not None or not self._queue.empty()

    def submit(self, kind: str, scope: dict, started_by: str | None, run_inline: bool = False) -> int:
        with self._lock:
            if self.busy and not run_inline:
                raise IngestionBusyError(f"Ingestion job {self._current_job} is already running")
            job_id = self.logs.create_job(kind, scope, started_by)
            if run_inline:
                self._run_job(job_id, kind, scope)
            else:
                self._ensure_worker()
                self._current_job = job_id
                self._queue.put((job_id, kind, scope))
        return job_id

    def cancel(self) -> bool:
        if self._current_job is None:
            return False
        self._cancel.set()
        return True

    def _targets(self, kind: str, scope: dict):
        filters = {k: scope.get(k) for k in ("document_type", "department", "category") if scope.get(k)}
        if kind in ("document", "retry"):
            ids = scope.get("source_document_ids") or []
            return len(ids), (self.source.get_document(i) for i in ids)
        if kind == "retry_failed":
            failed = [d["source_document_id"] for d in self.docs.failed(limit=10000)]
            return len(failed), (self.source.get_document(i) for i in failed)
        # full scans read metadata only; unchanged documents are skipped per document without fetching BLOBs
        total = self.source.count_documents(filters)
        return total, self.source.iter_documents(filters, self.settings.ingestion_page_size)

    def _run_job(self, job_id: int, kind: str, scope: dict) -> None:
        self._cancel.clear()
        self._current_job = job_id
        try:
            total, targets = self._targets(kind, scope)
        except NotFoundError as exc:
            self.logs.update_job(job_id, status="FAILED", error_message=exc.message, completed_at=local_now())
            return
        self.logs.update_job(job_id, status="RUNNING", total_documents=total)
        counts = {"COMPLETED": 0, "SKIPPED": 0, "FAILED": 0}
        processed = 0
        force = bool(scope.get("force")) or kind == "retry"
        incremental = bool(scope.get("incremental", True))
        for src in targets:
            if self._cancel.is_set():
                self.logs.update_job(job_id, status="CANCELLED", completed_at=local_now())
                return
            self.logs.update_job(job_id, current_document=src.document_name[:500])
            res = self.ingest_document(src, force=force, incremental=incremental, job_id=job_id)
            counts[res.status] = counts.get(res.status, 0) + 1
            processed += 1
            self.logs.update_job(job_id, processed_documents=processed, succeeded=counts["COMPLETED"],
                                 failed=counts["FAILED"], skipped=counts["SKIPPED"])
        self.logs.update_job(job_id, status="COMPLETED", current_document=None, completed_at=local_now(),
                             total_documents=max(total, processed))
        self.on_change()

    # ------------------------------------------------------------------ one document
    def _stage(self, stage: str, src: SourceDocument, doc_id: int | None, job_id: int | None):
        log_id = self.logs.start(stage, src.source_document_id, doc_id, job_id)
        if doc_id:
            self.docs.update(doc_id, processing_status=stage)
        return log_id

    def _metadata_values(self, src: SourceDocument) -> dict:
        return {
            "source_document_id": src.source_document_id, "source_key": f"{self.source.mapping.profile}:{src.source_document_id}",
            "document_name": src.document_name[:500], "document_title": (src.document_title or None) and src.document_title[:1000],
            "document_description": (src.document_description or None) and str(src.document_description)[:4000],
            "document_type": src.document_type, "file_extension": src.file_extension,
            "mime_type": src.mime_type or EXT_TO_MIME.get(src.file_extension or ""), "source_location": src.source_location,
            "department": src.department, "category": src.category, "version": src.version,
            "source_modified_date": src.last_modified_date,
        }

    def _download_to_temp(self, src: SourceDocument) -> tuple[Path, str, int]:
        limit = self.settings.max_file_size_mb * 1024 * 1024
        suffix = f".{src.file_extension}" if src.file_extension else ""
        fd, name = tempfile.mkstemp(prefix="idc_src_", suffix=suffix)
        salt = b""
        if self.source.mapping.profile == "pms_reusable_components" and src.extra.get("component_id") is not None:
            salt = f"COMP:{src.extra['component_id']}:".encode("utf-8")
        h = hashlib.sha256(salt)
        size = 0
        try:
            with os.fdopen(fd, "wb") as fh:
                for part in self.source.stream_blob(src.source_document_id):
                    size += len(part)
                    if size > limit:
                        raise ValueError(f"File larger than MAX_FILE_SIZE_MB={self.settings.max_file_size_mb}")
                    h.update(part)
                    fh.write(part)
        except Exception:
            Path(name).unlink(missing_ok=True)
            raise
        return Path(name), h.hexdigest(), size

    def ingest_document(self, src: SourceDocument, force: bool = False, incremental: bool = True,
                        job_id: int | None = None) -> DocResult:
        sid = src.source_document_id
        existing = self.docs.get_by_source_id(sid)
        model = self.embedder.model_name

        # incremental: nothing changed at the source since the last successful run
        if (existing and not force and incremental and existing["ingestion_status"] in ("COMPLETED", "SKIPPED")
                and existing.get("embedding_model") in (model, None)
                and (self.uvs is None or existing.get("uvs_doc_id") is not None)
                and src.last_modified_date is not None and existing.get("source_modified_date") is not None
                and src.last_modified_date <= existing["source_modified_date"]):
            lid = self.logs.start("CHECK", sid, existing["document_id"], job_id)
            self.logs.finish(lid, "SKIPPED", "Unchanged since last ingestion (modified date)")
            return DocResult(sid, "SKIPPED", existing["document_id"], existing["total_chunks"], "unchanged")

        values = self._metadata_values(src)
        values.update(ingestion_status="PROCESSING", processing_status="FETCHING", error_message=None)
        if existing and existing["ingestion_status"] == "FAILED":
            values["retry_count"] = (existing.get("retry_count") or 0) + 1
        doc_id = self.docs.upsert_from_source(values)
        stage_log = self._stage("FETCH", src, doc_id, job_id)
        lid = stage_log
        tmp: Path | None = None
        uvs_doc_id: int | None = None
        uvs_write_mode: str | None = None
        t0 = time.time()
        try:
            tmp, content_hash, size = self._download_to_temp(src)
            self.logs.finish(stage_log, "COMPLETED")

            # The shared UVS store performs hash-based reuse. No local chunk/vector copy is created.
            # The SQLite-only test backend retains the original local-store duplicate checks.
            if self.uvs is None:
                if (existing and not force and existing.get("content_hash") == content_hash
                        and existing.get("ingestion_status") in ("COMPLETED", "SKIPPED")
                        and existing.get("embedding_model") == model and existing.get("total_chunks")):
                    self.docs.update(doc_id, ingestion_status="COMPLETED", processing_status="UNCHANGED",
                                     file_size=size, last_ingested_date=local_now())
                    lid = self.logs.start("CHECK", sid, doc_id, job_id)
                    self.logs.finish(lid, "SKIPPED", "Content hash unchanged")
                    return DocResult(sid, "SKIPPED", doc_id, existing["total_chunks"], "content unchanged")
                dup = self.docs.find_completed_by_hash(content_hash, sid) if not force else None
                if dup:
                    meta_dup = dict((existing or {}).get("metadata") or {})
                    meta_dup.update(src.extra, duplicate_of=dup["document_id"])
                    self.docs.update(doc_id, ingestion_status="SKIPPED", processing_status="DUPLICATE",
                                     content_hash=content_hash, file_size=size, metadata=meta_dup,
                                     error_message=f"Duplicate of document {dup['document_id']} ({dup['document_name']})")
                    lid = self.logs.start("CHECK", sid, doc_id, job_id)
                    self.logs.finish(lid, "SKIPPED", f"Duplicate content of document {dup['document_id']}")
                    return DocResult(sid, "SKIPPED", doc_id, 0, f"duplicate of {dup['document_id']}")

            lid = self._stage("EXTRACT", src, doc_id, job_id)
            ext = self.parser.resolve_extension(tmp, src.file_extension, src.mime_type)
            parsed = self.parser.parse(tmp, ext)
            if not parsed.segments:
                raise ValueError("No extractable text" + ("" if self.settings.ocr_enabled else " (OCR disabled)"))
            self.logs.finish(lid, "COMPLETED")

            lid = self._stage("TERMS", src, doc_id, job_id)
            full_text = "\n".join(s.text for s in parsed.segments)
            auto_terms = self.terms.extract_document_terms(full_text)
            self.logs.finish(lid, "COMPLETED")

            lid = self._stage("EMBED", src, doc_id, job_id)
            meta = dict(src.extra)
            meta.update({k: v for k, v in parsed.metadata.items() if v}, total_chars=parsed.total_chars,
                        chunk_size=self.chunker.size, chunk_overlap=self.chunker.overlap)
            revision = (existing.get("revision") or 0) + (1 if existing and existing.get("content_hash") != content_hash else 0) \
                if existing else 1
            doc_values = {"ingestion_status": "COMPLETED", "processing_status": "STORED", "content_hash": content_hash,
                          "file_size": size, "file_extension": ext, "total_pages": parsed.total_pages,
                          "ocr_used": "Y" if parsed.ocr_used else "N", "metadata": meta, "revision": revision,
                          "last_ingested_date": local_now(), "error_message": None}
            if not values.get("mime_type"):
                doc_values["mime_type"] = EXT_TO_MIME.get(ext)
            if self.uvs is None:
                if self.settings.vector_db_type.lower() != "sqlite":
                    raise RuntimeError("Universal Vector Store is not configured; refusing a second Oracle embedding store")
                # SQLite-only test/development fallback.
                total = self.docs.replace_content(doc_id, self._batches(parsed.segments), model, auto_terms, doc_values)
                if total == 0:
                    raise ValueError("Text was extracted but produced no chunks")
                self.logs.finish(lid, "COMPLETED", document_id=doc_id)
                self.terms.invalidate()
                self.on_change()
                return DocResult(sid, "COMPLETED", doc_id, total)
            uvs_meta = {
                **meta,
                "source_document_id": sid,
                "source_mapping_profile": self.source.mapping.profile,
                "document_title": src.document_title,
                "document_description": src.document_description,
                "document_type": src.document_type,
                "department": src.department,
                "category": src.category,
                "source_modified_date": src.last_modified_date.isoformat() if src.last_modified_date else None,
            }
            if self.source.mapping.profile == "pms_reusable_components":
                uvs_source_key = f"COMPONENT_DET:{sid}"
            else:
                uvs_source_key = f"IDC_SOURCE:{self.source.mapping.profile}:{sid}"
            uvs_doc_id, reused, reembed_existing = self.uvs.prepare_document(
                source_key=uvs_source_key, file_name=src.document_name,
                file_path=src.source_location, file_type=ext, mime_type=src.mime_type or EXT_TO_MIME.get(ext),
                file_size=size, content_hash=content_hash, metadata=uvs_meta, expected_model=model,
                source_type=("COMPONENT_ATTACHMENT" if self.source.mapping.profile == "pms_reusable_components"
                             else "FILE"),
                component_id=(int(src.extra["component_id"]) if src.extra.get("component_id") is not None else None),
                component_detail_id=(int(sid) if self.source.mapping.profile == "pms_reusable_components"
                                     and str(sid).isdigit() else None))
            if reused:
                info = self.uvs.get_document_info(uvs_doc_id, model) or {}
                total = int(info.get("chunk_count") or 0)
                dimension = int(info.get("embedding_dimension") or self.settings.embedding_dimension)
                model = info.get("embedding_model") or model
                log.info("Reusing existing Universal Vector Store document %s for source %s", uvs_doc_id, sid)
            elif reembed_existing:
                uvs_write_mode = "additional_model"
                total, dimension = self.uvs.add_model_embeddings(uvs_doc_id, model, self.embedder,
                                                                  self.embedder.batch_size)
                uvs_write_mode = None
                log.info("Added model '%s' to existing UVS chunks for source %s", model, sid)
            else:
                uvs_write_mode = "content"
                total, dimension = self.uvs.write_content(
                    uvs_doc_id, self._batches(parsed.segments), model, parsed.total_chars, parsed.ocr_used, uvs_meta)
                uvs_write_mode = None
            if total == 0:
                raise ValueError("No chunks are available in the Universal Vector Store for this document")
            self.docs.complete_from_uvs(doc_id, uvs_doc_id, auto_terms, doc_values, total, model, dimension)
            self.logs.finish(lid, "COMPLETED", document_id=doc_id)
            self.terms.invalidate()
            self.on_change()
            log.info("Ingested %s (%s): %d chunks, %d terms in %.1fs", src.document_name, sid, total,
                     len(auto_terms), time.time() - t0)
            return DocResult(sid, "COMPLETED", doc_id, total)
        except Exception as exc:  # noqa: BLE001
            msg = f"{type(exc).__name__}: {exc}"
            if tmp is not None:
                msg = msg.replace(str(tmp), src.document_name)      # never expose server temp paths
            log.warning("Ingestion failed for %s: %s", sid, msg)
            self.logs.finish(lid, "FAILED", msg)                     # close the stage that failed
            self.docs.update(doc_id, ingestion_status="FAILED", processing_status="ERROR", error_message=msg)
            if uvs_doc_id is not None and self.uvs is not None and uvs_write_mode:
                try:
                    if uvs_write_mode == "additional_model":
                        self.uvs.restore_completed(uvs_doc_id)
                    else:
                        self.uvs.mark_failed(uvs_doc_id, msg)
                except Exception:
                    log.exception("Could not restore shared vector-store document status")
            lid = self.logs.start("ERROR", sid, doc_id, job_id)
            self.logs.finish(lid, "FAILED", msg)
            return DocResult(sid, "FAILED", doc_id, 0, msg)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)

    def _batches(self, segments):
        window = []
        size = max(16, self.embedder.batch_size * 4)
        for row in self.chunker.chunk(segments):
            window.append(row)
            if len(window) >= size:
                yield window, self.embedder.embed([r["chunk_text"] for r in window])
                window = []
        if window:
            yield window, self.embedder.embed([r["chunk_text"] for r in window])

    # ------------------------------------------------------------------ convenience
    def ingest_by_source_id(self, source_document_id: str, force: bool = False) -> DocResult:
        return self.ingest_document(self.source.get_document(source_document_id), force=force, incremental=False)

    def source_total(self) -> tuple[int | None, str | None]:
        """Source document count (read-only COUNT), cached briefly: it rarely changes between polls."""
        try:
            return self._source_count.get_or_compute("all", self.source.count_documents), None
        except Exception as exc:  # noqa: BLE001
            return None, str(exc)

    def status(self) -> dict:
        from app.core.perf import timed
        with timed("ingestion.status.counts"):
            counts = self.docs.status_counts()
        with timed("ingestion.status.source_count"):
            source_total, source_error = self.source_total()
        with timed("ingestion.status.totals"):
            totals = self.docs.totals()
        indexed = counts.get("COMPLETED", 0)
        known = sum(counts.values())
        pending = max(0, (source_total or 0) - known) + counts.get("PENDING", 0)
        jobs = self.logs.recent_jobs(10)
        current = next((j for j in jobs if j["status"] in ("RUNNING", "PENDING")), None)
        progress = None
        if current and current["total_documents"]:
            progress = round(100 * current["processed_documents"] / current["total_documents"], 1)
        return {"source_documents": source_total, "source_error": source_error, "indexed_documents": indexed,
                "pending_documents": pending, "processing_documents": counts.get("PROCESSING", 0),
                "failed_documents": counts.get("FAILED", 0), "skipped_documents": counts.get("SKIPPED", 0),
                "total_chunks": totals["chunks"], "total_embeddings": totals["embeddings"],
                "status_counts": counts, "current_job": current, "progress_percent": progress,
                "recent_jobs": jobs, "busy": self.busy}
