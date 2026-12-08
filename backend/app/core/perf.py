"""Request IDs, structured timing logs and small in-process caches.

Nothing here talks to a database; it only measures and memoises.
Logs never include passwords, tokens or document contents.
"""
from __future__ import annotations

import contextvars
import logging
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Callable

perf_log = logging.getLogger("app.perf")

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


def new_request_id(incoming: str | None = None) -> str:
    """Start a request: reuse a safe client-supplied X-Request-ID or make one, and bind it."""
    rid = incoming if incoming and incoming.isalnum() and len(incoming) <= 32 else uuid.uuid4().hex[:12]
    request_id_var.set(rid)
    return rid


def current_request_id() -> str:
    return request_id_var.get()


def _fmt(fields: dict) -> str:
    return " ".join(f"{k}={v}" for k, v in fields.items() if v is not None)


def log_timing(event: str, seconds: float, **fields: Any) -> None:
    """One structured line: [PERF] event=... rid=... ms=... key=value ..."""
    perf_log.info("[PERF] event=%s rid=%s ms=%.1f %s", event, current_request_id(), seconds * 1000.0, _fmt(fields))


@contextmanager
def timed(event: str, **fields: Any):
    """Time a block; extra fields can be added to the yielded dict inside the block."""
    started = time.perf_counter()
    extra: dict = dict(fields)
    try:
        yield extra
    except Exception as exc:
        extra["error"] = type(exc).__name__
        log_timing(event, time.perf_counter() - started, **extra)
        raise
    log_timing(event, time.perf_counter() - started, **extra)


class TTLCache:
    """Thread-safe TTL cache with single-flight computation per key.

    Concurrent callers asking for the same missing key wait for one computation
    instead of each running the (expensive) loader. ttl_seconds <= 0 disables caching
    (the loader still runs single-flight).
    """

    def __init__(self, name: str, ttl_seconds: float, max_entries: int = 256):
        self.name = name
        self.ttl = float(ttl_seconds)
        self.max_entries = max_entries
        self._data: dict[Any, tuple[float, Any]] = {}
        self._lock = threading.Lock()
        self._key_locks: dict[Any, threading.Lock] = {}

    def get(self, key: Any):
        with self._lock:
            item = self._data.get(key)
            if item and self.ttl > 0 and time.monotonic() - item[0] < self.ttl:
                return True, item[1]
        return False, None

    def put(self, key: Any, value: Any) -> None:
        if self.ttl <= 0:
            return
        with self._lock:
            if len(self._data) >= self.max_entries and key not in self._data:
                oldest = min(self._data.items(), key=lambda kv: kv[1][0])[0]
                self._data.pop(oldest, None)
            self._data[key] = (time.monotonic(), value)

    def get_or_compute(self, key: Any, loader: Callable[[], Any]):
        hit, value = self.get(key)
        if hit:
            perf_log.debug("[CACHE] hit cache=%s key=%s", self.name, key)
            return value
        with self._lock:
            key_lock = self._key_locks.setdefault(key, threading.Lock())
        with key_lock:
            hit, value = self.get(key)          # computed by another thread while we waited
            if hit:
                return value
            started = time.perf_counter()
            value = loader()
            self.put(key, value)
            perf_log.info("[CACHE] miss cache=%s key=%s load_ms=%.1f rid=%s", self.name, key,
                          (time.perf_counter() - started) * 1000.0, current_request_id())
            return value

    def invalidate(self, key: Any = None) -> None:
        with self._lock:
            if key is None:
                self._data.clear()
            else:
                self._data.pop(key, None)
