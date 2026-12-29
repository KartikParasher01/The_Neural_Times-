"""Offline unit tests for automatic 6-tier news image extraction."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.news.image_extractor import (
    ImageCandidate,
    backfill_article_images,
    build_fallback_image,
    extract_html_image_candidates,
    extract_rss_image,
    infer_article_category,
    resolve_article_image,
    validate_image_url,
    verify_image_url,
)
from src.news.rss_collector import make_article_id, parse_feed_entries
from src.schemas import SourceConfig, SourceDocument
from src.storage import init_db, save_documents

FIXED_NOW = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "data:image/png;base64,abc",
        "https://example.com/site-logo.png",
        "https://example.com/favicon.ico",
        "https://example.com/vector.svg",
        "https://example.com/pixel.gif",
        "https://example.com/images/32x32.png",
        "https://doubleclick.net/ad/banner.jpg",
        "https://example.com/avatar/author.jpg",
    ],
)
def test_validate_image_url_rejects_logos_trackers_and_junk(bad_url: str) -> None:
    assert validate_image_url(bad_url) is None


def test_validate_image_url_rejects_tiny_declared_dimensions_and_resolves_relative() -> None:
    assert validate_image_url("https://cdn.example.com/photo.jpg", width=1, height=1) is None
    assert validate_image_url("https://cdn.example.com/photo.jpg", width=100, height=400) is None
    assert (
        validate_image_url(
            "/media/hero.webp",
            base_url="https://news.example.com/2026/12/story",
            width=1200,
            height=630,
        )
        == "https://news.example.com/media/hero.webp"
    )


def test_rss_image_priority_media_content_over_thumbnail_over_enclosure() -> None:
    entry = {
        "media_content": [
            {"url": "https://cdn.example.com/logo.png", "type": "image/png"},  # rejected
            {"url": "https://cdn.example.com/hero.jpg", "type": "image/jpeg", "width": "1200"},
        ],
        "media_thumbnail": [{"url": "https://cdn.example.com/thumb.jpg"}],
        "enclosures": [{"href": "https://cdn.example.com/enc.jpg", "type": "image/jpeg"}],
    }
    chosen = extract_rss_image(
        entry,
        article_url="https://example.com/story",
        source_name="Example News",
        title="Hero story",
    )
    assert chosen is not None
    assert chosen.image_source == "rss_media_content"
    assert chosen.image_url == "https://cdn.example.com/hero.jpg"

    thumb_only = {
        "media_thumbnail": [{"url": "https://cdn.example.com/thumb.jpg"}],
        "enclosures": [{"href": "https://cdn.example.com/enc.jpg", "type": "image/jpeg"}],
    }
    chosen_thumb = extract_rss_image(
        thumb_only,
        article_url="https://example.com/story",
        source_name="Example News",
        title="Thumb story",
    )
    assert chosen_thumb is not None
    assert chosen_thumb.image_source == "rss_media_thumbnail"

    enc_only = {
        "enclosures": [{"href": "https://cdn.example.com/enc.png", "type": "image/png"}],
    }
    chosen_enc = extract_rss_image(
        enc_only,
        article_url="https://example.com/story",
        source_name="Example News",
        title="Enclosure story",
    )
    assert chosen_enc is not None
    assert chosen_enc.image_source == "rss_enclosure"


def test_html_metadata_priority_og_twitter_schema_org() -> None:
    html_doc = """
    <html><head>
      <meta property="og:image" content="/img/og-hero.jpg" />
      <meta property="og:image:alt" content="OG editorial photo" />
      <meta name="twitter:image" content="https://cdn.example.com/tw-hero.jpg" />
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "NewsArticle",
        "image": {
          "@type": "ImageObject",
          "url": "https://cdn.example.com/schema-hero.jpg",
          "caption": "Schema photo",
          "creditText": "Staff Photographer"
        }
      }
      </script>
    </head></html>
    """
    candidates = extract_html_image_candidates(
        html_doc,
        article_url="https://news.example.com/post",
        source_name="Example News",
        title="Fallback title",
    )
    assert [c.image_source for c in candidates] == [
        "og_image",
        "twitter_image",
        "schema_org",
    ]
    assert candidates[0].image_url == "https://news.example.com/img/og-hero.jpg"
    assert candidates[0].image_alt == "OG editorial photo"
    assert candidates[2].image_credit == "Staff Photographer"


def test_category_fallback_selection_uses_licensed_local_svgs() -> None:
    assert infer_article_category("New benchmark paper on agents", "arXiv cs.AI") == "research"
    assert infer_article_category("Chip export bill sparks debate", "TechCrunch AI") == "policy"
    assert infer_article_category("New open-source SDK release", "Hugging Face Blog") == "developers"
    assert infer_article_category("AI startup raises funding", "TechCrunch AI") == "industry"
    assert infer_article_category("Gemini model update", "Google AI Blog") == "models"

    fb = build_fallback_image(title="New paper", source_name="arXiv cs.AI")
    assert fb.image_url == "assets/fallbacks/research.svg"
    assert fb.image_extraction_status == "fallback"
    assert "CC0" in fb.image_license


def test_verify_image_url_checks_status_mime_and_min_size() -> None:
    ok_resp = MagicMock(
        status_code=200,
        headers={"Content-Type": "image/jpeg", "Content-Length": "48000"},
    )
    tiny_resp = MagicMock(
        status_code=200,
        headers={"Content-Type": "image/gif", "Content-Length": "43"},
    )
    html_resp = MagicMock(
        status_code=200,
        headers={"Content-Type": "text/html", "Content-Length": "50000"},
    )
    broken_resp = MagicMock(status_code=404, headers={})

    with patch("src.news.image_extractor.requests.head", return_value=ok_resp):
        assert verify_image_url("https://cdn.example.com/ok.jpg") is True
    with patch("src.news.image_extractor.requests.head", return_value=tiny_resp):
        assert verify_image_url("https://cdn.example.com/beacon.gif") is False
    with patch("src.news.image_extractor.requests.head", return_value=html_resp):
        assert verify_image_url("https://cdn.example.com/not-image") is False
    with patch("src.news.image_extractor.requests.head", return_value=broken_resp):
        assert verify_image_url("https://cdn.example.com/missing.jpg") is False


def test_resolve_article_image_caches_and_falls_back_on_failure(tmp_path: Path) -> None:
    db_path = tmp_path / "img.db"
    init_db(db_path)

    with patch("src.news.image_extractor.fetch_article_html", return_value=None) as mock_fetch:
        first = resolve_article_image(
            article_id="art-1",
            article_url="https://example.com/story",
            source_name="Google DeepMind",
            title="Gemini safety update",
            verify=True,
            db_path=db_path,
        )
        # Second call MUST hit image_cache and NOT re-fetch article HTML.
        second = resolve_article_image(
            article_id="art-1",
            article_url="https://example.com/story",
            source_name="Google DeepMind",
            title="Gemini safety update",
            verify=True,
            db_path=db_path,
        )

    assert mock_fetch.call_count == 1
    assert first.image_extraction_status == "fallback"
    assert second.image_url == first.image_url


def test_init_db_migrates_legacy_source_documents_table(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(db_path)) as conn:
        with conn:
            conn.execute(
                """
                CREATE TABLE source_documents (
                    article_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    summary TEXT,
                    source_name TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    canonical_url TEXT NOT NULL UNIQUE,
                    published_at TEXT,
                    fetched_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    author TEXT,
                    external_id TEXT
                )
                """
            )
            conn.execute(
                """
                INSERT INTO source_documents VALUES (
                    'old-1', 'Legacy Story', 'Summary', 'OpenAI', 'rss',
                    'https://openai.com/old', 'https://openai.com/old',
                    '2026-12-20T00:00:00+00:00', '2026-12-20T01:00:00+00:00',
                    '2026-12-20T01:00:00+00:00', NULL, NULL
                )
                """
            )

    init_db(db_path)

    with closing(sqlite3.connect(db_path)) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(source_documents)").fetchall()}
        row = conn.execute(
            "SELECT title, image_extraction_status FROM source_documents WHERE article_id = 'old-1'"
        ).fetchone()

    assert {
        "image_url",
        "image_alt",
        "image_source",
        "image_credit",
        "image_license",
        "image_extraction_status",
    }.issubset(cols)
    assert row == ("Legacy Story", "pending")


def test_rss_collector_captures_media_content_and_backfill_persists(tmp_path: Path) -> None:
    db_path = tmp_path / "pipeline.db"
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">
      <channel>
        <title>Test</title>
        <item>
          <title>Model Launch Story</title>
          <link>https://example.com/launch</link>
          <description>Exciting release.</description>
          <media:content url="https://cdn.example.com/launch.jpg" type="image/jpeg" width="1200" height="630"/>
        </item>
      </channel>
    </rss>"""
    source = SourceConfig(source_name="Example", source_type="rss", url="https://example.com/rss.xml")
    result = parse_feed_entries(xml, source, fetched_at=FIXED_NOW)
    assert len(result.documents) == 1
    assert result.documents[0].image_url == "https://cdn.example.com/launch.jpg"
    assert result.documents[0].image_source == "rss_media_content"

    save_documents(result.documents, db_path=db_path)
    with patch("src.news.image_extractor.verify_image_url", return_value=True):
        counts = backfill_article_images(db_path=db_path, limit=5, verify=True)

    assert counts["extracted"] == 1
    with closing(sqlite3.connect(db_path)) as conn:
        row = conn.execute(
            "SELECT image_url, image_source, image_extraction_status FROM source_documents"
        ).fetchone()
    assert row == ("https://cdn.example.com/launch.jpg", "rss_media_content", "extracted")
