# Intelligent Document Copilot: issue analysis and performance fixes

Scope: targeted changes to the uploaded project. The following are unchanged:

- No new Oracle tables, sequences or schema changes. The UVS write path is unchanged, and the only UVS tables read are UVS_DOCUMENTS, UVS_CHUNKS and UVS_EMBEDDINGS.
- Source Oracle stays read-only. Its only access is the existing guarded SELECT, which now also has a byte-range option.
- There is still one MongoDB collection, `copilot_state`. New indexes are created inside it.
- Gemini and Sentence Transformers, auth/roles, Thick Mode and the existing `.env` aliases are all unchanged.
- No re-embedding.
- API response shapes are unchanged. The only API changes are additive (new endpoints, an optional `ids` parameter, extra headers).

Full diff against the uploaded code: `PERFORMANCE_FIXES.diff`.

---

## A. Root-cause analysis

| # | Issue | Root cause (file · function) | Why it was slow | Fix |
|---|---|---|---|---|
| 1 | Index build takes ~3 min: fetch 3.9 s but convert ~168 s per 2000 rows | `database/universal_vector_store.py` · `iter_index_rows` | The SELECT returned `chunk_text` (CLOB) and `embedding` (BLOB) as **LOB locators**. Each row then needed separate round trips to read its text and its vector: ~4,000 network calls per 2,000 rows, and ~72,000 for 35,807 chunks. The "convert" time was really network time. `ORDER BY` also forced a temp sort of every payload before the first row arrived. | The scan returns only scalars. The text comes back as 4 × `DBMS_LOB.SUBSTR(...,1000,n)` VARCHAR2 slices (chunks up to 4,000 characters, each slice ≤ 4,000 bytes in AL32UTF8). The vector comes back as `DBMS_LOB.SUBSTR(embedding,2000,1)` RAW (384 × 4 = 1,536 bytes). Whole batches array-fetch with no LOB calls. There is no ORDER BY. Rarer longer rows are read in a second pass, 500 ids per query, with inline LOB fetch (`fetch_lobs=False` as an **execute() option**, or an output type handler on older drivers). The values returned are the same bytes and text that are stored. |
| 2 | Dashboard (and other pages) triggered the full index load | `services/search_index.py` · `SearchIndex.get` (synchronous rebuild in the request), reached via `search_service.suggestions` and the fingerprint path. Dashboard counts came from `mongo_document_repository` loading the whole catalogue. | Any request that touched the index (suggestions while typing, the first search) blocked its thread for the full build. Several such requests started several builds. Dashboard counts needed every UVS document row in Python. | The index is built **once, in the background**: a warm-up at start-up, plus single-flight (lock + event). Requests never rebuild synchronously. With no snapshot yet, a request waits at most `SEARCH_INDEX_WAIT_SECONDS`, then gets HTTP 503 + `Retry-After` and progress. Stale data is served while a background refresh runs. Suggestions use `peek()` and never trigger a build. The dashboard uses only COUNT/GROUP BY plus Mongo aggregates, and a test checks that it never instantiates the index. |
| 3 | Document list loaded everything | `repositories/mongo_document_repository.py` · `list`, `_uvs_catalog`, `_all_documents`, `distinct`, `status_counts`, `type_distribution` | Every page, facet and count read all ~9,367 UVS documents (including the metadata CLOB) and all Copilot documents, then filtered, sorted and sliced them in Python. | Oracle filters, sorts and pages (`COUNT`, `OFFSET … FETCH`, `JSON_VALUE` scalars, never the CLOB). Mongo does the same for Copilot-only documents (`count_documents`, `find(sort, limit)`, `$group`). An exact merge reads at most `limit` UVS rows plus the small number of Copilot-only rows. Facets use SQL `DISTINCT` and are cached for 300 s. |
| 4 | Index fingerprint was expensive | `mongo_document_repository.index_fingerprint` | Recomputed on access, it loaded all completed Mongo documents plus the whole UVS catalogue. | One Oracle aggregate (`index_stamp`: embedding count/max/sum plus completed document count and max `updated_date`) and one Mongo `$group`. It is checked in a background thread every `SEARCH_INDEX_CHECK_SECONDS`, never inside a request. |
| 5 | Search/chat latency | `services/embedding_service.py` (`SentenceTransformer(...)` with Hugging Face network checks; no query cache), `search_service.retrieve_chunks`, `rag_service.chat` (query rewrite on every follow-up and a **second** Gemini call for follow-up questions) | Behind the corporate proxy the model loaded slowly on the first search. Repeated queries re-encoded the same text. Chat made up to 3 sequential Gemini calls. A slow Gemini could hold a request for `max_retries × 90 s`. | The model loads local-files-only first (falling back to a normal load) and warms up in the background at start-up. There is an LRU query-embedding cache. The rewrite runs only for questions that refer back ("it", "that", "step 3", ≤ 4 words). Follow-ups come back **inline in the answer call**, with a fallback to the old call only if the model ignores the format. Gemini has an overall deadline (`GEMINI_DEADLINE_SECONDS`): retries stop when they would exceed it. Timeouts were **not** raised. |
| 6 | Chat history sent the oldest turns | `mongo_misc_repositories.MongoChatRepository.messages` | With a limit it returned the **first** N messages. Long chats sent stale context, and the rewrite and answer quality suffered. | It now returns the last N, in chronological order. |
| 7 | PDF preview downloaded the whole BLOB first | `frontend DocumentViewer` (`api.fileBytes` ArrayBuffer), `routes_documents.download` (no Range support), `PdfViewer` (up to 300 thumbnails rendered eagerly) | Nothing showed until the whole file had passed from Oracle through the API to the browser. Large PDFs also rendered hundreds of thumbnail canvases. | Download supports a single `Range` (206 / `Content-Range` / `Accept-Ranges` / `Content-Length`). `stream_blob` reads only that byte range from the LOB (still read-only). PDF.js loads by URL with the Authorization **header** (no token in the URL), `rangeChunkSize` 256 KB and `disableAutoFetch`. If range loading fails it falls back to the old whole-file path. Thumbnails render lazily through IntersectionObserver. |
| 8 | Document header read all chunk texts | `routes_documents.get_document` | Section headings came from `get_chunks(document_id)`, which read every chunk CLOB. | `section_headings()` runs `SELECT DISTINCT section_heading` with no CLOB. |
| 9 | Dashboard/Mongo scans | `MongoAccessLogRepository.recent_documents`, `MongoSearchHistoryRepository.activity/popular`, `MongoTermRepository.fingerprint/list` | Each loaded every access-log, history or term record into Python. `recent_documents` also dropped UVS-only documents (negative IDs). | These are now Mongo aggregations (`$sort`/`$group`/`$limit`) with projections. Recent documents resolve through the document repository, so UVS-only documents appear. Term names are fetched only for the page shown. |
| 10 | Frontend loading | `DashboardPage` (one all-or-nothing call every 15 s), `api.ts` (duplicate GETs), `ChatPage.openSession` (fetched the newest 200 documents and filtered, so it could miss a session's older documents) | The slowest part blocked the whole page. Hidden tabs kept polling. Sessions could open with missing documents. | There are 4 independent dashboard requests with per-section skeletons. Polls pause while the tab is hidden. GETs that are in flight together share one request, and facets are kept for 120 s. A session loads exactly its documents (`GET /documents?ids=…`). Search shows "index is loading" and retries automatically after a 503. |
| 11 | No way to see where time goes | — | Logs had no request correlation and no per-stage timings. | A request ID goes on every log line and in an `X-Request-ID` header, with `Server-Timing`. `[PERF]` lines cover index build/fetch/convert, `search.score_chunks` (embed/similarity), `search.metadata_lookup`, `chat.retrieval`, `chat.gemini_answer`, `gemini.generate`, dashboard parts, `documents.list.oracle/mongo`, `document.download.open`, and `[CACHE] miss` lines. Passwords, tokens, query strings and document contents are not logged. |

Kept intentionally (constraints): UVS-only documents still pass through as `-UVS_DOC_ID` with no Mongo mapping needed (tests cover this). `fetch_lobs` is never set as a cursor attribute. Thick Mode is still required in production. The test-only flag `IDC_SKIP_ORACLE_CLIENT_INIT=1` is set only by `tests/conftest.py`.

## B. Changed and new files

New:
- `backend/app/core/perf.py`
- `backend/scripts/perf_check.py`
- `backend/tests/test_performance_paths.py`

Changed backend files:
- `api/routes_core.py`, `api/routes_documents.py`
- `core/config.py`, `core/container.py`
- `database/mongo_store.py`, `database/source_db.py`, `database/universal_vector_store.py`
- `integrations/gemini_client.py`
- `main.py`
- `repositories/mongo_document_repository.py`, `repositories/mongo_misc_repositories.py`
- `services/download_service.py`, `embedding_service.py`, `ingestion_service.py`, `llm_service.py`, `rag_service.py`, `search_index.py`, `search_service.py`
- `tests/conftest.py`, `tests/test_uvs_only_document_fallback.py`
- `.env.example`, `requirements.txt`

Changed frontend files:
- `services/api.ts`, `hooks/useAsync.ts`
- `pages/DashboardPage.tsx`, `SearchPage.tsx`, `ChatPage.tsx`
- `components/viewer/DocumentViewer.tsx`, `PdfViewer.tsx`

New endpoints (additive; existing ones unchanged):
- `GET /api/dashboard/summary`, `/activity`, `/recent-documents`, `/document-types`. `/dashboard/statistics` keeps its exact keys and now builds them in parallel from the same cached parts.
- `GET /api/health/search-index`, which reports readiness and progress and never starts a build.
- `GET /api/documents?ids=…&ids=…` (optional parameter).

New settings are all optional and listed with their defaults at the end of `.env.example`.

## C. Optimisations summary

- **Oracle:** the index scan has no LOB locators and no ORDER BY. Catalogue queries read only `JSON_VALUE` scalars. COUNT, OFFSET/FETCH, GROUP BY and DISTINCT run in the database. IN-lists split at 1000. `LIKE … ESCAPE`.
- **Index:** a background warm-up at start-up. Single-flight builds. Stale-while-revalidate. Debounced invalidation after ingestion. A bounded wait then 503. Batched `np.frombuffer` vector decode.
- **Caching (in-process, no new infrastructure):** dashboard parts 30 s; facets 300 s; source document count 120 s; UVS document rows 300 s (including negative lookups); query embeddings (LRU 512). Every cache is invalidated when ingestion changes data.
- **MongoDB:** 9 compound indexes on `copilot_state` (`kind` plus hot fields); aggregations instead of loads into Python.
- **Gemini:** one call per chat answer instead of up to three; an overall deadline on retries.
- **Frontend:** progressive PDF, lazy thumbnails, an independent dashboard, GET de-duplication, no polling in hidden tabs, warm-up retry.

## D. Testing

Run in this sandbox (Linux, no Oracle, no Windows Instant Client):

| Check | Result |
|---|---|
| Backend test suite (`pytest`) | **91 passed, 4 skipped**. The skips are live-Oracle and Tesseract tests. The suite would not start on the uploaded code: 14 errors at import, because `main.py` requires `backend/.env` and `oci.dll` (fixed with the test-only skip flag). |
| New `test_performance_paths.py` (14 tests) | Pagination matches a full Python sort for both orders at offsets 0, 7, 15, 25, 40, 70 and the last page. Linked/overlaid documents and UVS-only pass-through are correct. The list never loads the catalogue or the index. Filters and department scoping work. Counts and type distribution are correct with no double counting. Document lookups are cached. Index rows keep unmapped UVS documents. **10 concurrent searches cause 1 build**, and the snapshot is then reused. Bounded wait gives a 503 and `peek` never builds. TTL cache is single-flight. The LOB-free scan converts short, 2,500-character, empty and >4,000-character rows correctly, with no ORDER BY and only the long row using the LOB path. Inline follow-up parsing works. The dashboard returns all legacy keys and **does not create the search index**. Range download returns 206 with correct bytes, a suffix range, and 416 when the range is out of bounds. |
| `test_uvs_only_document_fallback.py` | Passes. An unmapped UVS document gets `-731` and is not discarded. |
| Frontend `npm run build` (includes `tsc --noEmit`) | Passes. |
| Thick Mode, source read-only, UVS tables, Mongo on your servers | **Not runnable here.** Run `python scripts/perf_check.py` (see E). The production start-up path still calls `initialize_oracle_client()` and refuses Thin mode. |

## E. Before/after report

Only measured numbers are reported.

**Measured here: local synthetic benchmark, Python side of the index build only.** 35,807 chunks, 384-dim vectors, 9,367 documents, no database; 3 runs each.

| Build path | Median | Runs |
|---|---|---|
| Old `search_index.py` (per-row `blob_to_vector`) | 13.74 s | 14.29 / 12.20 / 13.74 s |
| New (batched decode) | 11.20 s | 11.20 / 12.42 / 9.56 s |

Both produce the same top-5 for a test query. This is a modest gain, and it is not where the 3 minutes went. Under the new design the build also no longer blocks any request.

**From your earlier logs (before):** fetch 3.87 s and convert ~168 s per 2,000 rows during the index scan.

**After, on your environment:** not measured here. The ~168 s was LOB round trips to EBSDB, which this sandbox cannot reproduce. To get real before/after numbers, run from `backend/` with the server's `.env`:

```
python scripts/perf_check.py --rows 2000
python scripts/perf_check.py --skip-oracle --api http://localhost:8000/api --user admin --password <pwd>
```

Part 1 times the **old LOB-locator fetch and the new inline fetch on the same 2,000 rows** and prints the ratio. Part 2 times the catalogue queries. Part 3 times the dashboard parts, list page 1 and offset 5000, facets cold and warm, search first and repeat, 10 concurrent searches, document open and a 256 KB ranged PDF read. Everything is read-only. Server logs carry matching `[PERF]` lines (correlate them with `rid=`).
