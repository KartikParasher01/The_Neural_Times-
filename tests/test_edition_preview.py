"""Offline unit tests for the Phase 1 Markdown edition preview."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from src.news.edition_preview import (
    build_edition_preview,
    format_ist,
    render_edition_markdown,
    select_preview_stories,
    trim_excerpt,
)
from src.news.rss_collector import make_article_id
from src.schemas import SourceDocument
from src.storage import save_documents


def _doc(
    url: str,
    title: str,
    source_name: str,
    published_at: datetime | None,
    summary: str | None = "Short summary.",
) -> SourceDocument:
    return SourceDocument(
        article_id=make_article_id(url),
        title=title,
        summary=summary,
        source_name=source_name,
        source_type="rss",
        source_url=url,
        canonical_url=url,
        published_at=published_at,
        fetched_at=datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc),
    )


def test_format_ist_converts_utc_and_handles_missing_date() -> None:
    assert format_ist("2026-12-28T00:00:00+00:00") == "28 Dec 2026, 05:30 IST"
    assert format_ist("2026-12-28T10:15:00Z") == "28 Dec 2026, 15:45 IST"
    assert format_ist(None) == "Unknown publication date"


def test_select_preview_stories_sorts_null_dates_last_and_caps_per_source(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "preview.db"
    docs = [
        _doc("https://example.com/tc-1", "TC 1", "TechCrunch AI", datetime(2026, 12, 28, 10, 0, tzinfo=timezone.utc)),
        _doc("https://example.com/tc-2", "TC 2", "TechCrunch AI", datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc)),
        _doc("https://example.com/tc-3", "TC 3", "TechCrunch AI", datetime(2026, 12, 28, 8, 0, tzinfo=timezone.utc)),
        _doc("https://example.com/oai-1", "OAI 1", "OpenAI", datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)),
        _doc("https://example.com/null-1", "No Date", "arXiv cs.AI", None),
    ]
    save_documents(docs, db_path=db_path)

    selected = select_preview_stories(db_path=db_path, limit=4, per_source=2)
    titles = [item["title"] for item in selected]
    # TC 3 is dropped by the per_source=2 cap; NULL date sorts last.
    assert titles == ["TC 1", "TC 2", "OAI 1", "No Date"]


def test_trim_excerpt_handles_long_and_missing_text() -> None:
    assert trim_excerpt(None) == "No source excerpt provided."
    assert trim_excerpt("   ") == "No source excerpt provided."
    long_text = "word " * 80
    trimmed = trim_excerpt(long_text, max_chars=40)
    assert trimmed.endswith("...")
    assert len(trimmed) <= 42


def test_build_edition_preview_writes_markdown_with_disclaimer_and_links(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "preview.db"
    docs = [
        _doc(
            "https://openai.com/index/example",
            "Example Release",
            "OpenAI",
            datetime(2026, 12, 28, 6, 0, tzinfo=timezone.utc),
            summary="Plain source excerpt.",
        )
    ]
    save_documents(docs, db_path=db_path)

    out_path = build_edition_preview(
        db_path=db_path,
        output_dir=tmp_path / "processed",
        edition_time=datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc),
    )
    text = out_path.read_text(encoding="utf-8")
    assert out_path.name == "preview_2026-12-28.md"
    assert "[Example Release](https://openai.com/index/example)" in text
    assert "28 Dec 2026, 11:30 IST" in text
    assert "zero LLM calls" in text
    assert "Plain source excerpt." in text


def test_render_edition_markdown_handles_empty_list() -> None:
    text = render_edition_markdown(
        [],
        edition_time=datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc),
    )
    assert "Stories included:** 0" in text
    assert "No stories found" in text
