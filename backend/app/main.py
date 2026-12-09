"""
FastAPI application entry point.

Oracle Instant Client is initialized before application modules can create
Oracle connection pools.

Run from backend:
    python -m uvicorn app.main:app --reload --port 8000
"""
from __future__ import annotations

import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

import oracledb
from dotenv import load_dotenv


# ---------------------------------------------------------------------------
# Environment and Oracle Thick Mode must be configured before app imports.
# ---------------------------------------------------------------------------
BACKEND_DIR = Path(__file__).resolve().parents[1]
ENV_FILE = BACKEND_DIR / ".env"

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)
boot_log = logging.getLogger("app.bootstrap")

# Test-only switch (set by backend/tests/conftest.py). Production never sets it, so Thick Mode
# initialisation and the backend/.env requirement below are unchanged for the real server.
SKIP_ORACLE_CLIENT_INIT = os.getenv("IDC_SKIP_ORACLE_CLIENT_INIT") == "1"

if ENV_FILE.exists():
    load_dotenv(ENV_FILE, override=False)
    boot_log.info("[BOOT] Loaded local environment file: %s", ENV_FILE)
else:
    boot_log.info(
        "[BOOT] No .env file found. Using environment variables provided by the host."
    )


def initialize_oracle_client() -> None:
    started = time.perf_counter()
    client_dir = os.getenv("ORACLE_CLIENT_LIB_DIR")

    if not client_dir:
        raise RuntimeError("ORACLE_CLIENT_LIB_DIR is missing in backend/.env")

    client_path = Path(client_dir)
    if not client_path.is_dir():
        raise RuntimeError(f"Oracle Client directory does not exist: {client_path}")
    if not (client_path / "oci.dll").is_file():
        raise RuntimeError(f"oci.dll not found in Oracle Client directory: {client_path}")

    try:
        if oracledb.is_thin_mode():
            boot_log.info("[ORACLE] Initializing Thick Mode from %s", client_path)
            oracledb.init_oracle_client(lib_dir=str(client_path))

        if oracledb.is_thin_mode():
            raise RuntimeError("Oracle Client initialization did not enable Thick Mode")

        boot_log.info(
            "[ORACLE] Thick Mode ready in %.2fs",
            time.perf_counter() - started,
        )
    except Exception:
        boot_log.exception("[ORACLE] Thick Mode initialization failed")
        raise


if SKIP_ORACLE_CLIENT_INIT:
    boot_log.warning("[ORACLE] IDC_SKIP_ORACLE_CLIENT_INIT=1: Thick Mode initialisation skipped (tests only)")
else:
    initialize_oracle_client()


# ---------------------------------------------------------------------------
# Application imports (after Oracle Thick Mode initialization).
# ---------------------------------------------------------------------------
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes_chat_ingest_terms import router as chat_router
from app.api.routes_core import router as core_router
from app.api.routes_documents import router as doc_router
from app.core.config import Settings, get_settings
from app.core.container import Container
from app.core.exceptions import CopilotError
from app.core.logging_config import configure_logging
from app.core.perf import new_request_id

log = logging.getLogger("app")


