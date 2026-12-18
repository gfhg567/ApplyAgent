"""Read-only extraction of job cards from untrusted HTML pages.

The extractor understands two structured formats plus a conservative anchor heuristic:
1. schema.org ``JobPosting`` JSON-LD blocks (common on official ATS career sites).
2. ``data-job-card`` containers with explicit job attributes (used by the local mock site).
3. Plain ``<a href>`` links whose path looks like a job detail page.

Everything extracted is treated as untrusted data: text is stripped of control characters,
whitespace-collapsed and length-capped; links must be public http(s) URLs.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any, Iterator
from urllib.parse import urljoin, urlsplit

from backend.app.discovery.catalog import DiscoverySource
from backend.app.policy.gateway import is_private_or_loopback_host

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+")
_WS_RE = re.compile(r"\s+")
_JOBISH_PATH_RE = re.compile(
    r"(job|jobs|position|positions|career|careers|campus|intern|interns|zhaopin|recruit|apply|detail|offer)",
    re.IGNORECASE,
)
_ID_SEGMENT_RE = re.compile(
    r"(?:^|/)(?:[0-9]{4,}|[0-9a-f]{8,}|[A-Za-z0-9_-]*[0-9]{3,}[A-Za-z0-9_-]*)(?:/|$)"
)
_NON_JOB_PATHS = {
    "/",
    "/login",
    "/register",
    "/signup",
    "/signin",
    "/about",
    "/about-us",
    "/contact",
    "/privacy",
    "/terms",
    "/help",
    "/faq",
    "/download",
    "/app",
    "/index.html",
    "/index.htm",
}
_GENERIC_ANCHOR_SKIP = {
    "查看",
    "查看详情",
    "更多",
    "查看更多",
    "详情",
    "立即申请",
    "投递",
    "申请",
    "全部",
    "首页",
    "登录",
    "注册",
    "next",
    "more",
    "view",
    "details",
    "apply",
}
_BAD_HREF_PREFIXES = (
    "#",
    "javascript:",
    "data:",
    "mailto:",
    "tel:",
    "blob:",
    "file:",
    "about:",
)
_VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}


@dataclass(frozen=True)
class RawJobCard:
    company_name: str
    title: str
    location: str
    batch_name: str
    external_id: str
    apply_url: str


@dataclass(frozen=True)
class ExtractResult:
    cards: tuple[RawJobCard, ...]
    dropped_invalid_urls: int


def clean_text(value: object, max_len: int) -> str:
    """Sanitize untrusted text: strip controls, collapse whitespace, cap length."""
    if not isinstance(value, str):
        return ""
    text = _CONTROL_RE.sub(" ", value)
    text = _WS_RE.sub(" ", text).strip()
    return text[:max_len].strip()


def is_safe_public_url(url: str, *, allow_loopback: bool) -> bool:
    """Allow only http(s) public URLs without embedded credentials."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    if parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    try:
        _ = parsed.port
    except ValueError:
        return False
    if is_private_or_loopback_host(host) and not allow_loopback:
        return False
    return True


def _resolve_href(base_url: str, href: object) -> str | None:
    if not isinstance(href, str):
        return None
    raw = href.strip()
    if not raw or raw.lower().startswith(_BAD_HREF_PREFIXES):
        return None
    try:
        absolute = urljoin(base_url, raw)
        parsed = urlsplit(absolute)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    cleaned = absolute.split("#", 1)[0]
    if len(cleaned) > 2048:
        return None
    return cleaned


def _last_path_segment(url: str) -> str:
    try:
        path = urlsplit(url).path.rstrip("/")
    except ValueError:
        return ""
    seg = path.rsplit("/", 1)[-1] if path else ""
    return clean_text(seg, 120)


def _iter_jsonld_jobpostings(raw_scripts: list[str]) -> Iterator[dict[str, Any]]:
    for raw in raw_scripts:
        text = (raw or "").strip()
        if not text or len(text) > 500_000:
            continue
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            continue
        stack: list[Any] = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, dict):
                if "@graph" in item:
                    stack.append(item["@graph"])
                types = item.get("@type")
                type_list = types if isinstance(types, list) else [types]
                if any(
                    isinstance(t, str) and t.lower() == "jobposting" for t in type_list
                ):
                    yield item


