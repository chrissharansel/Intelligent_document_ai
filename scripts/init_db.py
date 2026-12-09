"""
Initialise Copilot state in MongoDB, load terminology seed, and create the first administrator.
No Oracle tables or sequences are created. Existing UVS tables are only validated.

    python scripts/init_db.py --admin-user admin --admin-password "S3cure-Passw0rd"

Reads backend/.env. The source database is only read (a connectivity check).
"""
from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.config import get_settings  # noqa: E402
from app.core.container import Container  # noqa: E402
from app.core.logging_config import configure_logging  # noqa: E402
from app.core.security import hash_password  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--admin-user", default="admin")
    ap.add_argument("--admin-password", help="omit to be prompted")
    ap.add_argument("--skip-source-check", action="store_true")
    args = ap.parse_args()

    settings = get_settings()
    configure_logging("INFO")
    c = Container(settings)
    if settings.app_store_backend.lower() != "mongodb":
        print("Refusing initialization: production setup requires APP_STORE_BACKEND=mongodb")
        return 2
    print(f"Copilot state: MongoDB database={settings.mongo_database}, collection={settings.mongo_collection}")
    c.mongo_store.health()
    print("  MongoDB application store connected; no Oracle schema creation performed")
    if c.uvs is not None:
        h = c.uvs.health()
        if h.get("status") != "ok":
            print(f"Existing Universal Vector Store is not ready: {h}")
            return 2
        print("  Existing UVS tables validated; no tables or sequences created")
    n = c.terminology.load_seed()
    print(f"  terminology seed: {n} new rows")

    if c.repos.users.get_by_username(args.admin_user) is None:
        pwd = args.admin_password or getpass.getpass(f"Password for '{args.admin_user}': ")
        if len(pwd) < 8:
            print("Password must be at least 8 characters")
            return 1
        c.repos.users.create(args.admin_user, hash_password(pwd), "ADMIN", "Administrator")
        print(f"  administrator '{args.admin_user}' created")
    else:
        print(f"  administrator '{args.admin_user}' already exists")

    if not args.skip_source_check:
        try:
            h = c.source_db.health()
            print(f"Source ({h['dialect']}, profile {h['profile']}): {h['documents']} documents visible, read-only")
        except Exception as exc:  # noqa: BLE001
            print(f"Source check failed: {exc}")
            return 2
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
