# Intelligent Document Search & RAG Copilot

An enterprise app for searching and chatting with documents. You can search by natural language, abbreviations, full forms, synonyms and keywords. Documents open inside the app, and you can download the originals. Answers come from **Google Gemini** and are grounded in the retrieved content, with clickable citations that jump to the page.

It uses two Oracle responsibilities plus one MongoDB application-state store:

```
                 ┌──────────────────────────── React (Vite · TS · Tailwind) ────────────────────────────┐
                 │ Dashboard · Intelligent Search · Documents · Viewer + Chat · Ingestion · Terminology │
                 └───────────────────────────────────────────┬──────────────────────────────────────────┘
                                                             │ /api (JWT)
┌───────────────────────────────────────────── FastAPI backend ─────────────────────────────────────────────┐
│ source_db.py (SELECT only) → parsers → chunking → existing UVS document/vector storage                     │
│ terminology_service · hybrid search (UVS semantic vectors + BM25 + acronym + metadata)                     │
│ rag_service → llm_service → gemini_client                         viewer / download services (source BLOB)  │
└───────────────┬────────────────────────────┬──────────────────────────────┬───────────────────────────────┘
                │ read-only                  │ shared vector-store read/write│ application state
   ┌────────────▼─────────────┐  ┌───────────▼─────────────────┐  ┌────────▼─────────────────────────────┐
   │ SOURCE Oracle 19c        │  │ UNIVERSAL VECTOR STORE      │  │ MONGODB - ONE COLLECTION             │
   │ original documents (BLOB)│  │ Oracle 19c                  │  │ copilot_state                        │
   │ never written to         │  │ existing UVS_* objects only│  │ users, metadata, chat, terms, logs   │
   └──────────────────────────┘  └─────────────────────────────┘  └────────────────────────────────────┘
```

* **No new Oracle tables.** Startup and `init_db.py` never run Copilot Oracle DDL. The only Oracle objects used by the Copilot are the existing `UVS_DOCUMENTS`, `UVS_CHUNKS`, `UVS_EMBEDDINGS` tables and their existing sequences. All other Copilot state is kept in one MongoDB collection.
* **Source DB is read-only.** The source connector permits SELECT statements only, applies an engine-level SQL guard and starts Oracle transactions as read-only. Original files stay in the source database; downloads stream the original BLOB.
* **MongoDB application store** stores all Copilot-owned metadata, users, terminology, ingestion logs, chat sessions, messages, settings and access logs in exactly one collection named `copilot_state`. It creates no Oracle application tables.
* **Universal Vector Store** is the single store for document metadata required by retrieval, chunks and float32 embedding BLOBs in its already-existing `UVS_DOCUMENTS`, `UVS_CHUNKS` and `UVS_EMBEDDINGS` tables. Copilot validates and reuses these objects; it does not create Oracle tables or sequences. New document content is written into these same existing UVS tables.
* **Embeddings** use the same local CPU Sentence Transformers model and exact model identifier configured in UVS. The Copilot creates query vectors for search/chat; it only creates document vectors when content is not already indexed in UVS or the stored model differs.
* **Gemini** is the only LLM. Gemini receives only retrieved excerpts and never receives database access or credentials. The API key stays on the server.

---

## How the intelligent search works

| Step | What happens |
|---|---|
| Normalisation | Unicode and whitespace clean-up, light stemming, stop words |
| Acronym → full form | `ESS` becomes *Enterprise Scheduler Service*. Mappings come from the seed list, the Terminology Manager and definitions found inside documents |
| Full form → acronym | *Optical Character Recognition* also matches documents that only say `OCR` |
| Synonyms | *taking too much time* ≈ *long running* ≈ *running slow* … (editable groups) |
| Ambiguity | `PO` has two meanings (Purchase Order / Post Office). A meaning is chosen only when the other query words, the documents in scope or the corpus clearly favour it. Otherwise the abbreviation stays **ambiguous**, and a document gets credit for a meaning only if the document itself supports it |
| Retrieval | Semantic cosine similarity (best of the raw and expanded query) **plus** BM25 keyword relevance **plus** chunks that contain the acronym |
| Hybrid score | `0.45·semantic + 0.25·keyword + 0.15·acronym + 0.15·title/metadata`. Admins can change the weights in Settings, and you can tune them with `scripts/evaluate_search.py` |
| Rerank | Lexical signals: exact phrase, full query coverage, title hit. An optional local cross-encoder is available (`RERANKER_ENABLED=true`) |
| Results | One result per document: score, score breakdown, snippet with highlights, page and section, and *why it matched* |

