"""Local SQLite persistence for Phase 1 (idempotent upserts and run metrics)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.schemas import (
    GitHubRepository,
    ModelVersion,
    RepositorySnapshot,
    ResearchPaper,
    SourceDocument,
)

DEFAULT_DB_PATH = Path("data/neural_times.db")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS source_documents (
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
    external_id TEXT,
    image_url TEXT,
    image_alt TEXT,
    image_source TEXT,
    image_credit TEXT,
    image_license TEXT,
    image_extraction_status TEXT NOT NULL DEFAULT 'pending',
    image_usage_eligibility TEXT NOT NULL DEFAULT 'pending',
    primary_category TEXT,
    secondary_tags_json TEXT,
    region_tags_json TEXT,
    editorial_format TEXT,
    content_kind TEXT NOT NULL DEFAULT 'fact',
    pull_quote TEXT,
    pull_quote_source TEXT,
    key_stat TEXT,
    key_stat_source TEXT,
    takeaway TEXT
);

CREATE TABLE IF NOT EXISTS image_cache (
    article_id TEXT PRIMARY KEY,
    article_url TEXT NOT NULL,
    image_url TEXT,
    image_alt TEXT,
    image_source TEXT,
    image_credit TEXT,
    image_license TEXT,
    image_usage_eligibility TEXT NOT NULL DEFAULT 'pending',
    status TEXT NOT NULL,
    detail TEXT,
    checked_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_health (
    source_name TEXT PRIMARY KEY,
    source_url TEXT NOT NULL,
    last_attempt_at TEXT,
    last_success_at TEXT,
    last_status TEXT NOT NULL DEFAULT 'unknown',
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    last_fetched_count INTEGER NOT NULL DEFAULT 0,
    last_new_count INTEGER NOT NULL DEFAULT 0,
    last_skipped_watermark INTEGER NOT NULL DEFAULT 0,
    last_watermark_at TEXT,
    http_etag TEXT,
    http_last_modified TEXT
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    sources_ok INTEGER NOT NULL,
    sources_failed INTEGER NOT NULL,
    fetched_valid INTEGER NOT NULL,
    inserted_new INTEGER NOT NULL,
    already_seen INTEGER NOT NULL,
    skipped_invalid INTEGER NOT NULL,
    skipped_duplicates INTEGER NOT NULL,
    raw_output_path TEXT
);

CREATE TABLE IF NOT EXISTS usage_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at TEXT NOT NULL,
    provider TEXT NOT NULL,
    requests INTEGER NOT NULL,
    credits INTEGER NOT NULL,
    status TEXT NOT NULL,
    detail TEXT
);

CREATE TABLE IF NOT EXISTS research_papers (
    arxiv_id TEXT PRIMARY KEY,
    version TEXT,
    title TEXT NOT NULL,
    abstract TEXT,
    authors_json TEXT NOT NULL,
    categories_json TEXT NOT NULL,
    primary_category TEXT,
    published_at TEXT,
    updated_at TEXT,
    fetched_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    abs_url TEXT NOT NULL,
    pdf_url TEXT,
    doi TEXT,
    journal_ref TEXT,
    publication_status TEXT NOT NULL,
    is_foundational INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS github_repositories (
    repo_id INTEGER PRIMARY KEY,
    full_name TEXT NOT NULL,
    owner TEXT NOT NULL,
    description TEXT,
    repo_url TEXT NOT NULL,
    language TEXT,
    topics_json TEXT NOT NULL,
    license_spdx TEXT,
    archived INTEGER NOT NULL DEFAULT 0,
    is_fork INTEGER NOT NULL DEFAULT 0,
    pushed_at TEXT,
    fetched_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    category TEXT
);

CREATE TABLE IF NOT EXISTS repository_snapshots (
    repo_id INTEGER NOT NULL,
    snapshot_date TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    stars INTEGER NOT NULL,
    forks INTEGER NOT NULL,
    open_issues INTEGER NOT NULL,
    PRIMARY KEY (repo_id, snapshot_date),
    FOREIGN KEY (repo_id) REFERENCES github_repositories(repo_id)
);

CREATE TABLE IF NOT EXISTS model_versions (
    model_id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    family TEXT NOT NULL,
    developer TEXT NOT NULL,
    country TEXT NOT NULL,
    access_type TEXT NOT NULL,
    api_pricing_tier TEXT NOT NULL,
    license_type TEXT NOT NULL,
    context_window INTEGER,
    input_price_per_1m REAL,
    release_date TEXT,
    data_status TEXT NOT NULL,
    last_verified TEXT,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    representative_article_id TEXT NOT NULL,
    title TEXT NOT NULL,
    primary_category TEXT,
    source_count INTEGER NOT NULL DEFAULT 1,
    editorial_score REAL NOT NULL DEFAULT 0.0,
    score_breakdown_json TEXT,
    first_published_at TEXT,
    latest_published_at TEXT,
    clustered_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event_documents (
    event_id TEXT NOT NULL,
    article_id TEXT NOT NULL,
    is_representative INTEGER NOT NULL DEFAULT 0,
    similarity REAL NOT NULL DEFAULT 1.0,
    PRIMARY KEY (event_id, article_id),
    FOREIGN KEY (event_id) REFERENCES events(event_id)
);

CREATE TABLE IF NOT EXISTS event_summaries (
    event_id TEXT PRIMARY KEY,
    input_hash TEXT NOT NULL,
    what_happened TEXT,
    why_it_matters TEXT,
    practical_applications TEXT,
    caveats TEXT,
    pull_quote TEXT,
    pull_quote_source TEXT,
    key_stat TEXT,
    key_stat_source TEXT,
    takeaway TEXT,
    model_name TEXT NOT NULL,
    review_status TEXT NOT NULL DEFAULT 'needs_review',
    validation_notes_json TEXT,
    generated_at TEXT NOT NULL,
    reviewed_at TEXT
);

CREATE TABLE IF NOT EXISTS editions (
    edition_date TEXT PRIMARY KEY,
    edition_label TEXT NOT NULL,
    lead_event_id TEXT,
    story_count INTEGER NOT NULL,
    multi_source_count INTEGER NOT NULL DEFAULT 0,
    published_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS edition_stories (
    edition_date TEXT NOT NULL,
    event_id TEXT NOT NULL,
    rank INTEGER NOT NULL,
    title TEXT NOT NULL,
    source_name TEXT NOT NULL,
    source_url TEXT NOT NULL,
    section TEXT,
    published_ist TEXT,
    PRIMARY KEY (edition_date, event_id),
    FOREIGN KEY (edition_date) REFERENCES editions(edition_date)
);
"""


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(db_path)


