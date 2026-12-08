
"""
FastAPI application entry point.

Oracle Instant Client is initialized before any Oracle
connection pool is created.

Run:
    python -m uvicorn app.main:app --reload --port 8000
"""

from __future__ import annotations

import os
import logging
import time
from pathlib import Path
from contextlib import asynccontextmanager

import oracledb
from dotenv import load_dotenv


# ---------------------------------------------------------
# 1. Initialize logging as early as possible
# ---------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format=(
        "%(asctime)s | %(levelname)-8s | "
        "%(name)s | %(message)s"
    ),
    datefmt="%Y-%m-%d %H:%M:%S"
)

log = logging.getLogger("app.startup")


def log_step(step: str, message: str):
    log.info("[STARTUP] [%s] %s", step, message)


# ---------------------------------------------------------
# 2. Load backend environment
# ---------------------------------------------------------

BACKEND_DIR = Path(__file__).resolve().parents[1]
ENV_FILE = BACKEND_DIR / ".env"

log_step("1/5", f"Backend directory: {BACKEND_DIR}")
log_step("1/5", f"Loading environment file: {ENV_FILE}")

if not ENV_FILE.exists():
    raise RuntimeError(f"Backend .env file not found: {ENV_FILE}")

load_dotenv(ENV_FILE, override=True)

log_step("1/5", "Environment variables loaded successfully")


# ---------------------------------------------------------
# 3. Initialize Oracle Thick Mode
# ---------------------------------------------------------

def initialize_oracle_client():

    start_time = time.perf_counter()

    log_step("2/5", "Starting Oracle Client initialization")

    client_dir = os.getenv("ORACLE_CLIENT_LIB_DIR")

    if not client_dir:
        raise RuntimeError(
            "ORACLE_CLIENT_LIB_DIR is missing in backend/.env"
        )

    client_path = Path(client_dir)

    log_step("2/5", f"Oracle Client directory: {client_path}")

    if not client_path.exists():
        raise RuntimeError(
            f"Oracle Client directory does not exist: {client_path}"
        )

    if not (client_path / "oci.dll").exists():
        raise RuntimeError(
            f"oci.dll not found in Oracle Client directory: {client_path}"
        )

    try:

        if oracledb.is_thin_mode():

            log_step(
                "2/5",
                "Oracle is currently in Thin Mode. Initializing Thick Mode."
            )

            oracledb.init_oracle_client(
                lib_dir=str(client_path)
            )

        if oracledb.is_thin_mode():
            raise RuntimeError(
                "Oracle Client initialization did not enable Thick Mode"
            )

        elapsed = time.perf_counter() - start_time

        log_step(
            "2/5",
            f"Oracle Client initialized successfully in {elapsed:.2f}s"
        )

        log.info("[ORACLE] Connection mode: THICK")
        log.info("[ORACLE] Client directory: %s", client_path)

    except Exception:
        log.exception("[ORACLE] Oracle Client initialization failed")
        raise


# IMPORTANT:
# Must happen before importing application modules that
# create Oracle connections or pools.

initialize_oracle_client()


# ---------------------------------------------------------
# 4. Import application modules
# ---------------------------------------------------------

log_step("3/5", "Importing FastAPI and application modules")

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

log = logging.getLogger("app")


# ---------------------------------------------------------
# 5. Request logging middleware
# ---------------------------------------------------------

def add_request_logging(app: FastAPI):

    @app.middleware("http")
    async def request_logging(request: Request, call_next):

        start_time = time.perf_counter()

        method = request.method
        path = request.url.path

        log.info(
            "[HTTP] >>> %s %s",
            method,
            path
        )

        try:

            response = await call_next(request)

            elapsed = time.perf_counter() - start_time

            log.info(
                "[HTTP] <<< %s %s | Status=%s | Duration=%.2fs",
                method,
                path,
                response.status_code,
                elapsed
            )

            return response

        except Exception:

            elapsed = time.perf_counter() - start_time

            log.exception(
                "[HTTP] FAILED %s %s | Duration=%.2fs",
                method,
                path,
                elapsed
            )

            raise


# ---------------------------------------------------------
# 6. Create FastAPI application
# ---------------------------------------------------------

