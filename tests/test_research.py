"""Offline unit tests for the Phase 2 arXiv Research Library."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.research.arxiv_client import parse_arxiv_feed, split_arxiv_id
from src.storage import count_papers, save_papers, search_papers

FIXED_NOW = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)
LATER_NOW = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)

SAMPLE_ATOM_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/1706.03762v7</id>
    <updated>2023-08-02T00:41:18Z</updated>
    <published>2017-06-12T17:57:34Z</published>
    <title>Attention Is All You
      Need</title>
    <summary>We propose the Transformer, based solely on attention mechanisms.</summary>
    <author><name>Ashish Vaswani</name></author>
    <author><name>Noam Shazeer</name></author>
    <arxiv:doi>10.5555/example</arxiv:doi>
    <arxiv:journal_ref>NeurIPS 2017</arxiv:journal_ref>
    <link title="pdf" href="http://arxiv.org/pdf/1706.03762v7" rel="related" type="application/pdf"/>
    <arxiv:primary_category term="cs.CL"/>
    <category term="cs.CL"/>
    <category term="cs.LG"/>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/1706.03762v6</id>
    <title>Duplicate Base ID Entry</title>
    <summary>Should be skipped because base ID already seen.</summary>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/2612.99999v1</id>
    <title>   </title>
  </entry>
</feed>"""


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("http://arxiv.org/abs/1706.03762v7", ("1706.03762", "v7")),
        ("1706.03762", ("1706.03762", None)),
        ("http://arxiv.org/abs/cs/0101001v2", ("cs/0101001", "v2")),
    ],
)
def test_split_arxiv_id(raw: str, expected: tuple[str, str | None]) -> None:
    assert split_arxiv_id(raw) == expected


def test_parse_arxiv_feed_extracts_metadata_and_dedupes_base_id() -> None:
    papers, skipped_invalid = parse_arxiv_feed(
        SAMPLE_ATOM_XML,
        fetched_at=FIXED_NOW,
        foundational_ids={"1706.03762"},
    )
    assert len(papers) == 1
    assert skipped_invalid == 1

    paper = papers[0]
    assert paper.arxiv_id == "1706.03762"
    assert paper.version == "v7"
    assert paper.title == "Attention Is All You Need"
    assert paper.authors == ["Ashish Vaswani", "Noam Shazeer"]
    assert paper.categories == ["cs.CL", "cs.LG"]
    assert paper.primary_category == "cs.CL"
    assert paper.published_at == datetime(2017, 6, 12, 17, 57, 34, tzinfo=timezone.utc)
    assert paper.updated_at == datetime(2023, 8, 2, 0, 41, 18, tzinfo=timezone.utc)
    assert str(paper.abs_url) == "https://arxiv.org/abs/1706.03762"
    assert str(paper.pdf_url) == "https://arxiv.org/pdf/1706.03762v7"
    assert paper.doi == "10.5555/example"
    assert paper.journal_ref == "NeurIPS 2017"
    assert paper.publication_status == "preprint"
    assert paper.is_foundational is True


def test_parse_arxiv_feed_rejects_malformed_xml() -> None:
    with pytest.raises(ValueError, match="Malformed arXiv Atom XML"):
        parse_arxiv_feed(b"<feed><broken", fetched_at=FIXED_NOW)


def test_save_papers_idempotency_revision_update_and_foundational_preservation(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "research.db"
    papers, _ = parse_arxiv_feed(
        SAMPLE_ATOM_XML,
        fetched_at=FIXED_NOW,
        foundational_ids={"1706.03762"},
    )
    original = papers[0]

    assert save_papers([original], db_path=db_path) == (1, 0, 0)
    # Exact same version again -> already_seen
    assert save_papers([original.model_copy(update={"fetched_at": LATER_NOW})], db_path=db_path) == (
        0,
        0,
        1,
    )
    # Newer revision without foundational flag -> updates version, preserves foundational!
    revised = original.model_copy(
        update={
            "version": "v8",
            "updated_at": LATER_NOW,
            "fetched_at": LATER_NOW,
            "is_foundational": False,
        }
    )
    assert save_papers([revised], db_path=db_path) == (0, 1, 0)
    assert count_papers(db_path=db_path) == 1

    stored = search_papers(foundational_only=True, db_path=db_path)
    assert len(stored) == 1
    assert stored[0]["version"] == "v8"
    assert stored[0]["is_foundational"] is True
    assert stored[0]["fetched_at"] == FIXED_NOW.isoformat()
    assert stored[0]["last_seen_at"] == LATER_NOW.isoformat()


def test_search_papers_filters_safely(tmp_path: Path) -> None:
    db_path = tmp_path / "research.db"
    papers, _ = parse_arxiv_feed(
        SAMPLE_ATOM_XML,
        fetched_at=FIXED_NOW,
        foundational_ids={"1706.03762"},
    )
    save_papers(papers, db_path=db_path)

    assert len(search_papers(category="cs.CL", db_path=db_path)) == 1
    assert len(search_papers(category="cs.CV", db_path=db_path)) == 0
    assert len(search_papers(year=2017, db_path=db_path)) == 1
    assert len(search_papers(year=2025, db_path=db_path)) == 0
    assert len(search_papers(author="Shazeer", db_path=db_path)) == 1
    assert len(search_papers(query="Transformer", db_path=db_path)) == 1
    # Parameterized SQL safely handles quote characters.
    assert search_papers(query="' OR '1'='1", db_path=db_path) == []


def test_foundational_seed_list_has_20_unique_ids() -> None:
    from src.research.arxiv_client import FOUNDATIONAL_ARXIV_IDS

    assert len(FOUNDATIONAL_ARXIV_IDS) == 20
    assert len(set(FOUNDATIONAL_ARXIV_IDS)) == 20
