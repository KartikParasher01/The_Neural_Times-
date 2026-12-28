# The Neural Times

A source-first AI intelligence platform presented as a digital newspaper. This repository currently implements **Phase 1 (News)** and **Phase 2 (Research Library — arXiv API, 20 foundational papers, search/filter)** from [The_Neural_Times_Engineering_Roadmap_V2.md](The_Neural_Times_Engineering_Roadmap_V2.md), with **39 passing offline tests**.

## Project layout

```text
The_Neural_Times/
├── config/
│   └── sources.json            # 11 verified RSS feeds with enabled toggle
├── data/
│   ├── raw/                    # Local JSONL outputs (ignored by Git)
│   ├── processed/              # Preview Markdown editions (ignored by Git)
│   └── neural_times.db         # Shared local SQLite database (ignored by Git)
├── src/
│   ├── schemas.py              # Shared Pydantic contracts (SourceConfig, SourceDocument, ResearchPaper)
│   ├── storage.py              # Shared SQLite storage (news, pipeline_runs, usage_events, research_papers)
│   ├── main.py                 # News pipeline entrypoint (python -m src.main)
│   ├── news/                   # News desk (Phase 1)
│   │   ├── rss_collector.py    # Fetch, parse, normalize, dedupe, write JSONL
│   │   ├── tavily_client.py    # Capped Tavily search discovery (.env key)
│   │   └── edition_preview.py  # Newspaper-style Markdown preview (UTC -> IST)
│   └── research/               # Research library desk (Phase 2)
│       └── arxiv_client.py     # Official arXiv Atom API client + CLI search
├── tests/                      # Single test folder
│   ├── test_rss_collector.py
│   ├── test_storage.py
│   ├── test_edition_preview.py
│   ├── test_tavily_client.py
│   └── test_research.py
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
# Phase 1: Collect all enabled RSS feeds -> JSONL + SQLite (idempotent)
python -m src.main

# Phase 1: Build a diverse 10-story Markdown preview edition (IST dates)
python -m src.news.edition_preview --limit 10 --per-source 2

# Phase 1: Optional capped Tavily discovery (requires TAVILY_API_KEY in root .env)
python -m src.news.tavily_client --query "new AI model release" --max-queries 1 --max-results 5

# Phase 2: Seed 20 verified foundational papers + fetch 10 recent arXiv papers
python -m src.research.arxiv_client --seed-foundational --recent --max-results 10

# Phase 2: Search stored research papers (filters: --query, --category, --year, --author, --foundational-only)
python -m src.research.arxiv_client --search --category cs.CL --year 2023
python -m src.research.arxiv_client --search --foundational-only --limit 25

# Run all offline unit tests
python -m pytest -v
```

## Data & timestamp rules

- News uses deterministic SHA-256 `article_id` from `canonical_url`; Research uses stable base `arxiv_id` (separate from `version`) so revisions update instead of duplicating.
- All stored timestamps use **UTC**; `src/news/edition_preview.py` converts to **IST (UTC+05:30)** for display. Unknown publication dates stay `null`.
- arXiv manuscripts default to `publication_status="preprint"` until bibliographic/human review.
- Empty feeds (e.g., arXiv RSS on weekends) succeed with `0` items; one failing source does not stop the others.
