
from __future__ import annotations

import os
import sys
from pathlib import Path

import oracledb
from dotenv import load_dotenv
from pymongo import MongoClient


ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
ENV_FILE = BACKEND / ".env"

sys.path.insert(0, str(BACKEND))


def section(title):
    print("\n" + "=" * 65)
    print(title)
    print("=" * 65)


def status(label, success, message):
    symbol = "PASS" if success else "FAIL"
    print(f"[{symbol}] {label}: {message}")


def get_env(*names):
    """Return the first non-empty environment variable."""
    for name in names:
        value = os.getenv(name)
        if value:
            return value
    return None


# ---------------------------------------------------------
# Load environment
# ---------------------------------------------------------

def load_configuration():
    print("Loading configuration...")

    if not ENV_FILE.exists():
        print(f"ERROR: .env not found: {ENV_FILE}")
        return False

    load_dotenv(ENV_FILE, override=True)
    print(f"Loaded: {ENV_FILE}")
    return True


# ---------------------------------------------------------
# Oracle Client
# ---------------------------------------------------------

def initialize_oracle():
    section("1. ORACLE CLIENT - THICK MODE")

    client_dir = get_env(
        "ORACLE_CLIENT_LIB_DIR",
        "UVS_ORACLE_CLIENT_LIB_DIR"
    )

    if not client_dir:
        status("Oracle Client", False, "ORACLE_CLIENT_LIB_DIR missing")
        return False

    if not (Path(client_dir) / "oci.dll").exists():
        status("Oracle Client", False, "oci.dll not found")
        return False

    try:
        if oracledb.is_thin_mode():
            oracledb.init_oracle_client(lib_dir=client_dir)

        if oracledb.is_thin_mode():
            status("Oracle Client", False, "Still running in Thin Mode")
            return False

        status("Oracle Client", True, f"Thick Mode: {client_dir}")
        return True

    except Exception as exc:
        status("Oracle Client", False, str(exc))
        return False


# ---------------------------------------------------------
# Oracle connection helper
# ---------------------------------------------------------

def oracle_connection(dsn, username, password, label):
    if not dsn or not username or not password:
        status(
            label,
            False,
            "DSN, username, or password is missing"
        )
        return None

    try:
        conn = oracledb.connect(
            user=username,
            password=password,
            dsn=dsn
        )

        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT SYS_CONTEXT('USERENV', 'DB_NAME'), "
                "SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA') "
                "FROM DUAL"
            )
            db_name, schema = cursor.fetchone()

        status(
            label,
            True,
            f"Connected | Database={db_name} | Schema={schema}"
        )
        return conn

    except Exception as exc:
        status(label, False, str(exc))
        return None


# ---------------------------------------------------------
# UVS destination Oracle
# ---------------------------------------------------------

