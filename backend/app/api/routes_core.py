"""Auth, health, dashboard and settings endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.deps import get_container, get_current_user, require_admin
from app.core.container import Container
from app.core.security import CurrentUser, create_access_token, hash_password, verify_password
from app.schemas.requests import ChangePasswordRequest, LoginRequest, SearchWeights

router = APIRouter()


# --------------------------------------------------------------------------- auth
@router.post("/auth/login", tags=["auth"])
def login(body: LoginRequest, c: Container = Depends(get_container)):
    row = c.repos.users.get_by_username(body.username)
    if not row or row.get("active") != "Y" or not verify_password(body.password, row["password_hash"]):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid username or password")
    user = CurrentUser(row["user_id"], row["username"], row["role"], row.get("full_name"))
    s = c.settings
    token = create_access_token(user, s.jwt_secret, s.jwt_algorithm, s.jwt_expire_minutes)
    return {"access_token": token, "token_type": "bearer", "expires_in": s.jwt_expire_minutes * 60,
            "user": {"user_id": user.user_id, "username": user.username, "role": user.role,
                     "full_name": user.full_name}}


@router.get("/auth/me", tags=["auth"])
def me(user: CurrentUser = Depends(get_current_user)):
    return {"user_id": user.user_id, "username": user.username, "role": user.role, "full_name": user.full_name,
            "departments": user.departments}


@router.post("/auth/change-password", tags=["auth"])
def change_password(body: ChangePasswordRequest, user: CurrentUser = Depends(get_current_user),
                    c: Container = Depends(get_container)):
    row = c.repos.users.get(user.user_id)
    if not verify_password(body.current_password, row["password_hash"]):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Current password is incorrect")
    c.repos.users.update(user.user_id, password_hash=hash_password(body.new_password))
    return {"status": "ok"}


# --------------------------------------------------------------------------- health
def _probe(fn):
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "detail": str(getattr(exc, "message", exc))[:500]}


@router.get("/health", tags=["health"])
def health(c: Container = Depends(get_container)):
    return {"status": "ok", "app": c.settings.app_name}


@router.get("/health/source-db", tags=["health"])
def health_source(c: Container = Depends(get_container), _: CurrentUser = Depends(get_current_user)):
    return _probe(c.source_db.health)


@router.get("/health/app-db", tags=["health"])
def health_app_db(c: Container = Depends(get_container), _: CurrentUser = Depends(get_current_user)):
    if c.mongo_store is not None:
        return _probe(c.mongo_store.health)
    return _probe(c.vector_db.health)


@router.get("/health/vector-db", tags=["health"])
def health_vector(c: Container = Depends(get_container), _: CurrentUser = Depends(get_current_user)):
    return _probe(c.uvs.health if c.uvs is not None else c.vector_db.health)


@router.get("/health/embedding-model", tags=["health"])
def health_embedding(c: Container = Depends(get_container), _: CurrentUser = Depends(get_current_user)):
    return _probe(c.embedder.health)


@router.get("/health/gemini", tags=["health"])
def health_gemini(live: bool = Query(False), c: Container = Depends(get_container),
                  _: CurrentUser = Depends(get_current_user)):
    return _probe(lambda: c.gemini.health(live=live))


# --------------------------------------------------------------------------- dashboard
@router.get("/dashboard/statistics", tags=["dashboard"])
def dashboard(c: Container = Depends(get_container), user: CurrentUser = Depends(get_current_user)):
    ing = c.ingestion.status()
    return {
        "total_documents": ing["source_documents"], "indexed_documents": ing["indexed_documents"],
        "failed_documents": ing["failed_documents"], "pending_documents": ing["pending_documents"],
        "skipped_documents": ing["skipped_documents"], "total_chunks": ing["total_chunks"],
        "total_embeddings": ing["total_embeddings"], "source_error": ing["source_error"],
        "search_activity": c.repos.history.activity(14), "total_searches": c.repos.history.total(),
        "recent_documents": c.repos.access.recent_documents(None if user.is_admin else user.user_id, 8),
        "document_types": c.documents.type_distribution(), "ingestion_status": ing["status_counts"],
        "current_job": ing["current_job"],
    }


# --------------------------------------------------------------------------- settings
@router.get("/settings", tags=["settings"])
def get_settings_view(c: Container = Depends(get_container), _: CurrentUser = Depends(get_current_user)):
    s = c.settings
    return {
        "search_weights": c.search_weights(), "default_search_weights": s.search_weights,
        "search_top_k": s.search_top_k, "hybrid_search_enabled": s.hybrid_search_enabled,
        "reranker_enabled": s.reranker_enabled, "chunk_size": s.chunk_size, "chunk_overlap": s.chunk_overlap,
        "embedding_provider": s.embedding_provider, "embedding_model": s.embedding_model,
        "uvs_embedding_model_name": s.effective_uvs_embedding_model_name,
        "embedding_dimension": s.embedding_dimension, "embedding_device": s.embedding_device,
        "llm_provider": s.llm_provider, "gemini_model": s.gemini_model, "gemini_configured": bool(s.gemini_api_key),
        "source_db_type": s.source_db_type, "source_mapping_profile": c.source_db.mapping.profile,
        "application_store": s.app_store_backend, "vector_db_type": "Universal Vector Store (Oracle)", "supported_extensions": c.parser.supported_extensions,
    }


@router.put("/settings/search-weights", tags=["settings"])
def set_weights(body: SearchWeights, c: Container = Depends(get_container), user: CurrentUser = Depends(require_admin)):
    total = body.semantic + body.keyword + body.acronym + body.metadata
    if total <= 0:
        raise HTTPException(400, "At least one weight must be positive")
    weights = {k: round(v / total, 4) for k, v in body.model_dump().items()}
    c.repos.settings.set("search_weights", weights, user.username)
    return {"search_weights": weights}


@router.delete("/settings/search-weights", tags=["settings"])
def reset_weights(c: Container = Depends(get_container), user: CurrentUser = Depends(require_admin)):
    c.repos.settings.set("search_weights", None, user.username)
    return {"search_weights": c.search_weights()}


@router.get("/settings/users", tags=["settings"])
def list_users(c: Container = Depends(get_container), _: CurrentUser = Depends(require_admin)):
    return c.repos.users.list()
