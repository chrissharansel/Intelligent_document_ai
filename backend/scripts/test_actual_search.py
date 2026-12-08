
"""
End-to-end diagnostic for Intelligent Document Copilot search.

Tests:
1. Oracle UVS connection and model consistency
2. Query embedding generation
3. Complete in-memory search-index build
4. Semantic + BM25 retrieval and scoring
5. Document metadata lookup and reranking
6. Final search results

Read-only with respect to Oracle UVS. Does not create tables,
modify vectors, re-embed stored documents, or ingest documents.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import traceback
from pathlib import Path

from dotenv import load_dotenv
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]

env_file = BACKEND_DIR / ".env"

if not env_file.exists():
    raise FileNotFoundError(f"Backend .env not found: {env_file}")

load_dotenv(env_file, override=False)

print("[INFO] Loaded environment:", env_file)
print("[INFO] Oracle Client:", os.getenv("ORACLE_CLIENT_LIB_DIR"))

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import Settings
from app.core.container import Container


def heading(value):
    print("\n" + "=" * 78)
    print(value)
    print("=" * 78)


def report_error(stage, exc):
    print(f"\n[FAIL] {stage}")
    print(f"{type(exc).__name__}: {exc}")
    traceback.print_exc(limit=5)


def initialize_oracle():
    import oracledb

    if oracledb.is_thin_mode():
        client_dir = os.getenv("ORACLE_CLIENT_LIB_DIR")
        if client_dir:
            oracledb.init_oracle_client(lib_dir=client_dir)
        else:
            oracledb.init_oracle_client()

    print("[PASS] Oracle mode:", "THICK" if not oracledb.is_thin_mode() else "THIN")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--query",
        default=None,
        help="Search query to test. If omitted, the script asks for one.",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=5,
        help="Number of final documents to retrieve.",
    )
    parser.add_argument(
        "--build-timeout",
        type=int,
        default=900,
        help="Maximum seconds to wait for the complete search index.",
    )
    args = parser.parse_args()

    query = (args.query or input(
        "\nEnter a question to search in your documents: "
    )).strip()

    if not query:
        print("[FAIL] Search query cannot be empty.")
        return 1

    if args.top_k < 1 or args.top_k > 20:
        print("[FAIL] top-k must be between 1 and 20.")
        return 1

    heading("INTELLIGENT DOCUMENT COPILOT - ACTUAL SEARCH DIAGNOSTIC")
    print("[INFO] Backend:", BACKEND_DIR)
    print("[INFO] Query:", query)
    print("[INFO] Top K:", args.top_k)

    container = None
    failures = []

    # ------------------------------------------------------------------
    # Stage 1: Settings and Oracle
    # ------------------------------------------------------------------
    heading("STAGE 1 - CONFIGURATION AND ORACLE")

    try:
        initialize_oracle()
        settings = Settings()
        container = Container(settings)

        print("[INFO] UVS schema:", settings.uvs_db_schema)
        print("[INFO] Configured embedding provider:", settings.embedding_provider)
        print("[INFO] Configured embedding model:", settings.embedding_model)
        print("[INFO] Expected embedding dimension:", settings.embedding_dimension)
        print("[INFO] UVS model identifier:", settings.effective_uvs_embedding_model_name)

        health = container.uvs.health()
        print("[INFO] UVS health:", health)

        if health.get("status") != "ok":
            raise RuntimeError(f"UVS health check failed: {health}")

        configured_model = settings.effective_uvs_embedding_model_name
        available_models = {
            item["model"]: item
            for item in health.get("models", [])
        }

        if configured_model not in available_models:
            raise RuntimeError(
                "Embedding model identifier mismatch. "
                f"Configured='{configured_model}', "
                f"available={list(available_models)}"
            )

        stored_dimension = available_models[configured_model]["dimension"]

        if stored_dimension != settings.embedding_dimension:
            raise RuntimeError(
                f"Dimension mismatch: stored={stored_dimension}, "
                f"configured={settings.embedding_dimension}"
            )

        print("[PASS] Oracle UVS and embedding model configuration")

    except Exception as exc:
        report_error("Configuration / Oracle", exc)
        failures.append("Configuration / Oracle")
        return 1

    # ------------------------------------------------------------------
    # Stage 2: Query embedding
    # ------------------------------------------------------------------
    heading("STAGE 2 - QUERY EMBEDDING")

    try:
        started = time.perf_counter()

        query_vector = container.embedder.embed_query(query)

        elapsed = time.perf_counter() - started
        dimension = int(query_vector.shape[0])
        norm = float((query_vector @ query_vector) ** 0.5)

        print("[INFO] Query vector shape:", query_vector.shape)
        print("[INFO] Query vector dtype:", query_vector.dtype)
        print("[INFO] Query vector norm:", round(norm, 6))
        print("[INFO] Embedding duration:", round(elapsed, 3), "seconds")

        if dimension != stored_dimension:
            raise RuntimeError(
                f"Query dimension {dimension} does not match stored dimension "
                f"{stored_dimension}"
            )

        if not all(map(lambda x: bool(abs(float(x)) < float("inf")), query_vector)):
            raise RuntimeError("Query embedding contains invalid values.")

        if abs(norm - 1.0) > 0.02:
            raise RuntimeError(f"Query embedding is not normalized: norm={norm}")

        print("[PASS] Query embedding generation")

    except Exception as exc:
        report_error("Query embedding", exc)
        failures.append("Query embedding")
        return 1

    # ------------------------------------------------------------------
    # Stage 3: Build the actual search index
    # ------------------------------------------------------------------
    heading("STAGE 3 - SEARCH INDEX BUILD")

    try:
        index = container.search_index

        print("[INFO] Starting the same SearchIndex used by the application.")
        started = time.perf_counter()

        launched = index.start_background_build("diagnostic script")
        print("[INFO] New build started:", launched)

        last_progress = None

        while True:
            status = index.status()

            if status.get("ready"):
                break

            if not status.get("building"):
                if status.get("last_error"):
                    raise RuntimeError(
                        "Search index build failed: " + status["last_error"]
                    )

                raise RuntimeError(
                    "Search index stopped without producing a snapshot."
                )

            progress = status.get("progress", {})
            current = (
                progress.get("phase"),
                progress.get("rows"),
            )

            if current != last_progress:
                print(
                    "[BUILD]",
                    "phase=", current[0],
                    "rows=", current[1],
                    "elapsed=", progress.get("elapsed_seconds"),
                )
                last_progress = current

            if time.perf_counter() - started > args.build_timeout:
                raise TimeoutError(
                    f"Index did not finish within {args.build_timeout} seconds. "
                    f"Current status: {status}"
                )

            time.sleep(2)

        snapshot = index.peek()

        if snapshot is None or snapshot.size == 0:
            raise RuntimeError("Index is ready but contains zero searchable chunks.")

        print("[INFO] Index chunks:", snapshot.size)
        print("[INFO] Index documents:", len(snapshot.docs))
        print("[INFO] Vector matrix shape:", snapshot.matrix.shape)
        print("[INFO] Matrix dtype:", snapshot.matrix.dtype)
        print("[INFO] Build duration:", round(time.perf_counter() - started, 2), "seconds")
        print("[INFO] Index status:", index.status())

        if snapshot.matrix.shape[1] != dimension:
            raise RuntimeError(
                f"Index dimension {snapshot.matrix.shape[1]} "
                f"does not match query dimension {dimension}"
            )

        print("[PASS] Search index build")

    except Exception as exc:
        report_error("Search index build", exc)
        failures.append("Search index build")
        return 1

    # ------------------------------------------------------------------
    # Stage 4: Actual semantic + keyword retrieval
    # ------------------------------------------------------------------
    heading("STAGE 4 - SEMANTIC AND KEYWORD RETRIEVAL")

    try:
        started = time.perf_counter()

        hits, expansion, snapshot = container.search.score_chunks(
            query,
            filters=None,
            user=None,
            limit=50,
        )

        elapsed = time.perf_counter() - started

        print("[INFO] Search duration:", round(elapsed, 3), "seconds")
        print("[INFO] Expanded query:", expansion.expanded_text)
        print("[INFO] Weighted terms:", expansion.weighted_terms)
        print("[INFO] Acronyms detected:", len(expansion.acronyms))
        print("[INFO] Candidate chunks:", len(hits))

        for number, hit in enumerate(hits[:10], start=1):
            print(
                f"{number}. chunk_id={hit.chunk_id}, "
                f"document_id={hit.document_id}, "
                f"score={hit.score:.5f}, "
                f"breakdown={hit.breakdown}"
            )

        if not hits:
            print(
                "[WARN] Index exists and query embedding works, "
                "but retrieval returned no candidate chunks."
            )
        else:
            print("[PASS] Semantic and keyword retrieval")

    except Exception as exc:
        report_error("Semantic / keyword retrieval", exc)
        failures.append("Semantic / keyword retrieval")
        return 1

    # ------------------------------------------------------------------
    # Stage 5: Complete application search
    # ------------------------------------------------------------------
    heading("STAGE 5 - COMPLETE DOCUMENT SEARCH")

    try:
        started = time.perf_counter()

        result = container.search.search_documents(
            query,
            filters=None,
            user=None,
            top_k=args.top_k,
        )

        elapsed = time.perf_counter() - started

        print("[INFO] Search duration:", round(elapsed, 3), "seconds")
        print("[INFO] Service-reported duration:", result.get("took_ms"), "ms")
        print("[INFO] Total results:", result.get("total"))

        for number, item in enumerate(result.get("results", []), start=1):
            print("\n" + "-" * 65)
            print(f"RESULT {number}")
            print("Document:", item.get("document_name"))
            print("Document ID:", item.get("document_id"))
            print("Chunk ID:", item.get("chunk_id"))
            print("Score:", item.get("relevance_score"))
            print("Page:", item.get("page_number"))
            print("Snippet:", (item.get("snippet") or "")[:400])
            print("Match reasons:", item.get("match_reasons"))

        if result.get("total", 0) > 0:
            print("\n[PASS] Complete application search returned documents.")
        else:
            print(
                "\n[WARN] Search pipeline completed but returned zero final documents."
            )
            print(
                "[INFO] Check candidate scores, SEARCH_MIN_SCORE, "
                "metadata lookup and filters."
            )

    except Exception as exc:
        report_error("Complete document search", exc)
        failures.append("Complete document search")

    # ------------------------------------------------------------------
    # Final report
    # ------------------------------------------------------------------
    heading("FINAL DIAGNOSTIC RESULT")

    status = container.search_index.status()
    print("[INFO] Search index status:", status)

    if failures:
        print("[RESULT] FAILED STAGES:")
        for failure in failures:
            print(" -", failure)
        return 1

    if result.get("total", 0) == 0:
        print("[RESULT] SEARCH PIPELINE RAN, BUT RETURNED NO DOCUMENTS.")
        return 2

    print("[RESULT] END-TO-END SEARCH PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