_SOURCE_IMAGE_COLUMNS = (
    ("image_url", "TEXT"),
    ("image_alt", "TEXT"),
    ("image_source", "TEXT"),
    ("image_credit", "TEXT"),
    ("image_license", "TEXT"),
    ("image_extraction_status", "TEXT NOT NULL DEFAULT 'pending'"),
    ("image_usage_eligibility", "TEXT NOT NULL DEFAULT 'pending'"),
    ("primary_category", "TEXT"),
    ("secondary_tags_json", "TEXT"),
    ("region_tags_json", "TEXT"),
    ("editorial_format", "TEXT"),
    ("content_kind", "TEXT NOT NULL DEFAULT 'fact'"),
    ("pull_quote", "TEXT"),
    ("pull_quote_source", "TEXT"),
    ("key_stat", "TEXT"),
    ("key_stat_source", "TEXT"),
    ("takeaway", "TEXT"),
)


def _migrate_source_documents(conn: sqlite3.Connection) -> None:
    """Safely add image extraction columns to existing tables and backfill flags."""
    existing = {
        row[1]
        for row in conn.execute("PRAGMA table_info(source_documents)").fetchall()
    }
    for col_name, col_type in _SOURCE_IMAGE_COLUMNS:
        if col_name not in existing:
            conn.execute(
                f"ALTER TABLE source_documents ADD COLUMN {col_name} {col_type}"
            )

    cache_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(image_cache)").fetchall()
    }
    if "image_usage_eligibility" not in cache_cols:
        conn.execute(
            "ALTER TABLE image_cache ADD COLUMN image_usage_eligibility TEXT NOT NULL DEFAULT 'pending'"
        )

    # Backfill eligibility labels on previously resolved rows idempotently.
    conn.execute(
        """
        UPDATE source_documents
        SET image_usage_eligibility = 'eligible_editorial_link'
        WHERE image_extraction_status = 'extracted'
          AND image_usage_eligibility = 'pending'
        """
    )
    conn.execute(
        """
        UPDATE source_documents
        SET image_usage_eligibility = 'fallback_cc0'
        WHERE image_extraction_status = 'fallback'
          AND image_usage_eligibility = 'pending'
        """
    )
    conn.execute(
        """
        UPDATE image_cache
        SET image_usage_eligibility = 'eligible_editorial_link'
        WHERE status = 'extracted'
          AND image_usage_eligibility = 'pending'
        """
    )
    conn.execute(
        """
        UPDATE image_cache
        SET image_usage_eligibility = 'fallback_cc0'
        WHERE status = 'fallback'
          AND image_usage_eligibility = 'pending'
        """
    )


def init_db(db_path: Path = DEFAULT_DB_PATH) -> None:
    """Create database tables if they do not already exist and migrate columns."""
    with closing(_connect(db_path)) as conn:
        with conn:
            conn.executescript(SCHEMA_SQL)
            _migrate_source_documents(conn)


def save_documents(
    documents: list[SourceDocument],
    db_path: Path = DEFAULT_DB_PATH,
) -> tuple[int, int]:
    """Persist SourceDocuments idempotently, returning (inserted_new, already_seen).

    - New articles are inserted with fetched_at == last_seen_at.
    - Existing articles are NOT duplicated; only last_seen_at is updated so
      original first-seen history stays intact.
    """
    init_db(db_path)
    inserted_new = 0
    already_seen = 0

    with closing(_connect(db_path)) as conn:
        with conn:
            for doc in documents:
                published_iso = (
                    doc.published_at.astimezone(timezone.utc).isoformat()
                    if doc.published_at is not None
                    else None
                )
                fetched_iso = doc.fetched_at.astimezone(timezone.utc).isoformat()

                exists = conn.execute(
                    "SELECT image_url, image_extraction_status, primary_category FROM source_documents WHERE article_id = ?",
                    (doc.article_id,),
                ).fetchone()

                secondary_json = json.dumps(doc.secondary_tags, ensure_ascii=False)
                region_json = json.dumps(doc.region_tags, ensure_ascii=False)

                if exists is None:
                    conn.execute(
                        """
                        INSERT INTO source_documents (
                            article_id, title, summary, source_name, source_type,
                            source_url, canonical_url, published_at, fetched_at,
                            last_seen_at, author, external_id,
                            image_url, image_alt, image_source, image_credit,
                            image_license, image_extraction_status,
                            primary_category, secondary_tags_json, region_tags_json,
                            editorial_format, content_kind
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            doc.article_id,
                            doc.title,
                            doc.summary,
                            doc.source_name,
                            doc.source_type,
                            str(doc.source_url),
                            str(doc.canonical_url),
                            published_iso,
                            fetched_iso,
                            fetched_iso,
                            doc.author,
                            doc.external_id,
                            doc.image_url,
                            doc.image_alt,
                            doc.image_source,
                            doc.image_credit,
                            doc.image_license,
                            doc.image_extraction_status,
                            doc.primary_category,
                            secondary_json,
                            region_json,
                            doc.editorial_format,
                            doc.content_kind,
                        ),
                    )
                    inserted_new += 1
                else:
                    existing_img_url, existing_status, existing_cat = exists
                    if (
                        not existing_img_url
                        and existing_status in {None, "", "pending"}
                        and doc.image_url
                    ):
                        conn.execute(
                            """
                            UPDATE source_documents SET
                                last_seen_at = ?,
                                image_url = ?,
                                image_alt = ?,
                                image_source = ?,
                                image_credit = ?,
                                image_license = ?,
                                image_extraction_status = ?,
                                primary_category = COALESCE(primary_category, ?),
                                secondary_tags_json = COALESCE(secondary_tags_json, ?),
                                region_tags_json = COALESCE(region_tags_json, ?),
                                editorial_format = COALESCE(editorial_format, ?),
                                content_kind = ?
                            WHERE article_id = ?
                            """,
                            (
                                fetched_iso,
                                doc.image_url,
                                doc.image_alt,
                                doc.image_source,
                                doc.image_credit,
                                doc.image_license,
                                doc.image_extraction_status,
                                doc.primary_category,
                                secondary_json,
                                region_json,
                                doc.editorial_format,
                                doc.content_kind,
                                doc.article_id,
                            ),
                        )
                    elif existing_cat is None and doc.primary_category is not None:
                        conn.execute(
                            """
                            UPDATE source_documents SET
                                last_seen_at = ?,
                                primary_category = ?,
                                secondary_tags_json = ?,
                                region_tags_json = ?,
                                editorial_format = ?,
                                content_kind = ?
                            WHERE article_id = ?
                            """,
                            (
                                fetched_iso,
                                doc.primary_category,
                                secondary_json,
                                region_json,
                                doc.editorial_format,
                                doc.content_kind,
                                doc.article_id,
                            ),
                        )
                    else:
                        conn.execute(
                            "UPDATE source_documents SET last_seen_at = ? WHERE article_id = ?",
                            (fetched_iso, doc.article_id),
                        )
                    already_seen += 1

    return inserted_new, already_seen


def record_pipeline_run(
    *,
    started_at: datetime,
    sources_ok: int,
    sources_failed: int,
    fetched_valid: int,
    inserted_new: int,
    already_seen: int,
    skipped_invalid: int,
    skipped_duplicates: int,
    raw_output_path: Path | None,
    db_path: Path = DEFAULT_DB_PATH,
) -> int:
    """Record one ingestion run summary and return the generated run_id."""
    init_db(db_path)
    started_iso = started_at.astimezone(timezone.utc).isoformat()
    output_str = raw_output_path.as_posix() if raw_output_path is not None else None

    with closing(_connect(db_path)) as conn:
        with conn:
            cursor = conn.execute(
                """
                INSERT INTO pipeline_runs (
                    started_at, sources_ok, sources_failed, fetched_valid,
                    inserted_new, already_seen, skipped_invalid,
                    skipped_duplicates, raw_output_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    started_iso,
                    sources_ok,
                    sources_failed,
                    fetched_valid,
                    inserted_new,
                    already_seen,
                    skipped_invalid,
                    skipped_duplicates,
                    output_str,
                ),
            )
            return int(cursor.lastrowid)


