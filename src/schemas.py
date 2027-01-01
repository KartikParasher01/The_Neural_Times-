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
    category_hint: str | None = None
    credibility_tier: Literal["primary", "reputable_press", "research", "community"] = "reputable_press"
    region: Literal["India", "China", "United States", "Europe", "Asia-Pacific", "Global"] = "Global"
    requires_ai_filter: bool = False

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
    image_url: str | None = None
    image_alt: str | None = None
    image_source: str | None = None
    image_credit: str | None = None
    image_license: str | None = None
    image_extraction_status: Literal["pending", "extracted", "fallback", "failed"] = "pending"
    image_usage_eligibility: Literal[
        "pending", "eligible_editorial_link", "fallback_cc0", "ineligible"
    ] = "pending"
    primary_category: str | None = None
    secondary_tags: list[str] = Field(default_factory=list)
    region_tags: list[str] = Field(default_factory=list)
    editorial_format: str | None = None
    content_kind: Literal["fact", "opinion", "rumour", "discussion"] = "fact"

    @field_validator("article_id", "title", "source_name", "source_type")
    @classmethod
    def require_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("field must not be empty")
        return cleaned

    @field_validator(
        "summary",
        "author",
        "external_id",
        "image_url",
        "image_alt",
        "image_source",
        "image_credit",
        "image_license",
        mode="before",
    )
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


ModelCategory = Literal[
    "General-purpose LLMs",
    "Reasoning",
    "Coding",
    "Multimodal",
    "Image generation",
    "Video generation",
    "Audio and speech",
    "Embeddings",
    "Rerankers",
]


class ModelReleaseEvent(BaseModel):
    """Single dated milestone inside a model's release history."""

    model_config = ConfigDict(extra="forbid")

    date: str
    version: str
    note: str


class ModelBenchmarkSnapshot(BaseModel):
    """Cohort-aware benchmark record attached to a model version.

    Values stay None when unavailable; never fabricate scores or mix cohorts.
    """

    model_config = ConfigDict(extra="forbid")

    benchmark_name: str
    cohort: str
    metric: str
    value: float | None = None
    unit: str = "%"
    direction: Literal["higher", "lower"] = "higher"
    source_url: HttpUrl | None = None
    source_type: Literal["vendor", "independent", "sample"] = "sample"
    verification_status: Literal["verified", "incomplete", "non_comparable", "sample"] = "sample"


class ModelVersion(BaseModel):
    """Scalable data contract for the Global AI Model Directory (Phase 4).

    Unknown prices, context limits, speeds, and benchmarks stay None (never invented).
    Every record carries source provenance, last_verified date, and data_status.
    """

    model_config = ConfigDict(extra="forbid")

    model_id: str
    slug: str
    name: str
    family: str
    version: str
    developer: str
    country: str
    logo_code: str
    logo_color: str = "#231f1b"
    short_description: str
    overview: str
    categories: list[ModelCategory] = Field(min_length=1)
    primary_capabilities: list[str] = Field(default_factory=list)
    use_cases: list[str] = Field(default_factory=list)
    strengths: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    input_modalities: list[str] = Field(default_factory=list)
    output_modalities: list[str] = Field(default_factory=list)
    access_type: Literal["proprietary_api", "open_weights", "both", "research_access"]
    api_pricing_tier: Literal["free", "freemium", "paid", "none"]
    license_name: str
    license_type: Literal["proprietary", "permissive", "restrictive", "unknown"]
    context_window: int | None = Field(default=None, ge=0)
    max_input_tokens: int | None = Field(default=None, ge=0)
    max_output_tokens: int | None = Field(default=None, ge=0)
    input_price_per_1m: float | None = Field(default=None, ge=0)
    output_price_per_1m: float | None = Field(default=None, ge=0)
    cached_input_price_per_1m: float | None = Field(default=None, ge=0)
    pricing_unit: str = "USD per 1M tokens"
    pricing_note: str | None = None
    pricing_currency: str = "USD"
    supported_features: list[str] = Field(default_factory=list)
    release_date: str | None = None
    release_history: list[ModelReleaseEvent] = Field(default_factory=list)
    inference_speed_note: str | None = None
    task_suitability: str | None = None
    python_example: str | None = None
    docs_url: HttpUrl | None = None
    model_card_url: HttpUrl | None = None
    repo_url: HttpUrl | None = None
    source_url: HttpUrl | None = None
    last_verified: str | None = None
    data_status: Literal["verified", "sample", "partial"] = "sample"
    benchmarks: list[ModelBenchmarkSnapshot] = Field(default_factory=list)

    @field_validator("model_id", "slug", "name", "family", "version", "developer", "country", "logo_code")
    @classmethod
    def require_non_empty_model_field(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("field must not be empty")
        return cleaned

    @field_validator("release_date", "last_verified", mode="before")
    @classmethod
    def validate_optional_iso_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        if not cleaned:
            return None
        datetime.strptime(cleaned, "%Y-%m-%d")
        return cleaned