## Repository layout

```
intelligent-document-copilot/
├── backend/
│   ├── app/
│   │   ├── api/            deps.py, routes_core.py (auth/health/dashboard/settings),
│   │   │                   routes_documents.py (search/documents/preview/download), routes_chat_ingest_terms.py
│   │   ├── core/           config, security (JWT, PBKDF2), container (wiring), exceptions, logging
│   │   ├── database/       source_db.py (READ ONLY), universal_vector_store.py, mongo_store.py
│   │   ├── models/         tables.py – legacy SQLite test schema only
│   │   ├── repositories/   MongoDB repositories (one shared collection) + legacy SQLite test repositories
│   │   ├── schemas/        request models
│   │   ├── services/       ingestion, document_parser (+ parsers/), chunking, embedding, terminology,
│   │   │                   search_index, search, reranking, rag, llm, document_viewer, download
│   │   ├── integrations/   gemini_client.py
│   │   ├── utils/          text helpers
│   │   └── main.py
│   ├── config/             source_mapping.yaml, terminology_seed.yaml
│   ├── tests/              pytest suite + sample_factory.py (demo repository)
│   ├── requirements.txt  .env.example  .env.demo.example  Dockerfile
├── frontend/               React 19 + TypeScript + Vite + Tailwind 4 + react-pdf + lucide-react
├── scripts/                init_db.py, manage_users.py, run_ingestion.py, evaluate_search.py,
│                           disabled Oracle DDL generator, sql/source_readonly_user.sql
├── docs/                   architecture and operations notes
└── docker-compose.yml
```

---

## Windows setup (step by step)

### 1. Prerequisites

| Tool | Notes |
|---|---|
| **Python 3.11 or 3.12** (64-bit) | python.org installer, tick *Add python.exe to PATH* |
| **Node.js 22 LTS** | nodejs.org |
| **Tesseract OCR** (optional, for scanned PDFs) | UB-Mannheim installer → `C:\Program Files\Tesseract-OCR\tesseract.exe` |
| **LibreOffice** (optional, for .doc/.ppt/.xls) | libreoffice.org → `C:\Program Files\LibreOffice\program\soffice.exe` |
| Oracle access | Network access to both databases. python-oracledb *thin* mode needs **no Oracle Client** |

### 2. Backend

```powershell
cd intelligent-document-copilot\backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1          # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
python -m pip install --upgrade pip
# CPU-only PyTorch first (much smaller than the default CUDA build)
pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install -r requirements.txt
copy .env.example .env
notepad .env
```

Fill in `backend\.env`:

* `SOURCE_DB_*`: the read-only source repository. For the PMS reusable-component tables use `SOURCE_DB_SCHEMA=PMS_LIVE` and `SOURCE_MAPPING_PROFILE=pms_reusable_components`.
* `MONGO_URI`, `MONGO_DATABASE`, `MONGO_COLLECTION`: MongoDB connection and the single Copilot collection. Set `APP_STORE_BACKEND=mongodb`.
* `UVS_DB_*`: the existing Universal Vector Store Oracle connection. Set `UVS_DB_SCHEMA` to the owner of the existing `UVS_DOCUMENTS`, `UVS_CHUNKS` and `UVS_EMBEDDINGS` tables. No other Oracle tables are needed.
* `UVS_EMBEDDING_MODEL_NAME`: must exactly match the model identifier already stored in `UVS_EMBEDDINGS`. For the standard CPU model, use `sentence_transformers/sentence-transformers/all-MiniLM-L6-v2`.
* `GEMINI_API_KEY` and `GEMINI_MODEL` (default `gemini-3.8-flash`).
* `JWT_SECRET`: a long random value, e.g. from `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
* `TESSERACT_CMD` and `LIBREOFFICE_CMD`: the Windows paths above, if you installed them.

### 3. Connect the existing stores and create the first admin

```powershell
python ..\scripts\init_db.py --admin-user admin
```

This connects to MongoDB, validates the already-existing UVS tables, loads the terminology seed into the single MongoDB collection, and creates the Copilot administrator in that same collection. It does not create Oracle tables or sequences. Do not run Oracle DDL for the Copilot.

### 4. Start the backend

```powershell
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

