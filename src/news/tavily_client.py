"""Targeted Tavily search discovery client with credit caps and usage logging.

Security & cost notes:
- Reads TAVILY_API_KEY from the environment or a local root `.env` file.
- Never logs or prints the API key or Authorization header.
- Enforces a hard per-run query cap so bugs cannot burn free monthly credits.
- Logs every request and credit estimate in SQLite `usage_events`.
"""

from __future__ import annotations

import argparse
import email.utils
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from pydantic import ValidationError

from src.news.rss_collector import clean_html_text, make_article_id, normalize_url
from src.schemas import SourceDocument
from src.storage import DEFAULT_DB_PATH, record_usage_event, save_documents, total_credits_used

logger = logging.getLogger(__name__)

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
DEFAULT_ENV_PATH = Path(".env")
DEFAULT_TIMEOUT_SECONDS = 15
DEFAULT_MAX_QUERIES_PER_RUN = 5
DEFAULT_MAX_RESULTS = 5
CREDITS_BY_DEPTH = {"basic": 1, "advanced": 2}


def load_env_value(key: str, env_path: Path = DEFAULT_ENV_PATH) -> str | None:
    """Read a secret from os.environ or a simple local KEY=VALUE .env file."""
    env_val = os.environ.get(key)
    if env_val and env_val.strip():
        return env_val.strip()

    if not env_path.is_file():
        return None

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name.strip() == key:
            cleaned = value.strip().strip('"').strip("'")
            return cleaned or None

    return None


def parse_tavily_date(raw: str | None) -> datetime | None:
    """Parse a timezone-aware Tavily published_date to UTC, or return None."""
    if not raw or not raw.strip():
        return None
    candidate = raw.strip()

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
        return None

    return None


