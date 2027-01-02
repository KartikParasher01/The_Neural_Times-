"""Offline unit tests for Milestone 3 source-grounded summarizer & review gating."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from src.export_site import export_site
from src.news.clustering import cluster_articles, rank_event_clusters
from src.news.rss_collector import make_article_id
from src.news.summarizer import (
    compute_input_hash,
    summarize_top_events,
    validate_summary_grounding,
)
from src.schemas import SourceDocument
from src.storage import (
    approve_all_pending_summaries,
    get_event_summary,
    save_documents,
    save_event_clusters,
    set_event_summary_status,
)

NOW = datetime(2027, 1, 2, 9, 0, 0, tzinfo=timezone.utc)


def test_validate_summary_grounding_drops_fabricated_quote_and_stat() -> None:
    sources = [
        {
            "source_name": "The Verge AI",
            "title": "Google Gemini AI code breach investigated by FBI",
            "summary": 'A spokesperson said "we are cooperating with authorities" after 2 models were accessed.',
        }
    ]
    raw = {
        "what_happened": "FBI opened an investigation into a Gemini breach affecting 2 models.",
        "why_it_matters": "Highlights rising security risks around proprietary model weights.",
        "practical_applications": None,
        "caveats": "Investigation is ongoing.",
        "pull_quote": "this quote was completely invented by an llm",
        "pull_quote_source": "The Verge AI",
        "key_stat": "$999 million lost",
        "key_stat_source": "The Verge AI",
        "takeaway": "Model security is now a top concern.",
    }
    cleaned, notes = validate_summary_grounding(raw, sources)
    assert cleaned["pull_quote"] is None
    assert cleaned["key_stat"] is None
    assert "dropped_unverified_pull_quote" in notes
    assert "dropped_unverified_key_stat" in notes

    # Now supply a verbatim quote and grounded number -> both must pass!
    grounded = dict(
        raw,
        pull_quote="we are cooperating with authorities",
        key_stat="2 models accessed",
    )
    cleaned_ok, notes_ok = validate_summary_grounding(grounded, sources)
    assert cleaned_ok["pull_quote"] == "we are cooperating with authorities"
    assert cleaned_ok["pull_quote_source"] == "The Verge AI"
    assert cleaned_ok["key_stat"] == "2 models accessed"
    assert cleaned_ok["key_stat_source"] == "The Verge AI"
    assert notes_ok == []


def test_summarizer_disables_cleanly_without_api_key(tmp_path: Path) -> None:
    db_path = tmp_path / "no_key.db"
    counts = summarize_top_events(db_path=db_path, limit=5, api_key="")
    assert counts["summarized"] == 0
    assert counts["skipped_no_key"] == 5


def test_summarizer_caches_by_hash_and_export_only_includes_approved(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "review_gate.db"
    url = "https://example.com/qwen-audio-4"
    doc = SourceDocument(
        article_id=make_article_id(url),
        title="Alibaba launches Qwen-Audio-4 voice model",
        summary='Alibaba says "latency dropped by 40 percent" in live voice tests.',
        source_name="MarkTechPost",
        source_type="rss",
        source_url=url,
        canonical_url=url,
        published_at=NOW,
        fetched_at=NOW,
    )
    save_documents([doc], db_path=db_path)

    story_dict = {
        "article_id": doc.article_id,
        "title": doc.title,
        "source_name": doc.source_name,
        "source_url": str(doc.source_url),
        "published_at": NOW.isoformat(),
        "published_ist": NOW.isoformat(),
        "has_extracted_image": False,
        "has_summary": True,
        "credibility_tier": "reputable_press",
        "content_kind": "fact",
        "editorial_format": "Breaking News",
        "section": "models",
    }
    clusters = rank_event_clusters(cluster_articles([story_dict]), reference_time=NOW)
    save_event_clusters(clusters, db_path=db_path, clustered_at=NOW)
    event_id = clusters[0].event_id

    calls = 0

    def fake_provider(prompt: str) -> dict:
        nonlocal calls
        calls += 1
        assert "Qwen-Audio-4" in prompt
        return {
            "what_happened": "Alibaba released Qwen-Audio-4 for live voice tasks.",
            "why_it_matters": "Lower latency improves real-time voice assistants.",
            "practical_applications": "Live ASR and TTS applications.",
            "caveats": None,
            "pull_quote": "latency dropped by 40 percent",
            "pull_quote_source": "MarkTechPost",
            "key_stat": "40 percent lower latency",
            "key_stat_source": "MarkTechPost",
            "takeaway": "Real-time voice AI keeps getting faster.",
        }

    first = summarize_top_events(
        db_path=db_path, limit=5, provider_fn=fake_provider, now=NOW
    )
    second = summarize_top_events(
        db_path=db_path, limit=5, provider_fn=fake_provider, now=NOW
    )
    assert first["summarized"] == 1
    assert second["cached"] == 1
    assert calls == 1

    saved = get_event_summary(event_id, db_path=db_path)
    assert saved is not None
    assert saved["review_status"] == "needs_review"

    # Before approval, public export MUST NOT expose the unreviewed summary!
    json_path, _ = export_site(db_path=db_path, site_dir=tmp_path / "site", generated_at=NOW)
    payload_pending = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload_pending["stories"][0]["has_reviewed_summary"] is False
    assert payload_pending["stories"][0]["what_happened"] is None
    assert payload_pending["stories"][0]["pull_quote"] is None

    # After approval, public export MUST include the verified summary & quote/stat!
    assert set_event_summary_status(event_id, "approved", db_path=db_path) is True
    json_path2, _ = export_site(db_path=db_path, site_dir=tmp_path / "site2", generated_at=NOW)
    payload_ok = json.loads(json_path2.read_text(encoding="utf-8"))
    st = payload_ok["stories"][0]
    assert st["has_reviewed_summary"] is True
    assert st["what_happened"] == "Alibaba released Qwen-Audio-4 for live voice tasks."
    assert st["pull_quote"] == "latency dropped by 40 percent"
    assert st["key_stat"] == "40 percent lower latency"
    assert payload_ok["stats"]["reviewed_summaries"] == 1

    # Rejecting must hide it again cleanly.
    set_event_summary_status(event_id, "rejected", db_path=db_path)
    json_path3, _ = export_site(db_path=db_path, site_dir=tmp_path / "site3", generated_at=NOW)
    payload_rej = json.loads(json_path3.read_text(encoding="utf-8"))
    assert payload_rej["stories"][0]["has_reviewed_summary"] is False

    # compute_input_hash is deterministic regardless of input order.
    s1 = [{"source_name": "A", "title": "T1", "summary": "S1"}, {"source_name": "B", "title": "T2", "summary": "S2"}]
    assert compute_input_hash(s1) == compute_input_hash(list(reversed(s1)))
    assert approve_all_pending_summaries(db_path=db_path) == 0
