# The Neural Times

A source-first AI intelligence platform presented as a digital newspaper. This repository currently implements **Phase 1, Day 1** from [The_Neural_Times_Engineering_Roadmap_V2.md](The_Neural_Times_Engineering_Roadmap_V2.md): a free, minimal RSS ingestion pipeline with Pydantic validation, deterministic URL deduplication, structured UTC logs, JSONL output, and offline unit tests.

No API keys, paid services, LLMs, database, scheduler, or frontend are required at this stage.

## Project layout

```text
The_Neural_Times/
├── config/
│   └── sources.json          # Starter RSS registry (OpenAI, arXiv)
├── data/
│   └── raw/                  # Local JSONL outputs (ignored by Git)
├── src/
│   ├── schemas.py            # Pydantic data contracts (SourceConfig, SourceDocument)
│   ├── rss_collector.py      # Fetch, parse, normalize, validate, deduplicate, write JSONL
│   └── main.py               # CLI entrypoint (python -m src.main)
├── tests/
│   └── test_rss_collector.py # 15 offline unit tests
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
# Run the RSS collector from the project root
python -m src.main

# Run offline unit tests
python -m pytest -v
```

## Output format (`data/raw/rss_run_<timestamp>.jsonl`)

Each line is a validated UTF-8 JSON object matching `SourceDocument` in `src/schemas.py`:

- `article_id`: deterministic SHA-256 hex digest of `canonical_url`
- `title`: non-empty cleaned headline
- `summary`: feed-supplied excerpt/abstract (HTML stripped), or `null` (not an LLM summary)
- `source_url` / `canonical_url`: original entry link vs. normalized identity URL
- `published_at`: UTC ISO-8601 source publication timestamp, or `null` if unavailable (never replaced with `fetched_at`)
- `fetched_at`: UTC ISO-8601 retrieval timestamp
- `author` / `external_id`: optional provider metadata, or `null`

## Notes

- Empty feeds (e.g., arXiv on weekends) succeed with `0` items.
- One failing or malformed source does not stop other sources from running.
