"""Disabled intentionally: Copilot no longer creates application tables in Oracle.

Copilot-owned application state is stored in one MongoDB collection. Document
chunks and embeddings use only the existing UVS_* Oracle tables.
"""

def main() -> None:
    raise SystemExit(
        "Oracle DDL generation is disabled. Configure MongoDB for Copilot state "
        "and point UVS_DB_* at the existing UVS tables. No Copilot Oracle tables are required."
    )


if __name__ == "__main__":
    main()
