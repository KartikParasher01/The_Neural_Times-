"""Offline unit tests for Milestone 4 Morning Edition Archive & IST recency."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from src.export_site import _classify_recency_ist, export_site
from src.news.rss_collector import make_article_id
from src.schemas import SourceDocument
from src.storage import list_editions, save_documents


def test_classify_recency_respects_ist_midnight_boundary() -> None:
    # 2027-01-01T19:00:00Z == 2027-01-02 00:30 IST -> "today"
    assert _classify_recency_ist("2027-01-01T19:00:00+00:00", "2027-01-02") == "today"
    # 2027-01-01T18:00:00Z == 2027-01-01 23:30 IST -> "earlier"
    assert _classify_recency_ist("2027-01-01T18:00:00+00:00", "2027-01-02") == "earlier"
    # Undated entries must never masquerade as today.
    assert _classify_recency_ist(None, "2027-01-02") == "undated"


def test_export_site_persists_editions_idempotently_and_tracks_archive(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "archive.db"
    day1 = datetime(2027, 1, 1, 3, 0, 0, tzinfo=timezone.utc)  # 08:30 IST Jan 1
    day2 = datetime(2027, 1, 2, 3, 0, 0, tzinfo=timezone.utc)  # 08:30 IST Jan 2

    save_documents(
        [
            SourceDocument(
                article_id=make_article_id("https://example.com/day1-story"),
                title="AI policy update on Jan 1",
                summary="Summary day 1.",
                source_name="TechCrunch AI",
                source_type="rss",
                source_url="https://example.com/day1-story",
                canonical_url="https://example.com/day1-story",
                published_at=day1,
                fetched_at=day1,
            )
        ],
        db_path=db_path,
    )
    export_site(db_path=db_path, site_dir=tmp_path / "site", generated_at=day1)

    save_documents(
        [
            SourceDocument(
                article_id=make_article_id("https://example.com/day2-story"),
                title="OpenAI model launch on Jan 2",
                summary="Summary day 2.",
                source_name="OpenAI",
                source_type="rss",
                source_url="https://example.com/day2-story",
                canonical_url="https://example.com/day2-story",
                published_at=day2,
                fetched_at=day2,
            )
        ],
        db_path=db_path,
    )
    json_path, _ = export_site(db_path=db_path, site_dir=tmp_path / "site", generated_at=day2)
    # Re-exporting same IST date must stay idempotent (still 2 editions, not 3).
    export_site(db_path=db_path, site_dir=tmp_path / "site", generated_at=day2)

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["edition"]["edition_date_ist"] == "2027-01-02"
    assert payload["stats"]["today_count"] == 1
    assert payload["stats"]["earlier_count"] == 1
    assert payload["stats"]["editions_archived"] == 2

    recency_by_title = {s["title"]: s["recency_group"] for s in payload["stories"]}
    assert recency_by_title["OpenAI model launch on Jan 2"] == "today"
    assert recency_by_title["AI policy update on Jan 1"] == "earlier"

    editions = list_editions(db_path=db_path)
    assert [e["edition_date"] for e in editions] == ["2027-01-02", "2027-01-01"]
    assert len(editions[0]["top_stories"]) >= 1