def count_documents(db_path: Path = DEFAULT_DB_PATH) -> int:
    """Return total unique documents stored in source_documents."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT COUNT(*) FROM source_documents").fetchone()
        return int(row[0])


def record_usage_event(
    *,
    recorded_at: datetime,
    provider: str,
    requests_count: int,
    credits: int,
    status: str,
    detail: str | None = None,
    db_path: Path = DEFAULT_DB_PATH,
) -> int:
    """Record API usage/credit consumption in usage_events and return event_id."""
    init_db(db_path)
    recorded_iso = recorded_at.astimezone(timezone.utc).isoformat()
    with closing(_connect(db_path)) as conn:
        with conn:
            cursor = conn.execute(
                """
                INSERT INTO usage_events (
                    recorded_at, provider, requests, credits, status, detail
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (recorded_iso, provider, requests_count, credits, status, detail),
            )
            return int(cursor.lastrowid)


def total_credits_used(provider: str, db_path: Path = DEFAULT_DB_PATH) -> int:
    """Return cumulative logged credits for a given provider."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(credits), 0) FROM usage_events WHERE provider = ?",
            (provider,),
        ).fetchone()
        return int(row[0])


def save_papers(
    papers: list[ResearchPaper],
    db_path: Path = DEFAULT_DB_PATH,
) -> tuple[int, int, int]:
    """Upsert ResearchPapers by stable base arxiv_id.

    Returns (inserted_new, updated_revision, already_seen).
    - Preserves original fetched_at and never clears is_foundational.
    - Updates metadata when version or updated_at changes.
    """
    init_db(db_path)
    inserted_new = 0
    updated_revision = 0
    already_seen = 0

    with closing(_connect(db_path)) as conn:
        with conn:
            for paper in papers:
                pub_iso = (
                    paper.published_at.astimezone(timezone.utc).isoformat()
                    if paper.published_at is not None
                    else None
                )
                upd_iso = (
                    paper.updated_at.astimezone(timezone.utc).isoformat()
                    if paper.updated_at is not None
                    else None
                )
                fetched_iso = paper.fetched_at.astimezone(timezone.utc).isoformat()
                authors_json = json.dumps(paper.authors, ensure_ascii=False)
                categories_json = json.dumps(paper.categories, ensure_ascii=False)
                foundational_flag = 1 if paper.is_foundational else 0

                existing = conn.execute(
                    """
                    SELECT version, updated_at, is_foundational
                    FROM research_papers
                    WHERE arxiv_id = ?
                    """,
                    (paper.arxiv_id,),
                ).fetchone()

                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO research_papers (
                            arxiv_id, version, title, abstract, authors_json,
                            categories_json, primary_category, published_at,
                            updated_at, fetched_at, last_seen_at, abs_url,
                            pdf_url, doi, journal_ref, publication_status,
                            is_foundational
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            paper.arxiv_id,
                            paper.version,
                            paper.title,
                            paper.abstract,
                            authors_json,
                            categories_json,
                            paper.primary_category,
                            pub_iso,
                            upd_iso,
                            fetched_iso,
                            fetched_iso,
                            str(paper.abs_url),
                            str(paper.pdf_url) if paper.pdf_url is not None else None,
                            paper.doi,
                            paper.journal_ref,
                            paper.publication_status,
                            foundational_flag,
                        ),
                    )
                    inserted_new += 1
                    continue

                old_version, old_updated_at, old_foundational = existing
                keep_foundational = 1 if (old_foundational or foundational_flag) else 0
                is_revision = (paper.version != old_version) or (upd_iso != old_updated_at)

                if is_revision:
                    conn.execute(
                        """
                        UPDATE research_papers SET
                            version = ?, title = ?, abstract = ?, authors_json = ?,
                            categories_json = ?, primary_category = ?, published_at = ?,
                            updated_at = ?, last_seen_at = ?, abs_url = ?, pdf_url = ?,
                            doi = ?, journal_ref = ?, is_foundational = ?
                        WHERE arxiv_id = ?
                        """,
                        (
                            paper.version,
                            paper.title,
                            paper.abstract,
                            authors_json,
                            categories_json,
                            paper.primary_category,
                            pub_iso,
                            upd_iso,
                            fetched_iso,
                            str(paper.abs_url),
                            str(paper.pdf_url) if paper.pdf_url is not None else None,
                            paper.doi,
                            paper.journal_ref,
                            keep_foundational,
                            paper.arxiv_id,
                        ),
                    )
                    updated_revision += 1
                else:
                    conn.execute(
                        """
                        UPDATE research_papers
                        SET last_seen_at = ?, is_foundational = ?
                        WHERE arxiv_id = ?
                        """,
                        (fetched_iso, keep_foundational, paper.arxiv_id),
                    )
                    already_seen += 1

    return inserted_new, updated_revision, already_seen


def search_papers(
    *,
    category: str | None = None,
    year: int | None = None,
    author: str | None = None,
    query: str | None = None,
    foundational_only: bool = False,
    limit: int = 25,
    db_path: Path = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    """Search research_papers using parameterized SQL filters."""
    init_db(db_path)
    clauses: list[str] = []
    params: list[Any] = []

    if category and category.strip():
        clauses.append("categories_json LIKE ?")
        params.append(f'%"{category.strip()}"%')
    if year is not None:
        clauses.append("published_at LIKE ?")
        params.append(f"{year}-%")
    if author and author.strip():
        clauses.append("authors_json LIKE ?")
        params.append(f"%{author.strip()}%")
    if query and query.strip():
        like = f"%{query.strip()}%"
        clauses.append("(title LIKE ? OR COALESCE(abstract, '') LIKE ?)")
        params.extend([like, like])
    if foundational_only:
        clauses.append("is_foundational = 1")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)

    with closing(_connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f"""
            SELECT * FROM research_papers
            {where_sql}
            ORDER BY
                CASE WHEN published_at IS NULL THEN 1 ELSE 0 END ASC,
                published_at DESC,
                arxiv_id ASC
            LIMIT ?
            """,
            params,
        ).fetchall()

    results: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["authors"] = json.loads(item.pop("authors_json"))
        item["categories"] = json.loads(item.pop("categories_json"))
        item["is_foundational"] = bool(item["is_foundational"])
        results.append(item)
    return results


def count_papers(db_path: Path = DEFAULT_DB_PATH) -> int:
    """Return total unique papers stored in research_papers."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT COUNT(*) FROM research_papers").fetchone()
        return int(row[0])


