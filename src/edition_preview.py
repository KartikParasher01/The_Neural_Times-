"""Build a source-linked Markdown preview edition from local SQLite storage."""

from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.storage import DEFAULT_DB_PATH, init_db

IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_OUTPUT_DIR = Path("data/processed")
DEFAULT_LIMIT = 10
DEFAULT_PER_SOURCE = 2
MAX_EXCERPT_CHARS = 240


def format_ist(iso_utc: str | None) -> str:
    """Convert an ISO-8601 UTC timestamp string into readable IST display text."""
    if not iso_utc:
        return "Unknown publication date"
    candidate = iso_utc[:-1] + "+00:00" if iso_utc.endswith("Z") else iso_utc
    dt = datetime.fromisoformat(candidate).astimezone(IST)
    return dt.strftime("%d %b %Y, %H:%M IST")


def trim_excerpt(text: str | None, max_chars: int = MAX_EXCERPT_CHARS) -> str:
    """Collapse whitespace and trim a source excerpt neatly on a word boundary."""
    if not text:
        return "No source excerpt provided."
    cleaned = " ".join(text.split())
    if not cleaned:
        return "No source excerpt provided."
    if len(cleaned) <= max_chars:
        return cleaned
    shortened = cleaned[: max_chars - 1].rsplit(" ", 1)[0].rstrip(".,;:")
    return f"{shortened}..."


def select_preview_stories(
    db_path: Path = DEFAULT_DB_PATH,
    limit: int = DEFAULT_LIMIT,
    per_source: int = DEFAULT_PER_SOURCE,
) -> list[dict[str, str | None]]:
    """Select the newest stories while capping items per source for diversity.

    Rows with NULL published_at always sort after dated stories.
    """
    if limit <= 0 or per_source <= 0:
        raise ValueError("limit and per_source must be positive integers")

    init_db(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT
                article_id,
                title,
                summary,
                source_name,
                source_url,
                published_at,
                fetched_at
            FROM source_documents
            ORDER BY
                CASE WHEN published_at IS NULL THEN 1 ELSE 0 END ASC,
                published_at DESC,
                fetched_at DESC
            """
        ).fetchall()

    selected: list[dict[str, str | None]] = []
    counts_by_source: dict[str, int] = {}

    for row in rows:
        source_name = str(row["source_name"])
        if counts_by_source.get(source_name, 0) >= per_source:
            continue
        counts_by_source[source_name] = counts_by_source.get(source_name, 0) + 1
        selected.append(dict(row))
        if len(selected) >= limit:
            break

    return selected


def render_edition_markdown(
    stories: list[dict[str, str | None]],
    edition_time: datetime,
) -> str:
    """Render selected source records into a readable newspaper-style draft."""
    edition_ist = edition_time.astimezone(IST)
    lines = [
        "# The Neural Times — Sample Edition Preview",
        "",
        f"**Edition generated:** {edition_ist.strftime('%d %b %Y, %H:%M IST')}  ",
        f"**Stories included:** {len(stories)}",
        "",
        "> Draft preview built directly from collected RSS metadata (zero LLM calls). "
        "Review original links before treating any item as verified or publishing.",
        "",
        "---",
        "",
    ]

    if not stories:
        lines.append("No stories found in the database yet. Run `python -m src.main` first.")
        lines.append("")
        return "\n".join(lines)

    for idx, story in enumerate(stories, start=1):
        title = story["title"] or "Untitled"
        url = story["source_url"] or ""
        source_name = story["source_name"] or "Unknown source"
        published_text = format_ist(story["published_at"])
        excerpt = trim_excerpt(story["summary"])

        lines.extend(
            [
                f"## {idx}. [{title}]({url})",
                f"*{source_name} | {published_text}*",
                "",
                excerpt,
                "",
                f"Source: {url}",
                "",
            ]
        )

    return "\n".join(lines)


def build_edition_preview(
    db_path: Path = DEFAULT_DB_PATH,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    limit: int = DEFAULT_LIMIT,
    per_source: int = DEFAULT_PER_SOURCE,
    edition_time: datetime | None = None,
) -> Path:
    """Query SQLite, render Markdown, and save the preview under data/processed/."""
    run_time = edition_time or datetime.now(timezone.utc)
    stories = select_preview_stories(db_path=db_path, limit=limit, per_source=per_source)
    markdown = render_edition_markdown(stories, edition_time=run_time)

    output_dir.mkdir(parents=True, exist_ok=True)
    edition_date = run_time.astimezone(IST).strftime("%Y-%m-%d")
    output_path = output_dir / f"preview_{edition_date}.md"
    output_path.write_text(markdown, encoding="utf-8", newline="\n")
    return output_path


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate a source-linked Markdown preview edition from SQLite."
    )
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="Max stories")
    parser.add_argument(
        "--per-source",
        type=int,
        default=DEFAULT_PER_SOURCE,
        help="Max stories from any single source",
    )
    args = parser.parse_args()

    output_path = build_edition_preview(limit=args.limit, per_source=args.per_source)
    print(f"Preview edition written to {output_path.as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
