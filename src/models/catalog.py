"""Model catalog loader, validator, similarity matcher, and CLI (Phase 4).

Reads config/models_seed.json (clearly labelled sample entries until live
official-provider / Hugging Face importers are verified), validates every entry
through Pydantic `ModelVersion`, and upserts into shared SQLite storage.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from src.schemas import ModelVersion
from src.storage import DEFAULT_DB_PATH, count_models, list_models, save_models

DEFAULT_SEED_PATH = Path("config/models_seed.json")


def load_models_seed(seed_path: Path = DEFAULT_SEED_PATH) -> list[ModelVersion]:
    """Load and validate model version records from JSON."""
    raw = json.loads(seed_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("Model seed file must be a JSON array")
    return [ModelVersion.model_validate(item) for item in raw]


def compute_similar_models(
    target: dict[str, Any],
    all_models: list[dict[str, Any]],
    *,
    limit: int = 3,
) -> list[str]:
    """Find similar/alternative model_ids using deterministic tag overlap."""
    target_cats = set(target.get("categories", []))
    target_caps = set(target.get("primary_capabilities", []))
    target_in = set(target.get("input_modalities", []))
    target_out = set(target.get("output_modalities", []))

    scored: list[tuple[float, str]] = []
    for candidate in all_models:
        cid = candidate["model_id"]
        if cid == target["model_id"]:
            continue

        cat_overlap = len(target_cats & set(candidate.get("categories", [])))
        cap_overlap = len(target_caps & set(candidate.get("primary_capabilities", [])))
        mod_overlap = len(target_in & set(candidate.get("input_modalities", []))) + len(
            target_out & set(candidate.get("output_modalities", []))
        )
        same_access = 0.5 if candidate.get("access_type") == target.get("access_type") else 0.0
        diff_dev = 0.75 if candidate.get("developer") != target.get("developer") else 0.0

        score = cat_overlap * 3.0 + cap_overlap * 1.5 + mod_overlap * 0.75 + same_access + diff_dev
        if score > 0:
            scored.append((score, cid))

    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    return [cid for _, cid in scored[:limit]]


def attach_similar_models(models: list[dict[str, Any]], *, limit: int = 3) -> list[dict[str, Any]]:
    """Return copies of model dicts annotated with `similar_model_ids`."""
    enriched: list[dict[str, Any]] = []
    for model in models:
        item = dict(model)
        item["similar_model_ids"] = compute_similar_models(model, models, limit=limit)
        enriched.append(item)
    return enriched


def sync_models_seed(
    seed_path: Path = DEFAULT_SEED_PATH,
    db_path: Path = DEFAULT_DB_PATH,
) -> tuple[int, int, int]:
    """Validate seed JSON and upsert into SQLite. Returns (inserted, updated, total)."""
    models = load_models_seed(seed_path)
    inserted, updated = save_models(models, db_path=db_path)
    return inserted, updated, count_models(db_path=db_path)


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate and sync the AI Model Directory seed.")
    parser.add_argument("--seed-path", type=Path, default=DEFAULT_SEED_PATH)
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--list", action="store_true", help="List stored models.")
    parser.add_argument("--country", type=str, default=None)
    parser.add_argument("--developer", type=str, default=None)
    parser.add_argument("--license-type", type=str, default=None)
    args = parser.parse_args()

    if not args.list:
        inserted, updated, total = sync_models_seed(args.seed_path, args.db_path)
        print(f"Synced models: inserted={inserted} updated={updated} total={total}")

    rows = list_models(
        args.db_path,
        country=args.country,
        developer=args.developer,
        license_type=args.license_type,
    )
    if args.list:
        print(f"Found {len(rows)} model(s):")
        for m in rows:
            print(
                f"- {m['name']} ({m['developer']}, {m['country']}) | "
                f"{m['license_name']} | {', '.join(m['categories'])}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
