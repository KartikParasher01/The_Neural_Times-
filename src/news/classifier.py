"""Deterministic V1 editorial classifier (zero LLM calls, ₹0).

Assigns:
- `is_ai_relevant`: filters out non-AI noise from broad tech publications
- `primary_category`: one of 8 V1 categories
- `secondary_tags`: additional matching categories
- `region_tags`: India, China, United States, Europe, Asia-Pacific, Global
- `editorial_format`: Breaking News, AI in Practice, Hidden Gems, AI vs AI,
  The Reality Check, What Changed Today?, Did You Know?, The Conversation, or News Brief
- `content_kind`: fact, opinion, rumour, discussion
"""

from __future__ import annotations

import re
from dataclasses import dataclass

CATEGORIES = (
    "models",
    "research",
    "industry",
    "developers",
    "policy",
    "infrastructure",
    "conversation",
    "explainers",
)

CATEGORY_LABELS: dict[str, str] = {
    "models": "Models",
    "research": "Research",
    "industry": "Industry",
    "developers": "Developers",
    "policy": "Policy & Safety",
    "infrastructure": "Infrastructure",
    "conversation": "The Conversation",
    "explainers": "Explainers",
}

_AI_RELEVANCE_RE = re.compile(
    r"\b("
    r"ai|a\.i\.|artificial intelligence|llm|llms|gpt|gpt-\d|chatgpt|claude|gemini|"
    r"llama|deepseek|qwen|mistral|minimax|grok|openai|anthropic|deepmind|nvidia|"
    r"transformer|diffusion|neural|machine learning|deep learning|foundation model|"
    r"open[- ]weight|hugging ?face|ollama|vllm|lora|qlora|rag|embedding|agent|agentic|"
    r"gpu|npu|tpu|cuda|inference|training|robotics|humanoid|semiconductor|hbm|data ?cent(?:er|re)|"
    r"multimodal|benchmark|fine[- ]tun|quantiz|reasoning|arxiv|alignment"
    r")\b",
    re.IGNORECASE,
)

_REGION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("India", re.compile(r"\b(india|indian|bengaluru|bangalore|mumbai|delhi|hyderabad|sarvam|krutrim|upi|bhashini|meity|niti)\b", re.I)),
    ("China", re.compile(r"\b(china|chinese|beijing|shanghai|deepseek|qwen|alibaba|baidu|tencent|bytedance|minimax|zhipu|moonshot|kimi|huawei)\b", re.I)),
    ("Europe", re.compile(r"\b(europe|european|eu |eu's|uk|britain|british|france|french|germany|german|mistral|brussels|gdpr|ai act|london|paris|berlin)\b", re.I)),
    ("Asia-Pacific", re.compile(r"\b(japan|japanese|korea|korean|taiwan|tsmc|singapore|australia|apac|asia-pacific|tokyo|seoul)\b", re.I)),
    ("United States", re.compile(r"\b(u\.s\.|us |usa|america|american|congress|senate|white house|trump|fda|ftc|fbi|silicon valley|california|new york|faa)\b", re.I)),
)


@dataclass(frozen=True)
class ClassificationResult:
    is_relevant: bool
    primary_category: str
    secondary_tags: list[str]
    region_tags: list[str]
    editorial_format: str
    content_kind: str


def is_ai_relevant(
    title: str,
    summary: str | None,
    *,
    requires_ai_filter: bool = False,
) -> bool:
    """Return True if the article matches AI/ML/compute topics."""
    if not requires_ai_filter:
        return True
    return bool(_AI_RELEVANCE_RE.search(f"{title} {summary or ''}"))


def _detect_regions(title: str, summary: str | None, source_region: str) -> list[str]:
    text = f"{title} {summary or ''}"
    found: list[str] = []
    for region, pat in _REGION_PATTERNS:
        if pat.search(text):
            found.append(region)
    if source_region and source_region != "Global" and source_region not in found:
        # Tag region when it comes from a distinctly regional publication (India/China/Europe).
        if source_region in {"India", "China", "Asia-Pacific"}:
            found.append(source_region)
    return found or ([source_region] if source_region else ["Global"])


def _detect_content_kind(title: str, source_name: str) -> str:
    t = title.lower()
    src = source_name.lower()
    if any(k in src for k in ("hacker news", "reddit")):
        return "discussion"
    if any(k in t for k in ("rumor", "rumour", "reportedly", "leak", "leaked", "unconfirmed")):
        return "rumour"
    if any(
        k in t
        for k in (
            "slop",
            "opinion",
            "commentary",
            "i'm ready to",
            "i’m ready to",
            "why i ",
            "founder myth",
            "stupid",
            "favorite scoops",
            "book review",
            "future shock",
        )
    ):
        return "opinion"
    return "fact"


