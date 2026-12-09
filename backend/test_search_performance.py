
import os
import sys
import time
import logging
from pathlib import Path

import oracledb
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env", override=True)

client = os.getenv("ORACLE_CLIENT_LIB_DIR")
if client and oracledb.is_thin_mode():
    oracledb.init_oracle_client(lib_dir=client)

sys.path.insert(0, str(ROOT))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s"
)

from app.core.config import get_settings
from app.core.container import Container

settings = get_settings()
container = Container(settings)


def timed(label, operation):
    print(f"\nStarting: {label}", flush=True)
    start = time.perf_counter()

    try:
        result = operation()
        elapsed = time.perf_counter() - start
        print(f"SUCCESS: {label}: {elapsed:.2f} seconds", flush=True)
        return result
    except Exception as exc:
        elapsed = time.perf_counter() - start
        print(f"FAILED: {label}: {elapsed:.2f} seconds", flush=True)
        print(repr(exc), flush=True)
        raise


def main():
    timed("MongoDB health", container.mongo_store.health)
    timed("UVS health", container.uvs.health)

    print("\nEmbedding model:", container.embedder.model_name, flush=True)

    # Step 1: Check UVS fingerprint
    timed(
        "UVS embedding fingerprint",
        lambda: container.documents.index_fingerprint(
            container.embedder.model_name
        )
    )

    # Step 2: Build the search index
    snapshot = timed(
        "Build in-memory search index",
        container.search_index.get
    )

    print("Indexed chunks:", snapshot.size, flush=True)
    print("Embedding matrix:", snapshot.matrix.shape, flush=True)

    # Step 3: Test query embedding
    timed(
        "Query embedding",
        lambda: container.embedder.embed(["invoice"])
    )

    # Step 4: Test full search
    result = timed(
        "Full search",
        lambda: container.search.search_documents(
            "invoice",
            top_k=5
        )
    )

    print("Search results:", result["total"], flush=True)
    print("Search duration:", result["took_ms"], "ms", flush=True)


if __name__ == "__main__":
    main()
