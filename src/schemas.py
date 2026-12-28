"""Pydantic data contracts for The Neural Times (Phase 1)."""

from __future__ import annotations
from datetime import datetime, timezone
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator


class SourceConfig(BaseModel):
    """Configuration entry loaded from config/sources.json."""

    model_config = ConfigDict(extra="forbid")
    source_name: str
    source_type: Literal["rss"]
    url: HttpUrl
    enabled: bool = True

    @field_validator("source_name")
    @classmethod
    def require_non_empty_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("source_name must not be empty")
        return cleaned


class SourceDocument(BaseModel):
    """Normalized source document collected from a feed (pre-editorial).

    - `article_id` is a deterministic SHA-256 hex digest of `canonical_url`.
    - `summary` is the feed-supplied excerpt/abstract, NOT an LLM summary.
    - `published_at` stays None when the source omits a valid timezone-aware date.
      We never silently substitute `fetched_at`.
    - All stored timestamps are normalized to UTC.
    """

    model_config = ConfigDict(extra="forbid")

    article_id: str
    title: str
    summary: str | None = None
    source_name: str
    source_type: str
    source_url: HttpUrl
    canonical_url: HttpUrl
    published_at: datetime | None = None
    fetched_at: datetime
    author: str | None = None
    external_id: str | None = None

    @field_validator("article_id", "title", "source_name", "source_type")
    @classmethod
    def require_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("field must not be empty")
        return cleaned

    @field_validator("summary", "author", "external_id", mode="before")
    @classmethod
    def blank_to_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            return str(value).strip() or None
        return value.strip() or None

    @field_validator("published_at", "fetched_at")
    @classmethod
    def require_utc_aware(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamps must be timezone-aware")
        return value.astimezone(timezone.utc)


class ResearchPaper(BaseModel):
    """Normalized research paper record for the evergreen Research Library (Phase 2).

    - `arxiv_id` is the stable base ID (e.g. '1706.03762'), without version suffix.
    - `version` (e.g. 'v7') is tracked separately so revisions update cleanly
      instead of creating duplicate papers.
    - `publication_status` defaults to 'preprint' until human/bibliographic review.
    """

    model_config = ConfigDict(extra="forbid")

    arxiv_id: str
    version: str | None = None
    title: str
    abstract: str | None = None
    authors: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    primary_category: str | None = None
    published_at: datetime | None = None
    updated_at: datetime | None = None
    fetched_at: datetime
    abs_url: HttpUrl
    pdf_url: HttpUrl | None = None
    doi: str | None = None
    journal_ref: str | None = None
    publication_status: Literal["preprint", "published", "corrected", "retracted"] = "preprint"
    is_foundational: bool = False

    @field_validator("arxiv_id", "title")
    @classmethod
    def require_non_empty_paper_field(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("field must not be empty")
        return cleaned

    @field_validator("version", "abstract", "primary_category", "doi", "journal_ref", mode="before")
    @classmethod
    def blank_paper_field_to_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(str(value).split())
        return cleaned or None

    @field_validator("published_at", "updated_at", "fetched_at")
    @classmethod
    def require_paper_utc_aware(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamps must be timezone-aware")
        return value.astimezone(timezone.utc)
