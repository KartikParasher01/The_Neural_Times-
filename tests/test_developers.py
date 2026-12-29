"""Offline unit tests for Phase 3 GitHub Developer Discovery."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import requests

from src.developers.github_client import (
    parse_github_search_items,
    rank_repositories,
    run_github_discovery,
)
from src.storage import (
    count_repositories,
    count_snapshots,
    list_repositories_with_snapshots,
    save_repositories,
)

DAY1 = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)
DAY2 = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)


def _gh_item(
    repo_id: int,
    full_name: str,
    stars: int,
    *,
    archived: bool = False,
    fork: bool = False,
    license_id: str | None = "MIT",
    topics: list[str] | None = None,
    pushed_at: str = "2026-12-28T10:00:00Z",
) -> dict:
    return {
        "id": repo_id,
        "full_name": full_name,
        "owner": {"login": full_name.split("/")[0]},
        "description": "Open source LLM agent framework",
        "html_url": f"https://github.com/{full_name}",
        "language": "Python",
        "topics": topics if topics is not None else ["llm", "ai-agents"],
        "license": {"spdx_id": license_id} if license_id else None,
        "archived": archived,
        "fork": fork,
        "pushed_at": pushed_at,
        "stargazers_count": stars,
        "forks_count": max(stars // 10, 1),
        "open_issues_count": 5,
    }


def test_parse_github_search_items_filters_archived_forks_low_stars_and_noassertion() -> None:
    items = [
        _gh_item(101, "org/good-repo", 500, license_id="NOASSERTION"),
        _gh_item(101, "org/good-repo", 500),  # duplicate ID
        _gh_item(102, "org/archived-repo", 5000, archived=True),
        _gh_item(103, "org/forked-repo", 5000, fork=True),
        _gh_item(104, "org/tiny-repo", 10),
    ]
    repos, snaps, skipped = parse_github_search_items(
        items,
        category="agents",
        observed_at=DAY1,
        min_stars=50,
    )
    assert len(repos) == 1
    assert len(snaps) == 1
    assert skipped == 3
    assert repos[0].repo_id == 101
    assert repos[0].license_spdx is None  # NOASSERTION normalized to None
    assert snaps[0].snapshot_date == "2026-12-28"


def test_save_repositories_and_snapshots_are_idempotent_per_day(tmp_path: Path) -> None:
    db_path = tmp_path / "dev.db"
    repos1, snaps1, _ = parse_github_search_items(
        [_gh_item(1, "org/alpha", 1000)],
        category="llm",
        observed_at=DAY1,
    )
    assert save_repositories(repos1, snaps1, db_path=db_path) == (1, 0, 1)
    # Same day rerun updates snapshot in place instead of duplicating.
    assert save_repositories(repos1, snaps1, db_path=db_path) == (0, 1, 1)
    assert count_repositories(db_path=db_path) == 1
    assert count_snapshots(db_path=db_path) == 1

    # Next day adds a second snapshot row -> real star growth!
    repos2, snaps2, _ = parse_github_search_items(
        [_gh_item(1, "org/alpha-renamed", 1150)],
        category="llm",
        observed_at=DAY2,
    )
    assert save_repositories(repos2, snaps2, db_path=db_path) == (0, 1, 1)
    assert count_repositories(db_path=db_path) == 1  # rename did not duplicate!
    assert count_snapshots(db_path=db_path) == 2

    rows = list_repositories_with_snapshots(db_path=db_path)
    assert rows[0]["full_name"] == "org/alpha-renamed"
    assert rows[0]["latest_snapshot"]["stars"] == 1150
    assert rows[0]["previous_snapshot"]["stars"] == 1000


def test_rank_repositories_uses_cold_start_then_growth_mode(tmp_path: Path) -> None:
    db_path = tmp_path / "rank.db"
    repos_d1, snaps_d1, _ = parse_github_search_items(
        [_gh_item(1, "org/steady", 5000), _gh_item(2, "org/rocket", 200)],
        category="llm",
        observed_at=DAY1,
    )
    save_repositories(repos_d1, snaps_d1, db_path=db_path)

    cold = rank_repositories(list_repositories_with_snapshots(db_path=db_path), reference_time=DAY1)
    assert all(r["ranking_mode"] == "cold_start" for r in cold)
    assert all(r["star_growth"] is None for r in cold)
    assert cold[0]["full_name"] == "org/steady"

    # Day 2: org/rocket gains +500 stars while org/steady gains +10.
    repos_d2, snaps_d2, _ = parse_github_search_items(
        [_gh_item(1, "org/steady", 5010), _gh_item(2, "org/rocket", 700)],
        category="llm",
        observed_at=DAY2,
    )
    save_repositories(repos_d2, snaps_d2, db_path=db_path)

    warm = rank_repositories(list_repositories_with_snapshots(db_path=db_path), reference_time=DAY2)
    assert all(r["ranking_mode"] == "growth" for r in warm)
    assert warm[0]["full_name"] == "org/rocket"
    assert warm[0]["star_growth"] == 500
    assert warm[0]["rank"] == 1


def test_run_github_discovery_isolates_rate_limit_errors(tmp_path: Path) -> None:
    db_path = tmp_path / "rl.db"

    def fake_fetch(topic: str, **kwargs):
        if topic == "llm":
            raise requests.HTTPError("403 rate limit exceeded")
        return [_gh_item(200, "org/rag-tool", 800)], "8"

    with patch("src.developers.github_client.fetch_topic_repositories", side_effect=fake_fetch):
        code = run_github_discovery(
            db_path=db_path,
            env_path=tmp_path / ".env",
            observed_at=DAY1,
        )

    assert code == 0
    assert count_repositories(db_path=db_path) == 1
