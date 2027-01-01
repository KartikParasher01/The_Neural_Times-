"""Automatic news image extraction with 6-tier priority, validation, and caching.

Extraction priority:
1. RSS media:content and media:thumbnail
2. RSS image enclosures
3. Article og:image metadata
4. twitter:image metadata
5. Schema.org JSON-LD article image metadata
6. Licensed category-specific local editorial SVG fallback (CC0 / The Neural Times)

Zero paid APIs and zero image-generation models.
All external HTML and URLs are treated as untrusted data.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests

from src.storage import (
    DEFAULT_DB_PATH,
    get_cached_image,
    list_articles_needing_images,
    save_image_cache,
    update_document_image,
)

logger = logging.getLogger(__name__)

USER_AGENT = "TheNeuralTimes/0.1 (news image extractor; editorial-link-preview)"
DEFAULT_TIMEOUT_SECONDS = 8
MAX_HTML_BYTES = 262_144  # 256 KB cap so we never download giant pages
MIN_IMAGE_BYTES = 2_000   # reject 1x1 tracking pixels / tiny icons
MIN_DECLARED_WIDTH = 200
MIN_DECLARED_HEIGHT = 120

PUBLISHER_IMAGE_LICENSE = (
    "Publisher-provided editorial metadata (attribution link required; "
    "verify reuse rights before redistribution)"
)
FALLBACK_IMAGE_LICENSE = "Original local SVG (The Neural Times — CC0)"

FALLBACK_ASSETS: dict[str, tuple[str, str]] = {
    "research": (
        "assets/fallbacks/research.svg",
        "The Neural Times research desk illustration",
    ),
    "models": (
        "assets/fallbacks/models.svg",
        "The Neural Times model intelligence illustration",
    ),
    "industry": (
        "assets/fallbacks/industry.svg",
        "The Neural Times industry and adoption illustration",
    ),
    "developers": (
        "assets/fallbacks/developers.svg",
        "The Neural Times developer corner illustration",
    ),
    "policy": (
        "assets/fallbacks/policy.svg",
        "The Neural Times policy and safety illustration",
    ),
    "default": (
        "assets/fallbacks/default.svg",
        "The Neural Times editorial illustration",
    ),
}

_BLOCKED_EXTENSIONS = (".svg", ".ico", ".bmp", ".tiff", ".pdf", ".mp4", ".webm", ".mp3")
_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".avif")

_JUNK_URL_PATTERNS = re.compile(
    r"(?:"
    r"logo|favicon|apple-touch-icon|site-icon|brandmark|wordmark|"
    r"avatar|profile[-_]pic|gravatar|author[-_]photo|"
    r"pixel|beacon|spacer|blank|1x1|tracking|tracker|analytics|"
    r"doubleclick|googlesyndication|adsystem|sprite|badge|"
    r"placeholder|default[-_]image|missing[-_]image|no[-_]image|"
    r"wp-content/plugins|share[-_]button|social[-_]icon"
    r")",
    re.IGNORECASE,
)

_DIM_IN_URL_RE = re.compile(r"(?:^|[/?&_\-=])(\d{1,3})x(\d{1,3})(?:$|[/?&_\-.=])", re.IGNORECASE)


@dataclass(frozen=True)
class ImageCandidate:
    """Validated or raw image extraction result."""

    image_url: str
    image_alt: str | None
    image_source: str
    image_credit: str | None
    image_license: str
    image_extraction_status: str  # 'extracted' or 'fallback'
    image_usage_eligibility: str = "eligible_editorial_link"


class _ArticleMetaParser(HTMLParser):
    """Minimal stdlib HTML parser extracting og:image, twitter:image, and JSON-LD."""

    def __init__(self) -> None:
        super().__init__()
        self.og_images: list[tuple[str, str | None]] = []
        self.twitter_images: list[tuple[str, str | None]] = []
        self.og_alt: str | None = None
        self.twitter_alt: str | None = None
        self.json_ld_blocks: list[str] = []
        self._in_json_ld = False
        self._json_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_name = tag.lower()
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs if k}

        if tag_name == "meta":
            key = (attr_map.get("property") or attr_map.get("name") or "").lower()
            content = attr_map.get("content", "")
            if not content:
                return
            if key in {"og:image", "og:image:secure_url", "og:image:url"}:
                self.og_images.append((content, None))
            elif key == "og:image:alt" and not self.og_alt:
                self.og_alt = content
            elif key in {"twitter:image", "twitter:image:src"}:
                self.twitter_images.append((content, None))
            elif key == "twitter:image:alt" and not self.twitter_alt:
                self.twitter_alt = content
        elif tag_name == "script" and "ld+json" in attr_map.get("type", "").lower():
            self._in_json_ld = True
            self._json_buf = []

    def handle_data(self, data: str) -> None:
        if self._in_json_ld:
            self._json_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._in_json_ld:
            self._in_json_ld = False
            block = "".join(self._json_buf).strip()
            if block:
                self.json_ld_blocks.append(block)
            self._json_buf = []


def _parse_int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(str(value).strip())
    except (ValueError, TypeError):
        return None


def _clean_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    return cleaned or None


def validate_image_url(
    raw_url: str | None,
    *,
    base_url: str | None = None,
    width: int | None = None,
    height: int | None = None,
) -> str | None:
    """Validate and normalize an external image URL, rejecting logos/trackers/junk.

    Returns the cleaned absolute HTTP(S) URL or None if rejected.
    """
    if not raw_url or not isinstance(raw_url, str):
        return None
    candidate = raw_url.strip()
    if not candidate or candidate.lower().startswith(("data:", "javascript:", "blob:")):
        return None

    resolved = urljoin(base_url, candidate) if base_url else candidate
    parts = urlsplit(resolved)
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        return None

    path_lower = parts.path.lower()
    if path_lower.endswith(_BLOCKED_EXTENSIONS):
        return None

    # Reject obvious logo, favicon, avatar, ad, and tracking pixel patterns.
    if _JUNK_URL_PATTERNS.search(resolved):
        return None

    # Reject tiny declared RSS/HTML dimensions (e.g. 1x1 beacons or 32x32 icons).
    if width is not None and 0 < width < MIN_DECLARED_WIDTH:
        return None
    if height is not None and 0 < height < MIN_DECLARED_HEIGHT:
        return None

    # Reject tiny WxH hints encoded directly in filenames/paths (e.g. /32x32.png).
    dim_match = _DIM_IN_URL_RE.search(parts.path)
    if dim_match:
        w, h = int(dim_match.group(1)), int(dim_match.group(2))
        if w < MIN_DECLARED_WIDTH or h < MIN_DECLARED_HEIGHT:
            return None

    return resolved


def infer_article_category(title: str | None, source_name: str | None = None) -> str:
    """Deterministically pick a category for licensed local fallback art."""
    src = (source_name or "").lower()
    text = f"{title or ''} {source_name or ''}".lower()

    if "arxiv" in src or any(k in text for k in ("paper", "study", "benchmark", "preprint", "research")):
        return "research"
    if any(k in text for k in ("policy", "regulation", "bill", "safety", "cryptograph", "guardrail", "law", "trump", "eu ")):
        return "policy"
    if "hugging face" in src or any(k in text for k in ("github", "sdk", "open-source", "open source", "developer", "cli", "repo", "api")):
        return "developers"
    if any(k in text for k in ("funding", "acquisition", "enterprise", "company", "revenue", "chip", "nvidia", "board", "startup")):
        return "industry"
    if any(k in text for k in ("model", "gpt", "gemini", "claude", "llama", "deepseek", "qwen", "mistral", "agent")):
        return "models"
    return "default"


def build_fallback_image(
    *,
    title: str | None,
    source_name: str | None = None,
) -> ImageCandidate:
    """Return a licensed category-specific local editorial SVG fallback."""
    category = infer_article_category(title, source_name)
    url, alt = FALLBACK_ASSETS.get(category, FALLBACK_ASSETS["default"])
    return ImageCandidate(
        image_url=url,
        image_alt=alt,
        image_source=f"fallback_{category}",
        image_credit="The Neural Times",
        image_license=FALLBACK_IMAGE_LICENSE,
        image_extraction_status="fallback",
        image_usage_eligibility="fallback_cc0",
    )


def extract_rss_image(
    entry: Mapping[str, Any],
    *,
    article_url: str,
    source_name: str,
    title: str | None = None,
) -> ImageCandidate | None:
    """Extract image from RSS Tier 1 (media:content/thumbnail) and Tier 2 (enclosures)."""
    # Tier 1a: media:content
    for media in entry.get("media_content") or []:
        if not isinstance(media, Mapping):
            continue
        mime = str(media.get("type") or "").lower()
        medium = str(media.get("medium") or "").lower()
        if mime and not mime.startswith("image/"):
            continue
        if medium and medium not in {"image", ""}:
            continue
        valid_url = validate_image_url(
            media.get("url"),
            base_url=article_url,
            width=_parse_int_or_none(media.get("width")),
            height=_parse_int_or_none(media.get("height")),
        )
        if valid_url:
            alt = _clean_text(media.get("title") or media.get("description") or title)
            credit = _clean_text(media.get("credit")) or source_name
            return ImageCandidate(
                image_url=valid_url,
                image_alt=alt,
                image_source="rss_media_content",
                image_credit=credit,
                image_license=PUBLISHER_IMAGE_LICENSE,
                image_extraction_status="extracted",
            )

    # Tier 1b: media:thumbnail
    for thumb in entry.get("media_thumbnail") or []:
        if not isinstance(thumb, Mapping):
            continue
        valid_url = validate_image_url(
            thumb.get("url"),
            base_url=article_url,
            width=_parse_int_or_none(thumb.get("width")),
            height=_parse_int_or_none(thumb.get("height")),
        )
        if valid_url:
            return ImageCandidate(
                image_url=valid_url,
                image_alt=_clean_text(title),
                image_source="rss_media_thumbnail",
                image_credit=source_name,
                image_license=PUBLISHER_IMAGE_LICENSE,
                image_extraction_status="extracted",
            )

    # Tier 2: RSS image enclosures (via entry.enclosures and rel=enclosure links)
    enclosure_items: list[Mapping[str, Any]] = []
    for enc in entry.get("enclosures") or []:
        if isinstance(enc, Mapping):
            enclosure_items.append(enc)
    for lnk in entry.get("links") or []:
        if isinstance(lnk, Mapping) and str(lnk.get("rel") or "").lower() == "enclosure":
            enclosure_items.append(lnk)

    for enc in enclosure_items:
        raw_url = enc.get("href") or enc.get("url")
        mime = str(enc.get("type") or "").lower()
        is_image_mime = mime.startswith("image/")
        is_image_ext = isinstance(raw_url, str) and urlsplit(raw_url).path.lower().endswith(
            _IMAGE_EXTENSIONS
        )
        if not (is_image_mime or (not mime and is_image_ext)):
            continue
        valid_url = validate_image_url(
            raw_url,
            base_url=article_url,
            width=_parse_int_or_none(enc.get("width")),
            height=_parse_int_or_none(enc.get("height")),
        )
        if valid_url:
            return ImageCandidate(
                image_url=valid_url,
                image_alt=_clean_text(enc.get("title") or title),
                image_source="rss_enclosure",
                image_credit=source_name,
                image_license=PUBLISHER_IMAGE_LICENSE,
                image_extraction_status="extracted",
            )

    return None


def _extract_schema_org_images(
    json_ld_blocks: list[str],
    *,
    article_url: str,
    source_name: str,
    fallback_alt: str | None,
) -> list[ImageCandidate]:
    """Extract candidate images from Schema.org JSON-LD blocks."""
    candidates: list[ImageCandidate] = []

    def visit(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                visit(item)
            return
        if not isinstance(node, dict):
            return

        if "@graph" in node:
            visit(node["@graph"])

        image_field = node.get("image") or node.get("thumbnailUrl")
        items = image_field if isinstance(image_field, list) else [image_field]
        for img in items:
            if isinstance(img, str):
                valid = validate_image_url(img, base_url=article_url)
                if valid:
                    candidates.append(
                        ImageCandidate(
                            image_url=valid,
                            image_alt=fallback_alt,
                            image_source="schema_org",
                            image_credit=source_name,
                            image_license=PUBLISHER_IMAGE_LICENSE,
                            image_extraction_status="extracted",
                        )
                    )
            elif isinstance(img, dict):
                raw_url = img.get("url") or img.get("contentUrl")
                valid = validate_image_url(
                    raw_url if isinstance(raw_url, str) else None,
                    base_url=article_url,
                    width=_parse_int_or_none(img.get("width")),
                    height=_parse_int_or_none(img.get("height")),
                )
                if valid:
                    credit = (
                        _clean_text(img.get("creditText"))
                        or _clean_text(img.get("copyrightNotice"))
                        or source_name
                    )
                    alt = _clean_text(img.get("caption") or img.get("description")) or fallback_alt
                    lic = _clean_text(img.get("license")) or PUBLISHER_IMAGE_LICENSE
                    candidates.append(
                        ImageCandidate(
                            image_url=valid,
                            image_alt=alt,
                            image_source="schema_org",
                            image_credit=credit,
                            image_license=lic,
                            image_extraction_status="extracted",
                        )
                    )

    for block in json_ld_blocks:
        try:
            parsed = json.loads(block)
        except json.JSONDecodeError:
            continue
        visit(parsed)

    return candidates


def extract_html_image_candidates(
    html_text: str,
    *,
    article_url: str,
    source_name: str,
    title: str | None = None,
) -> list[ImageCandidate]:
    """Extract ordered image candidates from article HTML (Tiers 3 -> 4 -> 5)."""
    parser = _ArticleMetaParser()
    parser.feed(html_text)
    parser.close()

    candidates: list[ImageCandidate] = []
    seen_urls: set[str] = set()
    fallback_alt = _clean_text(title)

    # Tier 3: og:image
    for raw_url, _ in parser.og_images:
        valid = validate_image_url(raw_url, base_url=article_url)
        if valid and valid not in seen_urls:
            seen_urls.add(valid)
            candidates.append(
                ImageCandidate(
                    image_url=valid,
                    image_alt=_clean_text(parser.og_alt) or fallback_alt,
                    image_source="og_image",
                    image_credit=source_name,
                    image_license=PUBLISHER_IMAGE_LICENSE,
                    image_extraction_status="extracted",
                )
            )

    # Tier 4: twitter:image
    for raw_url, _ in parser.twitter_images:
        valid = validate_image_url(raw_url, base_url=article_url)
        if valid and valid not in seen_urls:
            seen_urls.add(valid)
            candidates.append(
                ImageCandidate(
                    image_url=valid,
                    image_alt=_clean_text(parser.twitter_alt) or fallback_alt,
                    image_source="twitter_image",
                    image_credit=source_name,
                    image_license=PUBLISHER_IMAGE_LICENSE,
                    image_extraction_status="extracted",
                )
            )

    # Tier 5: Schema.org JSON-LD
    for candidate in _extract_schema_org_images(
        parser.json_ld_blocks,
        article_url=article_url,
        source_name=source_name,
        fallback_alt=fallback_alt,
    ):
        if candidate.image_url not in seen_urls:
            seen_urls.add(candidate.image_url)
            candidates.append(candidate)

    return candidates


def verify_image_url(
    url: str,
    *,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> bool:
    """Confirm an external image URL resolves to a non-tiny raster image."""
    headers = {"User-Agent": USER_AGENT, "Accept": "image/avif,image/webp,image/*,*/*;q=0.8"}
    try:
        resp = requests.head(url, headers=headers, timeout=timeout, allow_redirects=True)
        if resp.status_code in {403, 405}:
            resp = requests.get(
                url,
                headers={**headers, "Range": "bytes=0-4095"},
                timeout=timeout,
                stream=True,
                allow_redirects=True,
            )
        if resp.status_code not in {200, 206}:
            return False

        content_type = resp.headers.get("Content-Type", "").lower().split(";")[0].strip()
        if not content_type.startswith("image/"):
            return False
        if content_type in {"image/svg+xml", "image/x-icon", "image/vnd.microsoft.icon"}:
            return False

        content_length = _parse_int_or_none(resp.headers.get("Content-Length"))
        if content_length is not None and content_length < MIN_IMAGE_BYTES:
            return False

        # For 206 range responses without total length, Content-Range gives total size.
        content_range = resp.headers.get("Content-Range", "")
        if "/" in content_range:
            total = _parse_int_or_none(content_range.rsplit("/", 1)[1])
            if total is not None and total < MIN_IMAGE_BYTES:
                return False

        return True
    except requests.RequestException:
        return False


def fetch_article_html(
    article_url: str,
    *,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> str | None:
    """Fetch up to 256 KB of HTML for an article page, failing safely to None."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml",
    }
    try:
        with requests.get(
            article_url,
            headers=headers,
            timeout=timeout,
            stream=True,
            allow_redirects=True,
        ) as resp:
            if resp.status_code != 200:
                return None
            content_type = resp.headers.get("Content-Type", "").lower()
            if content_type and "html" not in content_type and "xml" not in content_type:
                return None
            chunks: list[bytes] = []
            read_bytes = 0
            for chunk in resp.iter_content(chunk_size=16_384):
                chunks.append(chunk)
                read_bytes += len(chunk)
                if read_bytes >= MAX_HTML_BYTES:
                    break
            raw = b"".join(chunks)
            encoding = resp.encoding or "utf-8"
            return raw.decode(encoding, errors="replace")
    except requests.RequestException:
        return None


