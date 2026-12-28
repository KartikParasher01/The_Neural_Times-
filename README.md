# The Neural Times

A source-first AI intelligence platform presented as a digital newspaper. This repository currently completes **Phase 1** from [The_Neural_Times_Engineering_Roadmap_V2.md](The_Neural_Times_Engineering_Roadmap_V2.md): 11 verified RSS feeds, Pydantic validation, deterministic URL deduplication, local SQLite storage with idempotent upserts, capped Tavily discovery with `usage_events` credit tracking, a Markdown preview edition builder, and 31 offline unit tests.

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
│   ├── schemas.py              # Shared Pydantic data contracts
│   ├── storage.py              # Shared SQLite storage & usage_events telemetry
│   ├── main.py                 # CLI entrypoint (python -m src.main)
│   └── news/                   # News desk (Phase 1)
│       ├── rss_collector.py    # Fetch, parse, normalize, dedupe, write JSONL
│       ├── tavily_client.py    # Capped Tavily search discovery (.env key)
│       └── edition_preview.py  # Newspaper-style Markdown preview (UTC -> IST)
├── tests/                      # Single test folder
│   ├── test_rss_collector.py
│   ├── test_storage.py
│   ├── test_edition_preview.py
│   └── test_tavily_client.py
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
python -m src.news.edition_preview --limit 10 --per-source 2

# Optional capped Tavily discovery (requires TAVILY_API_KEY in root .env)
python -m src.news.tavily_client --query "new AI model release" --max-queries 1 --max-results 5

# Run offline unit tests
python -m pytest -v
```

## Storage & timestamp rules

- `article_id`: deterministic SHA-256 hex digest of `canonical_url` (primary key in SQLite)
- `source_url` / `canonical_url`: original entry link vs. normalized identity URL
- `published_at`: UTC ISO-8601 source publication timestamp, or `null` if unavailable (never replaced with `fetched_at`)
- `fetched_at` / `last_seen_at`: first-seen vs. latest-seen UTC retrieval timestamps
- All stored timestamps use **UTC**; `src/news/edition_preview.py` converts to **IST (UTC+05:30)** for display.
- Empty feeds (e.g., arXiv on weekends) succeed with `0` items; one failing source does not stop the others.
