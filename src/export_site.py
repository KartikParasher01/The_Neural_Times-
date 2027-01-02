"""Export approved local SQLite data as static JSON/JS for the preview website.

Writes:
- site/data.json  (clean read-model preview of what a future FastAPI API will serve)
- site/data.js    (window.NEURAL_TIMES_DATA wrapper so file:// opens work too)
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.developers.github_client import rank_repositories
from src.models.catalog import attach_similar_models
from src.news.classifier import CATEGORY_LABELS, classify_article
from src.news.clustering import EventCluster, cluster_articles, rank_event_clusters
from src.news.edition_preview import IST, format_ist, trim_excerpt
from src.news.image_extractor import FALLBACK_ASSETS
from src.storage import (
    DEFAULT_DB_PATH,
    count_repositories,
    init_db,
    list_approved_summaries_map,
    list_editions,
    list_models,
    list_repositories_with_snapshots,
    save_edition_snapshot,
    save_event_clusters,
    search_papers,
)

DEFAULT_SITE_DIR = Path("site")
DEFAULT_SOURCES_PATH = Path("config/sources.json")
DEFAULT_STORY_LIMIT = 120
DEFAULT_PER_SOURCE = 5
DEFAULT_CLUSTER_POOL = 320
DEFAULT_PAPER_LIMIT = 100
DEFAULT_REPO_LIMIT = 20


def _load_source_meta(config_path: Path = DEFAULT_SOURCES_PATH) -> dict[str, dict[str, Any]]:
    """Load category/region/credibility metadata from config/sources.json."""
    if not config_path.exists():
        return {}
    try:
        items = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    meta: dict[str, dict[str, Any]] = {}
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and item.get("source_name"):
                meta[str(item["source_name"])] = item
    return meta


def _classify_v1_section(title: str, source_name: str, summary: str | None) -> str:
    """Deterministically map a source article to one of the 8 V1 categories."""
    return classify_article(title, summary, source_name=source_name).primary_category


def _safe_json_list(raw: Any) -> list[str]:
    if not raw or not isinstance(raw, str):
        return []
    try:
        parsed = json.loads(raw)
        return [str(x) for x in parsed] if isinstance(parsed, list) else []
    except json.JSONDecodeError:
        return []


def _row_to_story(
    row: sqlite3.Row,
    source_meta: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    source_name = str(row["source_name"])
    s_meta = (source_meta or {}).get(source_name, {})
    cls = classify_article(
        str(row["title"]),
        row["summary"],
        source_name=source_name,
        category_hint=s_meta.get("category_hint"),
        source_region=str(s_meta.get("region") or "Global"),
        requires_ai_filter=bool(s_meta.get("requires_ai_filter", False)),
    )
    keys = set(row.keys())
    primary_category = (
        row["primary_category"]
        if "primary_category" in keys and row["primary_category"] in CATEGORY_LABELS
        else cls.primary_category
    )
    secondary_tags = (
        _safe_json_list(row["secondary_tags_json"])
        if "secondary_tags_json" in keys and row["secondary_tags_json"]
        else cls.secondary_tags
    )
    region_tags = (
        _safe_json_list(row["region_tags_json"])
        if "region_tags_json" in keys and row["region_tags_json"]
        else cls.region_tags
    )
    editorial_format = (
        row["editorial_format"]
        if "editorial_format" in keys and row["editorial_format"]
        else cls.editorial_format
    )
    content_kind = (
        row["content_kind"]
        if "content_kind" in keys and row["content_kind"]
        else cls.content_kind
    )

    raw_status = row["image_extraction_status"] or "fallback"
    has_real_image = raw_status == "extracted" and bool(row["image_url"])
    fallback_url, fallback_alt = FALLBACK_ASSETS.get(
        primary_category, FALLBACK_ASSETS["default"]
    )
    # Never fabricate quotes, stats, or takeaways — pass DB values or None verbatim.
    pull_quote = row["pull_quote"] if "pull_quote" in keys and row["pull_quote"] else None
    pull_quote_source = (
        row["pull_quote_source"]
        if "pull_quote_source" in keys and row["pull_quote_source"]
        else None
    )
    key_stat = row["key_stat"] if "key_stat" in keys and row["key_stat"] else None
    key_stat_source = (
        row["key_stat_source"]
        if "key_stat_source" in keys and row["key_stat_source"]
        else None
    )
    takeaway = row["takeaway"] if "takeaway" in keys and row["takeaway"] else None

    return {
        "article_id": row["article_id"],
        "title": row["title"],
        "excerpt": trim_excerpt(row["summary"], max_chars=240),
        "summary_full": trim_excerpt(row["summary"], max_chars=900),
        "has_summary": bool(row["summary"] and str(row["summary"]).strip()),
        "source_name": source_name,
        "source_type": row["source_type"],
        "source_url": row["source_url"],
        "credibility_tier": s_meta.get("credibility_tier", "reputable_press"),
        "published_at": row["published_at"],
        "published_ist": format_ist(row["published_at"]),
        "fetched_at": row["fetched_at"],
        "section": primary_category,
        "category_label": CATEGORY_LABELS.get(primary_category, "Industry"),
        "secondary_tags": secondary_tags,
        "region_tags": region_tags,
        "editorial_format": editorial_format,
        "content_kind": content_kind,
        "is_ai_relevant": cls.is_relevant,
        "image_url": row["image_url"] if has_real_image else fallback_url,
        "image_alt": row["image_alt"] or (row["title"] if has_real_image else fallback_alt),
        "image_source": row["image_source"] or f"fallback_{primary_category}",
        "image_credit": (row["image_credit"] or source_name) if has_real_image else "The Neural Times",
        "image_license": row["image_license"] or "Original local SVG (The Neural Times — CC0)",
        "image_extraction_status": "extracted" if has_real_image else "fallback",
        "has_extracted_image": has_real_image,
        "pull_quote": pull_quote,
        "pull_quote_source": pull_quote_source,
        "key_stat": key_stat,
        "key_stat_source": key_stat_source,
        "takeaway": takeaway,
    }


def _classify_recency_ist(
    published_at: str | None,
    edition_date_ist: str,
) -> str:
    """Strictly tag whether an article belongs to Today (IST), Earlier, or Undated."""
    if not published_at:
        return "undated"
    text = str(published_at).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return "undated"
    if dt.tzinfo is None:
        return "undated"
    pub_date_ist = dt.astimezone(IST).strftime("%Y-%m-%d")
    return "today" if pub_date_ist == edition_date_ist else "earlier"


def _cluster_to_story(
    cluster: EventCluster,
    approved_summaries: dict[str, dict[str, Any]] | None = None,
    edition_date_ist: str | None = None,
) -> dict[str, Any]:
    story = dict(cluster.representative)
    story["event_id"] = cluster.event_id
    story["source_count"] = cluster.source_count
    story["supporting_sources"] = cluster.supporting_sources
    story["editorial_score"] = cluster.editorial_score
    story["score_breakdown"] = cluster.score_breakdown
    if edition_date_ist:
        recency = _classify_recency_ist(story.get("published_at"), edition_date_ist)
        story["recency_group"] = recency
        story["is_today"] = recency == "today"

    # Only attach human-approved summaries; needs_review/rejected NEVER leak publicly.
    summary = (approved_summaries or {}).get(cluster.event_id)
    if summary:
        story["what_happened"] = summary.get("what_happened")
        story["why_it_matters"] = summary.get("why_it_matters")
        story["practical_applications"] = summary.get("practical_applications")
        story["caveats"] = summary.get("caveats")
        story["has_reviewed_summary"] = True
        story["summary_model"] = summary.get("model_name")
        if summary.get("pull_quote"):
            story["pull_quote"] = summary.get("pull_quote")
            story["pull_quote_source"] = summary.get("pull_quote_source")
        if summary.get("key_stat"):
            story["key_stat"] = summary.get("key_stat")
            story["key_stat_source"] = summary.get("key_stat_source")
        if summary.get("takeaway"):
            story["takeaway"] = summary.get("takeaway")
    else:
        story["what_happened"] = None
        story["why_it_matters"] = None
        story["practical_applications"] = None
        story["caveats"] = None
        story["has_reviewed_summary"] = False
        story["summary_model"] = None
    return story


def select_site_stories(
    db_path: Path = DEFAULT_DB_PATH,
    *,
    limit: int = DEFAULT_STORY_LIMIT,
    per_source: int = DEFAULT_PER_SOURCE,
    include_search: bool = False,
    include_arxiv: bool = False,
    reference_time: datetime | None = None,
    persist_clusters: bool = True,
) -> tuple[list[dict[str, Any]], int, int]:
    """Select clustered, ranked, diverse recent stories for the Today page.

    Excludes uncurated `source_type='search'` (e.g. broad Tavily test queries)
    and raw `arXiv` feeds by default so the newspaper front page highlights
    real AI news grouped by event with multi-source attribution.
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
                image_extraction_status,
                primary_category,
                secondary_tags_json,
                region_tags_json,
                editorial_format,
                content_kind,
                pull_quote,
                pull_quote_source,
                key_stat,
                key_stat_source,
                takeaway
            FROM source_documents
            {where_sql}
            ORDER BY
                CASE WHEN published_at IS NULL THEN 1 ELSE 0 END ASC,
                published_at DESC,
                fetched_at DESC
            LIMIT ?
            """,
            (max(DEFAULT_CLUSTER_POOL, limit * 2),),
        ).fetchall()

    source_meta = _load_source_meta()
    candidates: list[dict[str, Any]] = []
    for row in rows:
        story = _row_to_story(row, source_meta=source_meta)
        if not story["is_ai_relevant"]:
            continue
        candidates.append(story)

    clusters = cluster_articles(candidates)
    ranked_clusters = rank_event_clusters(
        clusters,
        reference_time=reference_time,
        front_page_size=15,
        max_per_source_front=2,
    )
    if persist_clusters:
        save_event_clusters(
            ranked_clusters,
            db_path=db_path,
            clustered_at=reference_time,
        )

    edition_date_ist = (
        (reference_time or datetime.now(timezone.utc)).astimezone(IST).strftime("%Y-%m-%d")
    )
    approved_summaries = list_approved_summaries_map(db_path=db_path)
    selected: list[dict[str, Any]] = []
    counts_by_source: dict[str, int] = {}
    for cluster in ranked_clusters:
        src = str(cluster.representative["source_name"])
        if counts_by_source.get(src, 0) >= per_source:
            continue
        counts_by_source[src] = counts_by_source.get(src, 0) + 1
        selected.append(
            _cluster_to_story(
                cluster,
                approved_summaries=approved_summaries,
                edition_date_ist=edition_date_ist,
            )
        )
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
                image_source, image_credit, image_license, image_extraction_status,
                primary_category, secondary_tags_json, region_tags_json,
                editorial_format, content_kind, pull_quote, pull_quote_source,
                key_stat, key_stat_source, takeaway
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
    source_meta = _load_source_meta()
    return [_row_to_story(row, source_meta=source_meta) for row in rows]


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
        reference_time=run_time,
        persist_clusters=True,
    )
    research_briefs = select_research_briefs(db_path=db_path, limit=6)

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

    category_counts = dict(Counter(s["section"] for s in stories))
    region_counts = dict(Counter(r for s in stories for r in (s.get("region_tags") or [])))
    format_counts = dict(Counter(s.get("editorial_format") or "News Brief" for s in stories))
    multi_source_events = sum(1 for s in stories if int(s.get("source_count") or 1) >= 2)
    reviewed_summaries_count = sum(1 for s in stories if s.get("has_reviewed_summary"))
    today_count = sum(1 for s in stories if s.get("recency_group") == "today")
    earlier_count = sum(1 for s in stories if s.get("recency_group") == "earlier")
    edition_date_ist = run_ist.strftime("%Y-%m-%d")
    edition_label = run_ist.strftime("%A, %d %B %Y")

    if stories:
        save_edition_snapshot(
            edition_date=edition_date_ist,
            edition_label=edition_label,
            stories=stories,
            published_at=run_time,
            db_path=db_path,
        )
    archive_editions = list_editions(limit=10, stories_per_edition=5, db_path=db_path)

    return {
        "edition": {
            "edition_date_ist": edition_date_ist,
            "generated_at_utc": run_time.isoformat(),
            "generated_at_ist": run_ist.strftime("%d %b %Y, %H:%M IST"),
            "date_label": edition_label,
            "includes_search": include_search,
        },
        "stats": {
            "news_documents_total": total_news_docs,
            "news_sources_active": news_sources_count,
            "stories_displayed": len(stories),
            "events_clustered": len(stories),
            "multi_source_events": multi_source_events,
            "reviewed_summaries": reviewed_summaries_count,
            "today_count": today_count,
            "earlier_count": earlier_count,
            "editions_archived": len(archive_editions),
            "category_counts": category_counts,
            "region_counts": region_counts,
            "format_counts": format_counts,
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
        "archive_editions": archive_editions,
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
