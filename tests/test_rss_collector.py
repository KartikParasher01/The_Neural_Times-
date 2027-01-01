"""Offline unit tests for Phase 1 RSS ingestion."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
import requests
from pydantic import ValidationError

from src.news.rss_collector import (
    FetchResult,
    clean_html_text,
    collect_all,
    load_sources,
    make_article_id,
    normalize_url,
    parse_feed_entries,
    write_jsonl,
)
from src.schemas import SourceConfig, SourceDocument

FIXED_NOW = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)


def _sample_source(
    name: str = "OpenAI",
    url: str = "https://openai.com/news/rss.xml",
) -> SourceConfig:
    return SourceConfig(source_name=name, source_type="rss", url=url)


def test_normalize_url_strips_tracking_and_preserves_content_params() -> None:
    raw = "HTTPS://Example.COM:443/news/post/?utm_source=x&id=42&fbclid=abc&a=1#section"
    assert normalize_url(raw) == "https://example.com/news/post?a=1&id=42"


def test_normalize_url_keeps_root_slash() -> None:
    assert normalize_url("https://example.com") == "https://example.com/"


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "ftp://example.com/file",
        "javascript:alert(1)",
        "https:///no-host",
    ],
)
def test_normalize_url_rejects_invalid_urls(bad_url: str) -> None:
    with pytest.raises(ValueError):
        normalize_url(bad_url)


def test_make_article_id_is_deterministic() -> None:
    url = "https://openai.com/index/example"
    assert make_article_id(url) == make_article_id(url)
    assert make_article_id(url) != make_article_id(url + "-other")
    assert len(make_article_id(url)) == 64


def test_clean_html_text_strips_tags_and_scripts() -> None:
    raw = "<p>Hello &amp; <b>world</b>.<script>alert('x')</script></p><p>Second.</p>"
    assert clean_html_text(raw) == "Hello & world. Second."


def test_source_document_enforces_utc_and_non_empty_title() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    published_ist = datetime(2026, 12, 26, 17, 30, 0, tzinfo=ist)

    doc = SourceDocument(
        article_id=make_article_id("https://example.com/a"),
        title="  Release note  ",
        summary="   ",
        source_name="Example",
        source_type="rss",
        source_url="https://example.com/a",
        canonical_url="https://example.com/a",
        published_at=published_ist,
        fetched_at=FIXED_NOW,
    )
    assert doc.title == "Release note"
    assert doc.summary is None
    assert doc.published_at == datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)

    with pytest.raises(ValidationError):
        SourceDocument(
            article_id="abc",
            title="   ",
            source_name="Example",
            source_type="rss",
            source_url="https://example.com/a",
            canonical_url="https://example.com/a",
            fetched_at=FIXED_NOW,
        )

    with pytest.raises(ValidationError):
        SourceDocument(
            article_id="abc",
            title="Valid",
            source_name="Example",
            source_type="rss",
            source_url="https://example.com/a",
            canonical_url="https://example.com/a",
            fetched_at=datetime(2026, 12, 26, 12, 0, 0),  # naive datetime
        )


def test_parse_empty_feed_returns_zero_documents_without_error() -> None:
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>Empty Feed</title>
        <link>https://example.com/</link>
        <description>No items yet</description>
      </channel>
    </rss>"""

    result = parse_feed_entries(xml, _sample_source(), fetched_at=FIXED_NOW)
    assert result.ok
    assert result.fetched_entries == 0
    assert result.documents == []
    assert result.skipped_invalid == 0
    assert result.skipped_duplicates == 0


def test_parse_malformed_feed_reports_error() -> None:
    result = parse_feed_entries(
        b"<rss><not-closed",
        _sample_source(),
        fetched_at=FIXED_NOW,
    )
    assert not result.ok
    assert result.error is not None
    assert "Malformed feed" in result.error
    assert result.documents == []


