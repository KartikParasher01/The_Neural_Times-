"""Offline unit tests for Milestone 1 Step 1A:
- arXiv image queue priority fix & usage eligibility
- Bounded retries with exponential backoff & Retry-After
- source_health tracking & monotonic watermarks
- Incremental feed collection (existing_ids, watermarks, HTTP 304)
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from src.news.image_extractor import resolve_article_image
from src.news.rss_collector import (
    fetch_feed_with_retries,
    make_article_id,
    parse_feed_entries,
)
from src.schemas import SourceConfig, SourceDocument
from src.storage import (
    get_existing_article_ids,
    get_source_health,
    get_source_watermark,
    init_db,
    list_articles_needing_images,
    save_documents,
    update_source_health,
)

T1 = datetime(2026, 12, 29, 10, 0, 0, tzinfo=timezone.utc)
T2 = datetime(2026, 12, 30, 10, 0, 0, tzinfo=timezone.utc)


def _doc(
    url: str,
    title: str,
    source_name: str,
    published_at: datetime | None,
    *,
    image_url: str | None = None,
    image_source: str | None = None,
) -> SourceDocument:
    return SourceDocument(
        article_id=make_article_id(url),
        title=title,
        summary="Excerpt.",
        source_name=source_name,
        source_type="rss",
        source_url=url,
        canonical_url=url,
        published_at=published_at,
        fetched_at=T2,
        image_url=image_url,
        image_source=image_source,
        image_extraction_status="pending",
    )


def test_image_queue_prioritizes_rss_news_over_plain_news_and_arxiv(tmp_path: Path) -> None:
    db_path = tmp_path / "queue.db"
    save_documents(
        [
            # Newest, but arXiv -> must be LAST (priority 3).
            _doc("https://arxiv.org/abs/2612.99999", "Paper", "arXiv cs.AI", T2),
            # Older, no RSS image -> priority 2.
            _doc("https://theverge.com/plain", "Plain News", "The Verge AI", T1),
            # Oldest, WITH pending rss_media_content -> MUST BE FIRST (priority 1)!
            _doc(
                "https://deepmind.google/hero",
                "DeepMind Hero",
                "Google DeepMind",
                T1 - timedelta(days=2),
                image_url="https://cdn.example.com/dm.jpg",
                image_source="rss_media_content",
            ),
        ],
        db_path=db_path,
    )

    ordered = list_articles_needing_images(db_path=db_path, limit=10)
    assert [r["title"] for r in ordered] == ["DeepMind Hero", "Plain News", "Paper"]

    rss_only = list_articles_needing_images(db_path=db_path, limit=10, rss_only=True)
    assert [r["title"] for r in rss_only] == ["DeepMind Hero"]


def test_arxiv_image_resolution_skips_html_and_marks_fallback_cc0(tmp_path: Path) -> None:
    db_path = tmp_path / "arxiv_img.db"
    init_db(db_path)

    with patch("src.news.image_extractor.fetch_article_html") as mock_html:
        chosen = resolve_article_image(
            article_id="ax-1",
            article_url="https://arxiv.org/abs/2612.00001",
            source_name="arXiv cs.AI",
            title="New Transformer Paper",
            verify=True,
            db_path=db_path,
        )

    mock_html.assert_not_called()
    assert chosen.image_extraction_status == "fallback"
    assert chosen.image_source == "fallback_research"
    assert chosen.image_usage_eligibility == "fallback_cc0"


def test_fetch_feed_retries_transient_503_with_exponential_backoff() -> None:
    resp_503 = MagicMock(status_code=503, headers={})
    resp_503.raise_for_status.side_effect = requests.HTTPError("503 Service Unavailable")
    resp_200 = MagicMock(
        status_code=200,
        content=b"<rss/>",
        headers={"ETag": '"abc"', "Last-Modified": "Wed, 01 Jan 2027 00:00:00 GMT"},
    )
    resp_200.raise_for_status.return_value = None

    delays: list[float] = []
    with patch(
        "src.news.rss_collector.requests.get",
        side_effect=[resp_503, resp_503, resp_200],
    ) as mock_get:
        res = fetch_feed_with_retries(
            "https://example.com/rss.xml",
            max_retries=2,
            backoff_seconds=1.0,
            sleep_fn=delays.append,
        )

    assert mock_get.call_count == 3
    assert delays == [1.0, 2.0]
    assert res.content == b"<rss/>"
    assert res.attempts == 3
    assert res.etag == '"abc"'


def test_fetch_feed_does_not_retry_permanent_404() -> None:
    resp_404 = MagicMock(status_code=404, headers={})
    resp_404.raise_for_status.side_effect = requests.HTTPError("404 Not Found")

    delays: list[float] = []
    with patch("src.news.rss_collector.requests.get", return_value=resp_404) as mock_get:
        with pytest.raises(requests.HTTPError):
            fetch_feed_with_retries(
                "https://example.com/missing.xml",
                max_retries=2,
                sleep_fn=delays.append,
            )

    assert mock_get.call_count == 1
    assert delays == []


def test_fetch_feed_respects_retry_after_and_supports_304() -> None:
    resp_429 = MagicMock(status_code=429, headers={"Retry-After": "4"})
    resp_429.raise_for_status.side_effect = requests.HTTPError("429 Too Many Requests")
    resp_304 = MagicMock(status_code=304, headers={"ETag": '"same"'})

    delays: list[float] = []
    with patch(
        "src.news.rss_collector.requests.get",
        side_effect=[resp_429, resp_304],
    ):
        res = fetch_feed_with_retries(
            "https://example.com/rss.xml",
            etag='"same"',
            max_retries=2,
            sleep_fn=delays.append,
        )

    assert delays == [4.0]
    assert res.not_modified is True
    assert res.content is None
    assert res.attempts == 2


def test_incremental_collection_skips_known_ids_and_old_watermark_keeps_undated() -> None:
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>Feed</title>
        <item>
          <title>Brand New</title>
          <link>https://example.com/new</link>
          <pubDate>Wed, 30 Dec 2026 12:00:00 +0000</pubDate>
        </item>
        <item>
          <title>Older Than Watermark</title>
          <link>https://example.com/old</link>
          <pubDate>Mon, 28 Dec 2026 12:00:00 +0000</pubDate>
        </item>
        <item>
          <title>Known ID Newer Date</title>
          <link>https://example.com/known</link>
          <pubDate>Wed, 30 Dec 2026 13:00:00 +0000</pubDate>
        </item>
        <item>
          <title>Undated New Item</title>
          <link>https://example.com/undated</link>
        </item>
      </channel>
    </rss>"""
    source = SourceConfig(source_name="Example", source_type="rss", url="https://example.com/rss.xml")
    known_id = make_article_id("https://example.com/known")

    res = parse_feed_entries(
        xml,
        source,
        fetched_at=T2,
        existing_ids={known_id},
        watermark=datetime(2026, 12, 29, 0, 0, 0, tzinfo=timezone.utc),
    )
    assert [d.title for d in res.documents] == ["Brand New", "Undated New Item"]
    assert res.skipped_incremental == 2
    assert res.max_published_at == datetime(2026, 12, 30, 13, 0, 0, tzinfo=timezone.utc)


