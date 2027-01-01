"""Phase 1 RSS collector: fetch, parse, normalize, validate, and deduplicate."""

from __future__ import annotations

import calendar
import email.utils
import hashlib
import html
import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import requests
from pydantic import ValidationError

from src.news.classifier import classify_article
from src.news.image_extractor import extract_rss_image
from src.schemas import SourceConfig, SourceDocument

logger = logging.getLogger(__name__)

USER_AGENT = "TheNeuralTimes/0.1 (RSS collector; local-dev)"
DEFAULT_TIMEOUT_SECONDS = 15
DEFAULT_MAX_RETRIES = 2
DEFAULT_BACKOFF_SECONDS = 1.0
MAX_RETRY_AFTER_SECONDS = 10.0
DEFAULT_MAX_ENTRIES_PER_SOURCE = 50
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

# Strip only known tracking parameters; preserve content-defining query params.
TRACKING_QUERY_PARAMS = frozenset(
    {
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
        "ref",
        "ref_src",
        "s",
    }
)


class _TextExtractor(HTMLParser):
    """Minimal stdlib HTML-to-text extractor that ignores script/style tags."""

    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "style"}:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        tag_name = tag.lower()
        if tag_name in {"script", "style"} and self._skip_depth > 0:
            self._skip_depth -= 1
        elif tag_name in {"p", "br", "div", "li"}:
            self._parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(data)

    def get_text(self) -> str:
        # Join directly so inline tags (e.g. <b>one</b>.) do not gain stray spaces.
        return "".join(self._parts)


@dataclass
class SourceCollectionResult:
    """Outcome summary for a single source collection attempt."""

    source_name: str
    source_url: str = ""
    documents: list[SourceDocument] = field(default_factory=list)
    fetched_entries: int = 0
    skipped_invalid: int = 0
    skipped_duplicates: int = 0
    skipped_incremental: int = 0
    skipped_irrelevant: int = 0
    not_modified: bool = False
    attempts: int = 0
    max_published_at: datetime | None = None
    http_etag: str | None = None
    http_last_modified: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass(frozen=True)
class FetchResult:
    """HTTP response metadata returned by fetch_feed_with_retries."""

    content: bytes | None
    not_modified: bool = False
    attempts: int = 1
    etag: str | None = None
    last_modified: str | None = None


def clean_html_text(raw: str | None) -> str | None:
    """Strip HTML tags and normalize whitespace from untrusted feed text."""
    if not raw:
        return None
    parser = _TextExtractor()
    parser.feed(html.unescape(raw))
    parser.close()
    text = re.sub(r"\s+", " ", parser.get_text()).strip()
    return text or None


def normalize_url(raw_url: str) -> str:
    """Normalize an HTTP(S) URL for deterministic identity comparison.

    Rules:
    - Require http/https scheme and a hostname.
    - Lowercase scheme and hostname; strip default ports (:80, :443).
    - Drop URL fragments (#section).
    - Drop known tracking parameters (utm_*, fbclid, gclid, etc.).
    - Keep content-defining query parameters and sort them deterministically.
    - Strip trailing slash on non-root paths.
    """
    cleaned = raw_url.strip()
    if not cleaned:
        raise ValueError("URL must not be empty")

    parts = urlsplit(cleaned)
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported URL scheme: {scheme!r}")
    if not parts.hostname:
        raise ValueError(f"URL is missing hostname: {cleaned!r}")

    hostname = parts.hostname.lower()
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"Invalid port in URL: {cleaned!r}") from exc

    is_default_port = (scheme == "http" and port == 80) or (
        scheme == "https" and port == 443
    )
    netloc = hostname if (port is None or is_default_port) else f"{hostname}:{port}"

    path = parts.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    filtered_params = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=False)
        if not key.lower().startswith("utm_")
        and key.lower() not in TRACKING_QUERY_PARAMS
    ]
    filtered_params.sort()
    query = urlencode(filtered_params, doseq=True)

    return urlunsplit((scheme, netloc, path, query, ""))


def make_article_id(canonical_url: str) -> str:
    """Compute a stable SHA-256 hex ID from a canonical URL."""
    return hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()


