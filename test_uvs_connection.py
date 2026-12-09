
import os
import socket
from pathlib import Path

import oracledb
from dotenv import load_dotenv

# Load Copilot backend .env
PROJECT_ROOT = Path(__file__).resolve().parent
ENV_FILE = PROJECT_ROOT / "backend" / ".env"

load_dotenv(ENV_FILE, override=True)

print("=" * 65)
print("UNIVERSAL VECTOR STORE - ORACLE CONNECTION TEST")
print("=" * 65)

# Read configuration
dsn = os.getenv("UVS_DB_DSN")
user = os.getenv("UVS_DB_USER")
password = os.getenv("UVS_DB_PASSWORD")
schema = os.getenv("UVS_DB_SCHEMA", "").strip()

print("\n1. ENVIRONMENT CONFIGURATION")

print("ENV file:", ENV_FILE)
print("ENV exists:", ENV_FILE.exists())
print("UVS_DB_USER configured:", bool(user))
print("UVS_DB_PASSWORD configured:", bool(password))
print("UVS_DB_DSN configured:", bool(dsn))
print("UVS_DB_SCHEMA:", schema or "(default user schema)")

if not all([dsn, user, password]):
    print("\nFAIL: Missing UVS_DB_DSN, UVS_DB_USER or UVS_DB_PASSWORD")
    raise SystemExit(1)

# Parse host and port from simple host:port/service DSN
try:
    host_port_service = dsn.split("/", 1)
    host_port = host_port_service[0]

    if ":" in host_port:
        host, port = host_port.rsplit(":", 1)
        port = int(port)
    else:
        host = host_port
        port = 1521

    print("\n2. NETWORK CONNECTIVITY")
    print("Host:", host)
    print("Port:", port)

    with socket.create_connection((host, port), timeout=8):
        print("PASS: Oracle listener port is reachable")

except Exception as e:
    print("FAIL: Network connection failed:", str(e))
    raise SystemExit(1)

# Optional Oracle thick mode
client_dir = os.getenv("ORACLE_CLIENT_LIB_DIR")

if client_dir:
    try:
        oracledb.init_oracle_client(lib_dir=client_dir)
        print("\nThick mode initialized")
    except Exception as e:
        print("\nThick mode initialization warning:", e)

# Oracle connection
print("\n3. ORACLE AUTHENTICATION")

try:
    conn = oracledb.connect(
        user=user,
        password=password,
        dsn=dsn
    )

    print("PASS: Oracle connection successful")

except Exception as e:
    print("FAIL: Oracle authentication/connection failed")
    print("Error:", e)
    raise SystemExit(1)

try:
    with conn.cursor() as cursor:

        print("\n4. DATABASE DETAILS")

        cursor.execute("""
            SELECT
                SYS_CONTEXT('USERENV', 'DB_NAME'),
                SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA'),
                SYS_CONTEXT('USERENV', 'SESSION_USER')
            FROM DUAL
        """)

        db_name, current_schema, session_user = cursor.fetchone()

        print("Database:", db_name)
        print("Current schema:", current_schema)
        print("Session user:", session_user)

        owner = schema.upper() if schema else current_schema.upper()

        print("\n5. EXISTING UVS TABLE CHECK")

        tables = [
            "UVS_DOCUMENTS",
            "UVS_CHUNKS",
            "UVS_EMBEDDINGS"
        ]

        for table in tables:
            cursor.execute("""
                SELECT COUNT(*)
                FROM ALL_TABLES
                WHERE OWNER = :owner
                  AND TABLE_NAME = :table_name
            """, owner=owner, table_name=table)

            exists = cursor.fetchone()[0] > 0

            if exists:
                print(f"PASS: {owner}.{table} exists")
            else:
                print(f"FAIL: {owner}.{table} not found")

        print("\n6. EXISTING UVS RECORD COUNTS")

        count_queries = {
            "UVS_DOCUMENTS": f"SELECT COUNT(*) FROM {owner}.UVS_DOCUMENTS",
            "UVS_CHUNKS": f"SELECT COUNT(*) FROM {owner}.UVS_CHUNKS",
            "UVS_EMBEDDINGS": f"SELECT COUNT(*) FROM {owner}.UVS_EMBEDDINGS"
        }

        for table, query in count_queries.items():
            try:
                cursor.execute(query)
                count = cursor.fetchone()[0]
                print(f"{table}: {count} records")
            except Exception as e:
                print(f"{table}: Query failed - {e}")

        print("\n7. DATABASE READ PERMISSION TEST")

        cursor.execute("SELECT 1 FROM DUAL")
        print("PASS: SELECT permission verified")

finally:
    conn.close()

print("\n" + "=" * 65)
print("CONNECTION TEST COMPLETED")
print("=" * 65)
