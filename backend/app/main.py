"""FastAPI application entry point:  uvicorn app.main:app --reload"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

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


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_dir)
    if settings.jwt_secret == "change-me" and settings.environment != "development":
        raise RuntimeError("Set JWT_SECRET to a long random value outside development")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.container = container or Container(settings)
        try:
            app.state.container.startup()
        except Exception:
            log.exception("Start-up failed (check MONGO_URI and UVS_DB_* settings)")
            raise
        yield

    app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan,
                  docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origin_list, allow_credentials=False,
                       allow_methods=["GET", "POST", "PUT", "DELETE"], allow_headers=["Authorization", "Content-Type"],
                       expose_headers=["Content-Disposition", "X-Original-Size"])

    @app.exception_handler(CopilotError)
    async def _copilot_error(_: Request, exc: CopilotError):
        if exc.status_code >= 500:
            log.error("%s: %s", type(exc).__name__, exc.message)
        return JSONResponse({"detail": exc.message, "error": type(exc).__name__}, status_code=exc.status_code)

    @app.exception_handler(ValueError)
    async def _value_error(_: Request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception):
        log.exception("Unhandled error")
        return JSONResponse({"detail": "Internal server error"}, status_code=500)

    for r in (core_router, doc_router, chat_router):
        app.include_router(r, prefix="/api")
    return app


app = create_app()