def parse_published_at(entry: Mapping[str, Any]) -> datetime | None:
    """Extract a UTC timezone-aware publication timestamp, or None if unavailable.

    Never substitutes fetch time when a feed omits or corrupts the date.
    """
    for struct_key in ("published_parsed", "updated_parsed"):
        parsed_struct = entry.get(struct_key)
        if parsed_struct is not None:
            try:
                timestamp = calendar.timegm(parsed_struct)
                return datetime.fromtimestamp(timestamp, tz=timezone.utc)
            except (OverflowError, TypeError, ValueError):
                continue

    for text_key in ("published", "updated"):
        raw_date = entry.get(text_key)
        if not isinstance(raw_date, str) or not raw_date.strip():
            continue
        candidate = raw_date.strip()

        try:
            dt = email.utils.parsedate_to_datetime(candidate)
            if dt.tzinfo is not None and dt.utcoffset() is not None:
                return dt.astimezone(timezone.utc)
        except (TypeError, ValueError):
            pass

        # Python 3.10's fromisoformat does not accept a trailing 'Z'.
        iso_candidate = candidate[:-1] + "+00:00" if candidate.endswith("Z") else candidate
        try:
            dt = datetime.fromisoformat(iso_candidate)
            if dt.tzinfo is not None and dt.utcoffset() is not None:
                return dt.astimezone(timezone.utc)
        except ValueError:
            continue

    return None


def load_sources(config_path: Path) -> list[SourceConfig]:
    """Load and validate the JSON source registry."""
    raw_data = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw_data, list):
        raise ValueError("Source registry must be a JSON array")
    return [SourceConfig.model_validate(item) for item in raw_data]


