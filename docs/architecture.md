# Architecture notes

## Data flow

1. **Source listing**: `SourceDatabase.iter_documents()` pages through the mapped source query, reading metadata only.
2. **Change detection**: `IngestionService.ingest_document()` compares the source `last_modified_date` with `DOCUMENTS.source_modified_date` (incremental). After fetching, it compares the SHA-256 `content_hash`.
3. **Fetch**: `stream_blob()` reads the LOB in 1 MB pieces into a temporary file while hashing. Memory use is bounded and the file is deleted afterwards.
4. **Parse**: `DocumentParser` detects the type from magic bytes first and the declared extension second, then dispatches to a parser in `services/parsers/`. Each parser returns `Segment`s carrying `page_number`, `section_heading` and `paragraph_number`.
5. **Terms**: `extract_abbreviations()` finds definitions in three forms:
   - *Full Form (ACR)*
   - *ACR (Full Form)*
   - *ACR stands for / = / : Full Form*

   Each one is scored by how well the initials match. Matches with confidence ≥ 0.95 are approved automatically. The rest wait for review.
6. **Chunk**: `ChunkingService` packs sentences into chunks of up to `CHUNK_SIZE` characters with sentence-aligned overlap. A chunk never crosses a page, slide or sheet boundary, and duplicates are dropped.
7. **Embed and store**: `DocumentRepository.replace_content()` consumes chunk batches lazily, embeds each batch, and writes chunks, embeddings and auto-terms in one transaction.

## Search index lifecycle

`SearchIndex.get()` checks a cheap fingerprint at most every 3 seconds:

* `COUNT`, `MAX` and `SUM` of `embedding_id` for the active model;
* `MAX(updated_date)` of `DOCUMENTS`.

When the fingerprint changes, it rebuilds the matrix and the BM25 postings. Terminology works the same way, using `DOCUMENT_TERMS`.

## Adding a database provider

Add a provider class to `app/database/engine_factory.py` (with `create(params) -> Engine`) and register it in `PROVIDERS`. The destination schema is SQLAlchemy Core, so it is portable. For the source side, also add the provider's read-only session setting to `SourceDatabase._install_guards()`.

## Adding a file format

Subclass `BaseParser` (`extensions = ("ext",)`, `parse(path) -> ParsedDocument`) and add it to `PARSER_CLASSES` in `services/document_parser.py`. For an in-app preview, add a renderer to `DocumentViewerService._render()` and a component to `frontend/src/components/viewer/`.
