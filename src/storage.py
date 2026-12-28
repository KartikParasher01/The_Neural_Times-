"""Local SQLite persistence for Phase 1 (idempotent upserts and run metrics)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.schemas import ResearchPaper, SourceDocument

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
    external_id TEXT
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
"""


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(db_path)


def init_db(db_path: Path = DEFAULT_DB_PATH) -> None:
    """Create database tables if they do not already exist."""
    with closing(_connect(db_path)) as conn:
        with conn:
            conn.executescript(SCHEMA_SQL)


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
                    "SELECT 1 FROM source_documents WHERE article_id = ?",
                    (doc.article_id,),
                ).fetchone()

                if exists is None:
                    conn.execute(
                        """
                        INSERT INTO source_documents (
                            article_id, title, summary, source_name, source_type,
                            source_url, canonical_url, published_at, fetched_at,
                            last_seen_at, author, external_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                        ),
                    )
                    inserted_new += 1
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
