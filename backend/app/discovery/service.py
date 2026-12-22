"""DiscoveryService: unified read-only job search across mainstream recruitment sources.

Search results are normalized into ``JobCard`` dicts, deduplicated and persisted into the
local ``jobs`` registry (``source='discovery:<source_id>'``) so discovered jobs join the
local job library used by recommendations and application lists. No application is ever
created, filled or submitted by discovery; the UI only opens official links externally.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote_plus

import httpx

from backend.app.config import AppConfig
from backend.app.discovery.adapters import probe_company_career_url, run_source_adapter
from backend.app.discovery.browser_rules import get_browser_rule
from backend.app.discovery.catalog import (
    DiscoverySource,
    build_catalog,
    default_search_source_ids,
)
from backend.app.discovery.collectors import (
    CollectOutcome,
    LoginBrowserCollector,
    PublicHttpCollector,
)
from backend.app.discovery.extract import RawJobCard, clean_text
from backend.app.domain.exceptions import ApplyAgentError, PolicyDeniedError
from backend.app.policy.redaction import RedactionGuard
from backend.app.registry.service import CompanyRegistryService, normalize_apply_url

_SOURCE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_WS_RE = re.compile(r"\s+")
_DISCOVERY_SOURCE_PREFIX = "discovery:"


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _card_id(apply_url: str) -> str:
    digest = hashlib.sha1(apply_url.encode("utf-8")).hexdigest()[:12]
    return f"disc-{digest}"


class DiscoveryService:
    """Read-only job discovery service backed by the local SQLite job registry."""

    def __init__(
        self,
        *,
        registry: CompanyRegistryService,
        redaction: RedactionGuard,
        config: AppConfig,
        allow_loopback: bool = False,
        sources: list[DiscoverySource] | None = None,
        http_collector: PublicHttpCollector | None = None,
        browser_collector: LoginBrowserCollector | None = None,
        adapter_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._registry = registry
        self._redaction = redaction
        self._config = config
        self._allow_loopback = allow_loopback
        self._adapter_transport = adapter_transport
        self._sources = list(sources) if sources is not None else build_catalog(config)
        self._sources_by_id = {s.id: s for s in self._sources}
        self._default_ids = default_search_source_ids(self._sources)
        self._http = http_collector or PublicHttpCollector(
            timeout_s=config.discovery_http_timeout_seconds,
            allow_loopback=allow_loopback,
        )
        self._browser = browser_collector or LoginBrowserCollector(
            config=config,
            headless=config.discovery_browser_headless,
            wait_ms=config.discovery_browser_wait_ms,
            allow_loopback=allow_loopback,
        )
        self._min_interval = config.discovery_min_interval_seconds
        self._last_run_at: dict[str, float] = {}
        self._search_lock = threading.Lock()

    # --- public API ---

    def list_sources(self) -> list[dict[str, Any]]:
        defaults = set(self._default_ids)
        items: list[dict[str, Any]] = []
        for source in self._sources:
            payload = source.to_public_dict()
            payload["default_selected"] = source.id in defaults
            items.append(payload)
        return items

    def search(
        self,
        *,
        keyword: str = "",
        city: str = "",
        source_ids: list[str] | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        kw = self._clean_query(keyword, 60)
        ct = self._clean_query(city, 40)
        if not kw and not ct:
            raise ApplyAgentError(
                code="INVALID_INPUT",
                safe_message="请输入岗位关键词或城市",
                retryable=False,
            )
        lim = max(1, min(200, int(limit)))
        selected = self._resolve_sources(source_ids)

        with self._search_lock:
            outcomes: dict[str, CollectOutcome] = {}
            http_sources = [s for s in selected if s.searchable and s.access_mode == "http"]
            browser_sources = [
                s for s in selected if s.searchable and s.access_mode == "browser"
            ]
            manual_sources = [s for s in selected if not s.searchable]

            for src in manual_sources:
                outcomes[src.id] = CollectOutcome(
                    "manual",
                    "该渠道暂无统一搜索入口：请点击渠道名称打开官网自行搜索，或在「企业岗位」维护企业官网入口",
                )

            if http_sources:

                def _run_http(src: DiscoverySource) -> tuple[str, CollectOutcome]:
                    self._respect_rate_limit(src.id)
                    if src.adapter:
                        try:
                            outcome = run_source_adapter(
                                src,
                                keyword=kw,
                                city=ct,
                                limit=lim,
                                timeout_s=self._config.discovery_http_timeout_seconds,
                                transport=self._adapter_transport,
                            )
                        except Exception:
                            outcome = CollectOutcome("error", "渠道检索失败（适配器异常）")
                        return src.id, outcome
                    url = self._build_url(src, kw, ct)
                    return src.id, self._http.collect(src, url, limit=lim)

                with ThreadPoolExecutor(max_workers=min(4, len(http_sources))) as pool:
                    for source_id, outcome in pool.map(_run_http, http_sources):
                        outcomes[source_id] = outcome

            for src in browser_sources:
                rule = get_browser_rule(src.browser_rule)
                city_note = ""
                if rule is not None:
                    if ct and not kw and not rule.city_code(ct):
                        outcomes[src.id] = CollectOutcome(
                            "empty",
                            f"暂不支持城市「{ct}」筛选，请输入岗位关键词后再检索",
                        )
                        continue
                    if ct and not rule.city_code(ct):
                        city_note = f"（未识别城市「{ct}」，已按关键词检索全部城市）"
                    url = rule.build_url(kw, ct)
                else:
                    url = self._build_url(src, kw, ct)
                self._respect_rate_limit(src.id)
                try:
                    outcomes[src.id] = self._browser.collect(
                        src, url, limit=lim, note=city_note
                    )
                except Exception:
                    outcomes[src.id] = CollectOutcome(
                        "error", "只读浏览器检索失败（窗口可能已关闭或站点访问受限）"
                    )

            # Normalize per source first, deduplicating across sources by normalized URL.
            per_source: dict[str, list[dict[str, Any]]] = {}
            seen_urls: set[str] = set()
            for src in selected:
                outcome = outcomes.get(src.id) or CollectOutcome("error", "未执行检索")
                candidates: list[dict[str, Any]] = []
                if outcome.status == "ok":
                    for raw_card in outcome.cards:
                        card = self._normalize_card(src, raw_card, seen_urls)
                        if card is None:
                            continue
                        seen_urls.add(card["_url_key"])
                        candidates.append(card)
                per_source[src.id] = candidates

            # Round-robin across sources so a multi-source search shows every channel fairly.
            cards: list[dict[str, Any]] = []
            cursors = {src.id: 0 for src in selected}
            while len(cards) < lim:
                progressed = False
                for src in selected:
                    if len(cards) >= lim:
                        break
                    queue = per_source.get(src.id, [])
                    index = cursors[src.id]
                    if index < len(queue):
                        cards.append(queue[index])
                        cursors[src.id] = index + 1
                        progressed = True
                if not progressed:
                    break

            saved_new = 0
            counts_by_source: dict[str, int] = {}
            for card in cards:
                source_id = card["source_id"]
                counts_by_source[source_id] = counts_by_source.get(source_id, 0) + 1
                source = self._sources_by_id[source_id]
                imported = self._import_card(source, card)
                if imported is not None:
                    job_id, observed_at, is_existing = imported
                    if not is_existing:
                        saved_new += 1
                    card["job_id"] = job_id
                    card["observed_at"] = observed_at
                card.pop("_url_key", None)

            source_results: list[dict[str, Any]] = []
            for src in selected:
                outcome = outcomes.get(src.id) or CollectOutcome("error", "未执行检索")
                found = len(per_source.get(src.id, []))
                returned = counts_by_source.get(src.id, 0)
                status = outcome.status
                message = outcome.message
                if status == "ok":
                    if returned == 0:
                        if found == 0:
                            status = "empty"
                            message = (
                                "岗位与其它渠道重复或链接无效，已合并去重"
                                if outcome.cards
                                else "未获取到可展示的岗位结果"
                            )
                        else:
                            status = "skipped"
                            message = "已达到本次搜索结果上限，未展示该渠道岗位，可换关键词或提高结果上限"
                    elif returned < found:
                        message = f"{message}；本次展示 {returned} 条"
                source_results.append(
                    {
                        "source_id": src.id,
                        "source_name": src.name,
                        "group": src.group,
                        "status": status,
                        "message": self._redaction.sanitize_text(message)[:300],
                        "count": returned,
                    }
                )
            return {
                "query": {"keyword": kw, "city": ct},
                "items": cards,
                "sources": source_results,
                "total": len(cards),
                "saved_count": saved_new,
                "generated_at": _iso_now(),
            }

    def probe_company_career_url(
        self,
        *,
        url: str,
        keyword: str = "",
        city: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        """Auto-detect ATS type (Beisen/Feishu Hire/Moka/generic) for any company career URL and import jobs."""
        kw = self._clean_query(keyword, 60)
        ct = self._clean_query(city, 40)
        lim = max(1, min(100, int(limit)))
        ats_kind, outcome = probe_company_career_url(
            url,
            keyword=kw,
            city=ct,
            limit=lim,
            timeout_s=self._config.discovery_http_timeout_seconds,
            transport=self._adapter_transport,
        )
        synthetic_source = DiscoverySource(
            id=f"probe-{ats_kind}",
            name=f"官网直连（{ats_kind}）",
            group="ats",
            access_mode="http",
            login_requirement="none",
            homepage=url,
        )
        if outcome.status != "ok" and ats_kind == "generic":
            outcome = self._http.collect(synthetic_source, url, limit=lim)
        cards: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        saved_new = 0
        if outcome.status == "ok":
            for raw_card in outcome.cards:
                card = self._normalize_card(synthetic_source, raw_card, seen_urls)
                if card is None:
                    continue
                seen_urls.add(card["_url_key"])
                imported = self._import_card(synthetic_source, card)
                if imported is not None:
                    job_id, observed_at, is_existing = imported
                    if not is_existing:
                        saved_new += 1
                    card["job_id"] = job_id
                    card["observed_at"] = observed_at
                card.pop("_url_key", None)
                cards.append(card)
                if len(cards) >= lim:
                    break
        return {
            "ats_type": ats_kind,
            "status": outcome.status,
            "message": self._redaction.sanitize_text(outcome.message)[:300],
            "items": cards,
            "total": len(cards),
            "saved_count": saved_new,
        }

    def list_saved_jobs(self, *, limit: int = 50) -> list[dict[str, Any]]:
        lim = max(1, min(200, int(limit)))
        rows = self._registry.list_jobs_by_source_prefix(
            _DISCOVERY_SOURCE_PREFIX, limit=lim
        )
        items: list[dict[str, Any]] = []
        for row in rows:
            source_id = (
                row.source[len(_DISCOVERY_SOURCE_PREFIX) :]
                if row.source.startswith(_DISCOVERY_SOURCE_PREFIX)
                else row.source
            )
            source = self._sources_by_id.get(source_id)
            items.append(
                {
                    "id": _card_id(row.apply_url),
                    "source_id": source_id,
                    "source_name": source.name if source else source_id,
                    "source_group": source.group if source else "public",
                    "company_name": row.company_name,
                    "title": row.title,
                    "location": row.location,
                    "batch_name": row.batch_name,
                    "external_id": row.external_id,
                    "apply_url": row.apply_url,
                    "job_id": row.id,
                    "login_required": bool(
                        source and source.login_requirement == "required"
                    ),
                    "observed_at": row.observed_at,
                }
            )
        return items

    def close(self) -> None:
        close_fn = getattr(self._browser, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass

    # --- internals ---

    @staticmethod
    def _clean_query(value: str, max_len: int) -> str:
        cleaned = _CONTROL_RE.sub(" ", value or "")
        cleaned = _WS_RE.sub(" ", cleaned).strip()
        return cleaned[:max_len]

    @staticmethod
    def _build_url(source: DiscoverySource, keyword: str, city: str) -> str:
        template = source.search_url_template or ""
        try:
            return template.format(keyword=quote_plus(keyword), city=quote_plus(city))
        except (KeyError, IndexError, ValueError):
            return template

    def _resolve_sources(self, source_ids: list[str] | None) -> list[DiscoverySource]:
        if source_ids:
            if len(source_ids) > 20:
                raise ApplyAgentError(
                    code="INVALID_INPUT",
                    safe_message="一次最多选择 20 个检索渠道",
                    retryable=False,
                )
            resolved: list[DiscoverySource] = []
            seen: set[str] = set()
            for raw_id in source_ids:
                sid = (raw_id or "").strip() if isinstance(raw_id, str) else ""
                if not _SOURCE_ID_RE.fullmatch(sid) or sid not in self._sources_by_id:
                    raise ApplyAgentError(
                        code="INVALID_INPUT",
                        safe_message=f"未知的检索渠道：{sid[:40]}",
                        retryable=False,
                    )
                if sid in seen:
                    continue
                seen.add(sid)
                resolved.append(self._sources_by_id[sid])
            return resolved
        return [
            self._sources_by_id[sid]
            for sid in self._default_ids
            if sid in self._sources_by_id
        ]

    def _respect_rate_limit(self, source_id: str) -> None:
        if self._min_interval <= 0:
            self._last_run_at[source_id] = time.monotonic()
            return
        last = self._last_run_at.get(source_id)
        now = time.monotonic()
        if last is not None:
            wait = self._min_interval - (now - last)
            if wait > 0:
                time.sleep(min(wait, self._min_interval))
        self._last_run_at[source_id] = time.monotonic()

    def _normalize_card(
        self,
        source: DiscoverySource,
        raw: RawJobCard,
        seen: set[str],
    ) -> dict[str, Any] | None:
        title = clean_text(raw.title, 200)
        if not title:
            return None
        try:
            _, normalized_url = normalize_apply_url(
                raw.apply_url, allow_loopback=self._allow_loopback
            )
        except (PolicyDeniedError, ApplyAgentError):
            return None
        if len(normalized_url) > 2048 or normalized_url in seen:
            return None
        company = clean_text(raw.company_name, 200) or "企业待确认"
        location = clean_text(raw.location, 120)
        batch = clean_text(raw.batch_name, 120)
        external_id = clean_text(raw.external_id, 120)
        return {
            "id": _card_id(normalized_url),
            "source_id": source.id,
            "source_name": source.name,
            "source_group": source.group,
            "company_name": company,
            "title": title,
            "location": location or None,
            "batch_name": batch or None,
            "external_id": external_id or None,
            "apply_url": normalized_url,
            "job_id": None,
            "login_required": source.login_requirement == "required",
            "observed_at": "",
            "_url_key": normalized_url,
        }

    def _import_card(
        self, source: DiscoverySource, card: dict[str, Any]
    ) -> tuple[str, str, bool] | None:
        try:
            res = self._registry.import_job(
                company_name=card["company_name"],
                title=card["title"],
                apply_url=card["apply_url"],
                external_id=card["external_id"],
                batch_name=card["batch_name"],
                location=card["location"],
                source=f"{_DISCOVERY_SOURCE_PREFIX}{source.id}",
                allow_loopback=self._allow_loopback,
            )
        except (ApplyAgentError, PolicyDeniedError):
            return None
        return res.job.id, res.job.observed_at, res.is_existing_job
