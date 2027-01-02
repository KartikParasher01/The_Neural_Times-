"""Source-grounded event summarizer with mechanical citation checks (Milestone 3).

Design guarantees:
- Zero fabrication: only uses titles and excerpts already stored in SQLite.
- Mechanical grounding validator strips any `pull_quote` not verbatim in sources
  and any `key_stat` containing numbers absent from the source corpus.
- Cached by deterministic `input_hash` so unchanged events cost 0 API calls.
- Hard per-run cap (`DEFAULT_MAX_EVENTS_PER_RUN = 15`) protects free-tier quotas.
- Every generated summary enters `review_status='needs_review'` until approved
  via `python -m src.news.review`.
- Reads `GEMINI_API_KEY` from environment / local `.env` (never logs secrets).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sqlite3
import sys
import time
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from src.news.tavily_client import load_env_value
from src.storage import (
    DEFAULT_DB_PATH,
    get_event_summary,
    init_db,
    record_usage_event,
    save_event_summary,
)

logger = logging.getLogger(__name__)

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_MAX_EVENTS_PER_RUN = 15
DEFAULT_TIMEOUT_SECONDS = 25

_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")
_WS_RE = re.compile(r"\s+")

ProviderFn = Callable[[str], dict[str, Any]]


def _norm_for_match(text: str) -> str:
    cleaned = (
        text.lower()
        .replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .strip(" \"'")
    )
    return _WS_RE.sub(" ", cleaned)


def _clean_optional_text(value: Any, *, max_chars: int = 600) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = _WS_RE.sub(" ", value).strip()
    if not cleaned or cleaned.lower() in {"null", "none", "n/a", "unknown", "not available"}:
        return None
    return cleaned[:max_chars]


def compute_input_hash(sources: list[dict[str, Any]]) -> str:
    """Deterministic SHA-256 fingerprint of an event's source inputs."""
    canonical = sorted(
        f"{s.get('source_name', '')}|{s.get('title', '')}|{s.get('summary', '') or ''}"
        for s in sources
    )
    return hashlib.sha256("\n".join(canonical).encode("utf-8")).hexdigest()[:24]


def build_summary_prompt(title: str, sources: list[dict[str, Any]]) -> str:
    """Build a strict source-grounded JSON extraction prompt."""
    lines = [
        "You are an editor for The Neural Times, an accuracy-first AI newspaper.",
        "Summarize ONLY facts explicitly present in the SOURCES below.",
        "Rules:",
        "- NEVER invent numbers, prices, quotes, dates, benchmarks, or claims.",
        "- If a field is not clearly supported by the sources, return null.",
        "- pull_quote MUST be an exact verbatim quote appearing in the source text, or null.",
        "- key_stat MUST cite a number/statistic that appears verbatim in the source text, or null.",
        "- Return ONLY valid JSON with keys:",
        '  {"what_happened": str|null, "why_it_matters": str|null, '
        '"practical_applications": str|null, "caveats": str|null, '
        '"pull_quote": str|null, "pull_quote_source": str|null, '
        '"key_stat": str|null, "key_stat_source": str|null, "takeaway": str|null}',
        "",
        f"EVENT HEADLINE: {title}",
        "SOURCES:",
    ]
    for idx, src in enumerate(sources, start=1):
        excerpt = _clean_optional_text(src.get("summary"), max_chars=700) or "(no excerpt provided)"
        lines.append(
            f"{idx}. [{src.get('source_name', 'Unknown')}] {src.get('title', '')} — {excerpt}"
        )
    return "\n".join(lines)


