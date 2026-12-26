"""Pydantic data contracts for The Neural Times (Phase 1)."""

from __future__ import annotations
from datetime import datetime, timezone
from typing import Literal
from pydantic import BaseModel, ConfigDict, HttpUrl, field_validator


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
