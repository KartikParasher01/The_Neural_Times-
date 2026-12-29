"""GitHub REST API collector and deterministic ranking for the Developers desk (Phase 3).

Works free without an API key (10 search requests/min, 60 core requests/hr).
Optionally reads GITHUB_TOKEN from environment or root `.env` if higher limits are needed.
"""

from __future__ import annotations

import argparse
import logging
import math
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests
from pydantic import ValidationError

from src.news.tavily_client import load_env_value
from src.schemas import GitHubRepository, RepositorySnapshot
from src.storage import (
    DEFAULT_DB_PATH,
    count_repositories,
    count_snapshots,
    list_repositories_with_snapshots,
    save_repositories,
)

logger = logging.getLogger(__name__)

GITHUB_SEARCH_URL = "https://api.github.com/search/repositories"
USER_AGENT = "TheNeuralTimes/0.1 (GitHub AI discovery; local-dev)"
DEFAULT_TIMEOUT_SECONDS = 15
DEFAULT_PER_PAGE = 10
DEFAULT_LOOKBACK_DAYS = 30
DEFAULT_MIN_STARS = 50
DEFAULT_TOP_LIMIT = 20

# Curated topic queries (5 calls -> stays comfortably inside free 10 req/min limit).
DEFAULT_CATEGORY_TOPICS: tuple[tuple[str, str], ...] = (
    ("llm", "llm"),
    ("rag", "rag"),
    ("agents", "ai-agents"),
    ("mcp", "mcp"),
    ("vector-db", "vector-database"),
)

AI_RELEVANCE_KEYWORDS = frozenset(
    {
        "ai",
        "llm",
        "rag",
        "agent",
        "agents",
        "ai-agents",
        "mcp",
        "vector-database",
        "embeddings",
        "transformer",
        "inference",
        "fine-tuning",
        "machine-learning",
        "deep-learning",
        "genai",
        "openai",
        "anthropic",
        "pytorch",
    }
)


def parse_github_timestamp(raw: str | None) -> datetime | None:
    """Parse an ISO-8601 GitHub UTC timestamp (handling trailing 'Z' in Python 3.10)."""
    if not raw or not raw.strip():
        return None
    candidate = raw.strip()
    iso_candidate = candidate[:-1] + "+00:00" if candidate.endswith("Z") else candidate
    try:
        dt = datetime.fromisoformat(iso_candidate)
    except ValueError:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt.astimezone(timezone.utc)


def parse_github_search_items(
    items: list[dict[str, Any]],
    *,
    category: str,
    observed_at: datetime,
    min_stars: int = DEFAULT_MIN_STARS,
    seen_ids: set[int] | None = None,
) -> tuple[list[GitHubRepository], list[RepositorySnapshot], int]:
    """Convert raw GitHub search items into validated repos and daily snapshots (pure).

    Filters out archived repos, forks, malformed entries, and repos below `min_stars`.
    Returns (repos, snapshots, skipped_count).
    """
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("observed_at must be timezone-aware")
    observed_utc = observed_at.astimezone(timezone.utc)
    snapshot_date = observed_utc.strftime("%Y-%m-%d")
    dedup = seen_ids if seen_ids is not None else set()

    repos: list[GitHubRepository] = []
    snapshots: list[RepositorySnapshot] = []
    skipped = 0

    for item in items:
        repo_id = item.get("id")
        if not isinstance(repo_id, int) or repo_id <= 0:
            skipped += 1
            continue
        if repo_id in dedup:
            continue

        if item.get("archived") or item.get("fork"):
            skipped += 1
            continue

        stars = item.get("stargazers_count", 0)
        if not isinstance(stars, int) or stars < min_stars:
            skipped += 1
            continue

        owner_obj = item.get("owner") or {}
        owner = owner_obj.get("login") if isinstance(owner_obj, dict) else None
        license_obj = item.get("license")
        license_spdx = (
            license_obj.get("spdx_id") if isinstance(license_obj, dict) else None
        )
        raw_topics = item.get("topics")
        topics = (
            [str(t).strip().lower() for t in raw_topics if str(t).strip()]
            if isinstance(raw_topics, list)
            else []
        )

        try:
            repo = GitHubRepository(
                repo_id=repo_id,
                full_name=str(item.get("full_name") or ""),
                owner=str(owner or ""),
                description=item.get("description"),
                repo_url=str(item.get("html_url") or ""),
                language=item.get("language"),
                topics=topics,
                license_spdx=license_spdx,
                archived=bool(item.get("archived", False)),
                is_fork=bool(item.get("fork", False)),
                pushed_at=parse_github_timestamp(item.get("pushed_at")),
                fetched_at=observed_utc,
                category=category,
            )
            snapshot = RepositorySnapshot(
                repo_id=repo.repo_id,
                snapshot_date=snapshot_date,
                observed_at=observed_utc,
                stars=stars,
                forks=int(item.get("forks_count", 0)),
                open_issues=int(item.get("open_issues_count", 0)),
            )
        except (ValidationError, ValueError, TypeError):
            skipped += 1
            continue

        dedup.add(repo.repo_id)
        repos.append(repo)
        snapshots.append(snapshot)

    return repos, snapshots, skipped