def validate_summary_grounding(
    raw: dict[str, Any],
    sources: list[dict[str, Any]],
) -> tuple[dict[str, str | None], list[str]]:
    """Mechanically verify quote & statistic grounding against source text."""
    notes: list[str] = []
    corpus_raw = " ".join(
        f"{s.get('title', '')} {s.get('summary', '') or ''}" for s in sources
    )
    corpus_norm = _norm_for_match(corpus_raw)
    corpus_nums = {n.replace(",", "") for n in _NUM_RE.findall(corpus_raw)}
    allowed_sources = {
        str(s.get("source_name") or "").strip().lower(): str(s.get("source_name") or "").strip()
        for s in sources
        if s.get("source_name")
    }

    cleaned: dict[str, str | None] = {
        "what_happened": _clean_optional_text(raw.get("what_happened"), max_chars=450),
        "why_it_matters": _clean_optional_text(raw.get("why_it_matters"), max_chars=380),
        "practical_applications": _clean_optional_text(raw.get("practical_applications"), max_chars=320),
        "caveats": _clean_optional_text(raw.get("caveats"), max_chars=300),
        "takeaway": _clean_optional_text(raw.get("takeaway"), max_chars=240),
        "pull_quote": _clean_optional_text(raw.get("pull_quote"), max_chars=260),
        "pull_quote_source": _clean_optional_text(raw.get("pull_quote_source"), max_chars=120),
        "key_stat": _clean_optional_text(raw.get("key_stat"), max_chars=140),
        "key_stat_source": _clean_optional_text(raw.get("key_stat_source"), max_chars=120),
    }

    # Pull quote MUST appear verbatim inside source titles/excerpts.
    if cleaned["pull_quote"]:
        quote_norm = _norm_for_match(cleaned["pull_quote"])
        if len(quote_norm) < 8 or quote_norm not in corpus_norm:
            cleaned["pull_quote"] = None
            cleaned["pull_quote_source"] = None
            notes.append("dropped_unverified_pull_quote")
        elif cleaned["pull_quote_source"]:
            matched = allowed_sources.get(cleaned["pull_quote_source"].lower())
            if matched:
                cleaned["pull_quote_source"] = matched
            else:
                cleaned["pull_quote_source"] = None
                notes.append("dropped_unmatched_pull_quote_source")

    # Every number inside key_stat MUST appear in the source corpus.
    if cleaned["key_stat"]:
        stat_nums = [n.replace(",", "") for n in _NUM_RE.findall(cleaned["key_stat"])]
        if not stat_nums or any(num not in corpus_nums for num in stat_nums):
            cleaned["key_stat"] = None
            cleaned["key_stat_source"] = None
            notes.append("dropped_unverified_key_stat")
        elif cleaned["key_stat_source"]:
            matched = allowed_sources.get(cleaned["key_stat_source"].lower())
            if matched:
                cleaned["key_stat_source"] = matched
            else:
                cleaned["key_stat_source"] = None
                notes.append("dropped_unmatched_key_stat_source")

    return cleaned, notes