API docs are at http://localhost:8000/api/docs. On the first run the embedding model (~90 MB) downloads to the Hugging Face cache. Set `EMBEDDING_CACHE_DIR` to control where it goes, or pre-copy it on offline servers.

### 5. Frontend

```powershell
cd ..\frontend
npm install
npm run dev            # http://localhost:5173  (proxies /api to http://localhost:8000)
```

For production, run `npm run build` and serve `frontend\dist` behind IIS or nginx, with `/api` proxied to the backend (see `frontend/nginx.conf`).

### 6. Index documents

Sign in, then go to **Ingestion Monitor → Start ingestion**. To schedule it instead, use Windows Task Scheduler:

```powershell
python scripts\run_ingestion.py                 # incremental
python scripts\run_ingestion.py --retry-failed
```

### Linux / macOS

Follow the same steps with `source .venv/bin/activate`, `cp` instead of `copy`, and `apt install tesseract-ocr libreoffice-core` (or `brew install tesseract libreoffice`).

### Try it without Oracle (local demo)

```bash
cd backend
python tests/sample_factory.py demo_source.db      # builds a small source repository (PDF, DOCX, PPTX, XLSX, CSV, HTML, TXT…)
cp .env.demo.example .env                          # SQLite source + destination; add GEMINI_API_KEY
uvicorn app.main:app --port 8000
```

Then run the frontend as above. Sign in as `admin` / `admin-password-1` and run ingestion.

### Docker

```bash
cp backend/.env.example backend/.env   # fill in
docker compose up --build              # UI on http://localhost:8080
```

---

## Mapping your source tables

`backend/config/source_mapping.yaml` maps the application's fields to SQL expressions in the source schema. Only SELECT statements are ever built from it. Two profiles are included:

* **`pms_reusable_components`**: one document per attachment in `DOY_PMS_REUSABLE_COMP_DET.UPLOAD_DOCUMENT`. The title, description, type, module (as department) and category come from `DOY_PMS_REUSABLE_COMPONENTS`. Keywords, complexity, status, benefit and project ID are stored as extra metadata.
* **`generic`**: a single `DOCUMENT_REPOSITORY` table. Rename its columns to match yours.

## Ingestion behaviour

| Situation | Result |
|---|---|
| New source document | Fetched (streamed to a temp file while hashing), parsed, chunked, embedded and stored in one transaction → `COMPLETED` |
| Incremental run, source modified date unchanged | `SKIPPED` without reading the BLOB |
| Modified date changed, same content hash | `SKIPPED` (content unchanged) |
| Content changed | Chunks, embeddings and auto-terms are replaced, and `revision` goes up by one |
| Same bytes as another indexed document | `SKIPPED`, marked `duplicate_of` |
| Parse or other error | `FAILED` with the error recorded. Retry one document or all failed documents from the UI or CLI (`retry_count` is tracked) |
| Embedding model changed | Re-processed with the new model |

Every stage (FETCH, EXTRACT, TERMS, EMBED, CHECK, ERROR) is written to `INGESTION_LOGS`. Jobs and their progress are in `INGESTION_JOBS`. Ingestion can be scoped by document type, department, category or specific IDs.

## Chat (RAG with Gemini)

* **Single-document chat:** the split-screen viewer, or `POST /api/chat/document/{id}`.
* **Multi-document chat:** the Document Chat page, or `POST /api/chat/multiple-documents`. A compare request retrieves a balanced set of passages from each document.
* **Summaries:** for questions like *"explain what this document is about"*, the app samples passages across the whole document rather than only the most similar ones.
* **Follow-ups:** the last turns are sent as conversation history. A short follow-up is rewritten into a standalone search query by Gemini before retrieval.
* **Citations:** Gemini must cite `[n]`. The backend removes any number that doesn't match a retrieved source. Each citation carries the document, page (or slide/sheet), section and chunk. Clicking one opens that page and highlights the passage.
* **Failures:** 429/5xx errors and timeouts are retried with backoff. If Gemini is still unavailable, the answer says so and the most relevant passages are listed instead. A missing or invalid key or model produces a clear configuration error.

## API

