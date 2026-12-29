"""Phase 1 entrypoint: collect RSS feeds and write normalized JSONL."""

from __future__ import annotations

import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from src.news.image_extractor import backfill_article_images
from src.news.rss_collector import collect_all, load_sources, write_jsonl
from src.storage import DEFAULT_DB_PATH, record_pipeline_run, save_documents

CONFIG_PATH = Path("config/sources.json")
RAW_OUTPUT_DIR = Path("data/raw")


def configure_logging() -> None:
    """Configure readable UTC key=value logs to stdout."""
    logging.Formatter.converter = time.gmtime
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)sZ level=%(levelname)s logger=%(name)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        stream=sys.stdout,
    )


def run_pipeline(
    config_path: Path = CONFIG_PATH,
    output_dir: Path = RAW_OUTPUT_DIR,
    db_path: Path = DEFAULT_DB_PATH,
) -> int:
    """Run one RSS collection pass.

    Returns 0 if at least one source succeeded (even with 0 items),
    or 1 if config loading failed or all sources failed.
    """
    logger = logging.getLogger("src.main")
    run_time = datetime.now(timezone.utc)

    try:
        sources = load_sources(config_path)
    except Exception as exc:
        logger.error("event=config_load_failed path=%s error=%r", config_path, str(exc))
        return 1

    if not sources:
        logger.warning("event=no_sources_configured path=%s", config_path)
        return 0

    documents, results = collect_all(sources=sources, fetched_at=run_time)

    filename = f"rss_run_{run_time.strftime('%Y%m%dT%H%M%SZ')}.jsonl"
    output_path = write_jsonl(documents, output_dir / filename)

    total_invalid = sum(r.skipped_invalid for r in results)
    total_duplicates = sum(r.skipped_duplicates for r in results)
    succeeded = sum(1 for r in results if r.ok)
    failed = len(results) - succeeded

    inserted_new, already_seen = save_documents(documents, db_path=db_path)

    # Best-effort automatic image enrichment; never interrupts news ingestion.
    image_counts = {"processed": 0, "extracted": 0, "fallback": 0, "failed": 0}
    try:
        image_counts = backfill_article_images(db_path=db_path, limit=25, verify=True)
    except Exception as exc:
        logger.error("event=image_enrichment_failed error=%r", type(exc).__name__)

    run_id = record_pipeline_run(
        started_at=run_time,
        sources_ok=succeeded,
        sources_failed=failed,
        fetched_valid=len(documents),
        inserted_new=inserted_new,
        already_seen=already_seen,
        skipped_invalid=total_invalid,
        skipped_duplicates=total_duplicates,
        raw_output_path=output_path,
        db_path=db_path,
    )

    logger.info(
        "event=run_complete run_id=%d sources_ok=%d sources_failed=%d valid=%d "
        "inserted_new=%d already_seen=%d invalid=%d duplicates=%d "
        "images_extracted=%d images_fallback=%d output=%s db=%s",
        run_id,
        succeeded,
        failed,
        len(documents),
        inserted_new,
        already_seen,
        total_invalid,
        total_duplicates,
        image_counts.get("extracted", 0),
        image_counts.get("fallback", 0),
        output_path.as_posix(),
        db_path.as_posix(),
    )

    return 0 if succeeded > 0 else 1


if __name__ == "__main__":
    configure_logging()
    raise SystemExit(run_pipeline())
