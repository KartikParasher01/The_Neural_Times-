"""Official arXiv API connector for the evergreen Research Library (Phase 2).

Uses Python's built-in xml.etree.ElementTree + requests (zero extra packages).
Respects arXiv API guidelines: polite User-Agent, bounded timeout, and a
3-second pause between consecutive API calls.
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

import requests
from pydantic import ValidationError

from src.schemas import ResearchPaper
from src.storage import DEFAULT_DB_PATH, count_papers, save_papers, search_papers

logger = logging.getLogger(__name__)

ARXIV_API_URL = "https://export.arxiv.org/api/query"
USER_AGENT = "TheNeuralTimes/0.1 (arXiv API research library; local-dev)"
DEFAULT_TIMEOUT_SECONDS = 20
DEFAULT_REQUEST_DELAY_SECONDS = 3.0
DEFAULT_CATEGORIES = ("cs.AI", "cs.LG", "cs.CL")

ATOM_NS = "http://www.w3.org/2005/Atom"
ARXIV_NS = "http://arxiv.org/schemas/atom"
NS = {"atom": ATOM_NS, "arxiv": ARXIV_NS}

# Starter seed list of 20 foundational AI papers (fetched live from arXiv API).
FOUNDATIONAL_ARXIV_IDS = (
    "1512.03385",  # ResNet
    "1706.03762",  # Attention Is All You Need (Transformer)
    "1810.04805",  # BERT
    "2005.11401",  # Retrieval-Augmented Generation (RAG)
    "2005.14165",  # GPT-3
    "2006.11239",  # DDPM (Diffusion Models)
    "2010.11929",  # ViT (Vision Transformer)
    "2103.00020",  # CLIP
    "2106.09685",  # LoRA
    "2112.10752",  # Latent Diffusion Models (Stable Diffusion)
    "2201.11903",  # Chain-of-Thought Prompting (CoT)
    "2203.02155",  # InstructGPT
    "2205.14135",  # FlashAttention
    "2210.03629",  # ReAct
    "2302.13971",  # LLaMA
    "2305.14314",  # QLoRA
    "2305.18290",  # DPO (Direct Preference Optimization)
    "2310.06770",  # SWE-bench
    "2401.04088",  # Mixtral of Experts
    "2501.12948",  # DeepSeek-R1
)

_ID_VERSION_RE = re.compile(r"^(?P<base>.+?)(?P<version>v\d+)?$")


def split_arxiv_id(raw_id_or_url: str) -> tuple[str, str | None]:
    """Split an arXiv ID or abs URL into (base_id, version).

    Example: 'http://arxiv.org/abs/1706.03762v7' -> ('1706.03762', 'v7').
    """
    cleaned = raw_id_or_url.strip()
    if "/abs/" in cleaned:
        cleaned = cleaned.split("/abs/", 1)[1]
    cleaned = cleaned.strip("/")
    if not cleaned:
        raise ValueError("arXiv ID must not be empty")

    match = _ID_VERSION_RE.match(cleaned)
    if not match:
        raise ValueError(f"Unrecognized arXiv ID: {raw_id_or_url!r}")
    return match.group("base"), match.group("version")


def parse_arxiv_timestamp(raw: str | None) -> datetime | None:
    """Parse an ISO-8601 arXiv Atom timestamp to UTC, or return None."""
    if not raw or not raw.strip():
        return None
    candidate = raw.strip()
    # Python 3.10's fromisoformat does not accept a trailing 'Z'.
    iso_candidate = candidate[:-1] + "+00:00" if candidate.endswith("Z") else candidate
    try:
        dt = datetime.fromisoformat(iso_candidate)
    except ValueError:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt.astimezone(timezone.utc)


def _collapse_text(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = " ".join(raw.split())
    return cleaned or None


def _to_https(url: str) -> str:
    return "https://" + url[len("http://") :] if url.startswith("http://") else url


def parse_arxiv_feed(
    xml_bytes: bytes,
    *,
    fetched_at: datetime,
    foundational_ids: set[str] | None = None,
) -> tuple[list[ResearchPaper], int]:
    """Parse arXiv Atom XML into validated ResearchPapers (pure, offline).

    Returns (papers, skipped_invalid). Deduplicates by base arxiv_id.
    """
    if fetched_at.tzinfo is None or fetched_at.utcoffset() is None:
        raise ValueError("fetched_at must be timezone-aware")
    fetched_utc = fetched_at.astimezone(timezone.utc)
    foundational = foundational_ids or set()

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ValueError(f"Malformed arXiv Atom XML: {exc}") from exc

    papers: list[ResearchPaper] = []
    seen_ids: set[str] = set()
    skipped_invalid = 0

    for entry in root.findall("atom:entry", NS):
        id_text = _collapse_text(entry.findtext("atom:id", default=None, namespaces=NS))
        if not id_text:
            skipped_invalid += 1
            continue

        try:
            base_id, version = split_arxiv_id(id_text)
        except ValueError:
            skipped_invalid += 1
            continue

        if base_id in seen_ids:
            continue

        title = _collapse_text(entry.findtext("atom:title", default=None, namespaces=NS))
        if not title:
            skipped_invalid += 1
            continue

        abstract = _collapse_text(
            entry.findtext("atom:summary", default=None, namespaces=NS)
        )
        authors = [
            name
            for author_el in entry.findall("atom:author", NS)
            if (name := _collapse_text(author_el.findtext("atom:name", default=None, namespaces=NS)))
        ]
        categories = [
            term.strip()
            for cat_el in entry.findall("atom:category", NS)
            if (term := cat_el.attrib.get("term", "")).strip()
        ]
        primary_el = entry.find("arxiv:primary_category", NS)
        primary_category = (
            primary_el.attrib.get("term", "").strip() or None
            if primary_el is not None
            else (categories[0] if categories else None)
        )

        published_at = parse_arxiv_timestamp(
            entry.findtext("atom:published", default=None, namespaces=NS)
        )
        updated_at = parse_arxiv_timestamp(
            entry.findtext("atom:updated", default=None, namespaces=NS)
        )
        doi = _collapse_text(entry.findtext("arxiv:doi", default=None, namespaces=NS))
        journal_ref = _collapse_text(
            entry.findtext("arxiv:journal_ref", default=None, namespaces=NS)
        )

        pdf_url: str | None = None
        for link_el in entry.findall("atom:link", NS):
            if link_el.attrib.get("title") == "pdf":
                href = link_el.attrib.get("href", "").strip()
                if href:
                    pdf_url = _to_https(href)
                    break

        abs_url = f"https://arxiv.org/abs/{base_id}"

        try:
            paper = ResearchPaper(
                arxiv_id=base_id,
                version=version,
                title=title,
                abstract=abstract,
                authors=authors,
                categories=categories,
                primary_category=primary_category,
                published_at=published_at,
                updated_at=updated_at,
                fetched_at=fetched_utc,
                abs_url=abs_url,
                pdf_url=pdf_url,
                doi=doi,
                journal_ref=journal_ref,
                publication_status="preprint",
                is_foundational=base_id in foundational,
            )
        except ValidationError:
            skipped_invalid += 1
            continue

        seen_ids.add(paper.arxiv_id)
        papers.append(paper)

    return papers, skipped_invalid


def fetch_arxiv_xml(
    params: dict[str, str | int],
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> bytes:
    """Query the official arXiv Atom API with a polite User-Agent."""
    response = requests.get(
        ARXIV_API_URL,
        params=params,
        headers={"User-Agent": USER_AGENT},
        timeout=timeout,
    )
    response.raise_for_status()
    return response.content


def fetch_papers_by_ids(
    arxiv_ids: list[str] | tuple[str, ...],
    *,
    foundational_ids: set[str] | None = None,
    fetched_at: datetime | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[list[ResearchPaper], int]:
    """Fetch a batch of papers by arXiv ID using a single API call."""
    if not arxiv_ids:
        return [], 0
    run_time = fetched_at or datetime.now(timezone.utc)
    xml_bytes = fetch_arxiv_xml(
        {"id_list": ",".join(arxiv_ids), "max_results": len(arxiv_ids)},
        timeout=timeout,
    )
    return parse_arxiv_feed(
        xml_bytes,
        fetched_at=run_time,
        foundational_ids=foundational_ids,
    )


def fetch_recent_papers(
    categories: tuple[str, ...] = DEFAULT_CATEGORIES,
    *,
    max_results: int = 10,
    fetched_at: datetime | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[list[ResearchPaper], int]:
    """Fetch the most recently submitted papers across selected arXiv categories."""
    if max_results <= 0:
        raise ValueError("max_results must be positive")
    run_time = fetched_at or datetime.now(timezone.utc)
    search_query = " OR ".join(f"cat:{cat}" for cat in categories)
    xml_bytes = fetch_arxiv_xml(
        {
            "search_query": search_query,
            "sortBy": "submittedDate",
            "sortOrder": "descending",
            "max_results": max_results,
        },
        timeout=timeout,
    )
    return parse_arxiv_feed(xml_bytes, fetched_at=run_time)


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
        description="Fetch foundational or recent papers from the official arXiv API."
    )
    parser.add_argument(
        "--seed-foundational",
        action="store_true",
        help="Fetch starter foundational AI papers (Transformer, BERT, RAG, LoRA, etc.).",
    )
    parser.add_argument(
        "--recent",
        action="store_true",
        help="Fetch recent papers from cs.AI, cs.LG, and cs.CL.",
    )
    parser.add_argument(
        "--max-results",
        type=int,
        default=10,
        help="Max recent papers to fetch (default: 10).",
    )
    parser.add_argument(
        "--search",
        action="store_true",
        help="Search stored papers in SQLite (combine with --query/--category/--year/--author).",
    )
    parser.add_argument("--query", type=str, default=None, help="Keyword filter for --search.")
    parser.add_argument("--category", type=str, default=None, help="arXiv category filter (e.g. cs.CL).")
    parser.add_argument("--year", type=int, default=None, help="Publication year filter (e.g. 2023).")
    parser.add_argument("--author", type=str, default=None, help="Author name filter for --search.")
    parser.add_argument(
        "--foundational-only",
        action="store_true",
        help="Show only foundational papers when using --search.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Max results to display with --search (default: 20).",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite database path (default: data/neural_times.db).",
    )
    args = parser.parse_args()

    if not args.seed_foundational and not args.recent and not args.search:
        parser.error("Choose at least one of --seed-foundational, --recent, or --search.")

    if args.search and not (args.seed_foundational or args.recent):
        matches = search_papers(
            category=args.category,
            year=args.year,
            author=args.author,
            query=args.query,
            foundational_only=args.foundational_only,
            limit=args.limit,
            db_path=args.db_path,
        )
        print(f"Found {len(matches)} paper(s):")
        for paper in matches:
            year_text = paper["published_at"][:4] if paper["published_at"] else "N/A"
            tag = " [foundational]" if paper["is_foundational"] else ""
            ver = paper["version"] or ""
            print(
                f"- {paper['arxiv_id']}{ver} ({year_text}, {paper['primary_category']})"
                f"{tag}: {paper['title']}"
            )
            print(f"  {paper['abs_url']}")
        return 0

    _configure_logging()
    all_papers: list[ResearchPaper] = []
    total_invalid = 0
    did_call = False

    if args.seed_foundational:
        try:
            papers, invalid = fetch_papers_by_ids(
                FOUNDATIONAL_ARXIV_IDS,
                foundational_ids=set(FOUNDATIONAL_ARXIV_IDS),
            )
            all_papers.extend(papers)
            total_invalid += invalid
            did_call = True
            logger.info(
                "event=arxiv_seed_done valid=%d invalid=%d",
                len(papers),
                invalid,
            )
        except (requests.RequestException, ValueError) as exc:
            logger.error("event=arxiv_seed_failed error=%r", str(exc))
            return 1

    if args.recent:
        if did_call:
            time.sleep(DEFAULT_REQUEST_DELAY_SECONDS)
        try:
            papers, invalid = fetch_recent_papers(max_results=args.max_results)
            all_papers.extend(papers)
            total_invalid += invalid
            logger.info(
                "event=arxiv_recent_done valid=%d invalid=%d",
                len(papers),
                invalid,
            )
        except (requests.RequestException, ValueError) as exc:
            logger.error("event=arxiv_recent_failed error=%r", str(exc))
            return 1

    inserted_new, updated_revision, already_seen = save_papers(
        all_papers,
        db_path=args.db_path,
    )
    total_in_db = count_papers(db_path=args.db_path)

    logger.info(
        "event=arxiv_complete inserted_new=%d updated_revision=%d "
        "already_seen=%d invalid=%d total_papers=%d",
        inserted_new,
        updated_revision,
        already_seen,
        total_invalid,
        total_in_db,
    )

    if args.search:
        matches = search_papers(
            category=args.category,
            year=args.year,
            author=args.author,
            query=args.query,
            foundational_only=args.foundational_only,
            limit=args.limit,
            db_path=args.db_path,
        )
        print(f"Found {len(matches)} paper(s):")
        for paper in matches:
            year_text = paper["published_at"][:4] if paper["published_at"] else "N/A"
            tag = " [foundational]" if paper["is_foundational"] else ""
            ver = paper["version"] or ""
            print(
                f"- {paper['arxiv_id']}{ver} ({year_text}, {paper['primary_category']})"
                f"{tag}: {paper['title']}"
            )
            print(f"  {paper['abs_url']}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