def search_tavily(
    query: str,
    *,
    api_key: str,
    search_depth: str = "basic",
    max_results: int = DEFAULT_MAX_RESULTS,
    time_range: str | None = "day",
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[list[dict[str, Any]], int]:
    """Call Tavily's Search API and return (raw_results, credits_used)."""
    if search_depth not in CREDITS_BY_DEPTH:
        raise ValueError(f"Unsupported search_depth: {search_depth!r}")
    if not query.strip():
        raise ValueError("Search query must not be empty")

    payload: dict[str, Any] = {
        "query": query.strip(),
        "search_depth": search_depth,
        "max_results": max_results,
        "topic": "news",
    }
    if time_range:
        payload["time_range"] = time_range

    response = requests.post(
        TAVILY_SEARCH_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=timeout,
    )
    response.raise_for_status()
    data = response.json()
    results = data.get("results", [])
    if not isinstance(results, list):
        raise ValueError("Unexpected Tavily response: 'results' is not a list")
    return results, CREDITS_BY_DEPTH[search_depth]


def normalize_tavily_results(
    results: list[dict[str, Any]],
    *,
    fetched_at: datetime,
    seen_ids: set[str] | None = None,
) -> tuple[list[SourceDocument], int, int]:
    """Normalize Tavily items into SourceDocuments.

    Returns (documents, skipped_invalid, skipped_duplicates).
    """
    if fetched_at.tzinfo is None or fetched_at.utcoffset() is None:
        raise ValueError("fetched_at must be timezone-aware")
    fetched_utc = fetched_at.astimezone(timezone.utc)
    dedup_ids = seen_ids if seen_ids is not None else set()

    documents: list[SourceDocument] = []
    skipped_invalid = 0
    skipped_duplicates = 0

    for item in results:
        raw_url = item.get("url")
        if not isinstance(raw_url, str) or not raw_url.strip():
            skipped_invalid += 1
            continue

        try:
            canonical_url = normalize_url(raw_url)
        except ValueError:
            skipped_invalid += 1
            continue

        article_id = make_article_id(canonical_url)
        if article_id in dedup_ids:
            skipped_duplicates += 1
            continue

        raw_title = item.get("title")
        title = clean_html_text(raw_title) if isinstance(raw_title, str) else None
        if not title:
            skipped_invalid += 1
            continue

        raw_content = item.get("content")
        summary = clean_html_text(raw_content) if isinstance(raw_content, str) else None
        published_at = parse_tavily_date(
            item.get("published_date") if isinstance(item.get("published_date"), str) else None
        )

        try:
            doc = SourceDocument(
                article_id=article_id,
                title=title,
                summary=summary,
                source_name="Tavily",
                source_type="search",
                source_url=raw_url.strip(),
                canonical_url=canonical_url,
                published_at=published_at,
                fetched_at=fetched_utc,
            )
        except ValidationError:
            skipped_invalid += 1
            continue

        dedup_ids.add(doc.article_id)
        documents.append(doc)

    return documents, skipped_invalid, skipped_duplicates


def run_tavily_discovery(
    queries: list[str],
    *,
    max_queries: int = DEFAULT_MAX_QUERIES_PER_RUN,
    search_depth: str = "basic",
    max_results: int = DEFAULT_MAX_RESULTS,
    time_range: str | None = "day",
    db_path: Path = DEFAULT_DB_PATH,
    env_path: Path = DEFAULT_ENV_PATH,
) -> int:
    """Run capped Tavily searches, log credits, and upsert results to SQLite."""
    api_key = load_env_value("TAVILY_API_KEY", env_path=env_path)
    if not api_key:
        logger.warning(
            "event=tavily_disabled reason=missing_api_key expected_env=%s",
            env_path.as_posix(),
        )
        return 0

    cleaned_queries = [q.strip() for q in queries if q.strip()]
    if not cleaned_queries:
        logger.warning("event=tavily_skipped reason=no_queries")
        return 0

    if max_queries <= 0:
        raise ValueError("max_queries must be positive")

    if len(cleaned_queries) > max_queries:
        logger.warning(
            "event=tavily_cap_applied requested=%d allowed=%d",
            len(cleaned_queries),
            max_queries,
        )
        cleaned_queries = cleaned_queries[:max_queries]

    run_time = datetime.now(timezone.utc)
    seen_ids: set[str] = set()
    all_docs: list[SourceDocument] = []
    succeeded = 0
    failed = 0
    total_invalid = 0
    total_duplicates = 0
    run_credits = 0

    for query in cleaned_queries:
        try:
            raw_results, credits = search_tavily(
                query,
                api_key=api_key,
                search_depth=search_depth,
                max_results=max_results,
                time_range=time_range,
            )
        except (requests.RequestException, ValueError) as exc:
            failed += 1
            record_usage_event(
                recorded_at=datetime.now(timezone.utc),
                provider="tavily",
                requests_count=1,
                credits=0,
                status="error",
                detail=f"{query} | {type(exc).__name__}",
                db_path=db_path,
            )
            logger.error(
                "event=tavily_query_failed query=%r error=%r",
                query,
                type(exc).__name__,
            )
            continue

        succeeded += 1
        run_credits += credits
        record_usage_event(
            recorded_at=datetime.now(timezone.utc),
            provider="tavily",
            requests_count=1,
            credits=credits,
            status="ok",
            detail=query,
            db_path=db_path,
        )

        docs, invalid, duplicates = normalize_tavily_results(
            raw_results,
            fetched_at=run_time,
            seen_ids=seen_ids,
        )
        all_docs.extend(docs)
        total_invalid += invalid
        total_duplicates += duplicates

        logger.info(
            "event=tavily_query_done query=%r credits=%d valid=%d invalid=%d duplicates=%d",
            query,
            credits,
            len(docs),
            invalid,
            duplicates,
        )

    inserted_new, already_seen = save_documents(all_docs, db_path=db_path)
    cumulative_credits = total_credits_used("tavily", db_path=db_path)

    logger.info(
        "event=tavily_complete queries_ok=%d queries_failed=%d run_credits=%d "
        "total_credits=%d inserted_new=%d already_seen=%d invalid=%d duplicates=%d",
        succeeded,
        failed,
        run_credits,
        cumulative_credits,
        inserted_new,
        already_seen,
        total_invalid,
        total_duplicates,
    )
    return 0 if succeeded > 0 else 1


def _configure_logging() -> None:
    logging.Formatter.converter = time.gmtime
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)sZ level=%(levelname)s logger=%(name)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        stream=sys.stdout,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run capped Tavily search discovery and persist to SQLite."
    )
    parser.add_argument(
        "--query",
        action="append",
        required=True,
        help="Search query (repeat flag for multiple queries).",
    )
    parser.add_argument(
        "--max-queries",
        type=int,
        default=DEFAULT_MAX_QUERIES_PER_RUN,
        help="Hard per-run query cap (default: 5).",
    )
    parser.add_argument(
        "--depth",
        choices=("basic", "advanced"),
        default="basic",
        help="Tavily search depth (basic=1 credit, advanced=2 credits).",
    )
    parser.add_argument(
        "--max-results",
        type=int,
        default=DEFAULT_MAX_RESULTS,
        help="Max results per query (default: 5).",
    )
    parser.add_argument(
        "--time-range",
        choices=("day", "week", "month", "year"),
        default="day",
        help="Recency window (default: day).",
    )
    args = parser.parse_args()

    _configure_logging()
    return run_tavily_discovery(
        args.query,
        max_queries=args.max_queries,
        search_depth=args.depth,
        max_results=args.max_results,
        time_range=args.time_range,
    )


if __name__ == "__main__":
    raise SystemExit(main())

