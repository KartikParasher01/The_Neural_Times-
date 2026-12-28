"""Offline unit tests for the Tavily search discovery client (zero credits spent)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import requests

from src.storage import count_documents, total_credits_used
from src.news.tavily_client import (
    load_env_value,
    normalize_tavily_results,
    parse_tavily_date,
    run_tavily_discovery,
)

FIXED_NOW = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)


def test_load_env_value_reads_dotenv_file(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("# comment\nTAVILY_API_KEY='fake-key-123'\n", encoding="utf-8")
    assert load_env_value("TAVILY_API_KEY", env_path=env_file) == "fake-key-123"


def test_parse_tavily_date_handles_iso_rfc_and_missing() -> None:
    assert parse_tavily_date("2026-12-28T06:00:00Z") == datetime(
        2026, 12, 28, 6, 0, 0, tzinfo=timezone.utc
    )
    assert parse_tavily_date("Mon, 28 Dec 2026 06:00:00 +0000") == datetime(
        2026, 12, 28, 6, 0, 0, tzinfo=timezone.utc
    )
    assert parse_tavily_date("2026-12-28 06:00:00") is None  # naive date -> None
    assert parse_tavily_date(None) is None


def test_normalize_tavily_results_dedupes_and_skips_invalid() -> None:
    raw = [
        {
            "title": "New AI Model",
            "url": "https://example.com/model?utm_source=tavily",
            "content": "<p>Fast <b>release</b>.</p>",
            "published_date": "2026-12-28T08:00:00Z",
        },
        {
            "title": "Duplicate Model Link",
            "url": "https://example.com/model/#top",
            "content": "Should deduplicate.",
        },
        {
            "title": "Bad URL",
            "url": "ftp://example.com/file.zip",
        },
        {
            "title": "",
            "url": "https://example.com/no-title",
        },
    ]
    docs, invalid, duplicates = normalize_tavily_results(raw, fetched_at=FIXED_NOW)
    assert len(docs) == 1
    assert invalid == 2
    assert duplicates == 1
    assert docs[0].source_name == "Tavily"
    assert docs[0].source_type == "search"
    assert docs[0].summary == "Fast release."
    assert str(docs[0].canonical_url) == "https://example.com/model"


def test_run_tavily_discovery_disables_cleanly_without_api_key(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    db_path = tmp_path / "test.db"
    env_file = tmp_path / ".env"  # does not exist

    with patch("src.news.tavily_client.search_tavily") as mock_search:
        exit_code = run_tavily_discovery(
            ["AI model releases"],
            db_path=db_path,
            env_path=env_file,
        )

    assert exit_code == 0
    mock_search.assert_not_called()


def test_run_tavily_discovery_enforces_query_cap_and_logs_credits(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("TAVILY_API_KEY", "test-fake-key")
    db_path = tmp_path / "test.db"

    fake_results = [
        {
            "title": "Example News",
            "url": "https://example.com/news-1",
            "content": "Excerpt.",
            "published_date": "2026-12-28T09:00:00Z",
        }
    ]

    with patch(
        "src.news.tavily_client.search_tavily",
        return_value=(fake_results, 1),
    ) as mock_search:
        exit_code = run_tavily_discovery(
            ["q1", "q2", "q3"],
            max_queries=2,
            db_path=db_path,
        )

    assert exit_code == 0
    assert mock_search.call_count == 2  # q3 blocked by max_queries=2
    assert total_credits_used("tavily", db_path=db_path) == 2
    assert count_documents(db_path=db_path) == 1  # same URL deduped across q1 & q2


def test_run_tavily_discovery_handles_http_error_gracefully(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("TAVILY_API_KEY", "test-fake-key")
    db_path = tmp_path / "test.db"

    with patch(
        "src.news.tavily_client.search_tavily",
        side_effect=requests.HTTPError("429 Too Many Requests"),
    ):
        exit_code = run_tavily_discovery(["q1"], db_path=db_path)

    assert exit_code == 1
    assert total_credits_used("tavily", db_path=db_path) == 0

