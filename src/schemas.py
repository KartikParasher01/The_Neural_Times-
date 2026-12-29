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


class GitHubRepository(BaseModel):
    """Stable metadata contract for an AI repository (Phase 3 Developers desk).

    Uses GitHub's numeric `repo_id` instead of `full_name` because repositories
    can be renamed or transferred across owners.
    """

    model_config = ConfigDict(extra="forbid")

    repo_id: int = Field(gt=0)
    full_name: str
    owner: str
    description: str | None = None
    repo_url: HttpUrl
    language: str | None = None
    topics: list[str] = Field(default_factory=list)
    license_spdx: str | None = None
    archived: bool = False
    is_fork: bool = False
    pushed_at: datetime | None = None
    fetched_at: datetime
    category: str | None = None

    @field_validator("full_name", "owner")
    @classmethod
    def require_non_empty_repo_field(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("field must not be empty")
        return cleaned

    @field_validator("description", "language", "license_spdx", "category", mode="before")
    @classmethod
    def blank_repo_field_to_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(str(value).split())
        if not cleaned or cleaned.upper() == "NOASSERTION":
            return None
        return cleaned

    @field_validator("pushed_at", "fetched_at")
    @classmethod
    def require_repo_utc_aware(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamps must be timezone-aware")
        return value.astimezone(timezone.utc)


class RepositorySnapshot(BaseModel):
    """Point-in-time GitHub metrics observation keyed by (repo_id, snapshot_date)."""

    model_config = ConfigDict(extra="forbid")

    repo_id: int = Field(gt=0)
    snapshot_date: str
    observed_at: datetime
    stars: int = Field(ge=0)
    forks: int = Field(ge=0)
    open_issues: int = Field(ge=0)

    @field_validator("snapshot_date")
    @classmethod
    def validate_iso_date(cls, value: str) -> str:
        cleaned = value.strip()
        datetime.strptime(cleaned, "%Y-%m-%d")
        return cleaned

    @field_validator("observed_at")
    @classmethod
    def require_snapshot_utc_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware")
        return value.astimezone(timezone.utc)
