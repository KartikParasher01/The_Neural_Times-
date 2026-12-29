"""Free public Hugging Face Hub API importer for open-weight models (Phase 4).

Enriches exact 1-to-1 open-weight records in SQLite with real repository ID,
commit SHA, license tag, pipeline_tag, downloads/likes note, and last_verified date.
Marks enriched records as `data_status="partial"` because unverified API pricing,
inference speeds, and benchmark cohorts remain None/N/A (never invented).
"""

from __future__ import annotations

import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from src.schemas import ModelReleaseEvent, ModelVersion
from src.storage import DEFAULT_DB_PATH, list_models, save_models

logger = logging.getLogger(__name__)

HF_API_BASE = "https://huggingface.co/api/models"
USER_AGENT = "TheNeuralTimes/0.1 (Hugging Face metadata importer; local-dev)"
DEFAULT_TIMEOUT_SECONDS = 15

# Exact 1-to-1 mappings only (never map a vague family entry to an arbitrary checkpoint).
HF_MODEL_MAPPINGS: dict[str, str] = {
    "deepseek-r1-open": "deepseek-ai/DeepSeek-R1",
    "meta-llama-3-1-8b": "meta-llama/Llama-3.1-8B-Instruct",
    "stability-sdxl-open": "stabilityai/stable-diffusion-xl-base-1.0",
    "openai-whisper-large-v3": "openai/whisper-large-v3",
    "baai-bge-small-en": "BAAI/bge-small-en-v1.5",
    "baai-bge-reranker-v2-m3": "BAAI/bge-reranker-v2-m3",
}

PERMISSIVE_LICENSES = frozenset(
    {"mit", "apache-2.0", "bsd", "bsd-2-clause", "bsd-3-clause", "isc", "mpl-2.0"}
)


def extract_hf_license(hf_data: dict[str, Any]) -> tuple[str | None, str]:
    """Extract (license_name, license_type) from HF cardData or tags."""
    raw_license: str | None = None
    card_data = hf_data.get("cardData")
    if isinstance(card_data, dict):
        lic = card_data.get("license")
        if isinstance(lic, str) and lic.strip():
            raw_license = lic.strip()

    if not raw_license:
        for tag in hf_data.get("tags", []) or []:
            if isinstance(tag, str) and tag.startswith("license:"):
                candidate = tag.split("license:", 1)[1].strip()
                if candidate:
                    raw_license = candidate
                    break

    if not raw_license:
        return None, "unknown"

    lower = raw_license.lower()
    if lower in PERMISSIVE_LICENSES:
        return raw_license, "permissive"
    if lower == "unknown":
        return raw_license, "unknown"
    return raw_license, "restrictive"


def apply_hf_metadata(
    model_dict: dict[str, Any],
    hf_data: dict[str, Any],
    *,
    repo_id: str,
    verified_date: str,
) -> ModelVersion:
    """Merge live Hugging Face metadata into a validated ModelVersion (pure)."""
    data = dict(model_dict)
    # Remove computed export fields if present before strict Pydantic validation.
    data.pop("similar_model_ids", None)

    license_name, license_type = extract_hf_license(hf_data)
    if license_name:
        data["license_name"] = license_name
        data["license_type"] = license_type

    sha = hf_data.get("sha")
    short_sha = sha[:7] if isinstance(sha, str) and len(sha) >= 7 else None
    data["version"] = f"{repo_id} ({short_sha})" if short_sha else repo_id
    data["model_card_url"] = f"https://huggingface.co/{repo_id}"
    data["source_url"] = f"{HF_API_BASE}/{repo_id}"
    data["last_verified"] = verified_date
    data["data_status"] = "partial"

    last_modified = hf_data.get("lastModified")
    mod_date = last_modified[:10] if isinstance(last_modified, str) and len(last_modified) >= 10 else verified_date
    downloads = hf_data.get("downloads")
    likes = hf_data.get("likes")
    pipeline_tag = hf_data.get("pipeline_tag")

    note_parts = ["Synced from Hugging Face Hub API"]
    if isinstance(pipeline_tag, str) and pipeline_tag.strip():
        note_parts.append(f"task={pipeline_tag.strip()}")
    if isinstance(downloads, int):
        note_parts.append(f"downloads={downloads:,}")
    if isinstance(likes, int):
        note_parts.append(f"likes={likes:,}")
    note = " | ".join(note_parts)

    history = [
        ev
        for ev in (data.get("release_history") or [])
        if isinstance(ev, dict) and ev.get("version") != data["version"]
    ]
    history.insert(
        0,
        ModelReleaseEvent(date=mod_date, version=data["version"], note=note).model_dump(),
    )
    data["release_history"] = history

    return ModelVersion.model_validate(data)


def fetch_hf_model(repo_id: str, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> dict[str, Any]:
    """Fetch public model metadata from the Hugging Face Hub API."""
    response = requests.get(
        f"{HF_API_BASE}/{repo_id}",
        headers={"User-Agent": USER_AGENT},
        timeout=timeout,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError(f"Unexpected Hugging Face response for {repo_id}")
    return payload


def enrich_models_from_hf(
    *,
    db_path: Path = DEFAULT_DB_PATH,
    mappings: dict[str, str] = HF_MODEL_MAPPINGS,
    verified_date: str | None = None,
) -> tuple[int, int]:
    """Fetch live HF metadata for mapped models and upsert into SQLite.

    Isolates per-model network errors so one failure does not block the rest.
    Returns (updated_count, failed_count).
    """
    check_date = verified_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    current_by_id = {m["model_id"]: m for m in list_models(db_path=db_path)}

    enriched: list[ModelVersion] = []
    failed = 0

    for model_id, repo_id in mappings.items():
        existing = current_by_id.get(model_id)
        if existing is None:
            logger.warning("event=hf_skip model_id=%s reason=not_in_db", model_id)
            continue
        try:
            hf_data = fetch_hf_model(repo_id)
            updated = apply_hf_metadata(
                existing,
                hf_data,
                repo_id=repo_id,
                verified_date=check_date,
            )
            enriched.append(updated)
            logger.info(
                "event=hf_model_synced model_id=%s repo=%s license=%s type=%s status=%s",
                model_id,
                repo_id,
                updated.license_name,
                updated.license_type,
                updated.data_status,
            )
        except (requests.RequestException, ValueError) as exc:
            failed += 1
            logger.error(
                "event=hf_model_failed model_id=%s repo=%s error=%r",
                model_id,
                repo_id,
                type(exc).__name__,
            )

    if enriched:
        save_models(enriched, db_path=db_path)

    logger.info(
        "event=hf_sync_complete updated=%d failed=%d",
        len(enriched),
        failed,
    )
    return len(enriched), failed


def _configure_logging() -> None:
    logging.Formatter.converter = time.gmtime
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)sZ level=%(levelname)s logger=%(name)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        stream=sys.stdout,
    )


def main() -> int:
    _configure_logging()
    updated, failed = enrich_models_from_hf()
    return 0 if updated > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