def save_repositories(
    repos: list[GitHubRepository],
    snapshots: list[RepositorySnapshot],
    db_path: Path = DEFAULT_DB_PATH,
) -> tuple[int, int, int]:
    """Upsert GitHub repos and daily snapshots idempotently.

    Returns (repos_inserted, repos_updated, snapshots_upserted).
    Preserves original first-seen `fetched_at` on existing repositories.
    """
    init_db(db_path)
    repos_inserted = 0
    repos_updated = 0
    snapshots_upserted = 0

    with closing(_connect(db_path)) as conn:
        with conn:
            for repo in repos:
                pushed_iso = (
                    repo.pushed_at.astimezone(timezone.utc).isoformat()
                    if repo.pushed_at is not None
                    else None
                )
                fetched_iso = repo.fetched_at.astimezone(timezone.utc).isoformat()
                topics_json = json.dumps(repo.topics, ensure_ascii=False)

                existing = conn.execute(
                    "SELECT category FROM github_repositories WHERE repo_id = ?",
                    (repo.repo_id,),
                ).fetchone()

                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO github_repositories (
                            repo_id, full_name, owner, description, repo_url,
                            language, topics_json, license_spdx, archived, is_fork,
                            pushed_at, fetched_at, last_seen_at, category
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            repo.repo_id,
                            repo.full_name,
                            repo.owner,
                            repo.description,
                            str(repo.repo_url),
                            repo.language,
                            topics_json,
                            repo.license_spdx,
                            1 if repo.archived else 0,
                            1 if repo.is_fork else 0,
                            pushed_iso,
                            fetched_iso,
                            fetched_iso,
                            repo.category,
                        ),
                    )
                    repos_inserted += 1
                else:
                    category = repo.category or existing[0]
                    conn.execute(
                        """
                        UPDATE github_repositories SET
                            full_name = ?, owner = ?, description = ?, repo_url = ?,
                            language = ?, topics_json = ?, license_spdx = ?,
                            archived = ?, is_fork = ?, pushed_at = ?,
                            last_seen_at = ?, category = ?
                        WHERE repo_id = ?
                        """,
                        (
                            repo.full_name,
                            repo.owner,
                            repo.description,
                            str(repo.repo_url),
                            repo.language,
                            topics_json,
                            repo.license_spdx,
                            1 if repo.archived else 0,
                            1 if repo.is_fork else 0,
                            pushed_iso,
                            fetched_iso,
                            category,
                            repo.repo_id,
                        ),
                    )
                    repos_updated += 1

            for snap in snapshots:
                observed_iso = snap.observed_at.astimezone(timezone.utc).isoformat()
                conn.execute(
                    """
                    INSERT INTO repository_snapshots (
                        repo_id, snapshot_date, observed_at, stars, forks, open_issues
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(repo_id, snapshot_date) DO UPDATE SET
                        observed_at = excluded.observed_at,
                        stars = excluded.stars,
                        forks = excluded.forks,
                        open_issues = excluded.open_issues
                    """,
                    (
                        snap.repo_id,
                        snap.snapshot_date,
                        observed_iso,
                        snap.stars,
                        snap.forks,
                        snap.open_issues,
                    ),
                )
                snapshots_upserted += 1

    return repos_inserted, repos_updated, snapshots_upserted


