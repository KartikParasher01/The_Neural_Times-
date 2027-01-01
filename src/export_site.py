"""Export approved local SQLite data as static JSON/JS for the preview website.

Writes:
- site/data.json  (clean read-model preview of what a future FastAPI API will serve)
- site/data.js    (window.NEURAL_TIMES_DATA wrapper so file:// opens work too)
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.developers.github_client import rank_repositories
from src.models.catalog import attach_similar_models
from src.news.edition_preview import IST, format_ist, trim_excerpt
from src.storage import (
    DEFAULT_DB_PATH,
    count_repositories,
    init_db,
    list_models,
    list_repositories_with_snapshots,
    search_papers,
)

DEFAULT_SITE_DIR = Path("site")
DEFAULT_STORY_LIMIT = 36
DEFAULT_PER_SOURCE = 8
DEFAULT_PAPER_LIMIT = 100
DEFAULT_REPO_LIMIT = 20


def _classify_v1_section(title: str, source_name: str, summary: str | None) -> str:
    """Deterministically map a source article to a V1 homepage news section."""
    src = (source_name or "").lower()
    text = f"{title} {summary or ''} {source_name}".lower()

    if "arxiv" in src:
        return "research"
    if "hugging face" in src or any(
        k in text for k in ("github", "open-source", "open source", "sdk", "cli", "developer", "api ")
    ):
        return "developers"
    if any(
        k in text
        for k in ("gpt", "claude", "gemini", "llama", "deepseek", "qwen", "mistral", "new model", "release", "checkpoint", "weights")
    ):
        return "models"
    if any(
        k in text
        for k in ("study", "paper", "research", "scientists", "benchmark", "cryptanalysis", "alignment", "experiment")
    ):
        return "research"
    if any(
        k in text
        for k in ("chip", "nvidia", "funding", "raises", "billion", "revenue", "company", "startup", "board", "acquisition", "enterprise", "workplace", "bill", "regulation", "congress", "trump", "healthcare", "hospital", "robot")
    ):
        return "industry"
    if any(
        k in text for k in ("guide", "tips", "how ", "why ", "explainer", "history", "what ", "future shock", "book")
    ):
        return "explainers"
    return "industry"


def _row_to_story(row: sqlite3.Row) -> dict[str, Any]:
    raw_status = row["image_extraction_status"] or "fallback"
    has_real_image = raw_status == "extracted" and bool(row["image_url"])
    return {
        "article_id": row["article_id"],
        "title": row["title"],
        "excerpt": trim_excerpt(row["summary"], max_chars=240),
        "summary_full": trim_excerpt(row["summary"], max_chars=900),
        "has_summary": bool(row["summary"] and str(row["summary"]).strip()),
        "source_name": str(row["source_name"]),
        "source_type": row["source_type"],
        "source_url": row["source_url"],
        "published_at": row["published_at"],
        "published_ist": format_ist(row["published_at"]),
        "fetched_at": row["fetched_at"],
        "section": _classify_v1_section(str(row["title"]), str(row["source_name"]), row["summary"]),
        "image_url": row["image_url"] if has_real_image else (row["image_url"] or "assets/fallbacks/default.svg"),
        "image_alt": row["image_alt"] or row["title"],
        "image_source": row["image_source"] or "fallback_default",
        "image_credit": row["image_credit"] or "The Neural Times",
        "image_license": row["image_license"] or "Original local SVG (The Neural Times — CC0)",
        "image_extraction_status": "extracted" if has_real_image else "fallback",
        "has_extracted_image": has_real_image,
    }


def select_site_stories(
    db_path: Path = DEFAULT_DB_PATH,
    *,
    limit: int = DEFAULT_STORY_LIMIT,
    per_source: int = DEFAULT_PER_SOURCE,
    include_search: bool = False,
    include_arxiv: bool = False,
) -> tuple[list[dict[str, Any]], int, int]:
    """Select diverse recent stories for the Today page.

    Excludes uncurated `source_type='search'` (e.g. broad Tavily test queries)
    and raw `arXiv` feeds by default so the newspaper front page highlights
    real AI news with verified editorial images.
    Returns (stories, total_eligible_docs, distinct_sources_count).
    """
    if limit <= 0 or per_source <= 0:
        raise ValueError("limit and per_source must be positive integers")

    init_db(db_path)
    clauses: list[str] = []
    if not include_search:
        clauses.append("source_type != 'search'")
    if not include_arxiv:
        clauses.append("LOWER(source_name) NOT LIKE '%arxiv%'")
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        stats_row = conn.execute(
            f"""
            SELECT COUNT(*) AS total_docs, COUNT(DISTINCT source_name) AS total_sources
            FROM source_documents
            {where_sql}
            """
        ).fetchone()
        rows = conn.execute(
            f"""
            SELECT
                article_id,
                title,
                summary,
                source_name,
                source_type,
                source_url,
                published_at,
                fetched_at,
                image_url,
                image_alt,
                image_source,
                image_credit,
                image_license,
                image_extraction_status
            FROM source_documents
            {where_sql}
            ORDER BY
                CASE WHEN published_at IS NULL THEN 1 ELSE 0 END ASC,
                published_at DESC,
                fetched_at DESC
            """
        ).fetchall()

    selected: list[dict[str, Any]] = []
    counts_by_source: dict[str, int] = {}

    for row in rows:
        source_name = str(row["source_name"])
        if counts_by_source.get(source_name, 0) >= per_source:
            continue
        counts_by_source[source_name] = counts_by_source.get(source_name, 0) + 1
        selected.append(_row_to_story(row))
        if len(selected) >= limit:
            break

    return selected, int(stats_row["total_docs"]), int(stats_row["total_sources"])


def select_research_briefs(
    db_path: Path = DEFAULT_DB_PATH,
    *,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Select compact latest arXiv research briefs for the homepage Research section."""
    init_db(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT
                article_id, title, summary, source_name, source_type,
                source_url, published_at, fetched_at, image_url, image_alt,
                image_source, image_credit, image_license, image_extraction_status
            FROM source_documents
            WHERE LOWER(source_name) LIKE '%arxiv%'
            ORDER BY
                CASE WHEN published_at IS NULL THEN 1 ELSE 0 END ASC,
                published_at DESC,
                fetched_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [_row_to_story(row) for row in rows]


def build_site_payload(
    db_path: Path = DEFAULT_DB_PATH,
    *,
    story_limit: int = DEFAULT_STORY_LIMIT,
    per_source: int = DEFAULT_PER_SOURCE,
    paper_limit: int = DEFAULT_PAPER_LIMIT,
    include_search: bool = False,
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    """Assemble the static read-model JSON payload from SQLite."""
    run_time = (generated_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    run_ist = run_time.astimezone(IST)

    stories, total_news_docs, news_sources_count = select_site_stories(
        db_path=db_path,
        limit=story_limit,
        per_source=per_source,
        include_search=include_search,
        include_arxiv=False,
    )
    research_briefs = select_research_briefs(db_path=db_path, limit=6)

    # Ensure lead story prefers a fresh article with a real verified editorial image.
    extracted_stories = [s for s in stories if s["has_extracted_image"]]
    if extracted_stories and not stories[0]["has_extracted_image"]:
        lead = extracted_stories[0]
        stories = [lead] + [s for s in stories if s["article_id"] != lead["article_id"]]

    raw_papers = search_papers(limit=paper_limit, db_path=db_path)
    papers = [
        {
            "arxiv_id": p["arxiv_id"],
            "version": p["version"],
            "title": p["title"],
            "abstract": p["abstract"],
            "authors": p["authors"],
            "categories": p["categories"],
            "primary_category": p["primary_category"],
            "published_at": p["published_at"],
            "published_year": int(p["published_at"][:4]) if p["published_at"] else None,
            "published_ist": format_ist(p["published_at"]),
            "abs_url": p["abs_url"],
            "pdf_url": p["pdf_url"],
            "doi": p["doi"],
            "journal_ref": p["journal_ref"],
            "publication_status": p["publication_status"],
            "is_foundational": bool(p["is_foundational"]),
        }
        for p in raw_papers
    ]

    foundational_count = sum(1 for p in papers if p["is_foundational"])

    repos_total = count_repositories(db_path=db_path)
    repos = rank_repositories(
        list_repositories_with_snapshots(db_path=db_path),
        reference_time=run_time,
        limit=DEFAULT_REPO_LIMIT,
    )
    ranking_mode = repos[0]["ranking_mode"] if repos else "cold_start"

    models = attach_similar_models(list_models(db_path=db_path), limit=3)
    models_sample_count = sum(1 for m in models if m.get("data_status") == "sample")
    models_countries = len({m["country"] for m in models}) if models else 0

    return {
        "edition": {
            "generated_at_utc": run_time.isoformat(),
            "generated_at_ist": run_ist.strftime("%d %b %Y, %H:%M IST"),
            "date_label": run_ist.strftime("%A, %d %B %Y"),
            "includes_search": include_search,
        },
        "stats": {
            "news_documents_total": total_news_docs,
            "news_sources_active": news_sources_count,
            "stories_displayed": len(stories),
            "papers_total": len(papers),
            "papers_foundational": foundational_count,
            "repos_total": repos_total,
            "repos_displayed": len(repos),
            "repos_ranking_mode": ranking_mode,
            "models_total": len(models),
            "models_sample_count": models_sample_count,
            "models_countries": models_countries,
        },
        "stories": stories,
        "research_briefs": research_briefs,
        "papers": papers,
        "repos": repos,
        "models": models,
    }


def export_site(
    db_path: Path = DEFAULT_DB_PATH,
    site_dir: Path = DEFAULT_SITE_DIR,
    *,
    story_limit: int = DEFAULT_STORY_LIMIT,
    per_source: int = DEFAULT_PER_SOURCE,
    include_search: bool = False,
    generated_at: datetime | None = None,
) -> tuple[Path, Path]:
    """Write site/data.json and site/data.js from SQLite."""
    payload = build_site_payload(
        db_path=db_path,
        story_limit=story_limit,
        per_source=per_source,
        include_search=include_search,
        generated_at=generated_at,
    )
    site_dir.mkdir(parents=True, exist_ok=True)

    json_text = json.dumps(payload, indent=2, ensure_ascii=False)
    json_path = site_dir / "data.json"
    json_path.write_text(json_text + "\n", encoding="utf-8", newline="\n")

    # Escape </ so embedded strings cannot accidentally terminate a <script> tag.
    safe_js_json = json_text.replace("</", "<\\/")
    js_path = site_dir / "data.js"
    js_path.write_text(
        f"window.NEURAL_TIMES_DATA = {safe_js_json};\n",
        encoding="utf-8",
        newline="\n",
    )
    return json_path, js_path


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Export real SQLite data to site/data.json and site/data.js."
    )
    parser.add_argument("--story-limit", type=int, default=DEFAULT_STORY_LIMIT)
    parser.add_argument("--per-source", type=int, default=DEFAULT_PER_SOURCE)
    parser.add_argument(
        "--include-search",
        action="store_true",
        help="Include uncurated search (Tavily) rows on the Today page.",
    )
    args = parser.parse_args()

    json_path, js_path = export_site(
        story_limit=args.story_limit,
        per_source=args.per_source,
        include_search=args.include_search,
    )
    print(f"Exported site data to {json_path.as_posix()} and {js_path.as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
