# The Neural Times

A source-first AI intelligence platform presented as a digital newspaper. This repository currently implements **Phase 1 (News)**, **Phase 2 (Research Library — 20 foundational + recent arXiv papers)**, **Phase 3 (GitHub Developer Discovery — snapshots & top-20 ranking)**, and an **early local broadsheet site preview** (`Today`, `Research`, and `Developers` tabs) reading real SQLite data.

## Project layout

```text
The_Neural_Times/
├── config/
│   └── sources.json            # 11 verified RSS feeds with enabled toggle
├── data/
│   ├── raw/                    # Local JSONL outputs (ignored by Git)
│   ├── processed/              # Preview Markdown editions (ignored by Git)
│   └── neural_times.db         # Shared local SQLite database (ignored by Git)
├── site/                       # Local static broadsheet preview (zero npm)
│   ├── index.html
│   ├── styles.css
│   └── app.js                  # data.json / data.js are generated & ignored
├── src/
│   ├── schemas.py              # Shared Pydantic contracts
│   ├── storage.py              # Shared SQLite storage & usage_events telemetry
│   ├── export_site.py          # Static read-model exporter -> site/data.json & data.js
│   ├── main.py                 # News pipeline entrypoint
│   ├── news/                   # Phase 1: News desk
│   │   ├── rss_collector.py
│   │   ├── tavily_client.py
│   │   └── edition_preview.py
│   ├── research/               # Phase 2: Research library
│   │   └── arxiv_client.py
│   └── developers/             # Phase 3: GitHub discovery
│       └── github_client.py
├── tests/                      # Single test folder
│   ├── test_rss_collector.py
│   ├── test_storage.py
│   ├── test_edition_preview.py
│   ├── test_tavily_client.py
│   ├── test_research.py
│   ├── test_developers.py
│   └── test_export_site.py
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

## Run & Test

```powershell
# Phase 1: Collect all enabled RSS feeds -> JSONL + SQLite
python -m src.main

# Phase 2: Seed 20 verified foundational papers + fetch 10 recent arXiv papers
python -m src.research.arxiv_client --seed-foundational --recent --max-results 10
python -m src.research.arxiv_client --search --foundational-only --limit 25

# Phase 3: Snapshot AI repos from GitHub REST API and print top 20
python -m src.developers.github_client --per-page 10

# Export real SQLite data to site/data.json & site/data.js and serve locally
python -m src.export_site
python -m http.server 8000 --bind 127.0.0.1 --directory site

# Run all offline unit tests
python -m pytest -v
```