def _jsonld_card(
    item: dict[str, Any], *, base_url: str, allow_loopback: bool
) -> RawJobCard | None:
    title = clean_text(item.get("title"), 200)
    if not title:
        return None
    raw_url = item.get("url")
    resolved = _resolve_href(base_url, raw_url)
    if not resolved or not is_safe_public_url(resolved, allow_loopback=allow_loopback):
        return None
    org = item.get("hiringOrganization")
    company = ""
    if isinstance(org, dict):
        company = clean_text(org.get("name"), 200)
    elif isinstance(org, str):
        company = clean_text(org, 200)
    location = ""
    loc = item.get("jobLocation")
    loc_first = loc[0] if isinstance(loc, list) and loc else loc
    if isinstance(loc_first, dict):
        addr = loc_first.get("address")
        if isinstance(addr, dict):
            parts = [addr.get("addressLocality"), addr.get("addressRegion")]
            joined = " ".join(
                p.strip() for p in parts if isinstance(p, str) and p.strip()
            )
            location = clean_text(joined, 120)
        if not location:
            location = clean_text(loc_first.get("name"), 120)
    elif isinstance(loc_first, str):
        location = clean_text(loc_first, 120)
    ident = item.get("identifier")
    external_id = ""
    if isinstance(ident, dict):
        val = ident.get("value")
        if isinstance(val, (str, int)) and not isinstance(val, bool):
            external_id = clean_text(str(val), 120)
    elif isinstance(ident, (str, int)) and not isinstance(ident, bool):
        external_id = clean_text(str(ident), 120)
    if not external_id:
        external_id = _last_path_segment(resolved)
    return RawJobCard(
        company_name=company or "企业待确认",
        title=title,
        location=location,
        batch_name="",
        external_id=external_id,
        apply_url=resolved,
    )