def resolve_article_image(
    *,
    article_id: str,
    article_url: str,
    source_name: str,
    title: str | None,
    existing_rss_image: ImageCandidate | None = None,
    verify: bool = True,
    db_path: Path = DEFAULT_DB_PATH,
    force: bool = False,
) -> ImageCandidate:
    """Resolve and cache the best valid image for one article (never raises)."""
    if not force:
        cached = get_cached_image(article_id, db_path=db_path)
        if cached is not None and cached.get("status") in {"extracted", "fallback"} and cached.get("image_url"):
            status = str(cached["status"])
            default_elig = "fallback_cc0" if status == "fallback" else "eligible_editorial_link"
            return ImageCandidate(
                image_url=str(cached["image_url"]),
                image_alt=cached.get("image_alt"),
                image_source=str(cached.get("image_source") or "cache"),
                image_credit=cached.get("image_credit"),
                image_license=str(cached.get("image_license") or PUBLISHER_IMAGE_LICENSE),
                image_extraction_status=status,
                image_usage_eligibility=str(cached.get("image_usage_eligibility") or default_elig),
            )

    detail: str | None = None

    # First check RSS-extracted image if already available.
    if existing_rss_image is not None:
        if not verify or verify_image_url(existing_rss_image.image_url):
            save_image_cache(
                article_id=article_id,
                article_url=article_url,
                candidate=existing_rss_image,
                detail="verified_rss",
                db_path=db_path,
            )
            return existing_rss_image
        detail = "rss_image_failed_verification"

    # Skip HTML fetching for arXiv papers (no editorial hero photo; avoids starving news queue).
    if "arxiv" in source_name.lower():
        fallback = build_fallback_image(title=title, source_name=source_name)
        save_image_cache(
            article_id=article_id,
            article_url=article_url,
            candidate=fallback,
            detail="arxiv_skipped_html",
            db_path=db_path,
        )
        return fallback

    # Next inspect article HTML metadata: og:image -> twitter:image -> schema.org.
    html_text = fetch_article_html(article_url)
    if html_text:
        candidates = extract_html_image_candidates(
            html_text,
            article_url=article_url,
            source_name=source_name,
            title=title,
        )
        for cand in candidates:
            if not verify or verify_image_url(cand.image_url):
                save_image_cache(
                    article_id=article_id,
                    article_url=article_url,
                    candidate=cand,
                    detail="verified_html",
                    db_path=db_path,
                )
                return cand
        detail = "html_had_no_valid_image"
    else:
        detail = detail or "article_html_unavailable"

    # Tier 6: Licensed category-specific local editorial SVG fallback.
    fallback = build_fallback_image(title=title, source_name=source_name)
    save_image_cache(
        article_id=article_id,
        article_url=article_url,
        candidate=fallback,
        detail=detail,
        db_path=db_path,
    )
    return fallback