def test_uvs():
    section("2. UVS DESTINATION ORACLE")

    dsn = get_env("UVS_DB_DSN", "ORACLE_DSN")
    username = get_env("UVS_DB_USER", "ORACLE_USER")
    password = get_env("UVS_DB_PASSWORD", "ORACLE_PASSWORD")

    conn = oracle_connection(
        dsn, username, password, "UVS Oracle"
    )

    if conn is None:
        return False

    try:
        schema = get_env(
            "UVS_DB_SCHEMA",
            "ORACLE_SCHEMA"
        ) or username

        required_tables = [
            "UVS_DOCUMENTS",
            "UVS_CHUNKS",
            "UVS_EMBEDDINGS"
        ]

        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT TABLE_NAME
                FROM ALL_TABLES
                WHERE OWNER = :owner
                AND TABLE_NAME IN (
                    'UVS_DOCUMENTS',
                    'UVS_CHUNKS',
                    'UVS_EMBEDDINGS'
                )
                """,
                owner=schema.upper()
            )

            found = {row[0] for row in cursor.fetchall()}

            for table in required_tables:
                if table not in found:
                    status(
                        table,
                        False,
                        f"Not visible under schema {schema}"
                    )
                    continue

                cursor.execute(
                    f"SELECT COUNT(*) FROM {schema}.{table}"
                )
                count = cursor.fetchone()[0]

                status(table, True, f"Existing rows: {count}")

        return set(required_tables).issubset(found)

    except Exception as exc:
        status("UVS table validation", False, str(exc))
        return False

    finally:
        conn.close()


# ---------------------------------------------------------
# Source Oracle
# ---------------------------------------------------------

def test_source():
    section("3. SOURCE ORACLE - READ ONLY CHECK")

    # These are the common configuration names used by the
    # Copilot application. Adjust aliases if config.py differs.
    dsn = get_env(
        "SOURCE_DB_DSN",
        "SOURCE_ORACLE_DSN"
    )

    username = get_env(
        "SOURCE_DB_USER",
        "SOURCE_DB_USERNAME",
        "SOURCE_ORACLE_USER"
    )

    password = get_env(
        "SOURCE_DB_PASSWORD",
        "SOURCE_ORACLE_PASSWORD"
    )

    host = get_env(
        "SOURCE_DB_HOST",
        "SOURCE_ORACLE_HOST"
    )

    port = get_env(
        "SOURCE_DB_PORT",
        "SOURCE_ORACLE_PORT"
    ) or "1521"

    service = get_env(
        "SOURCE_DB_SERVICE",
        "SOURCE_DB_SERVICE_NAME",
        "SOURCE_ORACLE_SERVICE"
    )

    if not dsn and host and service:
        dsn = f"{host}:{port}/{service}"

    if not dsn:
        status(
            "Source Oracle configuration",
            False,
            "Missing DSN or host + service name"
        )
        print("Expected configuration variables:")
        print("SOURCE_DB_DSN")
        print("or SOURCE_DB_HOST, SOURCE_DB_PORT, SOURCE_DB_SERVICE")
        print("Also requires SOURCE_DB_USER and SOURCE_DB_PASSWORD")
        return False

    conn = oracle_connection(
        dsn, username, password, "Source Oracle"
    )

    if conn is None:
        return False

    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT 1 FROM DUAL")
            result = cursor.fetchone()[0]

        status(
            "Source Oracle read-only query",
            result == 1,
            f"SELECT 1 FROM DUAL returned {result}"
        )
        return result == 1

    except Exception as exc:
        status("Source Oracle query", False, str(exc))
        return False

    finally:
        conn.close()


# ---------------------------------------------------------
# MongoDB
# ---------------------------------------------------------

def test_mongodb():
    section("4. MONGODB COPILOT STATE")

    uri = get_env("MONGODB_URI", "MONGO_URI", "MONGODB_URL")
    database = get_env("MONGO_DATABASE", "MONGODB_DATABASE") or (
        "intelligent_document_copilot"
    )
    collection = get_env("MONGO_COLLECTION", "MONGODB_COLLECTION") or (
        "copilot_state"
    )

    # Prefer the actual application settings where available.
    try:
        from app.core.config import get_settings

        settings = get_settings()
        database = settings.mongo_database
        collection = settings.mongo_collection

        # Use the application's configured URI if exposed.
        for attr in ("mongo_uri", "mongodb_uri", "mongo_url"):
            value = getattr(settings, attr, None)
            if value:
                uri = value
                break

    except Exception:
        pass

    if not uri:
        status(
            "MongoDB",
            False,
            "MongoDB connection URI not found in environment"
        )
        return False

    client = None

    try:
        client = MongoClient(
            uri,
            serverSelectionTimeoutMS=10000
        )

        client.admin.command("ping")

        db = client[database]
        collections = db.list_collection_names()

        status(
            "MongoDB connection",
            True,
            f"Connected | Database={database}"
        )

        if collection not in collections:
            status(
                "Copilot collection",
                False,
                f"{collection} not found"
            )
            return False

        count = db[collection].count_documents({})

        status(
            "Copilot collection",
            True,
            f"{collection} exists | Documents={count}"
        )

        return True

    except Exception as exc:
        status("MongoDB", False, str(exc))
        return False

    finally:
        if client:
            client.close()


# ---------------------------------------------------------
# Run all tests
# ---------------------------------------------------------

def main():

    print("\nINTELLIGENT DOCUMENT COPILOT - CONNECTION TEST")
    print("=" * 65)

    if not load_configuration():
        return 1

    oracle_ready = initialize_oracle()

    if oracle_ready:
        uvs_ok = test_uvs()
        source_ok = test_source()
    else:
        uvs_ok = False
        source_ok = False
        print("\nSkipping Oracle tests because Client initialization failed.")

    mongo_ok = test_mongodb()

    section("5. FINAL CONNECTION SUMMARY")

    status("Oracle Client Thick Mode", oracle_ready, "Initialization")
    status("UVS destination Oracle", uvs_ok, "Existing UVS tables")
    status("Source Oracle", source_ok, "Read-only connectivity")
    status("MongoDB", mongo_ok, "Copilot state")

    print("\nNo database tables or sequences were created.")
    print("No application records were modified or deleted.")

    return 0 if all([
        oracle_ready,
        uvs_ok,
        source_ok,
        mongo_ok
    ]) else 1


if __name__ == "__main__":
    sys.exit(main())