def list_repositories_with_snapshots(
    db_path: Path = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    """Return non-archived, non-fork repos with latest and previous snapshot data."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        repo_rows = conn.execute(
            """
            SELECT * FROM github_repositories
            WHERE archived = 0 AND is_fork = 0
            ORDER BY repo_id ASC
            """
        ).fetchall()

        results: list[dict[str, Any]] = []
        for row in repo_rows:
            snaps = conn.execute(
                """
                SELECT snapshot_date, observed_at, stars, forks, open_issues
                FROM repository_snapshots
                WHERE repo_id = ?
                ORDER BY snapshot_date DESC
                LIMIT 2
                """,
                (row["repo_id"],),
            ).fetchall()
            if not snaps:
                continue

            item = dict(row)
            item["topics"] = json.loads(item.pop("topics_json"))
            item["archived"] = bool(item["archived"])
            item["is_fork"] = bool(item["is_fork"])
            item["latest_snapshot"] = dict(snaps[0])
            item["previous_snapshot"] = dict(snaps[1]) if len(snaps) > 1 else None
            results.append(item)

    return results


def count_repositories(db_path: Path = DEFAULT_DB_PATH) -> int:
    """Return total unique repositories stored in github_repositories."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT COUNT(*) FROM github_repositories").fetchone()
        return int(row[0])


def count_snapshots(db_path: Path = DEFAULT_DB_PATH) -> int:
    """Return total daily snapshots stored in repository_snapshots."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT COUNT(*) FROM repository_snapshots").fetchone()
        return int(row[0])


def save_models(
    models: list[ModelVersion],
    db_path: Path = DEFAULT_DB_PATH,
    *,
    updated_at: datetime | None = None,
) -> tuple[int, int]:
    """Upsert ModelVersion records idempotently by model_id.

    Stores queryable filter columns alongside the full validated JSON payload so
    the schema scales cleanly to hundreds of model versions across modalities.
    Returns (inserted_new, updated_existing).
    """
    init_db(db_path)
    now_iso = (updated_at or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    inserted = 0
    updated = 0

    with closing(_connect(db_path)) as conn:
        with conn:
            for model in models:
                payload_json = model.model_dump_json()
                exists = conn.execute(
                    "SELECT 1 FROM model_versions WHERE model_id = ?",
                    (model.model_id,),
                ).fetchone()

                if exists is None:
                    conn.execute(
                        """
                        INSERT INTO model_versions (
                            model_id, slug, name, family, developer, country,
                            access_type, api_pricing_tier, license_type,
                            context_window, input_price_per_1m, release_date,
                            data_status, last_verified, payload_json, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            model.model_id,
                            model.slug,
                            model.name,
                            model.family,
                            model.developer,
                            model.country,
                            model.access_type,
                            model.api_pricing_tier,
                            model.license_type,
                            model.context_window,
                            model.input_price_per_1m,
                            model.release_date,
                            model.data_status,
                            model.last_verified,
                            payload_json,
                            now_iso,
                        ),
                    )
                    inserted += 1
                else:
                    conn.execute(
                        """
                        UPDATE model_versions SET
                            slug = ?, name = ?, family = ?, developer = ?, country = ?,
                            access_type = ?, api_pricing_tier = ?, license_type = ?,
                            context_window = ?, input_price_per_1m = ?, release_date = ?,
                            data_status = ?, last_verified = ?, payload_json = ?,
                            updated_at = ?
                        WHERE model_id = ?
                        """,
                        (
                            model.slug,
                            model.name,
                            model.family,
                            model.developer,
                            model.country,
                            model.access_type,
                            model.api_pricing_tier,
                            model.license_type,
                            model.context_window,
                            model.input_price_per_1m,
                            model.release_date,
                            model.data_status,
                            model.last_verified,
                            payload_json,
                            now_iso,
                            model.model_id,
                        ),
                    )
                    updated += 1

    return inserted, updated


def list_models(
    db_path: Path = DEFAULT_DB_PATH,
    *,
    developer: str | None = None,
    country: str | None = None,
    license_type: str | None = None,
    api_pricing_tier: str | None = None,
    min_context: int | None = None,
    max_input_price: float | None = None,
    query: str | None = None,
) -> list[dict[str, Any]]:
    """Query model_versions with independent parameterized SQL filters."""
    init_db(db_path)
    clauses: list[str] = []
    params: list[Any] = []

    if developer and developer.strip():
        clauses.append("developer = ?")
        params.append(developer.strip())
    if country and country.strip():
        clauses.append("country = ?")
        params.append(country.strip())
    if license_type and license_type.strip():
        clauses.append("license_type = ?")
        params.append(license_type.strip())
    if api_pricing_tier and api_pricing_tier.strip():
        clauses.append("api_pricing_tier = ?")
        params.append(api_pricing_tier.strip())
    if min_context is not None:
        clauses.append("context_window IS NOT NULL AND context_window >= ?")
        params.append(min_context)
    if max_input_price is not None:
        clauses.append("input_price_per_1m IS NOT NULL AND input_price_per_1m <= ?")
        params.append(max_input_price)
    if query and query.strip():
        like = f"%{query.strip()}%"
        clauses.append("(name LIKE ? OR developer LIKE ? OR payload_json LIKE ?)")
        params.extend([like, like, like])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with closing(_connect(db_path)) as conn:
        rows = conn.execute(
            f"""
            SELECT payload_json FROM model_versions
            {where_sql}
            ORDER BY
                CASE WHEN release_date IS NULL THEN 1 ELSE 0 END ASC,
                release_date DESC,
                name ASC
            """,
            params,
        ).fetchall()

    return [json.loads(row[0]) for row in rows]


def count_models(db_path: Path = DEFAULT_DB_PATH) -> int:
    """Return total unique model versions stored in model_versions."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT COUNT(*) FROM model_versions").fetchone()
        return int(row[0])


def get_cached_image(
    article_id: str,
    db_path: Path = DEFAULT_DB_PATH,
) -> dict[str, Any] | None:
    """Fetch a cached image extraction entry by article_id."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM image_cache WHERE article_id = ?",
            (article_id,),
        ).fetchone()
        return dict(row) if row is not None else None