def test_source_health_tracks_failures_resets_and_monotonic_watermark(tmp_path: Path) -> None:
    db_path = tmp_path / "health.db"

    update_source_health(
        source_name="TechCrunch AI",
        source_url="https://techcrunch.com/feed/",
        status="ok",
        attempted_at=T1,
        fetched_count=20,
        new_count=5,
        watermark_at=T1,
        db_path=db_path,
    )
    update_source_health(
        source_name="TechCrunch AI",
        source_url="https://techcrunch.com/feed/",
        status="error",
        attempted_at=T2,
        error="ReadTimeout",
        db_path=db_path,
    )

    after_err = get_source_health("TechCrunch AI", db_path=db_path)
    assert after_err is not None
    assert after_err["consecutive_failures"] == 1
    assert after_err["last_success_at"] == T1.isoformat()
    assert after_err["last_error"] == "ReadTimeout"
    assert after_err["last_watermark_at"] == T1.isoformat()

    # Subsequent success resets consecutive_failures and never regresses watermark.
    update_source_health(
        source_name="TechCrunch AI",
        source_url="https://techcrunch.com/feed/",
        status="ok",
        attempted_at=T2 + timedelta(hours=1),
        watermark_at=T1 - timedelta(days=5),
        db_path=db_path,
    )
    after_ok = get_source_health("TechCrunch AI", db_path=db_path)
    assert after_ok is not None
    assert after_ok["consecutive_failures"] == 0
    assert after_ok["last_error"] is None
    assert after_ok["last_watermark_at"] == T1.isoformat()
    assert get_source_watermark("TechCrunch AI", db_path=db_path) == T1
    assert get_existing_article_ids("TechCrunch AI", db_path=db_path) == set()
