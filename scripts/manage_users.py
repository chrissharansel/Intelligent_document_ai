"""
User administration for the destination database.

    python scripts/manage_users.py list
    python scripts/manage_users.py add jsmith --role USER --departments IT,Finance --name "Jane Smith"
    python scripts/manage_users.py password jsmith
    python scripts/manage_users.py disable jsmith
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
from app.core.security import hash_password  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    a = sub.add_parser("add")
    a.add_argument("username")
    a.add_argument("--role", choices=["USER", "ADMIN"], default="USER")
    a.add_argument("--departments", help="comma separated; omit for all departments")
    a.add_argument("--name")
    for name in ("password", "disable", "enable"):
        p = sub.add_parser(name)
        p.add_argument("username")
    args = ap.parse_args()

    users = Container(get_settings()).repos.users
    if args.cmd == "list":
        for u in users.list():
            print(f"{u['user_id']:>4}  {u['username']:<20} {u['role']:<6} active={u['active']}  "
                  f"departments={u['departments'] or 'ALL'}")
        return 0
    row = users.get_by_username(args.username)
    if args.cmd == "add":
        if row:
            print("User exists")
            return 1
        pwd = getpass.getpass("Password: ")
        if len(pwd) < 8:
            print("Password must be at least 8 characters")
            return 1
        depts = [d.strip() for d in args.departments.split(",")] if args.departments else None
        users.create(args.username, hash_password(pwd), args.role, args.name, depts)
        print("Created")
        return 0
    if not row:
        print("No such user")
        return 1
    if args.cmd == "password":
        users.update(row["user_id"], password_hash=hash_password(getpass.getpass("New password: ")))
    else:
        users.update(row["user_id"], active="Y" if args.cmd == "enable" else "N")
    print("Updated")
    return 0


if __name__ == "__main__":
    sys.exit(main())