def create_app(
    settings: Settings | None = None,
    container: Container | None = None,
) -> FastAPI:
    app_started = time.perf_counter()
    settings = settings or get_settings()

    configure_logging(settings.log_level, settings.log_dir)

    if settings.jwt_secret == "change-me" and settings.environment != "development":
        raise RuntimeError("Set JWT_SECRET to a long random value outside development")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        startup_started = time.perf_counter()
        log.info("=" * 72)
        log.info("[STARTUP] Intelligent Document Copilot starting")
        log.info("[STARTUP] Oracle mode: %s", "THIN" if oracledb.is_thin_mode() else "THICK")

        if oracledb.is_thin_mode() and not SKIP_ORACLE_CLIENT_INIT:
            raise RuntimeError(
                "Oracle is running in Thin Mode. Check ORACLE_CLIENT_LIB_DIR in backend/.env."
            )

        try:
            log.info("[STARTUP] Creating service container")
            container_started = time.perf_counter()
            app.state.container = container or Container(settings)
            log.info("[STARTUP] Container created in %.2fs",
                     time.perf_counter() - container_started)

            log.info("[STARTUP] Connecting to MongoDB and validating existing UVS tables")
            services_started = time.perf_counter()
            app.state.container.startup()
            log.info("[STARTUP] Service checks completed in %.2fs",
                     time.perf_counter() - services_started)

            # Log the existing UVS inventory only; do not write or rebuild it here.
            if app.state.container.uvs is not None:
                health = app.state.container.uvs.health()
                log.info(
                    "[STARTUP] UVS ready: schema=%s documents=%s chunks=%s embeddings=%s models=%s",
                    health.get("schema"),
                    health.get("documents"),
                    health.get("chunks"),
                    health.get("embeddings"),
                    health.get("models"),
                )

            # Embedding model + search index load in a background thread: the API is usable
            # at once, and the first search no longer pays the 3-minute index build.
            warm = getattr(app.state.container, "warm_up_background", None)
            if callable(warm):
                warm()
                log.info("[STARTUP] Background warm-up started (embedding model, search index)")

            log.info(
                "[STARTUP] Application ready in %.2fs",
                time.perf_counter() - startup_started,
            )
            log.info("=" * 72)
        except Exception:
            log.exception("[STARTUP] Application startup failed")
            raise

        yield

        log.info("[SHUTDOWN] Closing application services")
        active_container = getattr(app.state, "container", None)
        if active_container is not None:
            for attr in ("uvs", "source_db", "mongo_store"):
                try:
                    # Avoid instantiating lazy cached services solely to close them.
                    service = active_container.__dict__.get(attr)
                    close = getattr(service, "close", None)
                    if callable(close):
                        close()
                        log.info("[SHUTDOWN] Closed %s", attr)
                except Exception:
                    log.exception("[SHUTDOWN] Failed to close %s", attr)
        log.info("[SHUTDOWN] Complete")

    app = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )

    @app.middleware("http")
    async def request_logging(request: Request, call_next):
        started = time.perf_counter()
        method = request.method
        path = request.url.path          # path only: query strings may carry search text
        rid = new_request_id(request.headers.get("x-request-id"))
        log.info("[HTTP] >>> rid=%s %s %s", rid, method, path)
        try:
            response = await call_next(request)
            elapsed = time.perf_counter() - started
            log.info(
                "[HTTP] <<< rid=%s %s %s status=%d duration=%.2fs",
                rid,
                method,
                path,
                response.status_code,
                elapsed,
            )
            response.headers["X-Request-ID"] = rid
            response.headers["Server-Timing"] = f"app;dur={elapsed * 1000:.1f}"
            return response
        except Exception:
            log.exception(
                "[HTTP] FAILED rid=%s %s %s duration=%.2fs",
                rid,
                method,
                path,
                time.perf_counter() - started,
            )
            raise

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Range", "X-Request-ID"],
        expose_headers=["Content-Disposition", "X-Original-Size", "Accept-Ranges", "Content-Range",
                        "Content-Length", "X-Request-ID", "Server-Timing"],
    )

    @app.exception_handler(CopilotError)
    async def copilot_error_handler(_: Request, exc: CopilotError):
        if exc.status_code >= 500:
            log.error("[COPILOT-ERROR] %s: %s", type(exc).__name__, exc.message)
        else:
            log.warning("[COPILOT-ERROR] %s: %s", type(exc).__name__, exc.message)
        retry_after = getattr(exc, "retry_after", None)     # IndexNotReadyError: index still warming up
        return JSONResponse(
            {"detail": exc.message, "error": type(exc).__name__},
            status_code=exc.status_code,
            headers={"Retry-After": str(int(retry_after))} if retry_after else None,
        )

    @app.exception_handler(ValueError)
    async def value_error_handler(_: Request, exc: ValueError):
        log.warning("[VALIDATION-ERROR] %s", exc)
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(Exception)
    async def unhandled_error_handler(_: Request, exc: Exception):
        log.exception("[UNHANDLED-ERROR] Internal application error")
        return JSONResponse({"detail": "Internal server error"}, status_code=500)

    for name, router in (
        ("core", core_router),
        ("documents", doc_router),
        ("chat_ingest_terms", chat_router),
    ):
        app.include_router(router, prefix="/api")
        log.info("[ROUTES] Registered %s router", name)

    log.info("[BOOT] FastAPI app created in %.2fs", time.perf_counter() - app_started)
    return app


app = create_app()