def fetch_topic_repositories(
    topic: str,
    *,
    since_date: str,
    per_page: int = DEFAULT_PER_PAGE,
    token: str | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[list[dict[str, Any]], str | None]:
    """Search GitHub REST API for recently active repos matching a topic.

    Returns (items, rate_limit_remaining).
    """
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    query = f"topic:{topic} archived:false fork:false pushed:>={since_date}"
    response = requests.get(
        GITHUB_SEARCH_URL,
        params={
            "q": query,
            "sort": "stars",
            "order": "desc",
            "per_page": per_page,
        },
        headers=headers,
        timeout=timeout,
    )
    remaining = response.headers.get("X-RateLimit-Remaining")
    response.raise_for_status()
    data = response.json()
    items = data.get("items", [])
    if not isinstance(items, list):
        raise ValueError("Unexpected GitHub response: 'items' is not a list")
    return items, remaining


def _relevance_score(repo: dict[str, Any]) -> float:
    """Compute a 0..1 AI relevance signal from topics and description keywords."""
    topics = {str(t).lower() for t in repo.get("topics", [])}
    desc_words = set(str(repo.get("description") or "").lower().split())
    hits = len(topics & AI_RELEVANCE_KEYWORDS) + len(desc_words & AI_RELEVANCE_KEYWORDS)
    return min(hits / 4.0, 1.0)


def _recency_score(pushed_at: str | None, reference_time: datetime) -> float:
    """Compute a 0..1 activity recency signal decaying linearly over 30 days."""
    dt = parse_github_timestamp(pushed_at)
    if dt is None:
        return 0.0
    age_days = max((reference_time - dt).total_seconds() / 86400.0, 0.0)
    return max(0.0, 1.0 - (age_days / 30.0))


def _popularity_score(stars: int, max_log_stars: float) -> float:
    if stars <= 0 or max_log_stars <= 0:
        return 0.0
    return math.log10(stars + 1) / max_log_stars


def rank_repositories(
    rows: list[dict[str, Any]],
    *,
    reference_time: datetime | None = None,
    limit: int = DEFAULT_TOP_LIMIT,
) -> list[dict[str, Any]]:
    """Deterministically rank repositories with honest cold-start vs growth mode.

    - When a repo has an earlier snapshot (`previous_snapshot` != None):
      40% star growth + 25% AI relevance + 20% recency + 15% popularity (`growth`).
    - When only one snapshot exists (cold-start):
      40% recency + 35% AI relevance + 25% popularity (`cold_start`), star_growth=None.
    """
    if not rows:
        return []
    ref = (reference_time or datetime.now(timezone.utc)).astimezone(timezone.utc)

    max_log_stars = max(
        (math.log10(max(int(r["latest_snapshot"]["stars"]), 0) + 1) for r in rows),
        default=1.0,
    )
    max_growth = max(
        (
            max(
                int(r["latest_snapshot"]["stars"]) - int(r["previous_snapshot"]["stars"]),
                0,
            )
            for r in rows
            if r.get("previous_snapshot") is not None
        ),
        default=0,
    )

    ranked: list[dict[str, Any]] = []
    for row in rows:
        latest = row["latest_snapshot"]
        prev = row.get("previous_snapshot")
        stars = int(latest["stars"])
        rel = _relevance_score(row)
        rec = _recency_score(row.get("pushed_at"), ref)
        pop = _popularity_score(stars, max_log_stars)

        if prev is not None:
            star_growth: int | None = stars - int(prev["stars"])
            growth_norm = (max(star_growth, 0) / max_growth) if max_growth > 0 else 0.0
            score = 100.0 * (0.40 * growth_norm + 0.25 * rel + 0.20 * rec + 0.15 * pop)
            ranking_mode = "growth"
        else:
            star_growth = None
            score = 100.0 * (0.40 * rec + 0.35 * rel + 0.25 * pop)
            ranking_mode = "cold_start"

        ranked.append(
            {
                "repo_id": row["repo_id"],
                "full_name": row["full_name"],
                "owner": row["owner"],
                "description": row.get("description"),
                "repo_url": row["repo_url"],
                "language": row.get("language"),
                "topics": row.get("topics", []),
                "license_spdx": row.get("license_spdx"),
                "category": row.get("category"),
                "pushed_at": row.get("pushed_at"),
                "snapshot_date": latest["snapshot_date"],
                "stars": stars,
                "forks": int(latest["forks"]),
                "open_issues": int(latest["open_issues"]),
                "star_growth": star_growth,
                "ranking_mode": ranking_mode,
                "score": round(score, 2),
            }
        )

    ranked.sort(key=lambda item: (-item["score"], -item["stars"], item["repo_id"]))
    for position, item in enumerate(ranked[:limit], start=1):
        item["rank"] = position
    return ranked[:limit]


def run_github_discovery(
    *,
    per_page: int = DEFAULT_PER_PAGE,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    min_stars: int = DEFAULT_MIN_STARS,
    db_path: Path = DEFAULT_DB_PATH,
    env_path: Path = Path(".env"),
    observed_at: datetime | None = None,
) -> int:
    """Collect AI repositories across curated topics and persist snapshots."""
    run_time = (observed_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    since_date = (run_time - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    token = load_env_value("GITHUB_TOKEN", env_path=env_path)

    seen_ids: set[int] = set()
    all_repos: list[GitHubRepository] = []
    all_snapshots: list[RepositorySnapshot] = []
    succeeded = 0
    failed = 0
    total_skipped = 0

    for category, topic in DEFAULT_CATEGORY_TOPICS:
        try:
            items, remaining = fetch_topic_repositories(
                topic,
                since_date=since_date,
                per_page=per_page,
                token=token,
            )
        except (requests.RequestException, ValueError) as exc:
            failed += 1
            logger.error(
                "event=github_topic_failed category=%s topic=%s error=%r",
                category,
                topic,
                type(exc).__name__,
            )
            continue

        repos, snapshots, skipped = parse_github_search_items(
            items,
            category=category,
            observed_at=run_time,
            min_stars=min_stars,
            seen_ids=seen_ids,
        )
        all_repos.extend(repos)
        all_snapshots.extend(snapshots)
        total_skipped += skipped
        succeeded += 1

        logger.info(
            "event=github_topic_done category=%s topic=%s kept=%d skipped=%d rate_remaining=%s",
            category,
            topic,
            len(repos),
            skipped,
            remaining,
        )

    repos_inserted, repos_updated, snaps_saved = save_repositories(
        all_repos,
        all_snapshots,
        db_path=db_path,
    )
    logger.info(
        "event=github_complete topics_ok=%d topics_failed=%d repos_inserted=%d "
        "repos_updated=%d snapshots_saved=%d skipped=%d total_repos=%d total_snapshots=%d",
        succeeded,
        failed,
        repos_inserted,
        repos_updated,
        snaps_saved,
        total_skipped,
        count_repositories(db_path=db_path),
        count_snapshots(db_path=db_path),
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
        description="Collect AI repositories from GitHub REST API and rank top 20."
    )
    parser.add_argument("--per-page", type=int, default=DEFAULT_PER_PAGE)
    parser.add_argument("--min-stars", type=int, default=DEFAULT_MIN_STARS)
    parser.add_argument("--lookback-days", type=int, default=DEFAULT_LOOKBACK_DAYS)
    parser.add_argument("--rank-only", action="store_true", help="Print top 20 from SQLite.")
    parser.add_argument("--limit", type=int, default=DEFAULT_TOP_LIMIT)
    args = parser.parse_args()

    _configure_logging()
    code = 0
    if not args.rank_only:
        code = run_github_discovery(
            per_page=args.per_page,
            lookback_days=args.lookback_days,
            min_stars=args.min_stars,
        )

    ranked = rank_repositories(
        list_repositories_with_snapshots(),
        limit=args.limit,
    )
    print(f"\nTop {len(ranked)} AI Repositories:")
    for r in ranked:
        growth = f"+{r['star_growth']}" if r["star_growth"] is not None else "cold-start"
        print(
            f"#{r['rank']:2} | score={r['score']:5.1f} | stars={r['stars']:6} ({growth}) "
            f"| {r['category'] or '-':9} | {r['full_name']}"
        )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