| Area | Endpoints |
|---|---|
| Health | `GET /api/health`, `/api/health/source-db`, `/api/health/vector-db`, `/api/health/embedding-model`, `/api/health/gemini?live=true` |
| Auth | `POST /api/auth/login`, `GET /api/auth/me`, `POST /api/auth/change-password` |
| Search | `POST /api/search`, `GET /api/search/suggestions`, `GET /api/search/history` |
| Documents | `GET /api/documents`, `/api/documents/facets`, `/api/documents/{id}`, `/api/documents/{id}/preview`, `/api/documents/{id}/download`, `/api/documents/{id}/pages/{n}` |
| Chat | `POST /api/chat`, `POST /api/chat/document/{id}`, `POST /api/chat/multiple-documents`, `GET /api/chat/sessions`, `GET /api/chat/history/{sid}`, `DELETE /api/chat/history/{sid}`, `GET /api/chat/suggestions` |
| Ingestion (admin) | `POST /api/ingestion/start`, `POST /api/ingestion/document/{source_id}`, `POST /api/ingestion/retry/{document_id}`, `POST /api/ingestion/cancel`, `GET /api/ingestion/status`, `GET /api/ingestion/logs`, `GET /api/ingestion/source-documents` |
| Terminology | `GET /api/terminology`, `POST`, `PUT /{id}`, `DELETE /{id}` (admin), `GET /api/terminology/expand?q=` |
| Dashboard / Settings | `GET /api/dashboard/statistics`, `GET /api/settings`, `PUT/DELETE /api/settings/search-weights` (admin), `GET /api/settings/users` (admin) |

## Security

* JWT bearer authentication with PBKDF2-SHA256 password hashes. There are two roles: `ADMIN` (ingestion, terminology edits, search weights) and `USER`.
* Users can be restricted to departments (`scripts/manage_users.py add jsmith --departments IT,Finance`). The restriction applies to listing, search, chat, preview and download.
* Tokens are never accepted in URLs. Downloads and PDF bytes are fetched with the Authorization header.
* API responses never contain BLOB references, content hashes, source keys or file locations.
* Every SQL statement uses bind parameters. Identifiers from configuration are validated.
* Previews are generated server-side with all document text HTML-escaped. Original HTML is never rendered.
* View, preview, download and chat activity is recorded in `DOCUMENT_ACCESS_LOGS`. Errors and operations go to `backend/logs/copilot.log`.

## Tests

```bash
cd backend
pytest -v                                               # offline suite (SQLite + fake Gemini)
RUN_ORACLE_TESTS=1 pytest tests/test_oracle_integration.py -v    # live Oracle 19c, uses backend/.env
cd ../frontend && npm run build                         # type-check + production build
```

The offline suite covers the 25 required areas:

* source read-only enforcement;
* destination writes;
* metadata extraction;
* BLOB streaming;
* PDF, DOCX, PPTX and XLSX parsing, plus OCR;
* chunking and overlap;
* embeddings;
* vector storage (bit-exact BLOB round trip);
* acronym → full form, full form → acronym, semantic, keyword and hybrid search;
* original-file download;
* PDF preview;
* the Gemini chatbot, citation accuracy and Gemini failure handling;
* duplicate, incremental and failed-retry ingestion;
* conversation history.

It also checks roles and permissions and terminology CRUD. For speed, the offline suite uses a deterministic hashing embedder and a fake Gemini client. One test runs the real MiniLM model whenever it is available locally.

## Tuning search with your own queries

```bash
python scripts/evaluate_search.py scripts/search_eval_queries.yaml           # MRR, Recall@k, nDCG@10
python scripts/evaluate_search.py my_queries.yaml --grid --apply             # grid-search and save the best weights
```

## Scaling notes

* The search index (embedding matrix plus BM25 postings) is an in-memory copy of the existing UVS chunks and vectors. It reloads automatically when the UVS fingerprint changes; Copilot metadata remains in MongoDB. With 384-dimension vectors, 100,000 chunks use about 150 MB.
* Run uvicorn with **one worker per server** (the index and the ingestion worker are per-process). Scale out with more servers behind a load balancer, and run ingestion on one of them only.
* BLOBs are streamed in 1 MB chunks for both ingestion and downloads. `MAX_FILE_SIZE_MB` guards ingestion.


## Shared Universal Vector Store integration

The Copilot uses the existing Universal Vector Store (UVS) as its **only** chunk and
embedding store. It does not write document chunks or vectors to MongoDB. All Copilot-owned
application state is stored in exactly one MongoDB collection named `copilot_state`.

### Database responsibilities

- **Source Oracle database:** read-only; original document BLOBs and source metadata.
- **MongoDB (`MONGO_URI`):** application metadata, access control, users, chat history,
  terminology, settings and ingestion logs, all in the one `copilot_state` collection.
