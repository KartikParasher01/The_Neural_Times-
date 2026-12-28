"""Offline unit tests for local SQLite storage."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from src.news.rss_collector import make_article_id
from src.schemas import SourceDocument
from src.storage import count_documents, record_pipeline_run, save_documents

T1 = datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)
T2 = datetime(2026, 12, 27, 10, 0, 0, tzinfo=timezone.utc)


def _make_doc(
    url: str,
    title: str,
    fetched_at: datetime = T1,
    published_at: datetime | None = T1,
) -> SourceDocument:
    return SourceDocument(
        article_id=make_article_id(url),
        title=title,
        summary="Example summary",
        source_name="OpenAI",
        source_type="rss",
        source_url=url,
        canonical_url=url,
        published_at=published_at,
        fetched_at=fetched_at,
    )


def test_save_documents_is_idempotent_across_reruns(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    first_run = [
        _make_doc("https://example.com/a", "Article A", fetched_at=T1),
        _make_doc("https://example.com/b", "Article B", fetched_at=T1),
    ]
    second_run = [
        _make_doc("https://example.com/a", "Article A", fetched_at=T2),
        _make_doc("https://example.com/b", "Article B", fetched_at=T2),
    ]

    assert save_documents(first_run, db_path=db_path) == (2, 0)
    assert save_documents(second_run, db_path=db_path) == (0, 2)
    assert count_documents(db_path=db_path) == 2

    with closing(sqlite3.connect(db_path)) as conn:
        row = conn.execute(
            "SELECT fetched_at, last_seen_at FROM source_documents WHERE article_id = ?",
            (first_run[0].article_id,),
        ).fetchone()

    assert row == (T1.isoformat(), T2.isoformat())


def test_save_documents_inserts_only_new_records_on_second_run(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    doc_a = _make_doc("https://example.com/a", "Article A", fetched_at=T1)
    doc_b = _make_doc("https://example.com/b", "Article B", fetched_at=T2)

    assert save_documents([doc_a], db_path=db_path) == (1, 0)
    assert save_documents([doc_a, doc_b], db_path=db_path) == (1, 1)
    assert count_documents(db_path=db_path) == 2


def test_save_documents_preserves_null_published_at(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    doc = _make_doc(
        "https://example.com/no-date",
        "No Date",
        fetched_at=T1,
        published_at=None,
    )
    assert save_documents([doc], db_path=db_path) == (1, 0)

    with closing(sqlite3.connect(db_path)) as conn:
        published_at = conn.execute(
            "SELECT published_at FROM source_documents WHERE article_id = ?",
            (doc.article_id,),
        ).fetchone()[0]

    assert published_at is None


def test_record_pipeline_run_persists_metrics(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    run_id = record_pipeline_run(
        started_at=T1,
        sources_ok=11,
        sources_failed=0,
        fetched_valid=1768,
        inserted_new=1768,
        already_seen=0,
        skipped_invalid=0,
        skipped_duplicates=2,
        raw_output_path=Path("data/raw/run.jsonl"),
        db_path=db_path,
    )
    assert run_id == 1

    with closing(sqlite3.connect(db_path)) as conn:
        row = conn.execute(
            "SELECT sources_ok, inserted_new, already_seen, raw_output_path "
            "FROM pipeline_runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()

    assert row == (11, 1768, 0, "data/raw/run.jsonl")