def _detect_format(title: str, primary_category: str, content_kind: str, source_name: str) -> str:
    t = title.lower()
    if primary_category == "conversation" or content_kind == "discussion":
        return "The Conversation"
    if any(k in t for k in (" vs ", " vs. ", "versus", "compared to", "beats ")):
        return "AI vs AI"
    if any(k in t for k in ("reality check", "sunny story", "painted a different picture", "claim", "fact check", "hype")):
        return "The Reality Check"
    if any(k in t for k in ("did you know", "history of", "decades-old", "10 charts")):
        return "Did You Know?"
    if any(k in t for k in ("breaking", "launches", "emergency", "fbi", "takes effect", "ban ")):
        return "Breaking News"
    if any(k in t for k in ("update", "pricing", "cheaper", "new chatgpt", "api change", "removes ", "deprecated")):
        return "What Changed Today?"
    if any(k in t for k in ("how ", "case study", "helps ", "deploy", "workflow", "in production", "at scale", "for financial", "for biomedicine", "simulat")):
        return "AI in Practice"
    if primary_category == "developers" and not any(big in source_name.lower() for big in ("openai", "google", "microsoft", "nvidia")):
        return "Hidden Gems"
    return "News Brief"


def classify_article(
    title: str,
    summary: str | None = None,
    *,
    source_name: str = "",
    category_hint: str | None = None,
    source_region: str = "Global",
    requires_ai_filter: bool = False,
) -> ClassificationResult:
    """Classify an article into one primary category, secondary tags, region, and format."""
    relevant = is_ai_relevant(title, summary, requires_ai_filter=requires_ai_filter)
    t = (title or "").lower()
    src = (source_name or "").lower()
    content_kind = _detect_content_kind(title, source_name)
    regions = _detect_regions(title, summary, source_region)

    scores: dict[str, int] = {cat: 0 for cat in CATEGORIES}

    if category_hint in scores:
        scores[category_hint] += 2

    # Strong headline-first signals
    if any(k in src for k in ("hacker news", "reddit")) or "show hn" in t or "ask hn" in t:
        scores["conversation"] += 6

    if any(k in t for k in ("lawsuit", "lawsuits", "laws ", "laws of", "regulation", "ai act", "safety law", "congress", "senate", "bill", "privacy", "breach", "theft", "fbi", "security", "cybersecurity", "safety", "alignment", "refusal", "guardrail", "ban ", "accountability", "surveillance", "border", "export control")):
        scores["policy"] += 6

    if any(k in t for k in ("gpu", "chip", "semiconductor", "data center", "data centre", "energy", "power", "kubernetes", "storage", "container", "inference engine", "coreweave", "hbm", "tsmc", "cloud", "compute")):
        scores["infrastructure"] += 5

    if any(k in t for k in ("book review", "future shock", "guide to", "how to", "questions, answered", "explainer", "what is ", "tips and prompts", "state of llms", "year in review", "10 charts", "why biologists")):
        scores["explainers"] += 5

    if "arxiv" in src or any(k in t for k in ("study finds", "paper", "research", "breakthrough", "benchmark", "preprint", "nmr spectra", "math that even experts", "cryptanalysis", "neural network", "experiment", "sonnet for another machine", "safety cases", "distillation attack", "orthogonality")):
        scores["research"] += 5

    if any(k in t for k in ("github", "open-source", "open source", "ollama", "vllm", "lora", "quantiz", "sdk", "cli", "rust", "duckdb", "parquet", "drafter", "resource discovery", "microduck", "harness", "agentic", "coding agent", "framework", "developer")):
        scores["developers"] += 5

    if any(k in t for k in ("funding", "raises", "slumps", "startup", "ceo", "chief ai officer", "office in", "graveyard", "scoops", "workplace", "slop", "robot", "humanoid", "healthcare", "finance", "saas", "enterprise", "biggest bets", "revenue", "price")):
        scores["industry"] += 5

    has_release_verb = any(k in t for k in ("introducing", "introduces", "introduced", "unveils", "unveiled", "debuts", "rolls out", "launches", "launch", "releases", "release", "announcing", "announces", "beats ", "open-weight", "open weight", "weights", "beta", "update", "new chatgpt", "voyager", "animating worlds", "smarter with"))
    has_model_noun = bool(
        re.search(
            r"\b(model|models|gpt(?:-\d+)?|claude|gemini|llama|deepseek|qwen|mistral|grok|chatgpt|lfm\d*|voyager|embeddinggemma|granite|r1)\b",
            t,
        )
    )
    if has_release_verb and has_model_noun and content_kind != "opinion":
        scores["models"] += 6

    # Pick winning primary category + up to 2 secondary tags (prefer specific desks over broad industry on ties).
    priority = {c: i for i, c in enumerate(CATEGORIES)}
    ordered = sorted(CATEGORIES, key=lambda c: (-scores[c], priority[c]))
    primary = ordered[0] if scores[ordered[0]] > 0 else (category_hint if category_hint in scores else "industry")
    secondary = [c for c in ordered[1:] if scores[c] >= 4][:2]

    fmt = _detect_format(title, primary, content_kind, source_name)
    return ClassificationResult(
        is_relevant=relevant,
        primary_category=primary,
        secondary_tags=secondary,
        region_tags=regions,
        editorial_format=fmt,
        content_kind=content_kind,
    )