def save_image_cache(
    *,
    article_id: str,
    article_url: str,
    candidate: Any,
    detail: str | None = None,
    db_path: Path = DEFAULT_DB_PATH,
    checked_at: datetime | None = None,
) -> None:
    """Upsert an image extraction result into image_cache."""
    init_db(db_path)
    checked_iso = (checked_at or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    with closing(_connect(db_path)) as conn:
        with conn:
            conn.execute(
                """
                INSERT INTO image_cache (
                    article_id, article_url, image_url, image_alt, image_source,
                    image_credit, image_license, image_usage_eligibility,
                    status, detail, checked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(article_id) DO UPDATE SET
                    article_url = excluded.article_url,
                    image_url = excluded.image_url,
                    image_alt = excluded.image_alt,
                    image_source = excluded.image_source,
                    image_credit = excluded.image_credit,
                    image_license = excluded.image_license,
                    image_usage_eligibility = excluded.image_usage_eligibility,
                    status = excluded.status,
                    detail = excluded.detail,
                    checked_at = excluded.checked_at
                """,
                (
                    article_id,
                    article_url,
                    candidate.image_url,
                    candidate.image_alt,
                    candidate.image_source,
                    candidate.image_credit,
                    candidate.image_license,
                    getattr(candidate, "image_usage_eligibility", "pending"),
                    candidate.image_extraction_status,
                    detail,
                    checked_iso,
                ),
            )


def update_document_image(
    *,
    article_id: str,
    image_url: str | None,
    image_alt: str | None,
    image_source: str | None,
    image_credit: str | None,
    image_license: str | None,
    image_extraction_status: str,
    image_usage_eligibility: str = "pending",
    db_path: Path = DEFAULT_DB_PATH,
) -> None:
    """Update the image metadata and eligibility columns on a source_documents row."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        with conn:
            conn.execute(
                """
                UPDATE source_documents SET
                    image_url = ?,
                    image_alt = ?,
                    image_source = ?,
                    image_credit = ?,
                    image_license = ?,
                    image_extraction_status = ?,
                    image_usage_eligibility = ?
                WHERE article_id = ?
                """,
                (
                    image_url,
                    image_alt,
                    image_source,
                    image_credit,
                    image_license,
                    image_extraction_status,
                    image_usage_eligibility,
                    article_id,
                ),
            )


def list_articles_needing_images(
    *,
    db_path: Path = DEFAULT_DB_PATH,
    limit: int = 25,
    include_resolved: bool = False,
    rss_only: bool = False,
) -> list[dict[str, Any]]:
    """Return articles needing image extraction, prioritizing publisher RSS images.

    Priority order:
    1. Non-arXiv news articles that already carry a pending `rss_*` image URL.
    2. Non-arXiv news articles missing an image.
    3. arXiv research entries (resolved locally to research.svg without HTML fetches).
    """
    init_db(db_path)
    clauses = ["source_type != 'search'"]
    if not include_resolved:
        clauses.append(
            "(image_extraction_status IS NULL OR image_extraction_status IN ('pending', 'failed') "
            "OR image_url IS NULL)"
        )
    if rss_only:
        clauses.append("image_source LIKE 'rss_%'")
        clauses.append("image_url IS NOT NULL")

    where_sql = "WHERE " + " AND ".join(clauses)
    with closing(_connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f"""
            SELECT
                article_id, title, source_name, source_url,
                image_url, image_alt, image_source, image_credit,
                image_license, image_extraction_status, image_usage_eligibility
            FROM source_documents
            {where_sql}
            ORDER BY
                CASE
                    WHEN LOWER(source_name) LIKE '%arxiv%' THEN 3
                    WHEN image_source LIKE 'rss_%' AND image_url IS NOT NULL THEN 1
                    ELSE 2
                END ASC,
                CASE WHEN published_at IS NULL THEN 1 ELSE 0 END ASC,
                published_at DESC,
                fetched_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_source_health(
    source_name: str,
    db_path: Path = DEFAULT_DB_PATH,
) -> dict[str, Any] | None:
    """Return persisted health and watermark metadata for one source."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM source_health WHERE source_name = ?",
            (source_name,),
        ).fetchone()
        return dict(row) if row is not None else None


def list_source_health(db_path: Path = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    """Return health records for all tracked sources ordered by source_name."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM source_health ORDER BY source_name ASC"
        ).fetchall()
        return [dict(row) for row in rows]


def update_source_health(
    *,
    source_name: str,
    source_url: str,
    status: str,
    attempted_at: datetime,
    fetched_count: int = 0,
    new_count: int = 0,
    skipped_watermark: int = 0,
    watermark_at: datetime | None = None,
    error: str | None = None,
    http_etag: str | None = None,
    http_last_modified: str | None = None,
    db_path: Path = DEFAULT_DB_PATH,
) -> None:
    """Upsert per-source health, consecutive failure counts, and watermark."""
    init_db(db_path)
    attempt_iso = attempted_at.astimezone(timezone.utc).isoformat()
    incoming_wm = (
        watermark_at.astimezone(timezone.utc).isoformat()
        if watermark_at is not None
        else None
    )
    is_success = status in {"ok", "not_modified"}

    with closing(_connect(db_path)) as conn:
        with conn:
            existing = conn.execute(
                """
                SELECT last_success_at, consecutive_failures, last_watermark_at,
                       http_etag, http_last_modified
                FROM source_health
                WHERE source_name = ?
                """,
                (source_name,),
            ).fetchone()

            if existing is None:
                last_success = attempt_iso if is_success else None
                failures = 0 if is_success else 1
                best_wm = incoming_wm
                saved_etag = http_etag if is_success else None
                saved_lm = http_last_modified if is_success else None
                conn.execute(
                    """
                    INSERT INTO source_health (
                        source_name, source_url, last_attempt_at, last_success_at,
                        last_status, consecutive_failures, last_error,
                        last_fetched_count, last_new_count, last_skipped_watermark,
                        last_watermark_at, http_etag, http_last_modified
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        source_name,
                        source_url,
                        attempt_iso,
                        last_success,
                        status,
                        failures,
                        None if is_success else error,
                        fetched_count,
                        new_count,
                        skipped_watermark,
                        best_wm,
                        saved_etag,
                        saved_lm,
                    ),
                )
                return

            prev_success, prev_failures, prev_wm, prev_etag, prev_lm = existing
            last_success = attempt_iso if is_success else prev_success
            failures = 0 if is_success else int(prev_failures) + 1
            best_wm = prev_wm
            if incoming_wm is not None and (prev_wm is None or incoming_wm > prev_wm):
                best_wm = incoming_wm
            saved_etag = http_etag if (is_success and http_etag) else prev_etag
            saved_lm = (
                http_last_modified if (is_success and http_last_modified) else prev_lm
            )

            conn.execute(
                """
                UPDATE source_health SET
                    source_url = ?,
                    last_attempt_at = ?,
                    last_success_at = ?,
                    last_status = ?,
                    consecutive_failures = ?,
                    last_error = ?,
                    last_fetched_count = ?,
                    last_new_count = ?,
                    last_skipped_watermark = ?,
                    last_watermark_at = ?,
                    http_etag = ?,
                    http_last_modified = ?
                WHERE source_name = ?
                """,
                (
                    source_url,
                    attempt_iso,
                    last_success,
                    status,
                    failures,
                    None if is_success else error,
                    fetched_count,
                    new_count,
                    skipped_watermark,
                    best_wm,
                    saved_etag,
                    saved_lm,
                    source_name,
                ),
            )


def get_existing_article_ids(
    source_name: str,
    db_path: Path = DEFAULT_DB_PATH,
) -> set[str]:
    """Return known article_ids for a source to enable incremental deduplication."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT article_id FROM source_documents WHERE source_name = ?",
            (source_name,),
        ).fetchall()
        return {str(row[0]) for row in rows}