def create_app(
    settings: Settings | None = None,
    container: Container | None = None
) -> FastAPI:

    app_start = time.perf_counter()

    log_step("4/5", "Creating FastAPI application")

    settings = settings or get_settings()

    configure_logging(
        settings.log_level,
        settings.log_dir
    )

    # Re-create logger after application logging configuration.
    global log
    log = logging.getLogger("app")

    log.info("[APP] Application name: %s", settings.app_name)
    log.info("[APP] Environment: %s", settings.environment)
    log.info("[APP] Log level: %s", settings.log_level)

    if (
        settings.jwt_secret == "change-me"
        and settings.environment != "development"
    ):
        raise RuntimeError(
            "Set JWT_SECRET to a long random value outside development"
        )

    # -----------------------------------------------------
    # Application lifespan
    # -----------------------------------------------------

    @asynccontextmanager
    async def lifespan(app: FastAPI):

        startup_start = time.perf_counter()

        log.info("=" * 70)
        log.info("[LIFESPAN] APPLICATION STARTUP BEGIN")
        log.info("=" * 70)

        # Step 1: Oracle mode validation
        log.info("[LIFESPAN] Step 1/4: Checking Oracle Client mode")

        if oracledb.is_thin_mode():
            raise RuntimeError(
                "Oracle is running in Thin Mode. "
                "Check Oracle Client initialization."
            )

        log.info("[LIFESPAN] Oracle Client mode: THICK")

        # Step 2: Container creation
        log.info("[LIFESPAN] Step 2/4: Creating application container")

        container_start = time.perf_counter()

        try:

            app.state.container = container or Container(settings)

            log.info(
                "[LIFESPAN] Container created in %.2fs",
                time.perf_counter() - container_start
            )

        except Exception:

            log.exception(
                "[LIFESPAN] Failed to create application container"
            )

            raise

        # Step 3: Initialize application services
        log.info("[LIFESPAN] Step 3/4: Initializing application services")

        service_start = time.perf_counter()

        try:

            log.info("[SERVICES] Container startup started")

            app.state.container.startup()

            log.info(
                "[SERVICES] Container startup completed in %.2fs",
                time.perf_counter() - service_start
            )

        except Exception:

            log.exception(
                "[SERVICES] Container startup failed"
            )

            raise

        # Step 4: Startup completed
        total_startup = time.perf_counter() - startup_start

        log.info("[LIFESPAN] Step 4/4: Startup completed")
        log.info("=" * 70)
        log.info(
            "[LIFESPAN] APPLICATION STARTUP SUCCESSFUL | Total=%.2fs",
            total_startup
        )
        log.info("=" * 70)

        yield

        # -------------------------------------------------
        # Shutdown
        # -------------------------------------------------

        log.info("=" * 70)
        log.info("[LIFESPAN] APPLICATION SHUTDOWN BEGIN")
        log.info("=" * 70)

        shutdown_start = time.perf_counter()

        try:

            uvs = app.state.container.uvs

            if uvs is not None and hasattr(uvs, "close"):

                log.info("[SHUTDOWN] Closing UVS connection")

                uvs.close()

                log.info("[SHUTDOWN] UVS connection closed")

        except Exception:

            log.exception("[SHUTDOWN] Error closing UVS connection")

        try:

            source_db = app.state.container.source_db

            if source_db is not None and hasattr(source_db, "close"):

                log.info("[SHUTDOWN] Closing source database")

                source_db.close()

                log.info("[SHUTDOWN] Source database closed")

        except Exception:

            log.exception(
                "[SHUTDOWN] Error closing source database"
            )

        log.info(
            "[SHUTDOWN] Completed in %.2fs",
            time.perf_counter() - shutdown_start
        )

        log.info("=" * 70)
        log.info("[LIFESPAN] APPLICATION SHUTDOWN COMPLETE")
        log.info("=" * 70)

    # -----------------------------------------------------
    # FastAPI instance
    # -----------------------------------------------------

    app = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json"
    )

    add_request_logging(app)

    # -----------------------------------------------------
    # CORS
    # -----------------------------------------------------

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
        expose_headers=[
            "Content-Disposition",
            "X-Original-Size"
        ]
    )

    # -----------------------------------------------------
    # Exception handlers
    # -----------------------------------------------------

    @app.exception_handler(CopilotError)
    async def copilot_error_handler(
        request: Request,
        exc: CopilotError
    ):

        if exc.status_code >= 500:
            log.error(
                "[COPILOT-ERROR] %s: %s",
                type(exc).__name__,
                exc.message
            )

        else:
            log.warning(
                "[COPILOT-ERROR] %s: %s",
                type(exc).__name__,
                exc.message
            )

        return JSONResponse(
            {
                "detail": exc.message,
                "error": type(exc).__name__
            },
            status_code=exc.status_code
        )

    @app.exception_handler(ValueError)
    async def value_error_handler(
        request: Request,
        exc: ValueError
    ):

        log.exception("[VALIDATION-ERROR] ValueError")

        return JSONResponse(
            {"detail": str(exc)},
            status_code=400
        )

    @app.exception_handler(Exception)
    async def unhandled_error_handler(
        request: Request,
        exc: Exception
    ):

        log.exception(
            "[UNHANDLED-ERROR] Internal application error"
        )

        return JSONResponse(
            {"detail": "Internal server error"},
            status_code=500
        )

    # -----------------------------------------------------
    # Register API routes
    # -----------------------------------------------------

    log.info("[ROUTES] Registering API routers")

    for router_name, router in (
        ("core", core_router),
        ("documents", doc_router),
        ("chat_ingest_terms", chat_router)
    ):

        log.info("[ROUTES] Registering %s router", router_name)

        app.include_router(
            router,
            prefix="/api"
        )

        log.info("[ROUTES] %s router registered", router_name)

    log.info(
        "[APP] FastAPI application created in %.2fs",
        time.perf_counter() - app_start
    )

    return app


# ---------------------------------------------------------
# 7. Application instance
# ---------------------------------------------------------

log_step("5/5", "Creating application instance")

app = create_app()

log.info("[APP] Application module loaded successfully")
