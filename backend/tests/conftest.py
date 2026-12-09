"""
Shared fixtures.

* Source repository: a SQLite file shaped like the `generic` mapping profile,
  opened through SourceDatabase (read-only guards active).
* Destination: in-memory SQLite created from the same SQLAlchemy schema used on Oracle.
* Embeddings: the offline `hash` provider (the MiniLM model is used in real runs).
* Gemini: a fake google-genai client; no network calls.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

# Tests use SQLite/fakes, so skip the Windows Oracle Instant Client (oci.dll) Thick Mode init.
os.environ.setdefault("IDC_SKIP_ORACLE_CLIENT_INIT", "1")

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.core.config import Settings  # noqa: E402
from app.core.container import Container  # noqa: E402
from app.database.engine_factory import DbParams, create_db_engine  # noqa: E402
from sample_factory import build_source_db  # noqa: E402


def has_tesseract() -> bool:
    return shutil.which("tesseract") is not None


class FakeModels:
    """Mimics client.models.generate_content of google-genai."""

    def __init__(self):
        self.calls: list[dict] = []
        self.fail_with: Exception | None = None
        self.fail_times = 0

    def generate_content(self, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        if self.fail_with is not None and self.fail_times != 0:
            self.fail_times -= 1
            raise self.fail_with
        system = config.system_instruction or ""
        last = contents[-1].parts[0].text
        if "standalone search query" in system:
            q = last.rsplit("Latest question:", 1)[-1].strip()
            return SimpleNamespace(text=f"scheduled job monitoring {q}")
        if config.response_mime_type == "application/json":
            return SimpleNamespace(text=json.dumps(["What are the monitoring steps?", "Which SQL query is used?"]))
        if "Reply with the single word OK" in last:
            return SimpleNamespace(text="OK")
        # grounded answer: quote the first source and cite it, plus an invalid citation that must be dropped
        m = re.search(r"\[1\] [^\n]*\n([^\n]+)", last)
        first = (m.group(1)[:120] if m else "nothing")
        if "SOURCES" not in last:
            return SimpleNamespace(text="I could not find this information in the retrieved document content.")
        return SimpleNamespace(text=f"According to the document, {first} [1]. Extra unsupported marker [99].")


class FakeGenAIClient:
    def __init__(self):
        self.models = FakeModels()


@pytest.fixture(scope="session")
def source_db_file(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("src") / "source_repository.db"
    build_source_db(path, include_scanned=has_tesseract())
    return path


def make_settings(tmp: Path, source_path: Path, **overrides) -> Settings:
    base = dict(
        _env_file=None, environment="test", app_store_backend="sql", jwt_secret="test-secret-value-that-is-long-enough-123", log_dir=tmp / "logs",
        source_db_type="sqlite", source_db_path=str(source_path), source_mapping_profile="generic",
        source_db_schema=None, vector_db_type="sqlite", vector_db_path=":memory:",
        embedding_provider="hash", embedding_model="hash-test-model", embedding_dimension=384,
        gemini_api_key=None, gemini_model="gemini-3.8-flash", gemini_max_retries=2,
        bootstrap_admin_username="admin", bootstrap_admin_password="admin-password-1",
        chunk_size=400, chunk_overlap=60, ocr_enabled=True, search_min_score=0.05,
        # Deterministic tests: no background warm-up, ingestion waits for its index refresh,
        # and dashboard/facet caches do not hide just-ingested data.
        search_index_warmup_on_startup=False, embedding_warmup_on_startup=False,
        search_index_refresh_wait_seconds=30.0, search_index_debounce_seconds=0.0,
        dashboard_cache_seconds=0.0, facets_cache_seconds=0.0, source_count_cache_seconds=0.0,
    )
    base.update(overrides)
    return Settings(**base)


def make_container(tmp: Path, source_path: Path, **overrides) -> tuple[Container, FakeGenAIClient]:
    settings = make_settings(tmp, source_path, **overrides)
    fake = FakeGenAIClient()
    vector_engine = create_db_engine(DbParams("sqlite", path=":memory:"))
    c = Container(settings, vector_engine=vector_engine, gemini_client=fake)
    c.startup()
    return c, fake


@pytest.fixture
def container(tmp_path, source_db_file):
    c, fake = make_container(tmp_path, source_db_file)
    c.fake_gemini = fake
    return c


@pytest.fixture(scope="module")
def indexed(tmp_path_factory, source_db_file):
    """A container with every sample document ingested once (shared by read-only tests)."""
    tmp = tmp_path_factory.mktemp("indexed")
    c, fake = make_container(tmp, source_db_file)
    c.fake_gemini = fake
    job = c.ingestion.submit("bulk", {"incremental": True}, "test", run_inline=True)
    c.job_id = job
    return c


@pytest.fixture
def client(container):
    from fastapi.testclient import TestClient
    from app.main import create_app
    app = create_app(container.settings, container)
    with TestClient(app) as tc:
        token = tc.post("/api/auth/login", json={"username": "admin", "password": "admin-password-1"}).json()
        tc.headers["Authorization"] = f"Bearer {token['access_token']}"
        tc.container = container
        yield tc
