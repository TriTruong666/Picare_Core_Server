"""Link card extraction and Harvard-ready Top-10 web citation deduplication."""

from __future__ import annotations

import re
import unicodedata
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from app.services.llm.base import GroundingSource

MAX_WEB_CITATIONS = 10
MAX_LINK_CARDS = 6

_TRACKING_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "fbclid",
        "gclid",
        "yclid",
        "mc_cid",
        "mc_eid",
        "spm",
        "ref",
        "source",
        "si",
    }
)

_REDIRECT_HOSTS = frozenset(
    {
        "vertexaisearch.cloud.google.com",
        "grounding.googleapis.com",
        "www.google.com",
        "google.com",
    }
)

_CODE_SEGMENT_RE = re.compile(r"(```[\s\S]*?```|`[^`\n]+`)")
_MD_LINK_RE = re.compile(r"\[([^\]\n]{1,180})\]\((https?://[^\s)\]]+)\)")
_BARE_URL_RE = re.compile(r"(?<!\()(https?://[^\s<>)\"'\]]+)")
_DOMAIN_IN_TEXT_RE = re.compile(
    r"\b([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z]{2,})+)\b",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"[a-z0-9]{2,}", re.IGNORECASE)

_TRAILING_PUNCT = ".,;:!?)]}'\"»”’"


def _fold_text(text: str) -> str:
    if not text:
        return ""
    norm = unicodedata.normalize("NFC", text).lower().replace("đ", "d")
    stripped = "".join(
        ch for ch in unicodedata.normalize("NFD", norm) if unicodedata.category(ch) != "Mn"
    )
    return re.sub(r"\s+", " ", stripped).strip()


def _clean_raw_url(url: str) -> str:
    cleaned = (url or "").strip()
    while cleaned and cleaned[-1] in _TRAILING_PUNCT:
        if cleaned[-1] == ")" and cleaned.count("(") >= cleaned.count(")"):
            break
        cleaned = cleaned[:-1]
    return cleaned


def canonicalize_url(raw_url: str) -> str:
    """Normalize a URL for reliable deduplication across tracking params and trailing slashes."""
    url = _clean_raw_url(raw_url)
    if not url:
        return ""
    try:
        parsed = urlparse(url)
    except ValueError:
        return url.lower()

    scheme = (parsed.scheme or "https").lower()
    host = (parsed.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]

    path = re.sub(r"/{2,}", "/", parsed.path or "").rstrip("/")
    kept_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS and not k.lower().startswith("utm_")
    ]
    kept_query.sort()
    query_str = urlencode(kept_query)
    return urlunparse((scheme, host, path, "", query_str, ""))


def extract_domain(raw_url: str) -> str:
    url = _clean_raw_url(raw_url)
    if not url:
        return ""
    try:
        host = (urlparse(url).netloc or "").lower()
    except ValueError:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host.split(":")[0]


def is_redirect_grounding_url(raw_url: str) -> bool:
    domain = extract_domain(raw_url)
    if domain in _REDIRECT_HOSTS:
        return True
    return "grounding-api-redirect" in (raw_url or "").lower()


def resolve_website_and_title(raw_url: str, raw_title: str) -> tuple[str, str, str]:
    """Return `(website_name, clean_domain, clean_title)` cleanly even for Vertex redirect URLs."""
    domain = extract_domain(raw_url)
    title = re.sub(r"\s+", " ", (raw_title or "")).strip()

    if is_redirect_grounding_url(raw_url):
        # Gemini grounding often stores publisher domain or "Title - Publisher" in src.title
        m = _DOMAIN_IN_TEXT_RE.search(title)
        if m:
            extracted_dom = m.group(1).lower()
            if extracted_dom.startswith("www."):
                extracted_dom = extracted_dom[4:]
            domain = extracted_dom
        else:
            domain = ""

    # Derive crisp website label from domain or publisher suffix
    website = domain
    if title and (" - " in title or " | " in title or " — " in title):
        parts = re.split(r"\s+[|\-—]\s+", title)
        if len(parts) >= 2 and 2 <= len(parts[-1]) <= 42:
            if not website or _fold_text(parts[-1]).replace(" ", "") in _fold_text(website):
                website = parts[-1].strip()
            clean_title = " - ".join(parts[:-1]).strip() or title
        else:
            clean_title = title
    else:
        clean_title = title

    # If clean_title is literally just the domain name, make website = domain and keep clean title
    if not clean_title or _fold_text(clean_title) == _fold_text(domain):
        clean_title = title or domain or _clean_raw_url(raw_url)

    if not website:
        website = domain or "Web"

    return website, domain, clean_title


def _tokenize_keywords(text: str) -> set[str]:
    folded = _fold_text(text)
    return {w for w in _WORD_RE.findall(folded) if len(w) >= 3}