def get_source_watermark(
    source_name: str,
    db_path: Path = DEFAULT_DB_PATH,
) -> datetime | None:
    """Return the latest known UTC publication watermark for a source."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        health_row = conn.execute(
            "SELECT last_watermark_at FROM source_health WHERE source_name = ?",
            (source_name,),
        ).fetchone()
        doc_row = conn.execute(
            "SELECT MAX(published_at) FROM source_documents WHERE source_name = ?",
            (source_name,),
        ).fetchone()

    candidates = [
        val for val in (health_row[0] if health_row else None, doc_row[0] if doc_row else None) if val
    ]
    if not candidates:
        return None
    raw = max(candidates)
    iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    dt = datetime.fromisoformat(iso)
    return dt.astimezone(timezone.utc) if dt.tzinfo is not None else None


def save_event_clusters(
    clusters: list[Any],
    db_path: Path = DEFAULT_DB_PATH,
    *,
    clustered_at: datetime | None = None,
) -> tuple[int, int]:
    """Persist computed event clusters cleanly, returning (events_saved, links_saved)."""
    init_db(db_path)
    now_iso = (clustered_at or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    events_saved = 0
    links_saved = 0

    with closing(_connect(db_path)) as conn:
        with conn:
            conn.execute("DELETE FROM event_documents")
            conn.execute("DELETE FROM events")
            for cluster in clusters:
                rep = cluster.representative
                rep_id = str(rep["article_id"])
                pub_dates = [
                    str(m["published_at"])
                    for m in cluster.members
                    if m.get("published_at")
                ]
                first_pub = min(pub_dates) if pub_dates else None
                latest_pub = max(pub_dates) if pub_dates else None
                breakdown_json = json.dumps(cluster.score_breakdown, ensure_ascii=False)

                conn.execute(
                    """
                    INSERT INTO events (
                        event_id, representative_article_id, title, primary_category,
                        source_count, editorial_score, score_breakdown_json,
                        first_published_at, latest_published_at, clustered_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cluster.event_id,
                        rep_id,
                        str(rep["title"]),
                        rep.get("section"),
                        cluster.source_count,
                        float(cluster.editorial_score),
                        breakdown_json,
                        first_pub,
                        latest_pub,
                        now_iso,
                    ),
                )
                events_saved += 1

                for member in cluster.members:
                    m_id = str(member["article_id"])
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO event_documents (
                            event_id, article_id, is_representative, similarity
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (
                            cluster.event_id,
                            m_id,
                            1 if m_id == rep_id else 0,
                            float(cluster.similarities.get(m_id, 1.0)),
                        ),
                    )
                    links_saved += 1

    return events_saved, links_saved


def count_events(db_path: Path = DEFAULT_DB_PATH) -> int:
    """Return total active event clusters stored in events."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT COUNT(*) FROM events").fetchone()
        return int(row[0])


def save_event_summary(
    *,
    event_id: str,
    input_hash: str,
    what_happened: str | None,
    why_it_matters: str | None,
    practical_applications: str | None,
    caveats: str | None,
    pull_quote: str | None,
    pull_quote_source: str | None,
    key_stat: str | None,
    key_stat_source: str | None,
    takeaway: str | None,
    model_name: str,
    validation_notes: list[str] | None = None,
    review_status: str = "needs_review",
    generated_at: datetime | None = None,
    db_path: Path = DEFAULT_DB_PATH,
) -> None:
    """Upsert a generated event summary (always enters review unless specified)."""
    if review_status not in {"needs_review", "approved", "rejected"}:
        raise ValueError(f"Invalid review_status: {review_status!r}")
    init_db(db_path)
    gen_iso = (generated_at or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    notes_json = json.dumps(validation_notes or [], ensure_ascii=False)

    with closing(_connect(db_path)) as conn:
        with conn:
            conn.execute(
                """
                INSERT INTO event_summaries (
                    event_id, input_hash, what_happened, why_it_matters,
                    practical_applications, caveats, pull_quote, pull_quote_source,
                    key_stat, key_stat_source, takeaway, model_name,
                    review_status, validation_notes_json, generated_at, reviewed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                ON CONFLICT(event_id) DO UPDATE SET
                    input_hash = excluded.input_hash,
                    what_happened = excluded.what_happened,
                    why_it_matters = excluded.why_it_matters,
                    practical_applications = excluded.practical_applications,
                    caveats = excluded.caveats,
                    pull_quote = excluded.pull_quote,
                    pull_quote_source = excluded.pull_quote_source,
                    key_stat = excluded.key_stat,
                    key_stat_source = excluded.key_stat_source,
                    takeaway = excluded.takeaway,
                    model_name = excluded.model_name,
                    review_status = excluded.review_status,
                    validation_notes_json = excluded.validation_notes_json,
                    generated_at = excluded.generated_at,
                    reviewed_at = NULL
                """,
                (
                    event_id,
                    input_hash,
                    what_happened,
                    why_it_matters,
                    practical_applications,
                    caveats,
                    pull_quote,
                    pull_quote_source,
                    key_stat,
                    key_stat_source,
                    takeaway,
                    model_name,
                    review_status,
                    notes_json,
                    gen_iso,
                ),
            )


def get_event_summary(
    event_id: str,
    db_path: Path = DEFAULT_DB_PATH,
) -> dict[str, Any] | None:
    """Return one summary record by event_id, or None."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM event_summaries WHERE event_id = ?",
            (event_id,),
        ).fetchone()
    if row is None:
        return None
    item = dict(row)
    item["validation_notes"] = json.loads(item.pop("validation_notes_json") or "[]")
    return item