class _JobHtmlParser(HTMLParser):
    """Collect JSON-LD scripts, ``data-job-card`` containers and plain anchors."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.jsonld_scripts: list[str] = []
        self.data_cards: list[tuple[dict[str, str], str, str]] = []
        self.anchors: list[tuple[str, str]] = []
        self._in_jsonld = False
        self._jsonld_buf: list[str] = []
        self._card_attrs: dict[str, str] | None = None
        self._card_depth = 0
        self._card_href = ""
        self._card_anchor_text: list[str] = []
        self._anchor: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = {k.lower(): (v or "") for k, v in attrs}
        if tag == "script" and "ld+json" in attr.get("type", "").lower():
            self._in_jsonld = True
            self._jsonld_buf = []
            return
        if self._card_attrs is not None:
            if tag not in _VOID_TAGS:
                self._card_depth += 1
        elif "data-job-card" in attr:
            self._card_attrs = attr
            self._card_depth = 1
            self._card_href = ""
            self._card_anchor_text = []
            return
        if tag == "a" and attr.get("href") and self._anchor is None:
            self._anchor = {
                "href": attr["href"],
                "text": [],
                "in_card": self._card_attrs is not None,
            }

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # Self-closing tags never affect card nesting.
        _ = tag, attrs

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._in_jsonld:
            self.jsonld_scripts.append("".join(self._jsonld_buf))
            self._jsonld_buf = []
            self._in_jsonld = False
            return
        if tag == "a" and self._anchor is not None:
            text = clean_text("".join(self._anchor["text"]), 220)
            if self._anchor["in_card"]:
                if not self._card_href:
                    self._card_href = str(self._anchor["href"])
                if not self._card_anchor_text:
                    self._card_anchor_text.append(text)
            else:
                self.anchors.append((str(self._anchor["href"]), text))
            self._anchor = None
        if self._card_attrs is not None:
            self._card_depth -= 1
            if self._card_depth <= 0:
                self.data_cards.append(
                    (
                        self._card_attrs,
                        self._card_href,
                        "".join(self._card_anchor_text).strip(),
                    )
                )
                self._card_attrs = None
                self._card_depth = 0
                self._card_href = ""
                self._card_anchor_text = []

    def handle_data(self, data: str) -> None:
        if self._in_jsonld:
            self._jsonld_buf.append(data)
        if self._anchor is not None:
            self._anchor["text"].append(data)


def _looks_like_job_href(path: str, source: DiscoverySource) -> bool:
    if source.job_href_pattern:
        try:
            return re.search(source.job_href_pattern, path, re.IGNORECASE) is not None
        except re.error:
            return False
    lower = path.lower()
    if not lower or lower in _NON_JOB_PATHS:
        return False
    stripped = lower.strip("/")
    if stripped in ("jobs", "job", "careers", "campus", "interns", "positions", "zhaopin"):
        return False
    if _JOBISH_PATH_RE.search(lower):
        return True
    return bool(_ID_SEGMENT_RE.search(path))


def extract_cards(
    html: str,
    *,
    base_url: str,
    source: DiscoverySource,
    limit: int,
    allow_loopback: bool,
) -> ExtractResult:
    """Extract up to ``limit`` unique job cards from untrusted HTML."""
    parser = _JobHtmlParser()
    try:
        parser.feed((html or "")[:2_000_000])
        parser.close()
    except Exception:
        # Malformed HTML from a live site must never crash a search.
        pass

    max_cards = max(1, limit)
    seen: set[str] = set()
    cards: list[RawJobCard] = []
    dropped = 0

    def add(card: RawJobCard) -> None:
        if card.apply_url in seen or len(cards) >= max_cards:
            return
        seen.add(card.apply_url)
        cards.append(card)

    # 1) JSON-LD JobPosting (richest structured metadata).
    for item in _iter_jsonld_jobpostings(parser.jsonld_scripts):
        if len(cards) >= max_cards:
            break
        raw_url = item.get("url")
        resolved = _resolve_href(base_url, raw_url)
        if resolved and not is_safe_public_url(resolved, allow_loopback=allow_loopback):
            dropped += 1
            continue
        card = _jsonld_card(item, base_url=base_url, allow_loopback=allow_loopback)
        if card is not None:
            add(card)

    # 2) Explicit data-job-card containers (used by the local mock site).
    base_no_query = base_url.split("?", 1)[0].rstrip("/")
    for attrs, href, anchor_text in parser.data_cards:
        if len(cards) >= max_cards:
            break
        resolved = _resolve_href(base_url, href)
        if not resolved:
            dropped += 1
            continue
        if not is_safe_public_url(resolved, allow_loopback=allow_loopback):
            dropped += 1
            continue
        if resolved.split("?", 1)[0].rstrip("/") == base_no_query:
            continue
        title = clean_text(attrs.get("data-job-title") or anchor_text, 200)
        if not title:
            continue
        company = clean_text(attrs.get("data-job-company"), 200) or "企业待确认"
        add(
            RawJobCard(
                company_name=company,
                title=title,
                location=clean_text(attrs.get("data-job-location"), 120),
                batch_name=clean_text(attrs.get("data-job-batch"), 120),
                external_id=clean_text(attrs.get("data-job-external-id"), 120)
                or _last_path_segment(resolved),
                apply_url=resolved,
            )
        )

    # 3) Conservative plain-anchor heuristic for unverified real sites.
    for href, text in parser.anchors:
        if len(cards) >= max_cards:
            break
        resolved = _resolve_href(base_url, href)
        if not resolved:
            continue
        try:
            path = urlsplit(resolved).path or "/"
        except ValueError:
            continue
        if not _looks_like_job_href(path, source):
            continue
        if not is_safe_public_url(resolved, allow_loopback=allow_loopback):
            dropped += 1
            continue
        title = clean_text(text, 200)
        if len(title) < 2 or title.lower() in _GENERIC_ANCHOR_SKIP:
            continue
        add(
            RawJobCard(
                company_name="企业待确认",
                title=title,
                location="",
                batch_name="",
                external_id=_last_path_segment(resolved),
                apply_url=resolved,
            )
        )

    return ExtractResult(cards=tuple(cards), dropped_invalid_urls=dropped)
