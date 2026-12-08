"""Streams original files from the read-only source database."""
from __future__ import annotations

import re
from typing import Iterator
from urllib.parse import quote

from app.core.exceptions import NotFoundError, PermissionDeniedError
from app.core.security import CurrentUser
from app.database.source_db import SourceDatabase
from app.repositories.document_repository import DocumentRepository
from app.services.document_parser import EXT_TO_MIME


def content_disposition(filename: str, inline: bool) -> str:
    """RFC 6266 / 5987 header preserving the original (possibly non-ASCII) filename."""
    kind = "inline" if inline else "attachment"
    ascii_name = re.sub(r'[^\x20-\x7e]|["\\]', "_", filename) or "document"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"


class DownloadService:
    def __init__(self, source: SourceDatabase, docs: DocumentRepository):
        self.source = source
        self.docs = docs

    def authorize(self, document_id: int, user: CurrentUser) -> dict:
        doc = self.docs.get(document_id)
        if doc is None:
            raise NotFoundError(f"Document {document_id} not found")
        if not user.can_access_department(doc.get("department")):
            raise PermissionDeniedError("You do not have access to this document")
        return doc

    def open(self, doc: dict, chunk_size: int = 1024 * 1024, start: int = 0, length: int | None = None,
             size_hook=None) -> tuple[Iterator[bytes], str, str]:
        """Return (byte iterator, media type, filename). Bytes come straight from the source BLOB."""
        if not doc.get("source_document_id"):
            raise NotFoundError(
                "The original file is not linked to the read-only source database. "
                "The extracted text remains available from the UVS chunks."
            )
        filename = doc["document_name"]
        ext = (doc.get("file_extension") or "").lower()
        if ext and not filename.lower().endswith(f".{ext}"):
            filename = f"{filename}.{ext}"
        media = doc.get("mime_type") or EXT_TO_MIME.get(ext) or "application/octet-stream"
        return self.source.stream_blob(doc["source_document_id"], chunk_size, start=start, length=length,
                                       size_hook=size_hook), media, filename
