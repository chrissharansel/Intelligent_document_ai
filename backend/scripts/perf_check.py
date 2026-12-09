"""
Read-only performance check for YOUR environment (Oracle Thick Mode, UVS in EBSDB, MongoDB).

It measures, and prints, real timings. Nothing is written to Oracle (source or UVS) or MongoDB.

  Part 1  Oracle UVS scan: the OLD LOB-locator fetch vs the NEW inline VARCHAR2/RAW fetch
          for the same number of rows (default 2000).
  Part 2  Catalogue queries used by the document list / dashboard (COUNT, page, GROUP BY).
  Part 3  (optional) HTTP endpoints of a running backend: dashboard, list pages, facets,
          search (cold/warm), 10 concurrent searches, document open, ranged PDF download.

Usage (from backend/, same .env as the server):
    python scripts/perf_check.py                      # parts 1-2
    python scripts/perf_check.py --rows 5000
    python scripts/perf_check.py --api http://localhost:8000/api --user admin --password ***
          [--query "invoice approval"] [--document-id -1234]

Passwords are read from the arguments/env only and never printed.
"""
from __future__ import annotations

import argparse
import os
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))


def ms(seconds: float) -> str:
    return f"{seconds * 1000:,.0f} ms"


def part_oracle(rows: int) -> None:
    import app.main  # noqa: F401  - loads backend/.env and initialises Thick Mode exactly like the server
    import oracledb

    from app.core.config import get_settings
    from app.database.universal_vector_store import UniversalVectorStore

    settings = get_settings()
    print(f"Oracle mode: {'THIN' if oracledb.is_thin_mode() else 'THICK'}")
    uvs = UniversalVectorStore(settings)
    model = settings.effective_uvs_embedding_model_name
    try:
        print("\n== Part 1: UVS index scan, %d rows (model=%s) ==" % (rows, model))
        # OLD: LOB locators + one LOB read per text and per vector (what the previous code effectively did).
        sql_old = f"""SELECT c.chunk_id, c.doc_id, c.chunk_text, c.page_number, c.section_heading, e.embedding
                      FROM {uvs.chunks} c JOIN {uvs.embeddings} e ON e.chunk_id = c.chunk_id AND e.model_name = :m
                      JOIN {uvs.docs} d ON d.doc_id = c.doc_id WHERE d.status = 'COMPLETED'
                      FETCH FIRST {int(rows)} ROWS ONLY"""
        with uvs.connection() as conn, conn.cursor() as cur:
            cur.arraysize = 2000
            t0 = time.perf_counter()
            cur.execute(sql_old, m=model)
            got = cur.fetchall()
            t_fetch = time.perf_counter() - t0
            t1 = time.perf_counter()
            for r in got:
                text = r[2].read() if hasattr(r[2], "read") else r[2]
                vec = r[5].read() if hasattr(r[5], "read") else r[5]
                _ = (text, vec)
            t_conv = time.perf_counter() - t1
        print(f"OLD  LOB locators : fetch {ms(t_fetch)}, convert (LOB reads) {ms(t_conv)}, "
              f"total {ms(t_fetch + t_conv)} for {len(got)} rows")

        t0 = time.perf_counter()
        gen = uvs.iter_index_rows(model, batch_size=rows)
        first = next(gen, [])
        gen.close()
        t_new = time.perf_counter() - t0
        print(f"NEW  inline scalars: {ms(t_new)} for {len(first)} rows (fetch + conversion, first batch)")
        if t_new > 0 and got:
            print(f"     ratio old/new: {(t_fetch + t_conv) / t_new:,.1f}x")

        print("\n== Part 2: catalogue queries (document list / dashboard) ==")
        for label, fn in [
            ("index_stamp (fingerprint)", lambda: uvs.index_stamp(model)),
            ("catalog_count", lambda: uvs.catalog_count({})),
            ("catalog_page offset=0 limit=25", lambda: uvs.catalog_page({}, "updated", 0, 25)),
            ("catalog_page offset=5000 limit=25", lambda: uvs.catalog_page({}, "updated", 5000, 25)),
            ("catalog_type_counts", lambda: uvs.catalog_type_counts()),
            ("catalog_distinct(department)", lambda: uvs.catalog_distinct("department")),
            ("totals", lambda: uvs.totals()),
        ]:
            t0 = time.perf_counter()
            fn()
            print(f"{label:38s} {ms(time.perf_counter() - t0)}")
    finally:
        uvs.close()


def part_api(base: str, user: str, password: str, query: str, document_id: int | None) -> None:
    import httpx

    print(f"\n== Part 3: HTTP endpoints at {base} ==")
    with httpx.Client(base_url=base, timeout=300) as client:
        r = client.post("/auth/login", json={"username": user, "password": password})
        r.raise_for_status()
        client.headers["Authorization"] = f"Bearer {r.json()['access_token']}"

        def timed_get(label, url, **kw):
            t0 = time.perf_counter()
            resp = client.get(url, **kw)
            print(f"{label:44s} {resp.status_code}  {ms(time.perf_counter() - t0)}"
                  f"  rid={resp.headers.get('x-request-id', '-')}")
            return resp

        timed_get("GET /health/search-index", "/health/search-index")
        for part in ("summary", "activity", "recent-documents", "document-types"):
            timed_get(f"GET /dashboard/{part}", f"/dashboard/{part}")
        timed_get("GET /dashboard/statistics (combined)", "/dashboard/statistics")
        timed_get("GET /dashboard/statistics (cached)", "/dashboard/statistics")
        timed_get("GET /documents page 1", "/documents", params={"limit": 25})
        timed_get("GET /documents offset 5000", "/documents", params={"limit": 25, "offset": 5000})
        timed_get("GET /documents/facets (cold)", "/documents/facets")
        timed_get("GET /documents/facets (cached)", "/documents/facets")

        def search():
            t0 = time.perf_counter()
            resp = client.post("/search", json={"query": query})
            return resp.status_code, time.perf_counter() - t0

        for label in ("POST /search (first)", "POST /search (repeat)"):
            code, sec = search()
            print(f"{label:44s} {code}  {ms(sec)}")
        with ThreadPoolExecutor(10) as pool:
            results = list(pool.map(lambda _: search(), range(10)))
        times = [s for _, s in results]
        print(f"{'10 concurrent POST /search':44s} codes={sorted({c for c, _ in results})} "
              f"median {ms(statistics.median(times))} max {ms(max(times))}")

        if document_id is None:
            items = client.get("/documents", params={"limit": 1}).json()["items"]
            document_id = items[0]["document_id"] if items else None
        if document_id is not None:
            timed_get(f"GET /documents/{document_id}", f"/documents/{document_id}")
            timed_get(f"GET /documents/{document_id}/preview", f"/documents/{document_id}/preview")
            timed_get("GET download Range bytes=0-262143", f"/documents/{document_id}/download",
                      params={"inline": "true"}, headers={"Range": "bytes=0-262143"})


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rows", type=int, default=2000)
    ap.add_argument("--skip-oracle", action="store_true")
    ap.add_argument("--api")
    ap.add_argument("--user", default=os.getenv("PERF_USER", "admin"))
    ap.add_argument("--password", default=os.getenv("PERF_PASSWORD"))
    ap.add_argument("--query", default="invoice approval")
    ap.add_argument("--document-id", type=int)
    args = ap.parse_args()
    if not args.skip_oracle:
        part_oracle(args.rows)
    if args.api:
        if not args.password:
            sys.exit("--password (or PERF_PASSWORD) is required for --api")
        part_api(args.api.rstrip("/"), args.user, args.password, args.query, args.document_id)


if __name__ == "__main__":
    main()
