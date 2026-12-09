"""
Provider-neutral engine creation.

Each database type is a small provider class, so another engine (PostgreSQL,
SQL Server...) can be added later by registering one more provider.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import quote_plus

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

_IDENT = re.compile(r"^[A-Za-z][A-Za-z0-9_$#]{0,127}$")


def safe_identifier(name: str | None) -> str | None:
    if name is None or name == "":
        return None
    if not _IDENT.match(name):
        raise ValueError(f"Invalid database identifier: {name!r}")
    return name


@dataclass
class DbParams:
    db_type: str
    host: str | None = None
    port: int = 1521
    service: str | None = None
    user: str | None = None
    password: str | None = None
    dsn: str | None = None
    path: str | None = None
    schema: str | None = None
    pool_size: int = 5
    max_overflow: int = 5


class OracleProvider:
    name = "oracle"

    def url(self, p: DbParams) -> str:
        if not (p.user and p.password):
            raise ValueError("Oracle user and password are required")
        if p.dsn:
            return f"oracle+oracledb://{quote_plus(p.user)}:{quote_plus(p.password)}@{p.dsn}"
        if not (p.host and p.service):
            raise ValueError("Oracle host and service name (or a DSN) are required")
        return (f"oracle+oracledb://{quote_plus(p.user)}:{quote_plus(p.password)}@{p.host}:{p.port}"
                f"/?service_name={quote_plus(p.service)}")

    def create(self, p: DbParams) -> Engine:
        return create_engine(self.url(p), pool_size=p.pool_size, max_overflow=p.max_overflow,
                             pool_pre_ping=True, pool_recycle=1800, future=True)


class SqliteProvider:
    """Used for local development and the automated test-suite."""
    name = "sqlite"

    def create(self, p: DbParams) -> Engine:
        if p.path in (None, "", ":memory:"):
            engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                                   poolclass=StaticPool, future=True)
        else:
            engine = create_engine(f"sqlite:///{p.path}", connect_args={"check_same_thread": False},
                                   future=True)

        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()
        return engine


PROVIDERS = {"oracle": OracleProvider(), "sqlite": SqliteProvider()}


def create_db_engine(p: DbParams) -> Engine:
    provider = PROVIDERS.get(p.db_type.lower())
    if provider is None:
        raise ValueError(f"Unsupported database type '{p.db_type}'. Supported: {sorted(PROVIDERS)}")
    return provider.create(p)