def list_event_summaries(
    *,
    status: str | None = None,
    limit: int = 50,
    db_path: Path = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    """List event summaries optionally filtered by review_status."""
    init_db(db_path)
    clauses: list[str] = []
    params: list[Any] = []
    if status is not None:
        if status not in {"needs_review", "approved", "rejected"}:
            raise ValueError(f"Invalid review_status: {status!r}")
        clauses.append("s.review_status = ?")
        params.append(status)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)

    with closing(_connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f"""
            SELECT s.*, e.title AS event_title, e.source_count, e.editorial_score
            FROM event_summaries s
            LEFT JOIN events e ON e.event_id = s.event_id
            {where_sql}
            ORDER BY COALESCE(e.editorial_score, 0) DESC, s.generated_at DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
    results: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["validation_notes"] = json.loads(item.pop("validation_notes_json") or "[]")
        results.append(item)
    return results


def set_event_summary_status(
    event_id: str,
    status: str,
    *,
    reviewed_at: datetime | None = None,
    db_path: Path = DEFAULT_DB_PATH,
) -> bool:
    """Update review_status on an existing event summary. Returns True if updated."""
    if status not in {"needs_review", "approved", "rejected"}:
        raise ValueError(f"Invalid review_status: {status!r}")
    init_db(db_path)
    rev_iso = (reviewed_at or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    with closing(_connect(db_path)) as conn:
        with conn:
            cur = conn.execute(
                """
                UPDATE event_summaries
                SET review_status = ?, reviewed_at = ?
                WHERE event_id = ?
                """,
                (status, rev_iso, event_id),
            )
            return cur.rowcount > 0


def approve_all_pending_summaries(
    *,
    reviewed_at: datetime | None = None,
    db_path: Path = DEFAULT_DB_PATH,
) -> int:
    """Approve all summaries currently marked needs_review. Returns count updated."""
    init_db(db_path)
    rev_iso = (reviewed_at or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    with closing(_connect(db_path)) as conn:
        with conn:
            cur = conn.execute(
                """
                UPDATE event_summaries
                SET review_status = 'approved', reviewed_at = ?
                WHERE review_status = 'needs_review'
                """,
                (rev_iso,),
            )
            return int(cur.rowcount)


def list_approved_summaries_map(
    db_path: Path = DEFAULT_DB_PATH,
) -> dict[str, dict[str, Any]]:
    """Return approved summaries keyed by event_id for public site export."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM event_summaries WHERE review_status = 'approved'"
        ).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        item = dict(row)
        item["validation_notes"] = json.loads(item.pop("validation_notes_json") or "[]")
        out[str(item["event_id"])] = item
    return out


def save_edition_snapshot(
    *,
    edition_date: str,
    edition_label: str,
    stories: list[dict[str, Any]],
    published_at: datetime,
    top_n: int = 20,
    db_path: Path = DEFAULT_DB_PATH,
) -> None:
    """Persist an idempotent daily morning edition snapshot keyed by IST date."""
    init_db(db_path)
    pub_iso = published_at.astimezone(timezone.utc).isoformat()
    lead_id = str(stories[0].get("event_id") or stories[0].get("article_id")) if stories else None
    multi_count = sum(1 for s in stories if int(s.get("source_count") or 1) >= 2)

    with closing(_connect(db_path)) as conn:
        with conn:
            conn.execute(
                """
                INSERT INTO editions (
                    edition_date, edition_label, lead_event_id,
                    story_count, multi_source_count, published_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(edition_date) DO UPDATE SET
                    edition_label = excluded.edition_label,
                    lead_event_id = excluded.lead_event_id,
                    story_count = excluded.story_count,
                    multi_source_count = excluded.multi_source_count,
                    published_at = excluded.published_at
                """,
                (edition_date, edition_label, lead_id, len(stories), multi_count, pub_iso),
            )
            conn.execute(
                "DELETE FROM edition_stories WHERE edition_date = ?",
                (edition_date,),
            )
            for rank, story in enumerate(stories[:top_n], start=1):
                ev_id = str(story.get("event_id") or story.get("article_id"))
                conn.execute(
                    """
                    INSERT INTO edition_stories (
                        edition_date, event_id, rank, title,
                        source_name, source_url, section, published_ist
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        edition_date,
                        ev_id,
                        rank,
                        str(story["title"]),
                        str(story["source_name"]),
                        str(story["source_url"]),
                        story.get("section"),
                        story.get("published_ist"),
                    ),
                )


def list_editions(
    *,
    limit: int = 10,
    stories_per_edition: int = 5,
    db_path: Path = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    """Return archived editions newest-first with top headline snapshots."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        ed_rows = conn.execute(
            """
            SELECT * FROM editions
            ORDER BY edition_date DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        result: list[dict[str, Any]] = []
        for ed in ed_rows:
            st_rows = conn.execute(
                """
                SELECT event_id, rank, title, source_name, source_url, section, published_ist
                FROM edition_stories
                WHERE edition_date = ?
                ORDER BY rank ASC
                LIMIT ?
                """,
                (ed["edition_date"], stories_per_edition),
            ).fetchall()
            item = dict(ed)
            item["top_stories"] = [dict(r) for r in st_rows]
            result.append(item)
    return result
