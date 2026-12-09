from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=200)


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8, max_length=200)


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    top_k: int | None = Field(default=None, ge=1, le=100)
    document_type: str | None = None
    department: str | None = None
    category: str | None = None
    file_extension: str | None = None
    modified_from: datetime | None = None
    modified_to: datetime | None = None


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, max_length=36)
    document_ids: list[int] | None = Field(default=None, max_length=20)


class DocumentChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, max_length=36)


class MultiDocumentChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    document_ids: list[int] = Field(min_length=1, max_length=20)
    session_id: str | None = Field(default=None, max_length=36)


class IngestionStartRequest(BaseModel):
    mode: Literal["incremental", "full"] = "incremental"
    document_type: str | None = None
    department: str | None = None
    category: str | None = None
    source_document_ids: list[str] | None = Field(default=None, max_length=1000)
    force: bool = False
    retry_failed: bool = False


class TermCreate(BaseModel):
    original_term: str = Field(min_length=1, max_length=200)
    expanded_term: str = Field(min_length=1, max_length=500)
    term_type: Literal["ACRONYM", "SYNONYM", "TERM"] = "ACRONYM"
    confidence: float = Field(default=1.0, ge=0, le=1)
    context_keywords: str | None = Field(default=None, max_length=1000)
    document_id: int | None = None

    @field_validator("original_term", "expanded_term")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("must not be blank")
        return v


class TermUpdate(BaseModel):
    original_term: str | None = Field(default=None, max_length=200)
    expanded_term: str | None = Field(default=None, max_length=500)
    term_type: Literal["ACRONYM", "SYNONYM", "TERM"] | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    context_keywords: str | None = Field(default=None, max_length=1000)
    status: Literal["APPROVED", "SUGGESTED", "REJECTED"] | None = None


class SearchWeights(BaseModel):
    semantic: float = Field(ge=0, le=1)
    keyword: float = Field(ge=0, le=1)
    acronym: float = Field(ge=0, le=1)
    metadata: float = Field(ge=0, le=1)