def test_parse_feed_handles_missing_dates_invalid_entries_and_duplicates() -> None:
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>Test Feed</title>
        <link>https://example.com/</link>
        <description>Fixture</description>
        <item>
          <title>Valid With Date</title>
          <link>https://example.com/post-1?utm_source=rss</link>
          <description>&lt;p&gt;Summary &lt;b&gt;one&lt;/b&gt;.&lt;/p&gt;</description>
          <pubDate>Wed, 23 Dec 2026 08:30:00 +0000</pubDate>
          <guid>post-1</guid>
        </item>
        <item>
          <title>Duplicate Of Post 1</title>
          <link>https://example.com/post-1/#top</link>
          <description>Should be deduplicated.</description>
        </item>
        <item>
          <title>Valid Without Date</title>
          <link>https://example.com/post-2</link>
          <description>No pubDate element here.</description>
        </item>
        <item>
          <title></title>
          <link>https://example.com/no-title</link>
        </item>
        <item>
          <title>Bad URL Scheme</title>
          <link>ftp://example.com/file.zip</link>
        </item>
        <item>
          <title>Missing Link</title>
        </item>
      </channel>
    </rss>"""

    result = parse_feed_entries(xml, _sample_source(), fetched_at=FIXED_NOW)
    assert result.ok
    assert result.fetched_entries == 6
    assert len(result.documents) == 2
    assert result.skipped_duplicates == 1
    assert result.skipped_invalid == 3

    first, second = result.documents
    assert str(first.source_url) == "https://example.com/post-1?utm_source=rss"
    assert str(first.canonical_url) == "https://example.com/post-1"
    assert first.summary == "Summary one."
    assert first.published_at == datetime(2026, 12, 23, 8, 30, 0, tzinfo=timezone.utc)
    assert first.fetched_at == FIXED_NOW
    assert first.external_id == "post-1"

    # Unknown publication time must stay None, never fetched_at.
    assert second.published_at is None
    assert second.fetched_at == FIXED_NOW


def test_collect_all_isolates_source_failures_and_deduplicates_across_sources() -> None:
    good_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>Good</title>
        <item>
          <title>Shared Story</title>
          <link>https://example.com/shared</link>
        </item>
      </channel>
    </rss>"""

    sources = [
        _sample_source("Broken", "https://broken.example.com/rss.xml"),
        _sample_source("GoodOne", "https://good1.example.com/rss.xml"),
        _sample_source("GoodTwo", "https://good2.example.com/rss.xml"),
    ]

    def fake_fetch(url: str, **kwargs) -> FetchResult:
        if "broken" in url:
            raise requests.HTTPError("503 Server Error")
        return FetchResult(content=good_xml)

    with patch("src.news.rss_collector.fetch_feed_with_retries", side_effect=fake_fetch):
        docs, results = collect_all(sources, fetched_at=FIXED_NOW)

    assert len(results) == 3
    assert not results[0].ok
    assert results[1].ok and len(results[1].documents) == 1
    assert results[2].ok and len(results[2].documents) == 0
    assert results[2].skipped_duplicates == 1
    assert len(docs) == 1


def test_collect_all_skips_disabled_sources() -> None:
    good_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>Good</title>
        <item>
          <title>Enabled Story</title>
          <link>https://example.com/enabled</link>
        </item>
      </channel>
    </rss>"""

    disabled = SourceConfig(
        source_name="Paused",
        source_type="rss",
        url="https://paused.example.com/rss.xml",
        enabled=False,
    )
    active = _sample_source("Active", "https://active.example.com/rss.xml")

    with patch(
        "src.news.rss_collector.fetch_feed_with_retries",
        return_value=FetchResult(content=good_xml),
    ) as mock_fetch:
        docs, results = collect_all([disabled, active], fetched_at=FIXED_NOW)

    mock_fetch.assert_called_once()
    assert mock_fetch.call_args.args[0] == "https://active.example.com/rss.xml"
    assert mock_fetch.call_args.kwargs["timeout"] == 15
    assert len(results) == 1
    assert results[0].source_name == "Active"
    assert len(docs) == 1


def test_load_sources_validates_repo_config() -> None:
    sources = load_sources(Path("config/sources.json"))
    assert len(sources) == 59
    names = {s.source_name for s in sources}
    assert {"OpenAI", "Google DeepMind", "Hugging Face Blog", "arXiv cs.AI", "The Verge AI"}.issubset(names)
    regions = {s.region for s in sources}
    assert {"India", "China", "Europe", "United States", "Global"}.issubset(regions)
    assert all(s.enabled for s in sources)


def test_parse_feed_caps_huge_archives_and_filters_non_ai_entries() -> None:
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>Broad Tech</title>
        <item>
          <title>Play your vinyl records on an iPhone</title>
          <link>https://example.com/vinyl</link>
          <pubDate>Wed, 30 Dec 2026 10:00:00 +0000</pubDate>
        </item>
        <item>
          <title>Old AI Model Release</title>
          <link>https://example.com/old-ai</link>
          <pubDate>Mon, 01 Dec 2025 10:00:00 +0000</pubDate>
        </item>
        <item>
          <title>New LLM Benchmark Release</title>
          <link>https://example.com/new-ai</link>
          <pubDate>Thu, 31 Dec 2026 10:00:00 +0000</pubDate>
        </item>
      </channel>
    </rss>"""
    source = SourceConfig(
        source_name="BroadTech",
        source_type="rss",
        url="https://example.com/rss.xml",
        region="India",
        requires_ai_filter=True,
    )
    result = parse_feed_entries(xml, source, fetched_at=FIXED_NOW, max_entries=2)
    assert result.ok
    assert result.skipped_irrelevant == 1
    assert [d.title for d in result.documents] == ["New LLM Benchmark Release"]
    assert "India" in result.documents[0].region_tags
    assert result.documents[0].primary_category is not None


def test_write_jsonl_round_trips_through_pydantic(tmp_path: Path) -> None:
    doc = SourceDocument(
        article_id=make_article_id("https://example.com/roundtrip"),
        title="Roundtrip Test",
        summary="Check UTF-8: ₹0 budget",
        source_name="Example",
        source_type="rss",
        source_url="https://example.com/roundtrip",
        canonical_url="https://example.com/roundtrip",
        published_at=None,
        fetched_at=FIXED_NOW,
    )
    out_file = write_jsonl([doc], tmp_path / "out.jsonl")
    lines = out_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    restored = SourceDocument.model_validate_json(lines[0])
    assert restored == doc