def _parse_json_response(text: str) -> dict[str, Any]:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*|\s*```$", "", stripped, flags=re.IGNORECASE).strip()
    parsed = json.loads(stripped)
    if not isinstance(parsed, dict):
        raise ValueError("Model response must be a JSON object")
    return parsed


def make_gemini_provider(
    api_key: str,
    *,
    model_name: str = DEFAULT_GEMINI_MODEL,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> ProviderFn:
    """Create a callable that invokes the Gemini REST API (JSON mode)."""
    url = f"{GEMINI_API_BASE}/{model_name}:generateContent"

    def _call(prompt: str) -> dict[str, Any]:
        resp = requests.post(
            url,
            params={"key": api_key},
            json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.1,
                    "responseMimeType": "application/json",
                },
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
        candidates = payload.get("candidates") or []
        if not candidates:
            raise ValueError("Gemini returned no candidates")
        parts = (candidates[0].get("content") or {}).get("parts") or []
        text = "".join(str(p.get("text") or "") for p in parts)
        return _parse_json_response(text)

    return _call


def _load_top_events_with_sources(
    *,
    db_path: Path,
    limit: int,
) -> list[dict[str, Any]]:
    init_db(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        event_rows = conn.execute(
            """
            SELECT event_id, title, editorial_score, source_count
            FROM events
            ORDER BY editorial_score DESC, source_count DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

        events: list[dict[str, Any]] = []
        for ev in event_rows:
            doc_rows = conn.execute(
                """
                SELECT d.source_name, d.title, d.summary, d.source_url
                FROM event_documents ed
                JOIN source_documents d ON d.article_id = ed.article_id
                WHERE ed.event_id = ?
                ORDER BY ed.is_representative DESC, d.published_at DESC
                """,
                (ev["event_id"],),
            ).fetchall()
            events.append(
                {
                    "event_id": str(ev["event_id"]),
                    "title": str(ev["title"]),
                    "sources": [dict(r) for r in doc_rows],
                }
            )
    return events


def summarize_top_events(
    *,
    db_path: Path = DEFAULT_DB_PATH,
    limit: int = 10,
    provider_fn: ProviderFn | None = None,
    model_name: str = DEFAULT_GEMINI_MODEL,
    api_key: str | None = None,
    now: datetime | None = None,
) -> dict[str, int]:
    """Generate cached, grounded summaries for top-ranked events.

    If neither `provider_fn` nor `GEMINI_API_KEY` is provided, disables cleanly
    with zero errors and zero API calls.
    """
    capped_limit = max(0, min(limit, DEFAULT_MAX_EVENTS_PER_RUN))
    counts = {"processed": 0, "summarized": 0, "cached": 0, "failed": 0, "skipped_no_key": 0}
    run_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

    caller = provider_fn
    if caller is None:
        key = api_key if api_key is not None else load_env_value("GEMINI_API_KEY")
        if not key:
            logger.info("event=summarizer_disabled reason=missing_GEMINI_API_KEY")
            counts["skipped_no_key"] = capped_limit
            return counts
        caller = make_gemini_provider(key, model_name=model_name)

    events = _load_top_events_with_sources(db_path=db_path, limit=capped_limit)
    for event in events:
        event_id = event["event_id"]
        sources = event["sources"]
        if not sources:
            continue
        counts["processed"] += 1
        input_hash = compute_input_hash(sources)

        existing = get_event_summary(event_id, db_path=db_path)
        if existing is not None and existing.get("input_hash") == input_hash:
            counts["cached"] += 1
            continue

        prompt = build_summary_prompt(event["title"], sources)
        try:
            raw_result = caller(prompt)
            cleaned, notes = validate_summary_grounding(raw_result, sources)
            save_event_summary(
                event_id=event_id,
                input_hash=input_hash,
                what_happened=cleaned["what_happened"],
                why_it_matters=cleaned["why_it_matters"],
                practical_applications=cleaned["practical_applications"],
                caveats=cleaned["caveats"],
                pull_quote=cleaned["pull_quote"],
                pull_quote_source=cleaned["pull_quote_source"],
                key_stat=cleaned["key_stat"],
                key_stat_source=cleaned["key_stat_source"],
                takeaway=cleaned["takeaway"],
                model_name=model_name,
                validation_notes=notes,
                review_status="needs_review",
                generated_at=run_time,
                db_path=db_path,
            )
            record_usage_event(
                recorded_at=run_time,
                provider="gemini",
                requests_count=1,
                credits=0,
                status="ok",
                detail=f"event_id={event_id}",
                db_path=db_path,
            )
            counts["summarized"] += 1
            logger.info(
                "event=summary_saved event_id=%s status=needs_review notes=%s",
                event_id,
                notes,
            )
        except Exception as exc:
            counts["failed"] += 1
            record_usage_event(
                recorded_at=run_time,
                provider="gemini",
                requests_count=1,
                credits=0,
                status="error",
                detail=f"event_id={event_id} error={type(exc).__name__}",
                db_path=db_path,
            )
            logger.error(
                "event=summary_failed event_id=%s error=%r",
                event_id,
                type(exc).__name__,
            )

    logger.info("event=summarizer_complete %s", counts)
    return counts


def _configure_logging() -> None:
    logging.Formatter.converter = time.gmtime
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)sZ level=%(levelname)s logger=%(name)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        stream=sys.stdout,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate cached, source-grounded summaries for top ranked events."
    )
    parser.add_argument("--limit", type=int, default=10, help="Max events to summarize (cap: 15).")
    parser.add_argument("--model", type=str, default=DEFAULT_GEMINI_MODEL)
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    args = parser.parse_args()

    _configure_logging()
    counts = summarize_top_events(
        db_path=args.db_path,
        limit=args.limit,
        model_name=args.model,
    )
    if counts["skipped_no_key"]:
        print("GEMINI_API_KEY not configured — summarizer skipped cleanly (₹0 used).")
    else:
        print(f"Summarizer finished: {counts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