def _parse_retry_after(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        delay = float(raw.strip())
    except ValueError:
        return None
    if delay < 0:
        return None
    return min(delay, MAX_RETRY_AFTER_SECONDS)


def fetch_feed_with_retries(
    url: str,
    *,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
    etag: str | None = None,
    last_modified: str | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> FetchResult:
    """Fetch raw feed bytes with bounded retries and exponential backoff.

    Retries ONLY transient failures (Timeout, ConnectionError, HTTP 429/5xx).
    Never retries permanent client errors (400, 401, 403, 404, 410).
    Supports conditional GET (If-None-Match / If-Modified-Since -> 304).
    """
    headers: dict[str, str] = {"User-Agent": USER_AGENT}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    total_attempts = max_retries + 1
    last_exc: requests.RequestException | None = None

    for attempt in range(1, total_attempts + 1):
        try:
            response = requests.get(url, headers=headers, timeout=timeout)
        except (requests.Timeout, requests.ConnectionError) as exc:
            last_exc = exc
            if attempt >= total_attempts:
                raise
            delay = min(backoff_seconds * (2 ** (attempt - 1)), MAX_RETRY_AFTER_SECONDS)
            logger.warning(
                "event=source_retry url=%s attempt=%d/%d delay=%.1fs reason=%r",
                url,
                attempt,
                total_attempts,
                delay,
                type(exc).__name__,
            )
            sleep_fn(delay)
            continue

        if response.status_code == 304:
            return FetchResult(
                content=None,
                not_modified=True,
                attempts=attempt,
                etag=response.headers.get("ETag") or etag,
                last_modified=response.headers.get("Last-Modified") or last_modified,
            )

        if response.status_code in RETRYABLE_STATUS_CODES:
            try:
                response.raise_for_status()
            except requests.HTTPError as exc:
                last_exc = exc
                if attempt >= total_attempts:
                    raise
                retry_after = _parse_retry_after(response.headers.get("Retry-After"))
                delay = (
                    retry_after
                    if retry_after is not None
                    else min(backoff_seconds * (2 ** (attempt - 1)), MAX_RETRY_AFTER_SECONDS)
                )
                logger.warning(
                    "event=source_retry url=%s attempt=%d/%d delay=%.1fs status=%d",
                    url,
                    attempt,
                    total_attempts,
                    delay,
                    response.status_code,
                )
                sleep_fn(delay)
                continue

        response.raise_for_status()
        return FetchResult(
            content=response.content,
            not_modified=False,
            attempts=attempt,
            etag=response.headers.get("ETag"),
            last_modified=response.headers.get("Last-Modified"),
        )

    assert last_exc is not None
    raise last_exc


def fetch_feed_bytes(url: str, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> bytes:
    """Fetch raw feed bytes over HTTP(S) with a descriptive User-Agent."""
    result = fetch_feed_with_retries(url, timeout=timeout, max_retries=0)
    return result.content or b""


def parse_feed_entries(
    feed_bytes: bytes,
    source: SourceConfig,
    fetched_at: datetime,
    seen_ids: set[str] | None = None,
    *,
    existing_ids: set[str] | None = None,
    watermark: datetime | None = None,
    max_entries: int | None = DEFAULT_MAX_ENTRIES_PER_SOURCE,
) -> SourceCollectionResult:
    """Parse raw feed bytes into validated, deduplicated SourceDocuments.

    Kept pure (no network I/O) so unit tests can exercise edge cases offline.
    Incremental filtering:
    - If `existing_ids` is provided and contains `article_id`, skip it.
    - If `watermark` is provided and `published_at` is known and `<= watermark`, skip it.
    - Undated entries (published_at is None) are NOT skipped solely by watermark.
    """
    result = SourceCollectionResult(
        source_name=source.source_name,
        source_url=str(source.url),
    )
    dedup_ids = seen_ids if seen_ids is not None else set()
    known_ids = existing_ids or set()
    wm_utc = (
        watermark.astimezone(timezone.utc)
        if watermark is not None and watermark.tzinfo is not None
        else None
    )

    if fetched_at.tzinfo is None or fetched_at.utcoffset() is None:
        raise ValueError("fetched_at must be timezone-aware")
    fetched_utc = fetched_at.astimezone(timezone.utc)

    parsed = feedparser.parse(feed_bytes)
    entries = parsed.get("entries", [])
    result.fetched_entries = len(entries)

    if parsed.get("bozo") and not entries:
        exc = parsed.get("bozo_exception")
        result.error = f"Malformed feed: {exc}"
        logger.warning(
            "event=source_malformed source=%s error=%r",
            source.source_name,
            result.error,
        )
        return result

    if parsed.get("bozo"):
        logger.warning(
            "event=source_bozo_with_entries source=%s entries=%d error=%r",
            source.source_name,
            len(entries),
            str(parsed.get("bozo_exception")),
        )

    # Cap massive full-archive RSS feeds (e.g., 2,000+ entries) to the newest items.
    if max_entries is not None and len(entries) > max_entries:
        def _entry_sort_key(item: Mapping[str, Any]) -> tuple[int, float]:
            dt = parse_published_at(item)
            if dt is None:
                return (1, 0.0)
            return (0, -dt.timestamp())

        entries = sorted(entries, key=_entry_sort_key)[:max_entries]

    for idx, entry in enumerate(entries, start=1):
        raw_link = entry.get("link")
        if not isinstance(raw_link, str) or not raw_link.strip():
            result.skipped_invalid += 1
            logger.debug(
                "event=entry_skipped source=%s index=%d reason=missing_link",
                source.source_name,
                idx,
            )
            continue

        try:
            canonical_url = normalize_url(raw_link)
        except ValueError as exc:
            result.skipped_invalid += 1
            logger.debug(
                "event=entry_skipped source=%s index=%d reason=invalid_url detail=%r",
                source.source_name,
                idx,
                str(exc),
            )
            continue

        article_id = make_article_id(canonical_url)
        if article_id in dedup_ids:
            result.skipped_duplicates += 1
            continue

        raw_title = entry.get("title")
        title = clean_html_text(raw_title) if isinstance(raw_title, str) else None
        if not title:
            result.skipped_invalid += 1
            logger.debug(
                "event=entry_skipped source=%s index=%d reason=missing_title url=%s",
                source.source_name,
                idx,
                canonical_url,
            )
            continue

        raw_summary = entry.get("summary") or entry.get("description")
        summary = clean_html_text(raw_summary) if isinstance(raw_summary, str) else None
        author = entry.get("author") if isinstance(entry.get("author"), str) else None
        external_id = entry.get("id") if isinstance(entry.get("id"), str) else None
        published_at = parse_published_at(entry)

        if published_at is not None and (
            result.max_published_at is None or published_at > result.max_published_at
        ):
            result.max_published_at = published_at

        # Incremental skip: already persisted OR older/equal to source watermark.
        if article_id in known_ids:
            dedup_ids.add(article_id)
            result.skipped_incremental += 1
            continue
        if wm_utc is not None and published_at is not None and published_at <= wm_utc:
            dedup_ids.add(article_id)
            result.skipped_incremental += 1
            continue

        cls_result = classify_article(
            title,
            summary,
            source_name=source.source_name,
            category_hint=source.category_hint,
            source_region=source.region,
            requires_ai_filter=source.requires_ai_filter,
        )
        if not cls_result.is_relevant:
            dedup_ids.add(article_id)
            result.skipped_irrelevant += 1
            continue

        rss_image = extract_rss_image(
            entry,
            article_url=raw_link.strip(),
            source_name=source.source_name,
            title=title,
        )

        try:
            doc = SourceDocument(
                article_id=article_id,
                title=title,
                summary=summary,
                source_name=source.source_name,
                source_type=source.source_type,
                source_url=raw_link.strip(),
                canonical_url=canonical_url,
                published_at=published_at,
                fetched_at=fetched_utc,
                author=author,
                external_id=external_id,
                image_url=rss_image.image_url if rss_image else None,
                image_alt=rss_image.image_alt if rss_image else None,
                image_source=rss_image.image_source if rss_image else None,
                image_credit=rss_image.image_credit if rss_image else None,
                image_license=rss_image.image_license if rss_image else None,
                image_extraction_status="pending",
                primary_category=cls_result.primary_category,
                secondary_tags=cls_result.secondary_tags,
                region_tags=cls_result.region_tags,
                editorial_format=cls_result.editorial_format,
                content_kind=cls_result.content_kind,
            )
        except ValidationError as exc:
            result.skipped_invalid += 1
            logger.debug(
                "event=entry_skipped source=%s index=%d reason=validation_error detail=%r",
                source.source_name,
                idx,
                str(exc.errors()[0]["msg"]),
            )
            continue

        dedup_ids.add(doc.article_id)
        result.documents.append(doc)

    return result


def collect_source(
    source: SourceConfig,
    seen_ids: set[str] | None = None,
    fetched_at: datetime | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    *,
    existing_ids: set[str] | None = None,
    watermark: datetime | None = None,
    etag: str | None = None,
    last_modified: str | None = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
    max_entries: int | None = DEFAULT_MAX_ENTRIES_PER_SOURCE,
) -> SourceCollectionResult:
    """Fetch and parse a single source, isolating network/parse errors."""
    run_time = fetched_at or datetime.now(timezone.utc)
    try:
        fetch_result = fetch_feed_with_retries(
            str(source.url),
            timeout=timeout,
            max_retries=max_retries,
            etag=etag,
            last_modified=last_modified,
        )
    except requests.RequestException as exc:
        logger.error(
            "event=source_fetch_failed source=%s url=%s error=%r",
            source.source_name,
            source.url,
            str(exc),
        )
        return SourceCollectionResult(
            source_name=source.source_name,
            source_url=str(source.url),
            attempts=max_retries + 1,
            error=f"Fetch failed: {exc}",
        )

    if fetch_result.not_modified:
        return SourceCollectionResult(
            source_name=source.source_name,
            source_url=str(source.url),
            not_modified=True,
            attempts=fetch_result.attempts,
            http_etag=fetch_result.etag,
            http_last_modified=fetch_result.last_modified,
        )

    result = parse_feed_entries(
        feed_bytes=fetch_result.content or b"",
        source=source,
        fetched_at=run_time,
        seen_ids=seen_ids,
        existing_ids=existing_ids,
        watermark=watermark,
        max_entries=max_entries,
    )
    result.attempts = fetch_result.attempts
    result.http_etag = fetch_result.etag
    result.http_last_modified = fetch_result.last_modified
    return result


def collect_all(
    sources: list[SourceConfig],
    fetched_at: datetime | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    *,
    incremental_state: Mapping[str, Mapping[str, Any]] | None = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
    max_entries: int | None = DEFAULT_MAX_ENTRIES_PER_SOURCE,
) -> tuple[list[SourceDocument], list[SourceCollectionResult]]:
    """Collect from all configured sources with cross-source deduplication."""
    run_time = fetched_at or datetime.now(timezone.utc)
    seen_ids: set[str] = set()
    all_documents: list[SourceDocument] = []
    results: list[SourceCollectionResult] = []

    for source in sources:
        if not source.enabled:
            logger.info(
                "event=source_skipped source=%s reason=disabled",
                source.source_name,
            )
            continue

        state = (incremental_state or {}).get(source.source_name, {})
        result = collect_source(
            source=source,
            seen_ids=seen_ids,
            fetched_at=run_time,
            timeout=timeout,
            existing_ids=state.get("existing_ids"),
            watermark=state.get("watermark"),
            etag=state.get("etag"),
            last_modified=state.get("last_modified"),
            max_retries=max_retries,
            max_entries=max_entries,
        )
        results.append(result)
        all_documents.extend(result.documents)

        status = "not_modified" if result.not_modified else ("ok" if result.ok else "error")
        logger.info(
            "event=source_done source=%s status=%s attempts=%d fetched=%d valid=%d "
            "incremental_skipped=%d irrelevant_skipped=%d invalid=%d duplicates=%d error=%r",
            result.source_name,
            status,
            result.attempts,
            result.fetched_entries,
            len(result.documents),
            result.skipped_incremental,
            result.skipped_irrelevant,
            result.skipped_invalid,
            result.skipped_duplicates,
            result.error,
        )

    return all_documents, results


def write_jsonl(documents: list[SourceDocument], output_path: Path) -> Path:
    """Write validated SourceDocuments as UTF-8 JSONL (one JSON object per line)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="\n") as handle:
        for doc in documents:
            handle.write(doc.model_dump_json())
            handle.write("\n")
    return output_path