def build_deduped_web_citations(
    web_sources: list[GroundingSource],
    *,
    query: str,
    answer_text: str,
    start_id: int = 1,
    max_items: int = MAX_WEB_CITATIONS,
) -> list[dict[str, Any]]:
    """Deduplicate web grounding sources and return top `max_items` Harvard citations."""
    if not web_sources:
        return []

    answer_folded = _fold_text(answer_text)
    answer_urls = {
        canonicalize_url(u)
        for u in _BARE_URL_RE.findall(answer_text or "")
        if canonicalize_url(u)
    }
    for _, md_url in _MD_LINK_RE.findall(answer_text or ""):
        canon = canonicalize_url(md_url)
        if canon:
            answer_urls.add(canon)

    ref_tokens = _tokenize_keywords(f"{query} {answer_text[:2500]}")

    seen_canon_urls: set[str] = set()
    seen_domain_title: set[tuple[str, str]] = set()
    seen_long_titles: set[str] = set()
    scored_candidates: list[tuple[float, int, dict[str, Any]]] = []

    for orig_idx, src in enumerate(web_sources):
        raw_url = _clean_raw_url(src.url)
        if not raw_url or not re.match(r"^https?://", raw_url, re.IGNORECASE):
            continue

        is_redirect = is_redirect_grounding_url(raw_url)
        canon_url = canonicalize_url(raw_url)
        website, domain, clean_title = resolve_website_and_title(raw_url, src.title)
        title_key = _fold_text(clean_title)
        dom_key = _fold_text(domain or website)

        # Deduplicate strictly across canonical URL, (domain, title), and identical long titles
        if not is_redirect and canon_url in seen_canon_urls:
            continue
        if (dom_key, title_key) in seen_domain_title:
            continue
        if len(title_key) >= 24 and title_key in seen_long_titles:
            continue

        # Also catch duplicate redirect URLs whose raw URL matches exactly
        if is_redirect and raw_url in seen_canon_urls:
            continue

        seen_canon_urls.add(raw_url if is_redirect else canon_url)
        seen_domain_title.add((dom_key, title_key))
        if len(title_key) >= 24:
            seen_long_titles.add(title_key)

        # Compute relevance score
        score = 0.0
        if canon_url in answer_urls:
            score += 8.0
        if dom_key and len(dom_key) >= 4 and dom_key in answer_folded:
            score += 3.5

        src_tokens = _tokenize_keywords(f"{clean_title} {src.snippet or ''}")
        if src_tokens and ref_tokens:
            overlap = len(src_tokens & ref_tokens)
            score += min(4.5, overlap * 0.65)

        # Earlier Gemini grounding hits are generally higher-confidence
        score += max(0.0, 1.8 - orig_idx * 0.12)

        # Slight preference for direct non-redirect URLs with clean descriptive titles
        if not is_redirect:
            score += 0.4
        if len(clean_title) < 5 or title_key in {"home", "index", "page", "untitled"}:
            score -= 1.0

        scored_candidates.append(
            (
                score,
                orig_idx,
                {
                    "type": "web",
                    "title": clean_title,
                    "website": website,
                    "domain": domain,
                    "url": raw_url,
                    "snippet": (src.snippet or "").strip()[:240],
                },
            )
        )

    scored_candidates.sort(key=lambda item: (-item[0], item[1]))
    top_selected = scored_candidates[:max_items]

    result: list[dict[str, Any]] = []
    for offset, (_, _, entry) in enumerate(top_selected):
        result.append({"id": start_id + offset, **entry})
    return result


def extract_link_cards_from_answer(
    answer_text: str,
    *,
    web_citations: list[dict[str, Any]] | None = None,
    max_cards: int = MAX_LINK_CARDS,
) -> list[dict[str, Any]]:
    """Extract distinct external URLs from AI prose into structured `link_card` items."""
    if not answer_text or "http" not in answer_text.lower():
        return []

    citation_by_canon: dict[str, dict[str, Any]] = {}
    citation_by_domain: dict[str, dict[str, Any]] = {}
    for c in web_citations or []:
        c_url = str(c.get("url") or "")
        canon = canonicalize_url(c_url)
        if canon:
            citation_by_canon[canon] = c
        c_dom = str(c.get("domain") or extract_domain(c_url)).lower()
        if c_dom and c_dom not in citation_by_domain:
            citation_by_domain[c_dom] = c

    # Strip fenced code blocks and inline code spans so code examples don't spawn link cards
    prose_segments = _CODE_SEGMENT_RE.split(answer_text)
    prose_only = "\n".join(seg for idx, seg in enumerate(prose_segments) if idx % 2 == 0)

    extracted: list[tuple[str, str]] = []
    seen_canon: set[str] = set()

    # 1. Markdown links [Label](https://...) take priority since they carry semantic labels
    for label, raw_url in _MD_LINK_RE.findall(prose_only):
        url = _clean_raw_url(raw_url)
        canon = canonicalize_url(url)
        if not canon or canon in seen_canon:
            continue
        seen_canon.add(canon)
        extracted.append((url, label.strip()))

    # 2. Bare URLs mentioned directly in prose
    prose_without_md_links = _MD_LINK_RE.sub(" ", prose_only)
    for raw_url in _BARE_URL_RE.findall(prose_without_md_links):
        url = _clean_raw_url(raw_url)
        canon = canonicalize_url(url)
        if not canon or canon in seen_canon:
            continue
        seen_canon.add(canon)
        extracted.append((url, ""))

    cards: list[dict[str, Any]] = []
    for url, md_label in extracted[:max_cards]:
        canon = canonicalize_url(url)
        domain = extract_domain(url)
        matched = citation_by_canon.get(canon) or citation_by_domain.get(domain)

        website, clean_domain, resolved_title = resolve_website_and_title(
            url,
            md_label or (str(matched.get("title") or "") if matched else ""),
        )

        # Avoid ugly bare URL as title when a cleaner domain/label exists
        title = resolved_title
        if re.match(r"^https?://", title, re.IGNORECASE):
            title = website or clean_domain or url

        description = ""
        if matched and matched.get("snippet"):
            description = str(matched.get("snippet")).strip()[:180]

        cards.append(
            {
                "kind": "link_card",
                "url": url,
                "domain": clean_domain or domain,
                "site_name": website or clean_domain or domain,
                "title": title,
                "description": description,
            }
        )

    return cards