def backfill_article_images(
    *,
    db_path: Path = DEFAULT_DB_PATH,
    limit: int = 25,
    verify: bool = True,
    force: bool = False,
    rss_only: bool = False,
) -> dict[str, int]:
    """Process images for stored articles, prioritizing publisher RSS candidates."""
    rows = list_articles_needing_images(
        db_path=db_path,
        limit=limit,
        include_resolved=force,
        rss_only=rss_only,
    )
    counts = {
        "processed": 0,
        "extracted": 0,
        "rss_extracted": 0,
        "html_extracted": 0,
        "fallback": 0,
        "arxiv_skipped": 0,
        "failed": 0,
    }

    for row in rows:
        article_id = str(row["article_id"])
        article_url = str(row["source_url"])
        source_name = str(row["source_name"])
        title = row.get("title")

        existing_rss: ImageCandidate | None = None
        if row.get("image_url") and str(row.get("image_source") or "").startswith("rss_"):
            existing_rss = ImageCandidate(
                image_url=str(row["image_url"]),
                image_alt=row.get("image_alt"),
                image_source=str(row["image_source"]),
                image_credit=row.get("image_credit"),
                image_license=str(row.get("image_license") or PUBLISHER_IMAGE_LICENSE),
                image_extraction_status="extracted",
                image_usage_eligibility="eligible_editorial_link",
            )

        try:
            chosen = resolve_article_image(
                article_id=article_id,
                article_url=article_url,
                source_name=source_name,
                title=title,
                existing_rss_image=existing_rss,
                verify=verify,
                db_path=db_path,
                force=force,
            )
            update_document_image(
                article_id=article_id,
                image_url=chosen.image_url,
                image_alt=chosen.image_alt,
                image_source=chosen.image_source,
                image_credit=chosen.image_credit,
                image_license=chosen.image_license,
                image_extraction_status=chosen.image_extraction_status,
                image_usage_eligibility=chosen.image_usage_eligibility,
                db_path=db_path,
            )
            counts["processed"] += 1
            if chosen.image_extraction_status == "extracted":
                counts["extracted"] += 1
                if chosen.image_source.startswith("rss_"):
                    counts["rss_extracted"] += 1
                else:
                    counts["html_extracted"] += 1
            elif chosen.image_extraction_status == "fallback":
                counts["fallback"] += 1
                if "arxiv" in source_name.lower():
                    counts["arxiv_skipped"] += 1
            logger.info(
                "event=image_resolved source=%s status=%s origin=%s eligibility=%s article_id=%s",
                source_name,
                chosen.image_extraction_status,
                chosen.image_source,
                chosen.image_usage_eligibility,
                article_id[:12],
            )
        except Exception as exc:
            counts["failed"] += 1
            update_document_image(
                article_id=article_id,
                image_url=None,
                image_alt=None,
                image_source=None,
                image_credit=None,
                image_license=None,
                image_extraction_status="failed",
                image_usage_eligibility="ineligible",
                db_path=db_path,
            )
            logger.error(
                "event=image_failed source=%s article_id=%s error=%r",
                source_name,
                article_id[:12],
                type(exc).__name__,
            )

    logger.info("event=image_backfill_complete %s", counts)
    return counts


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
        description="Backfill and cache editorial images for stored news articles."
    )
    parser.add_argument("--limit", type=int, default=25, help="Max articles to process.")
    parser.add_argument("--no-verify", action="store_true", help="Skip HTTP HEAD verification.")
    parser.add_argument("--force", action="store_true", help="Ignore cached results and re-extract.")
    parser.add_argument(
        "--rss-only",
        action="store_true",
        help="Validate only articles that already have pending rss_* image candidates.",
    )
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    args = parser.parse_args()

    _configure_logging()
    backfill_article_images(
        db_path=args.db_path,
        limit=args.limit,
        verify=not args.no_verify,
        force=args.force,
        rss_only=args.rss_only,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
