"""Deterministic event clustering & multi-signal editorial ranking (Milestone 2, ₹0).

Uses pure Python stdlib TF-IDF cosine similarity + UK/US spelling normalization
to group articles covering the same news event into a single story while
retaining all supporting source links. Zero paid APIs or external ML packages.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from", "has",
        "have", "how", "in", "into", "is", "it", "its", "new", "not", "of", "on", "or",
        "out", "over", "says", "said", "that", "the", "their", "this", "to", "up",
        "was", "what", "when", "who", "why", "will", "with", "you", "your", "after",
        "about", "more", "just", "now", "one", "can", "all", "than", "also", "been",
        "being", "they", "them", "could", "would", "should", "may", "might", "no",
        "yes", "her", "his", "our", "we", "he", "she", "ai", "artificial", "intelligence",
        "news", "today", "report", "reports", "announces", "announced", "announcing",
        "launches", "launched", "launch", "releases", "released", "release", "says",
        "amid", "over", "under", "first", "latest", "here", "there", "some", "many",
        "make", "makes", "made", "take", "takes", "get", "gets", "got", "going",
    }
)

_SPELLING_MAP = {
    "apologises": "apologizes",
    "apologise": "apologize",
    "apologised": "apologized",
    "centre": "center",
    "centres": "centers",
    "defence": "defense",
    "organisation": "organization",
    "organisations": "organizations",
    "organise": "organize",
    "summarise": "summarize",
    "summarises": "summarize",
    "analyse": "analyze",
    "analysing": "analyzing",
    "criticism": "criticism",
    "criticises": "criticizes",
    "criticised": "criticized",
    "recognise": "recognize",
    "recognises": "recognize",
    "prioritise": "prioritize",
    "modelled": "modeled",
    "modelling": "modeling",
    "labour": "labor",
    "behaviour": "behavior",
    "colour": "color",
    "favour": "favor",
    "licence": "license",
    "programme": "program",
    "programmes": "programs",
}

_EPISODE_RE = re.compile(r"\b(?:episode|ep\.?)\s*(\d+)\b", re.IGNORECASE)
_HYPHEN_MODEL_RE = re.compile(r"\b[a-z][a-z0-9]*(?:-[a-z0-9]+)+\b", re.IGNORECASE)
_MODEL_VERSION_RE = re.compile(r"\b(gpt|grok|gemini|claude|llama|qwen|deepseek|mistral|o|r)\s+(\d+(?:\.\d+)?)\b", re.IGNORECASE)
_BIG_MONEY_RE = re.compile(r"\b(?:billion|million)\b|\$\d+(?:\.\d+)?\s*(?:b|bn|billion|m|million)\b", re.IGNORECASE)

_CREDIBILITY_SCORES = {
    "primary": 18.0,
    "reputable_press": 14.0,
    "research": 13.0,
    "community": 9.0,
}

_FORMAT_BONUS = {
    "Breaking News": 5.0,
    "AI vs AI": 4.0,
    "The Reality Check": 4.0,
    "What Changed Today?": 3.0,
    "AI in Practice": 3.0,
    "Hidden Gems": 2.0,
    "Did You Know?": 1.0,
    "The Conversation": 1.0,
    "News Brief": 0.0,
}


@dataclass
class EventCluster:
    """One deduplicated real-world news event with a lead article and supporting links."""

    event_id: str
    representative: dict[str, Any]
    members: list[dict[str, Any]]
    similarities: dict[str, float] = field(default_factory=dict)
    editorial_score: float = 0.0
    score_breakdown: dict[str, float] = field(default_factory=dict)

    @property
    def source_count(self) -> int:
        return len({m["source_name"] for m in self.members})

    @property
    def supporting_sources(self) -> list[dict[str, Any]]:
        rep_id = self.representative["article_id"]
        others = [m for m in self.members if m["article_id"] != rep_id]
        others.sort(
            key=lambda m: (
                -_CREDIBILITY_SCORES.get(str(m.get("credibility_tier") or "reputable_press"), 12.0),
                -(_parse_dt(m.get("published_at")).timestamp() if _parse_dt(m.get("published_at")) else 0.0),
            )
        )
        return [
            {
                "article_id": m["article_id"],
                "source_name": m["source_name"],
                "title": m["title"],
                "source_url": m["source_url"],
                "published_at": m.get("published_at"),
                "published_ist": m.get("published_ist"),
                "similarity": round(self.similarities.get(m["article_id"], 0.0), 3),
            }
            for m in others
        ]


def _parse_dt(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo else None
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else None


def normalize_tokens(text: str) -> list[str]:
    """Extract normalized comparison tokens (preserving model/version identifiers)."""
    lowered = (text or "").lower().replace("’", "'").replace("‘", "'")
    # Preserve hyphenated identifiers such as river-1-base, qwen-image-3.5, gpt-5.
    specials = [m.group(0) for m in _HYPHEN_MODEL_RE.finditer(lowered)]
    raw_words = re.findall(r"[a-z0-9]+", lowered)
    tokens: list[str] = []
    for word in raw_words:
        mapped = _SPELLING_MAP.get(word, word)
        if len(mapped) <= 1 or mapped in _STOPWORDS:
            continue
        # Light plural stripping only on longer words to keep names like 'dots'/'ios' intact.
        if len(mapped) >= 6 and mapped.endswith("s") and not mapped.endswith("ss"):
            mapped = mapped[:-1]
        tokens.append(mapped)
    # Add full hyphenated identifiers and model+version pairs (e.g. "grok 5" -> "grok5").
    for sp in specials:
        if len(sp) >= 4:
            tokens.append(sp)
    for m in _MODEL_VERSION_RE.finditer(lowered):
        tokens.append(f"{m.group(1)}{m.group(2)}")
    return tokens


def _episode_number(title: str) -> str | None:
    match = _EPISODE_RE.search(title or "")
    return match.group(1) if match else None


def _within_window(
    a: dict[str, Any],
    b: dict[str, Any],
    max_window_hours: int,
) -> bool:
    dt_a = _parse_dt(a.get("published_at"))
    dt_b = _parse_dt(b.get("published_at"))
    if dt_a is None or dt_b is None:
        return True
    diff_hours = abs((dt_a - dt_b).total_seconds()) / 3600.0
    return diff_hours <= max_window_hours


def _representative_rank_key(story: dict[str, Any]) -> tuple[Any, ...]:
    tl = str(story.get("title") or "").lower()
    is_podcast = "episode " in tl or "ep " in tl or "podcast" in tl
    is_opinion = story.get("content_kind") in {"opinion", "rumour"}
    cred = _CREDIBILITY_SCORES.get(str(story.get("credibility_tier") or "reputable_press"), 12.0)
    has_img = 1 if story.get("has_extracted_image") else 0
    has_excerpt = 1 if story.get("has_summary") else 0
    dt = _parse_dt(story.get("published_at"))
    ts = dt.timestamp() if dt is not None else 0.0
    return (
        has_img,
        0 if is_podcast else 1,
        0 if is_opinion else 1,
        cred,
        has_excerpt,
        ts,
    )


def _make_event_id(member_ids: list[str]) -> str:
    joined = "|".join(sorted(member_ids))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def cluster_articles(
    articles: list[dict[str, Any]],
    *,
    similarity_threshold: float = 0.38,
    same_source_threshold: float = 0.68,
    max_window_hours: int = 72,
) -> list[EventCluster]:
    """Group articles covering the same event via centroid-safe TF-IDF cosine similarity.

    Returns one EventCluster per real-world story, with the best representative
    selected and all supporting source links preserved.
    """
    n = len(articles)
    if n == 0:
        return []

    token_lists = [normalize_tokens(str(a.get("title") or "")) for a in articles]
    counters = [Counter(toks) for toks in token_lists]
    episodes = [_episode_number(str(a.get("title") or "")) for a in articles]
    hyphen_sets = [
        {m.group(0).lower() for m in _HYPHEN_MODEL_RE.finditer(str(a.get("title") or ""))}
        for a in articles
    ]

    df: Counter[str] = Counter()
    for cnt in counters:
        for tok in cnt:
            df[tok] += 1

    vecs: list[dict[str, float]] = []
    norms: list[float] = []
    for cnt in counters:
        vec = {
            tok: (1.0 + math.log(freq)) * (math.log((n + 1.0) / (df[tok] + 1.0)) + 1.0)
            for tok, freq in cnt.items()
        }
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        vecs.append(vec)
        norms.append(norm)

    def pair_similarity(i: int, j: int) -> float:
        if not _within_window(articles[i], articles[j], max_window_hours):
            return 0.0
        # Never merge two different numbered podcast/series episodes.
        if episodes[i] is not None and episodes[j] is not None and episodes[i] != episodes[j]:
            return 0.0
        shared = set(vecs[i]) & set(vecs[j])
        if not shared:
            return 0.0
        has_shared_model_id = bool(hyphen_sets[i] & hyphen_sets[j])
        # Avoid generic 2-word coincidences like "tech 2027".
        if len(shared) < 3 and not has_shared_model_id:
            return 0.0
        dot = sum(vecs[i][tok] * vecs[j][tok] for tok in shared)
        sim = dot / (norms[i] * norms[j])
        same_src = str(articles[i].get("source_name") or "") == str(articles[j].get("source_name") or "")
        needed = same_source_threshold if same_src else similarity_threshold
        return sim if sim >= needed else 0.0

    # Centroid-safe greedy clustering (ordered by highest representative quality first)
    # prevents chain-merging unrelated articles A-B-C into a mega cluster.
    order = sorted(range(n), key=lambda idx: _representative_rank_key(articles[idx]), reverse=True)
    raw_clusters: list[tuple[int, list[int], dict[str, float]]] = []

    for idx in order:
        best_pos = -1
        best_sim = 0.0
        for pos, (anchor_idx, _, _) in enumerate(raw_clusters):
            sim = pair_similarity(anchor_idx, idx)
            if sim > best_sim:
                best_sim = sim
                best_pos = pos

        if best_pos >= 0:
            _, member_indices, sim_map = raw_clusters[best_pos]
            member_indices.append(idx)
            sim_map[articles[idx]["article_id"]] = best_sim
        else:
            raw_clusters.append((idx, [idx], {articles[idx]["article_id"]: 1.0}))

    clusters: list[EventCluster] = []
    for _, member_indices, sim_map in raw_clusters:
        members = [articles[i] for i in member_indices]
        rep = max(members, key=_representative_rank_key)
        event_id = _make_event_id([str(m["article_id"]) for m in members])
        clusters.append(
            EventCluster(
                event_id=event_id,
                representative=rep,
                members=members,
                similarities=sim_map,
            )
        )
    return clusters


def score_event(
    cluster: EventCluster,
    *,
    reference_time: datetime | None = None,
) -> tuple[float, dict[str, float]]:
    """Compute a transparent 0-100 editorial score from 5 grounded signals."""
    ref = (reference_time or datetime.now(timezone.utc)).astimezone(timezone.utc)
    rep = cluster.representative

    # 1. Freshness (0–30): exponential decay with ~24h half-life.
    member_dts = [_parse_dt(m.get("published_at")) for m in cluster.members]
    valid_dts = [d for d in member_dts if d is not None]
    if valid_dts:
        newest_dt = max(valid_dts)
        age_hours = max(0.0, (ref - newest_dt).total_seconds() / 3600.0)
        freshness = round(30.0 * math.exp(-age_hours / 34.0), 2)
    else:
        freshness = 4.0

    # 2. Multi-source confirmation / importance (0–25)
    src_count = cluster.source_count
    if src_count >= 4:
        confirmation = 25.0
    elif src_count == 3:
        confirmation = 21.0
    elif src_count == 2:
        confirmation = 15.0
    else:
        confirmation = 6.0

    # 3. Source credibility (0–18): best credibility among confirming publishers.
    credibility = max(
        _CREDIBILITY_SCORES.get(str(m.get("credibility_tier") or "reputable_press"), 12.0)
        for m in cluster.members
    )

    # 4. Impact & editorial format (0–17, with quality penalties)
    fmt = str(rep.get("editorial_format") or "News Brief")
    impact = 6.0 + _FORMAT_BONUS.get(fmt, 0.0)
    tl = str(rep.get("title") or "").lower()
    if any(
        kw in tl
        for kw in (
            "launch", "release", "open-weight", "open weight", "breach", "lawsuit",
            "ai act", "regulation", "safety", "breakthrough",
            "benchmark", "study finds", "apologiz", "apologis", "acquisition",
            "ban ", "export control", "gpt-5", "claude", "gemini", "grok 5", "deepseek", "qwen",
        )
    ) or _BIG_MONEY_RE.search(tl):
        impact += 5.0
    if any(bad in tl for bad in ("episode ", "ep ", "podcast", "scoops of 202", "favorite scoops")):
        impact -= 8.0
    if any(low in tl for low in ("spambots", "conning ", "auction-junk", "pc case", "copper pc")):
        impact -= 6.0
    if rep.get("content_kind") == "rumour":
        impact -= 3.0
    elif rep.get("content_kind") == "opinion":
        impact -= 2.0
    impact = round(max(0.0, min(17.0, impact)), 2)

    # 5. Reader readiness / visual quality (0–10)
    readiness = (6.0 if rep.get("has_extracted_image") else 0.0) + (
        4.0 if rep.get("has_summary") else 0.0
    )

    total = round(min(100.0, freshness + confirmation + credibility + impact + readiness), 2)
    breakdown = {
        "freshness": freshness,
        "confirmation": confirmation,
        "credibility": credibility,
        "impact": impact,
        "readiness": readiness,
    }
    cluster.editorial_score = total
    cluster.score_breakdown = breakdown
    return total, breakdown


def rank_event_clusters(
    clusters: list[EventCluster],
    *,
    reference_time: datetime | None = None,
    front_page_size: int = 15,
    max_per_source_front: int = 2,
) -> list[EventCluster]:
    """Score and sort clusters, applying light publisher & category diversity on front page."""
    for cluster in clusters:
        score_event(cluster, reference_time=reference_time)

    ordered = sorted(
        clusters,
        key=lambda c: (
            -c.editorial_score,
            -c.source_count,
            -(_parse_dt(c.representative.get("published_at")).timestamp() if _parse_dt(c.representative.get("published_at")) else 0.0),
        ),
    )

    # Keep the lead story strictly factual & non-podcast; defer skipped items only past slot #0.
    front: list[EventCluster] = []
    deferred: list[EventCluster] = []
    overflow: list[EventCluster] = []
    source_counts: dict[str, int] = {}

    for cluster in ordered:
        src = str(cluster.representative.get("source_name") or "")
        if len(front) < front_page_size and source_counts.get(src, 0) < max_per_source_front:
            if not front:
                tl = str(cluster.representative.get("title") or "").lower()
                if "episode " in tl or "podcast" in tl or cluster.representative.get("content_kind") == "opinion":
                    deferred.append(cluster)
                    continue
            front.append(cluster)
            source_counts[src] = source_counts.get(src, 0) + 1
            while deferred and len(front) < front_page_size:
                d_cluster = deferred.pop(0)
                d_src = str(d_cluster.representative.get("source_name") or "")
                if source_counts.get(d_src, 0) < max_per_source_front:
                    front.append(d_cluster)
                    source_counts[d_src] = source_counts.get(d_src, 0) + 1
                else:
                    overflow.append(d_cluster)
        else:
            overflow.append(cluster)

    return front + deferred + overflow
