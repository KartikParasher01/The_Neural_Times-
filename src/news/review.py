"""Simple CLI editorial review queue for event summaries (Milestone 3).

Usage:
    python -m src.news.review --list
    python -m src.news.review --list --status approved
    python -m src.news.review --approve <event_id>
    python -m src.news.review --reject <event_id>
    python -m src.news.review --approve-all
"""

from __future__ import annotations

import argparse
from pathlib import Path

from src.storage import (
    DEFAULT_DB_PATH,
    approve_all_pending_summaries,
    list_event_summaries,
    set_event_summary_status,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Inspect, approve, or reject AI-generated event summaries before publishing."
    )
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="List summaries in the queue.")
    group.add_argument("--approve", metavar="EVENT_ID", help="Approve one event summary.")
    group.add_argument("--reject", metavar="EVENT_ID", help="Reject one event summary.")
    group.add_argument("--approve-all", action="store_true", help="Approve all needs_review items.")
    parser.add_argument(
        "--status",
        choices=("needs_review", "approved", "rejected"),
        default=None,
        help="Optional filter when using --list.",
    )
    parser.add_argument("--limit", type=int, default=25)
    args = parser.parse_args()

    if args.approve:
        ok = set_event_summary_status(args.approve, "approved", db_path=args.db_path)
        print(f"Approved {args.approve}." if ok else f"Not found: {args.approve}")
        return 0 if ok else 1

    if args.reject:
        ok = set_event_summary_status(args.reject, "rejected", db_path=args.db_path)
        print(f"Rejected {args.reject}." if ok else f"Not found: {args.reject}")
        return 0 if ok else 1

    if args.approve_all:
        count = approve_all_pending_summaries(db_path=args.db_path)
        print(f"Approved {count} pending summar{'y' if count == 1 else 'ies'}.")
        return 0

    items = list_event_summaries(status=args.status, limit=args.limit, db_path=args.db_path)
    if not items:
        print("No summaries match that filter.")
        return 0

    for item in items:
        title = item.get("event_title") or item["event_id"]
        print(f"\n[{item['review_status'].upper()}] {item['event_id']} — {title}")
        if item.get("what_happened"):
            print(f"  What happened: {item['what_happened']}")
        if item.get("why_it_matters"):
            print(f"  Why it matters: {item['why_it_matters']}")
        if item.get("practical_applications"):
            print(f"  Practical use: {item['practical_applications']}")
        if item.get("caveats"):
            print(f"  Caveats: {item['caveats']}")
        if item.get("pull_quote"):
            print(f"  Quote ({item.get('pull_quote_source') or 'source'}): \"{item['pull_quote']}\"")
        if item.get("key_stat"):
            print(f"  Stat ({item.get('key_stat_source') or 'source'}): {item['key_stat']}")
        if item.get("validation_notes"):
            print(f"  Validator notes: {', '.join(item['validation_notes'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
