# The Neural Times

A source-first AI intelligence platform presented as a digital newspaper. This repository currently implements **Phase 1** from [The_Neural_Times_Engineering_Roadmap_V2.md](The_Neural_Times_Engineering_Roadmap_V2.md): a free, minimal RSS ingestion pipeline with 11 verified feeds, Pydantic validation, deterministic URL deduplication, local SQLite storage with idempotent upserts, run metrics, offline unit tests, and a Markdown preview edition builder.

No API keys, paid services, LLMs, scheduler, or frontend are required at this stage.

## Project layout

```text
The_Neural_Times/
├── config/
│   └── sources.json            # 11 verified RSS feeds with enabled toggle
├── data/
│   ├── raw/                    # Local JSONL outputs (ignored by Git)
│   ├── processed/              # Preview Markdown editions (ignored by Git)
│   └── neural_times.db         # Local SQLite database (ignored by Git)
├── src/
│   ├── schemas.py              # Pydantic data contracts (SourceConfig, SourceDocument)
│   ├── rss_collector.py        # Fetch, parse, normalize, validate, deduplicate, write JSONL
│   ├── storage.py              # SQLite schema, idempotent upserts, pipeline_runs metrics
│   ├── edition_preview.py      # Newspaper-style Markdown preview builder (UTC -> IST)
│   └── main.py                 # CLI entrypoint (python -m src.main)
├── tests/
│   ├── test_rss_collector.py   # Offline RSS/schema unit tests
│   ├── test_storage.py         # Offline SQLite unit tests
│   └── test_edition_preview.py # Offline preview edition tests
├── requirements.txt
├── .env.example
└── .gitignore
```

## Setup (Windows PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

On macOS/Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Run & Test

```powershell
# Collect all enabled RSS feeds -> JSONL + SQLite (idempotent across reruns)
python -m src.main

# Build a diverse 10-story Markdown preview edition (max 2 per source, IST dates)
python -m src.edition_preview --limit 10 --per-source 2

# Run offline unit tests
python -m pytest -v
```

## Verified Phase 1 RSS sources (`config/sources.json`)

OpenAI, Google DeepMind, Google AI Blog, Hugging Face Blog, NVIDIA Blog, arXiv cs.AI, arXiv cs.LG, arXiv cs.CL, MIT Tech Review AI, TechCrunch AI, and The Verge AI. Each entry has `"enabled": true` so you can pause a source without removing its URL.

## Storage & timestamp rules

- `article_id`: deterministic SHA-256 hex digest of `canonical_url` (primary key in SQLite)
- `source_url` / `canonical_url`: original entry link vs. normalized identity URL
- `published_at`: UTC ISO-8601 source publication timestamp, or `null` if unavailable (never replaced with `fetched_at`)
- `fetched_at` / `last_seen_at`: first-seen vs. latest-seen UTC retrieval timestamps
- All stored timestamps use **UTC**; `src/edition_preview.py` converts to **IST (UTC+05:30)** for display.
- Empty feeds (e.g., arXiv on weekends) succeed with `0` items; one failing source does not stop the others.
