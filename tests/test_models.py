"""Offline unit tests for the redesigned Phase 4 AI Model Directory."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from unittest.mock import patch

import requests

from src.export_site import export_site
from src.models.catalog import attach_similar_models, load_models_seed, sync_models_seed
from src.models.hf_client import apply_hf_metadata, enrich_models_from_hf, extract_hf_license
from src.storage import count_models, list_models

T_NOW = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)

EXPECTED_CATEGORIES = {
    "General-purpose LLMs",
    "Reasoning",
    "Coding",
    "Multimodal",
    "Image generation",
    "Video generation",
    "Audio and speech",
    "Embeddings",
    "Rerankers",
}


def test_models_seed_validates_and_covers_all_9_categories() -> None:
    models = load_models_seed()
    assert len(models) == 20
    assert len({m.model_id for m in models}) == 20
    assert len({m.slug for m in models}) == 20

    covered_cats = {cat for m in models for cat in m.categories}
    assert covered_cats == EXPECTED_CATEGORIES

    countries = {m.country for m in models}
    assert {"USA", "China", "France", "Canada", "Germany"}.issubset(countries)
    assert all(m.data_status == "sample" for m in models)


def test_sync_models_seed_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "models.db"
    assert sync_models_seed(db_path=db_path) == (20, 0, 20)
    assert sync_models_seed(db_path=db_path) == (0, 20, 20)
    assert count_models(db_path=db_path) == 20


def test_list_models_supports_independent_filters(tmp_path: Path) -> None:
    db_path = tmp_path / "models.db"
    sync_models_seed(db_path=db_path)

    china_permissive = list_models(
        db_path=db_path,
        country="China",
        license_type="permissive",
    )
    names = {m["name"] for m in china_permissive}
    assert "DeepSeek-R1" in names
    assert "BGE Small EN v1.5" in names

    free_local = list_models(db_path=db_path, api_pricing_tier="free")
    assert len(free_local) >= 2

    large_ctx = list_models(db_path=db_path, min_context=100000)
    assert all((m["context_window"] or 0) >= 100000 for m in large_ctx)

    # Parameterized SQL safely handles quote characters.
    assert list_models(db_path=db_path, query="' OR '1'='1") == []


def test_attach_similar_models_never_includes_self(tmp_path: Path) -> None:
    db_path = tmp_path / "models.db"
    sync_models_seed(db_path=db_path)
    enriched = attach_similar_models(list_models(db_path=db_path), limit=3)

    for m in enriched:
        sim = m["similar_model_ids"]
        assert m["model_id"] not in sim
        assert len(sim) <= 3


def test_export_site_includes_models_with_similar_links(tmp_path: Path) -> None:
    db_path = tmp_path / "site.db"
    sync_models_seed(db_path=db_path)

    json_path, _ = export_site(db_path=db_path, site_dir=tmp_path / "site", generated_at=T_NOW)
    payload = json.loads(json_path.read_text(encoding="utf-8"))

    assert payload["stats"]["models_total"] == 20
    assert payload["stats"]["models_sample_count"] == 20
    assert len(payload["models"]) == 20
    assert "similar_model_ids" in payload["models"][0]


def test_extract_hf_license_maps_permissive_and_restrictive() -> None:
    assert extract_hf_license({"cardData": {"license": "mit"}}) == ("mit", "permissive")
    assert extract_hf_license({"tags": ["license:apache-2.0"]}) == ("apache-2.0", "permissive")
    assert extract_hf_license({"cardData": {"license": "llama3.1"}}) == ("llama3.1", "restrictive")
    assert extract_hf_license({"tags": []}) == (None, "unknown")


def test_apply_hf_metadata_updates_sha_license_and_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "hf.db"
    sync_models_seed(db_path=db_path)
    target = next(m for m in list_models(db_path=db_path) if m["model_id"] == "deepseek-r1-open")

    fake_hf = {
        "sha": "abcdef1234567890",
        "lastModified": "2025-05-28T10:00:00.000Z",
        "cardData": {"license": "mit"},
        "pipeline_tag": "text-generation",
        "downloads": 123456,
        "likes": 9876,
    }
    once = apply_hf_metadata(
        target,
        fake_hf,
        repo_id="deepseek-ai/DeepSeek-R1",
        verified_date="2026-12-29",
    )
    assert once.version == "deepseek-ai/DeepSeek-R1 (abcdef1)"
    assert once.license_name == "mit"
    assert once.license_type == "permissive"
    assert once.data_status == "partial"
    assert once.last_verified == "2026-12-29"
    assert str(once.source_url) == "https://huggingface.co/api/models/deepseek-ai/DeepSeek-R1"

    # Re-applying the exact same SHA does not duplicate release_history rows.
    twice = apply_hf_metadata(
        once.model_dump(mode="json"),
        fake_hf,
        repo_id="deepseek-ai/DeepSeek-R1",
        verified_date="2026-12-29",
    )
    assert len(twice.release_history) == len(once.release_history)


def test_enrich_models_from_hf_isolates_failures(tmp_path: Path) -> None:
    db_path = tmp_path / "hf_iso.db"
    sync_models_seed(db_path=db_path)

    def fake_fetch(repo_id: str, timeout: int = 15):
        if "DeepSeek" in repo_id:
            raise requests.HTTPError("429 Too Many Requests")
        return {
            "sha": "1234567890abcdef",
            "cardData": {"license": "apache-2.0"},
            "downloads": 5000,
            "likes": 250,
        }

    with patch("src.models.hf_client.fetch_hf_model", side_effect=fake_fetch):
        updated, failed = enrich_models_from_hf(
            db_path=db_path,
            mappings={
                "deepseek-r1-open": "deepseek-ai/DeepSeek-R1",
                "baai-bge-small-en": "BAAI/bge-small-en-v1.5",
            },
            verified_date="2026-12-29",
        )

    assert updated == 1
    assert failed == 1
    bge = next(m for m in list_models(db_path=db_path) if m["model_id"] == "baai-bge-small-en")
    assert bge["data_status"] == "partial"
