
"""
Read-only diagnostics for the existing Oracle Universal Vector Store.

Default: quick diagnostic sample.
--full-scan: read every matching chunk/vector through the application's
             existing iter_index_rows() method.

No INSERT, UPDATE, DELETE, DDL, re-embedding, or commits.
Run from the backend directory.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import traceback
from pathlib import Path

# Ensure imports work when launched from the backend directory.
BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

try:
    from dotenv import load_dotenv
    load_dotenv(BACKEND_DIR / ".env", override=False)
except ImportError:
    print("[WARN] python-dotenv is unavailable; relying on the environment.")

import numpy as np
import oracledb

from app.core.config import Settings
from app.database.universal_vector_store import UniversalVectorStore


def section(title: str):
    print("\n" + "=" * 75)
    print(title)
    print("=" * 75)


def check(name: str, fn):
    print(f"\n[TEST] {name}")
    started = time.perf_counter()
    try:
        result = fn()
        elapsed = time.perf_counter() - started
        print(f"[PASS] {name} ({elapsed:.2f}s)")
        if result is not None:
            print(result)
        return True, result
    except Exception as exc:
        elapsed = time.perf_counter() - started
        print(f"[FAIL] {name} ({elapsed:.2f}s)")
        print(f"{type(exc).__name__}: {exc}")
        traceback.print_exc(limit=3)
        return False, None


def initialize_oracle_client():
    if oracledb.is_thin_mode():
        client_dir = os.getenv("ORACLE_CLIENT_LIB_DIR")
        if client_dir:
            oracledb.init_oracle_client(lib_dir=client_dir)
        else:
            oracledb.init_oracle_client()
    print(f"[INFO] Oracle mode: {'THICK' if not oracledb.is_thin_mode() else 'THIN'}")


def sql_diagnostics(store, model_name):
    """Read-only checks against the three existing UVS tables."""
    results = {}

    with store.connection() as conn:
        with conn.cursor() as cur:
            queries = {
                "completed_documents": (
                    f"SELECT COUNT(*) FROM {store.docs} WHERE status='COMPLETED'"
                ),
                "all_chunks": (
                    f"SELECT COUNT(*) FROM {store.chunks}"
                ),
                "all_embeddings_for_model": (
                    f"SELECT COUNT(*) FROM {store.embeddings} WHERE model_name=:m"
                ),
                "distinct_embedding_dimensions": (
                    f"SELECT embedding_dim, COUNT(*) "
                    f"FROM {store.embeddings} WHERE model_name=:m "
                    f"GROUP BY embedding_dim ORDER BY embedding_dim"
                ),
                "chunks_without_embedding_for_model": (
                    f"""SELECT COUNT(*)
                        FROM {store.chunks} c
                        JOIN {store.docs} d ON d.doc_id=c.doc_id
                        WHERE d.status='COMPLETED'
                        AND NOT EXISTS (
                            SELECT 1 FROM {store.embeddings} e
                            WHERE e.chunk_id=c.chunk_id AND e.model_name=:m
                        )"""
                ),
                "embeddings_without_chunk": (
                    f"""SELECT COUNT(*)
                        FROM {store.embeddings} e
                        WHERE e.model_name=:m
                        AND NOT EXISTS (
                            SELECT 1 FROM {store.chunks} c
                            WHERE c.chunk_id=e.chunk_id
                        )"""
                ),
                "embeddings_with_wrong_dimension": (
                    f"""SELECT COUNT(*)
                        FROM {store.embeddings}
                        WHERE model_name=:m AND embedding_dim != 384"""
                ),
            }

            for name, sql in queries.items():
                print(f"\n  {name}:")
                cur.execute(sql, {"m": model_name} if ":m" in sql else {})
                rows = cur.fetchall()
                results[name] = rows
                for row in rows:
                    print(f"    {row}")

    return results


def scan_index_rows(store, model_name, full_scan, batch_size):
    """Exercise the exact streaming method used by the search-index builder."""
    section("UVS INDEX ROW SCAN")

    total_rows = 0
    valid_vectors = 0
    invalid_vectors = 0
    empty_text = 0
    dimensions = {}
    first_rows = []
    started = time.perf_counter()

    iterator = store.iter_index_rows(model_name, batch_size=batch_size)

    try:
        for batch_number, batch in enumerate(iterator, start=1):
            total_rows += len(batch)

            for row in batch:
                vector = row.embedding_vector
                vector_bytes = len(vector) if vector is not None else 0

                if vector_bytes == 0 or vector_bytes % 4 != 0:
                    invalid_vectors += 1
                else:
                    dimension = vector_bytes // 4
                    dimensions[dimension] = dimensions.get(dimension, 0) + 1
                    if dimension == 384:
                        valid_vectors += 1
                    else:
                        invalid_vectors += 1

                if not row.chunk_text:
                    empty_text += 1

                if len(first_rows) < 5:
                    first_rows.append({
                        "chunk_id": row.chunk_id,
                        "document_id": row.document_id,
                        "page_number": row.page_number,
                        "text_length": len(row.chunk_text or ""),
                        "vector_bytes": vector_bytes,
                    })

            elapsed = time.perf_counter() - started
            print(
                f"[BATCH {batch_number}] rows={len(batch):,} "
                f"total={total_rows:,} elapsed={elapsed:.2f}s"
            )

            if not full_scan:
                break

    finally:
        close = getattr(iterator, "close", None)
        if close:
            close()

    elapsed = time.perf_counter() - started

    print("\n[SCAN SUMMARY]")
    print(f"Rows read:             {total_rows:,}")
    print(f"Valid 384-d vectors:   {valid_vectors:,}")
    print(f"Invalid vectors:       {invalid_vectors:,}")
    print(f"Empty chunk texts:     {empty_text:,}")
    print(f"Vector dimensions:     {dimensions}")
    print(f"Elapsed seconds:       {elapsed:.2f}")
    print(f"Rows per second:       {total_rows / elapsed:.1f}" if elapsed else "Rows/sec: n/a")
    print(f"Full scan requested:   {full_scan}")

    print("\n[EXAMPLE ROWS]")
    for row in first_rows:
        print(row)

    if total_rows == 0:
        raise RuntimeError(
            "The index query returned zero rows. Check model name, document "
            "status, and the chunk-to-embedding join."
        )

    if valid_vectors == 0:
        raise RuntimeError("No valid 384-dimensional vectors were read.")

    return {
        "rows": total_rows,
        "valid_vectors": valid_vectors,
        "invalid_vectors": invalid_vectors,
        "dimensions": dimensions,
        "seconds": elapsed,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--full-scan",
        action="store_true",
        help="Read all matching UVS chunks and vectors. This may take several minutes.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=500,
        help="Rows per Oracle fetch batch (default: 500).",
    )
    args = parser.parse_args()

    if args.batch_size < 1 or args.batch_size > 5000:
        parser.error("--batch-size must be between 1 and 5000")

    section("ORACLE UVS DIAGNOSTIC")
    print(f"[INFO] Backend directory: {BACKEND_DIR}")
    print(f"[INFO] Batch size: {args.batch_size}")
    print(f"[INFO] Full scan: {args.full_scan}")

    store = None
    failures = []

    try:
        ok, _ = check("Initialize Oracle Client", initialize_oracle_client)
        if not ok:
            failures.append("Oracle Client initialization")
            return 1

        settings = Settings()
        model_name = settings.effective_uvs_embedding_model_name

        print(f"\n[INFO] UVS schema: {settings.uvs_db_schema}")
        print(f"[INFO] Embedding model: {model_name}")
        print(f"[INFO] Expected dimension: {settings.embedding_dimension}")

        store = UniversalVectorStore(settings)

        ok, health = check("UVS health and table access", store.health)
        if not ok or health.get("status") != "ok":
            failures.append("UVS health/table access")
            return 1

        ok, _ = check(
            "Read-only SQL consistency checks",
            lambda: sql_diagnostics(store, model_name),
        )
        if not ok:
            failures.append("SQL consistency checks")

        ok, _ = check(
            "Read UVS chunks and stored vectors",
            lambda: scan_index_rows(
                store, model_name, args.full_scan, args.batch_size
            ),
        )
        if not ok:
            failures.append("UVS index row scan")

        section("FINAL RESULT")
        if failures:
            print("[RESULT] DIAGNOSTIC COMPLETED WITH FAILURES")
            for failure in failures:
                print(f"  - {failure}")
            return 1

        print("[RESULT] All executed checks passed.")
        if not args.full_scan:
            print(
                "[INFO] Only a sample batch was read. "
                "Run with --full-scan to test the complete index stream."
            )
        return 0

    except Exception as exc:
        print(f"\n[FATAL] {type(exc).__name__}: {exc}")
        traceback.print_exc()
        return 1

    finally:
        if store is not None:
            store.close()
            print("\n[INFO] UVS connection pool closed.")


if __name__ == "__main__":
    raise SystemExit(main())