- **Universal Vector Store (`UVS_DB_*`):** `UVS_DOCUMENTS`, `UVS_CHUNKS` and
  `UVS_EMBEDDINGS`. The Copilot reads and writes indexed document content here.

Set `UVS_DB_*` to the existing Universal Vector Store destination Oracle connection.
Set `UVS_DB_SCHEMA` to the owner configured as `ORACLE_SCHEMA` in the Universal Vector
Store project's `.env`. The Copilot does not need a separate Oracle application schema.

### Embedding compatibility

`UVS_EMBEDDING_MODEL_NAME` must exactly match `MODEL_NAME` stored in `UVS_EMBEDDINGS`.
For the standard CPU Sentence Transformers configuration, use:

```env
EMBEDDING_PROVIDER=sentence_transformers
EMBEDDING_MODEL=sentence-transformers/all-MiniLM-L6-v2
EMBEDDING_DIMENSION=384
UVS_EMBEDDING_MODEL_NAME=sentence_transformers/sentence-transformers/all-MiniLM-L6-v2
```

The Copilot generates a vector for each search/chat query and compares it with the
existing UVS vectors. During ingestion, it first checks UVS by source key and content
hash. If the same content is already indexed with the configured model, it links to the
existing UVS document and does not generate document embeddings again. If the content
is not indexed, the Copilot writes its extracted chunks and vectors into UVS. If the same
content exists with a different model, it adds vectors for the configured model to the
existing UVS chunks without deleting the other model's vectors. No second chunk/embedding
copy is written to the Copilot DB.

For the `pms_reusable_components` source mapping, the Copilot uses the same
`COMPONENT_DET:<component_detail_id>` source key and the same component-id hash salt as
the UVS component ingestion connector. This lets it recognise documents already indexed
from `DOY_PMS_REUSABLE_COMP_DET`. For other source mapping profiles, it uses an
`IDC_SOURCE:<profile>:<source_document_id>` key and checks content hashes for reuse.

### Permissions

The UVS Oracle account needs:
- `SELECT` on `UVS_DOCUMENTS`, `UVS_CHUNKS`, and `UVS_EMBEDDINGS`
- `INSERT`, `UPDATE`, and `DELETE` on those three tables
- `SELECT` on `UVS_DOC_SEQ` and `UVS_CHUNK_SEQ`

The Copilot application database account still needs its normal application-schema
permissions. The source database account remains read-only. When the PMS mapping profile
is used, the UVS source key and hash salt are aligned with the existing component
attachment connector so already-indexed attachments can be reused without regenerating
their document vectors.

### Existing installations

Startup applies a non-destructive `uvs_doc_id` column migration to the Copilot
`documents` table. The old Copilot chunk/embedding table definitions remain only for
backward compatibility; new installations do not create those local content tables and
the ingestion code refuses to write to them.


## Using an existing Universal Vector Store (UVS)

The Copilot reads already-created document content directly from the existing
Oracle `UVS_DOCUMENTS`, `UVS_CHUNKS`, and `UVS_EMBEDDINGS` tables. It does not
re-chunk or re-embed those records during search.

MongoDB (`copilot_state`) remains the store for Copilot-owned application state
such as users, chat sessions, search history, terminology, and optional
document metadata. A MongoDB document-to-UVS mapping is not required just to
search an existing UVS document.

When a completed UVS document has no matching Copilot metadata record, the
backend exposes it as a read-only, in-memory document with ID `-UVS_DOC_ID`.
This negative ID is only an application reference used by search, document
details, extracted-text preview, and document chat. It does not create a MongoDB
record or change the Oracle UVS document ID. Existing Mongo-linked documents
continue to use their Copilot document IDs.

For UVS-only records, extracted-text preview and chat are available from the
stored chunks. Downloading the original file or re-ingesting it is available
only when the document also has a valid source-database reference.

### Search-index performance

The UVS index reader sets `cursor.fetch_lobs = False` where supported, so
python-oracledb fetches CLOB and BLOB values as Python strings and bytes rather
than creating a LOB locator for every row. Index-build logs report each batch,
vector conversion, metadata load, and final matrix shape.

Search uses the existing stored vectors. Only the user's query is embedded by
the local Sentence Transformers model. The first model load may take longer
while the model is initialized or downloaded into the local Hugging Face cache;
subsequent requests reuse the loaded model.
