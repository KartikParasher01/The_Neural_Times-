"""Offline unit tests for the deterministic V1 editorial classifier."""

from __future__ import annotations

from src.news.classifier import CATEGORIES, classify_article, is_ai_relevant


def test_ai_relevance_filter_rejects_unrelated_general_tech() -> None:
    assert is_ai_relevant("Trump bans Chinese connected cars", "Auto trade policy.", requires_ai_filter=True) is False
    assert is_ai_relevant("Play your records with an iPhone", "Music gadget review.", requires_ai_filter=True) is False
    assert is_ai_relevant("DeepSeek releases open-weight reasoning model", None, requires_ai_filter=True) is True
    assert is_ai_relevant("Any headline", None, requires_ai_filter=False) is True


def test_classifier_covers_all_eight_v1_categories() -> None:
    cases = [
        ("OpenAI introduces GPT-5 model", "OpenAI", "models"),
        ("Study finds neural network math breakthrough", "MIT Research", "research"),
        ("AI startup raises $40M for healthcare automation", "TechCrunch AI", "industry"),
        ("Open-source Ollama quantization framework update", "Hugging Face Blog", "developers"),
        ("EU AI Act safety law takes effect", "TechPolicy.Press", "policy"),
        ("New GPU chip and data center energy report", "The Next Platform", "infrastructure"),
        ("Show HN: Local LLM agent runner in Rust", "Hacker News AI", "conversation"),
        ("A beginner explainer and guide to transformers", "MIT Tech Review AI", "explainers"),
    ]
    seen = set()
    for title, source, expected in cases:
        result = classify_article(title, None, source_name=source)
        assert result.primary_category == expected, f"{title} -> {result.primary_category}"
        seen.add(result.primary_category)
    assert seen == set(CATEGORIES)


def test_classifier_detects_regions_formats_and_content_kind() -> None:
    india = classify_article(
        "Sarvam unveils Indian-language AI workflow in Bengaluru",
        None,
        source_name="Inc42",
        source_region="India",
    )
    assert "India" in india.region_tags

    china = classify_article(
        "DeepSeek vs Qwen benchmark comparison in Beijing",
        None,
        source_name="TechNode (China)",
        source_region="China",
    )
    assert "China" in china.region_tags
    assert china.editorial_format == "AI vs AI"

    hn = classify_article(
        "Ask HN: Are AI coding agents worth it?",
        None,
        source_name="Hacker News AI",
    )
    assert hn.content_kind == "discussion"
    assert hn.editorial_format == "The Conversation"

    opinion = classify_article(
        "Why I think AI workplace slop is inevitable",
        None,
        source_name="The Verge AI",
    )
    assert opinion.content_kind == "opinion"

    rumour = classify_article(
        "OpenAI reportedly testing new reasoning model",
        None,
        source_name="TechCrunch AI",
    )
    assert rumour.content_kind == "rumour"

    policy_bill = classify_article(
        "Chip export bill sparks debate",
        None,
        source_name="TechCrunch AI",
    )
    assert policy_bill.primary_category == "policy"
