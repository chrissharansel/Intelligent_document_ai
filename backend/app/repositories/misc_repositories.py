"""Terms, ingestion logs/jobs, access logs, chat, users, search history, settings."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy import and_, delete, desc, func, insert, or_, select, true, update

from app.database.vector_db import VectorDatabase
from app.models.tables import (app_settings, app_users, chat_messages, chat_sessions, document_access_logs,
                               document_terms, documents, ingestion_jobs, ingestion_logs, search_history, local_now)


def _rows(result) -> list[dict]:
    return [dict(r._mapping) for r in result]


class TermRepository:
    def __init__(self, db: VectorDatabase):
        self.db = db

    def list(self, *, status: str | None = None, term_type: str | None = None, source: str | None = None,
             search: str | None = None, document_id: int | None = None, global_only: bool = False,
             offset: int = 0, limit: int = 200) -> tuple[list[dict], int]:
        conds = []
        if status:
            conds.append(document_terms.c.status == status)
        if term_type:
            conds.append(document_terms.c.term_type == term_type)
        if source:
            conds.append(document_terms.c.source == source)
        if document_id is not None:
            conds.append(document_terms.c.document_id == document_id)
        if global_only:
            conds.append(document_terms.c.document_id.is_(None))
        if search:
            like = f"%{search.lower()}%"
            conds.append(or_(func.lower(document_terms.c.original_term).like(like),
                             func.lower(document_terms.c.expanded_term).like(like)))
        where = and_(*conds) if conds else true()
        with self.db.connect() as c:
            total = c.execute(select(func.count()).select_from(document_terms).where(where)).scalar_one()
            rows = _rows(c.execute(
                select(document_terms, documents.c.document_name)
                .select_from(document_terms.outerjoin(documents, documents.c.document_id == document_terms.c.document_id))
                .where(where).order_by(document_terms.c.original_term, document_terms.c.term_id)
                .offset(offset).limit(limit)))
        return rows, total

    def active_terms(self) -> list[dict]:
        """Everything the terminology service uses: approved terms (global + per document)."""
        with self.db.connect() as c:
            return _rows(c.execute(select(document_terms).where(document_terms.c.status == "APPROVED")))

    def fingerprint(self) -> tuple:
        with self.db.connect() as c:
            return tuple(c.execute(select(func.count(), func.max(document_terms.c.updated_date),
                                          func.sum(document_terms.c.term_id))).first())

    def get(self, term_id: int) -> dict | None:
        with self.db.connect() as c:
            r = c.execute(select(document_terms).where(document_terms.c.term_id == term_id)).first()
        return dict(r._mapping) if r else None

    def find(self, original: str, expanded: str, document_id: int | None) -> dict | None:
        doc_cond = (document_terms.c.document_id.is_(None) if document_id is None
                    else document_terms.c.document_id == document_id)
        with self.db.connect() as c:
            r = c.execute(select(document_terms).where(and_(
                func.upper(document_terms.c.original_term) == original.upper(),
                func.lower(document_terms.c.expanded_term) == expanded.lower(), doc_cond))).first()
        return dict(r._mapping) if r else None

    def create(self, **values) -> int:
        with self.db.begin() as c:
            return int(c.execute(insert(document_terms).values(**values)).inserted_primary_key[0])

    def update(self, term_id: int, **values) -> bool:
        with self.db.begin() as c:
            return c.execute(update(document_terms).where(document_terms.c.term_id == term_id)
                             .values(**values, updated_date=local_now())).rowcount > 0

    def delete(self, term_id: int) -> bool:
        with self.db.begin() as c:
            return c.execute(delete(document_terms).where(document_terms.c.term_id == term_id)).rowcount > 0


class IngestionLogRepository:
    def __init__(self, db: VectorDatabase):
        self.db = db

    def start(self, stage: str, source_document_id: str | None, document_id: int | None = None,
              job_id: int | None = None) -> int:
        with self.db.begin() as c:
            return int(c.execute(insert(ingestion_logs).values(
                job_id=job_id, source_document_id=source_document_id, document_id=document_id,
                processing_stage=stage, status="PROCESSING")).inserted_primary_key[0])

    def finish(self, log_id: int, status: str, error: str | None = None, document_id: int | None = None) -> None:
        vals = {"status": status, "completed_at": local_now(), "error_message": (error or None) and error[:4000]}
        if document_id is not None:
            vals["document_id"] = document_id
        with self.db.begin() as c:
            c.execute(update(ingestion_logs).where(ingestion_logs.c.log_id == log_id).values(**vals))

    def list(self, *, status: str | None = None, source_document_id: str | None = None, job_id: int | None = None,
             limit: int = 200) -> list[dict]:
        conds = []
        if status:
            conds.append(ingestion_logs.c.status == status)
        if source_document_id:
            conds.append(ingestion_logs.c.source_document_id == source_document_id)
        if job_id:
            conds.append(ingestion_logs.c.job_id == job_id)
        with self.db.connect() as c:
            return _rows(c.execute(select(ingestion_logs).where(and_(*conds) if conds else true())
                                   .order_by(desc(ingestion_logs.c.log_id)).limit(limit)))

    # jobs
    def create_job(self, job_type: str, scope: dict, started_by: str | None) -> int:
        with self.db.begin() as c:
            return int(c.execute(insert(ingestion_jobs).values(job_type=job_type, scope=scope, status="PENDING",
                                                               started_by=started_by)).inserted_primary_key[0])

    def update_job(self, job_id: int, **values) -> None:
        with self.db.begin() as c:
            c.execute(update(ingestion_jobs).where(ingestion_jobs.c.job_id == job_id).values(**values))

    def get_job(self, job_id: int) -> dict | None:
        with self.db.connect() as c:
            r = c.execute(select(ingestion_jobs).where(ingestion_jobs.c.job_id == job_id)).first()
        return dict(r._mapping) if r else None

    def recent_jobs(self, limit: int = 10) -> list[dict]:
        with self.db.connect() as c:
            return _rows(c.execute(select(ingestion_jobs).order_by(desc(ingestion_jobs.c.job_id)).limit(limit)))

    def mark_stale_jobs(self) -> None:
        """Jobs left RUNNING by a previous process are marked INTERRUPTED at start-up."""
        with self.db.begin() as c:
            c.execute(update(ingestion_jobs).where(ingestion_jobs.c.status.in_(["PENDING", "RUNNING"]))
                      .values(status="INTERRUPTED", completed_at=local_now()))
            c.execute(update(documents).where(documents.c.ingestion_status == "PROCESSING")
                      .values(ingestion_status="FAILED", error_message="Interrupted by application restart"))


class AccessLogRepository:
    def __init__(self, db: VectorDatabase):
        self.db = db

    def log(self, document_id: int, action: str, user_id: int | None, username: str | None, ip: str | None) -> None:
        with self.db.begin() as c:
            c.execute(insert(document_access_logs).values(document_id=document_id, action=action, user_id=user_id,
                                                          username=username, client_ip=ip))

    def recent_documents(self, user_id: int | None = None, limit: int = 10) -> list[dict]:
        sub = (select(document_access_logs.c.document_id, func.max(document_access_logs.c.accessed_at).label("last"))
               .where(document_access_logs.c.user_id == user_id if user_id else true())
               .group_by(document_access_logs.c.document_id).subquery())
        with self.db.connect() as c:
            return _rows(c.execute(
                select(documents.c.document_id, documents.c.document_name, documents.c.document_title,
                       documents.c.file_extension, sub.c.last.label("last_accessed"))
                .join(sub, sub.c.document_id == documents.c.document_id)
                .order_by(desc(sub.c.last)).limit(limit)))


class ChatRepository:
    def __init__(self, db: VectorDatabase):
        self.db = db

    def create_session(self, user_id: int, document_ids: list[int], title: str) -> str:
        sid = str(uuid.uuid4())
        with self.db.begin() as c:
            c.execute(insert(chat_sessions).values(
                session_id=sid, user_id=user_id, document_id=document_ids[0] if len(document_ids) == 1 else None,
                document_ids=document_ids, session_title=title[:500]))
        return sid

    def get_session(self, session_id: str) -> dict | None:
        with self.db.connect() as c:
            r = c.execute(select(chat_sessions).where(chat_sessions.c.session_id == session_id)).first()
        return dict(r._mapping) if r else None

    def list_sessions(self, user_id: int, limit: int = 50) -> list[dict]:
        with self.db.connect() as c:
            return _rows(c.execute(select(chat_sessions).where(chat_sessions.c.user_id == user_id)
                                   .order_by(desc(chat_sessions.c.updated_date)).limit(limit)))

    def add_message(self, session_id: str, role: str, content: str, citations: list | None = None) -> int:
        with self.db.begin() as c:
            mid = c.execute(insert(chat_messages).values(session_id=session_id, role=role, message_content=content,
                                                         citations=citations)).inserted_primary_key[0]
            c.execute(update(chat_sessions).where(chat_sessions.c.session_id == session_id)
                      .values(updated_date=local_now()))
        return int(mid)

    def messages(self, session_id: str, limit: int | None = None) -> list[dict]:
        q = select(chat_messages).where(chat_messages.c.session_id == session_id)
        with self.db.connect() as c:
            if limit:
                rows = _rows(c.execute(q.order_by(desc(chat_messages.c.message_id)).limit(limit)))
                return list(reversed(rows))
            return _rows(c.execute(q.order_by(chat_messages.c.message_id)))

    def delete_session(self, session_id: str) -> bool:
        with self.db.begin() as c:
            c.execute(delete(chat_messages).where(chat_messages.c.session_id == session_id))
            return c.execute(delete(chat_sessions).where(chat_sessions.c.session_id == session_id)).rowcount > 0


class UserRepository:
    def __init__(self, db: VectorDatabase):
        self.db = db

    def get_by_username(self, username: str) -> dict | None:
        with self.db.connect() as c:
            r = c.execute(select(app_users).where(func.lower(app_users.c.username) == username.lower())).first()
        return dict(r._mapping) if r else None

    def get(self, user_id: int) -> dict | None:
        with self.db.connect() as c:
            r = c.execute(select(app_users).where(app_users.c.user_id == user_id)).first()
        return dict(r._mapping) if r else None

    def count(self) -> int:
        with self.db.connect() as c:
            return c.execute(select(func.count()).select_from(app_users)).scalar_one()

    def create(self, username: str, password_hash: str, role: str = "USER", full_name: str | None = None,
               departments: list[str] | None = None) -> int:
        with self.db.begin() as c:
            return int(c.execute(insert(app_users).values(
                username=username, password_hash=password_hash, role=role, full_name=full_name,
                departments=",".join(departments) if departments else None)).inserted_primary_key[0])

    def update(self, user_id: int, **values) -> None:
        with self.db.begin() as c:
            c.execute(update(app_users).where(app_users.c.user_id == user_id).values(**values))

    def list(self) -> list[dict]:
        with self.db.connect() as c:
            return _rows(c.execute(select(app_users.c.user_id, app_users.c.username, app_users.c.full_name,
                                          app_users.c.role, app_users.c.departments, app_users.c.active)
                                   .order_by(app_users.c.username)))


class SearchHistoryRepository:
    def __init__(self, db: VectorDatabase):
        self.db = db

    def add(self, user_id: int | None, query: str, expanded: str | None, filters: dict | None, count: int,
            duration_ms: int) -> None:
        with self.db.begin() as c:
            c.execute(insert(search_history).values(user_id=user_id, query_text=query[:1000],
                                                    expanded_query=(expanded or "")[:4000], filters=filters,
                                                    result_count=count, duration_ms=duration_ms))

    def for_user(self, user_id: int, limit: int = 20) -> list[dict]:
        with self.db.connect() as c:
            return _rows(c.execute(select(search_history).where(search_history.c.user_id == user_id)
                                   .order_by(desc(search_history.c.search_id)).limit(limit)))

    def popular(self, prefix: str | None = None, limit: int = 8) -> list[str]:
        q = select(search_history.c.query_text, func.count().label("n")).where(search_history.c.result_count > 0)
        if prefix:
            q = q.where(func.lower(search_history.c.query_text).like(f"{prefix.lower()}%"))
        with self.db.connect() as c:
            return [r[0] for r in c.execute(q.group_by(search_history.c.query_text)
                                            .order_by(desc("n")).limit(limit))]

    def activity(self, days: int = 14) -> list[dict]:
        since = local_now() - timedelta(days=days)
        with self.db.connect() as c:
            rows = c.execute(select(search_history.c.created_date).where(search_history.c.created_date >= since))
            counts: dict[str, int] = {}
            for (d,) in rows:
                key = (d if isinstance(d, datetime) else datetime.fromisoformat(str(d))).strftime("%Y-%m-%d")
                counts[key] = counts.get(key, 0) + 1
        out = []
        for i in range(days - 1, -1, -1):
            day = (local_now() - timedelta(days=i)).strftime("%Y-%m-%d")
            out.append({"date": day, "searches": counts.get(day, 0)})
        return out

    def total(self) -> int:
        with self.db.connect() as c:
            return c.execute(select(func.count()).select_from(search_history)).scalar_one()


class SettingsRepository:
    def __init__(self, db: VectorDatabase):
        self.db = db

    def get(self, key: str):
        with self.db.connect() as c:
            r = c.execute(select(app_settings.c.setting_value).where(app_settings.c.setting_key == key)).first()
        return r[0] if r else None

    def set(self, key: str, value, updated_by: str | None) -> None:
        with self.db.begin() as c:
            exists = c.execute(select(app_settings.c.setting_key).where(app_settings.c.setting_key == key)).first()
            if exists:
                c.execute(update(app_settings).where(app_settings.c.setting_key == key)
                          .values(setting_value=value, updated_by=updated_by, updated_date=local_now()))
            else:
                c.execute(insert(app_settings).values(setting_key=key, setting_value=value, updated_by=updated_by))
