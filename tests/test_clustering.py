"""Offline unit tests for Milestone 2 event clustering and editorial ranking."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.news.clustering import (
    cluster_articles,
    normalize_tokens,
    rank_event_clusters,
)
from src.storage import count_events, save_event_clusters

NOW = datetime(2027, 1, 2, 8, 0, 0, tzinfo=timezone.utc)


def _article(
    article_id: str,
    title: str,
    source_name: str,
    *,
    hours_ago: float = 2.0,
    has_image: bool = False,
    has_summary: bool = True,
    credibility_tier: str = "reputable_press",
    content_kind: str = "fact",
    editorial_format: str = "News Brief",
    section: str = "policy",
) -> dict:
    pub = NOW - timedelta(hours=hours_ago)
    return {
        "article_id": article_id,
        "title": title,
        "source_name": source_name,
        "source_url": f"https://example.com/{article_id}",
        "published_at": pub.isoformat(),
        "published_ist": pub.isoformat(),
        "has_extracted_image": has_image,
        "has_summary": has_summary,
        "credibility_tier": credibility_tier,
        "content_kind": content_kind,
        "editorial_format": editorial_format,
        "section": section,
    }


def test_normalize_tokens_handles_uk_us_spelling_and_hyphen_ids() -> None:
    uk = set(normalize_tokens("Meta AI chief apologises for defence centre"))
    us = set(normalize_tokens("Meta AI chief apologizes for defense center"))
    assert "apologize" in uk and "apologize" in us
    assert "defense" in uk and "defense" in us
    assert "center" in uk and "center" in us

    model_toks = set(normalize_tokens("River AI releases River-1-Base model"))
    assert "river-1-base" in model_toks


def test_cluster_articles_merges_multi_publisher_story_and_picks_best_lead() -> None:
    articles = [
        _article(
            "a1",
            "Meta AI chief apologizes for calling humans 'so stupid'",
            "Tom's Hardware",
            has_image=False,
        ),
        _article(
            "a2",
            "Meta AI chief apologizes for saying AI is superior to 'stupid' humans",
            "The Guardian AI",
            has_image=True,
            credibility_tier="reputable_press",
        ),
        _article(
            "a3",
            "Meta AI chief Wang apologises for language after 'humans are so stupid' remark",
            "SCMP Tech",
            has_image=True,
        ),
    ]
    clusters = cluster_articles(articles)
    assert len(clusters) == 1
    cluster = clusters[0]
    assert cluster.source_count == 3
    assert cluster.representative["article_id"] in {"a2", "a3"}
    assert len(cluster.supporting_sources) == 2
    assert {s["source_name"] for s in cluster.supporting_sources} | {
        cluster.representative["source_name"]
    } == {"Tom's Hardware", "The Guardian AI", "SCMP Tech"}


def test_cluster_articles_avoids_generic_two_word_and_episode_false_positives() -> None:
    articles = [
        _article("law", "Meet the new tech laws of 2027", "The Verge AI"),
        _article("top", "Top Tech 2027", "IEEE Spectrum AI"),
        _article("ep4", "Black Box: The Chatbots | Life Raft | Episode 4", "The Guardian AI"),
        _article("ep5", "Black Box: The Chatbots | The Line | Episode 5", "The Guardian AI"),
    ]
    clusters = cluster_articles(articles)
    assert len(clusters) == 4


def test_cluster_articles_respects_time_window() -> None:
    old = _article(
        "old",
        "Google Gemini code breach investigated by FBI",
        "The Verge AI",
        hours_ago=120.0,
    )
    fresh = _article(
        "fresh",
        "Google Gemini code breach investigated by FBI",
        "SCMP Tech",
        hours_ago=2.0,
    )
    assert len(cluster_articles([old, fresh], max_window_hours=72)) == 2


def test_ranking_boosts_multi_source_factual_story_over_podcast_and_persists(
    tmp_path: Path,
) -> None:
    podcast = _article(
        "pod1",
        "Black Box: The Chatbots | The Line | Episode 5",
        "The Guardian AI",
        hours_ago=0.5,
        has_image=True,
    )
    breach_a = _article(
        "br1",
        "Google Gemini AI code breach investigated by FBI",
        "The Verge AI",
        hours_ago=4.0,
        has_image=True,
        editorial_format="Breaking News",
    )
    breach_b = _article(
        "br2",
        "Google Gemini AI code breach draws FBI investigation",
        "SCMP Tech",
        hours_ago=5.0,
        has_image=True,
    )
    clusters = cluster_articles([podcast, breach_a, breach_b])
    ranked = rank_event_clusters(clusters, reference_time=NOW)
    assert ranked[0].representative["article_id"] in {"br1", "br2"}
    assert ranked[0].source_count == 2
    assert ranked[0].editorial_score > ranked[1].editorial_score
    assert set(ranked[0].score_breakdown) == {
        "freshness",
        "confirmation",
        "credibility",
        "impact",
        "readiness",
    }

    db_path = tmp_path / "events.db"
    events_saved, links_saved = save_event_clusters(ranked, db_path=db_path, clustered_at=NOW)
    assert events_saved == 2
    assert links_saved == 3
    assert count_events(db_path=db_path) == 2
