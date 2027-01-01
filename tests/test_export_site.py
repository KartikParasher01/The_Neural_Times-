"""Offline unit tests for the static site read-model exporter."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from src.export_site import _classify_v1_section, export_site
from src.news.rss_collector import make_article_id
from src.schemas import GitHubRepository, RepositorySnapshot, ResearchPaper, SourceDocument
from src.storage import save_documents, save_papers, save_repositories

T_NOW = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)


def _news_doc(
    url: str,
    title: str,
    *,
    source_name: str = "OpenAI",
    source_type: str = "rss",
    published_at: datetime | None = T_NOW,
) -> SourceDocument:
    return SourceDocument(
        article_id=make_article_id(url),
        title=title,
        summary="Plain summary.",
        source_name=source_name,
        source_type=source_type,
        source_url=url,
        canonical_url=url,
        published_at=published_at,
        fetched_at=T_NOW,
    )


def test_export_site_excludes_search_rows_by_default_and_escapes_script_close(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "site.db"
    save_documents(
        [
            _news_doc("https://openai.com/a", "Safe </script> Title"),
            _news_doc(
                "https://spam.example.com/b",
                "Tavily Noise",
                source_name="Tavily",
                source_type="search",
            ),
            _news_doc(
                "https://deepmind.google/c",
                "Undated Entry",
                source_name="Google DeepMind",
                published_at=None,
            ),
        ],
        db_path=db_path,
    )
    save_papers(
        [
            ResearchPaper(
                arxiv_id="1706.03762",
                version="v7",
                title="Attention Is All You Need",
                abstract="Transformer paper.",
                authors=["Ashish Vaswani"],
                categories=["cs.CL"],
                primary_category="cs.CL",
                published_at=datetime(2017, 6, 12, 17, 57, 34, tzinfo=timezone.utc),
                fetched_at=T_NOW,
                abs_url="https://arxiv.org/abs/1706.03762",
                pdf_url="https://arxiv.org/pdf/1706.03762v7",
                is_foundational=True,
            )
        ],
        db_path=db_path,
    )

    save_repositories(
        [
            GitHubRepository(
                repo_id=42,
                full_name="org/cool-llm",
                owner="org",
                description="Helpful LLM framework",
                repo_url="https://github.com/org/cool-llm",
                language="Python",
                topics=["llm"],
                license_spdx="MIT",
                pushed_at=T_NOW,
                fetched_at=T_NOW,
                category="llm",
            )
        ],
        [
            RepositorySnapshot(
                repo_id=42,
                snapshot_date="2026-12-28",
                observed_at=T_NOW,
                stars=1200,
                forks=150,
                open_issues=12,
            )
        ],
        db_path=db_path,
    )

    json_path, js_path = export_site(db_path=db_path, site_dir=tmp_path / "site", generated_at=T_NOW)
    payload = json.loads(json_path.read_text(encoding="utf-8"))

    assert payload["stats"]["news_documents_total"] == 2
    assert payload["stats"]["news_sources_active"] == 2
    assert [s["title"] for s in payload["stories"]] == ["Safe </script> Title", "Undated Entry"]
    assert payload["stories"][1]["published_ist"] == "Unknown publication date"
    assert payload["stats"]["papers_total"] == 1
    assert payload["stats"]["papers_foundational"] == 1
    assert payload["stats"]["repos_total"] == 1
    assert payload["stats"]["repos_displayed"] == 1
    assert payload["repos"][0]["full_name"] == "org/cool-llm"
    assert payload["repos"][0]["ranking_mode"] == "cold_start"
    assert payload["repos"][0]["star_growth"] is None

    js_text = js_path.read_text(encoding="utf-8")
    assert js_text.startswith("window.NEURAL_TIMES_DATA = ")
    assert "</script>" not in js_text
    assert "<\\/script>" in js_text


def test_export_site_can_include_search_rows_when_requested(tmp_path: Path) -> None:
    db_path = tmp_path / "site.db"
    save_documents(
        [
            _news_doc("https://openai.com/a", "RSS Story"),
            _news_doc(
                "https://example.com/b",
                "Search Story",
                source_name="Tavily",
                source_type="search",
            ),
        ],
        db_path=db_path,
    )
    json_path, _ = export_site(
        db_path=db_path,
        site_dir=tmp_path / "site",
        include_search=True,
        generated_at=T_NOW,
    )
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["stats"]["news_documents_total"] == 2
    assert {s["source_name"] for s in payload["stories"]} == {"OpenAI", "Tavily"}


def test_classify_v1_section_avoids_misclassifying_opinion_and_roundups() -> None:
    assert (
        _classify_v1_section(
            "Claude’s office suite is a logical step toward workplace slopification",
            "The Verge AI",
            "Claude's version of Google Docs makes perfect sense.",
        )
        == "industry"
    )
    assert (
        _classify_v1_section(
            "AI is giving people an extreme case of future shock",
            "MIT Tech Review AI",
            "Anthropic's AI software Claude was toiling...",
        )
        == "explainers"
    )
    assert (
        _classify_v1_section(
            "We dug, we pestered, we published: our favorite scoops of 2026",
            "TechCrunch AI",
            "Developer and API news roundup.",
        )
        == "industry"
    )
    assert (
        _classify_v1_section(
            "Meta has been selling a sunny story about AI, but in private its chief AI officer painted a different picture",
            "TechCrunch AI",
            "How executives discussed internal AI plans.",
        )
        == "industry"
    )
    assert (
        _classify_v1_section(
            "Dedicated cryptanalysis safeguards for Gemini",
            "Google DeepMind",
            None,
        )
        == "research"
    )
    assert (
        _classify_v1_section(
            "Agentic Resource Discovery 1.0 and Banyan",
            "Hugging Face Blog",
            None,
        )
        == "developers"
    )


def test_export_site_does_not_fabricate_lead_highlights_and_uses_category_fallback(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "highlights.db"
    save_documents(
        [
            _news_doc(
                "https://example.com/gpu-clusters",
                "Inside new AI GPU data center power demand",
                source_name="The Next Platform",
            )
        ],
        db_path=db_path,
    )
    json_path, _ = export_site(db_path=db_path, site_dir=tmp_path / "site", generated_at=T_NOW)
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    story = payload["stories"][0]
    assert story["section"] == "infrastructure"
    assert story["image_url"] == "assets/fallbacks/infrastructure.svg"
    assert story["image_extraction_status"] == "fallback"
    assert story["pull_quote"] is None
    assert story["key_stat"] is None
    assert story["takeaway"] is None
    assert payload["stats"]["category_counts"]["infrastructure"] == 1
