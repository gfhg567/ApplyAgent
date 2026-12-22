"""Integration tests for browser-source extraction rules (URL building + DOM rules)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from backend.app.config import AppConfig
from backend.app.discovery import browser_rules
from backend.app.discovery.browser_rules import BrowserSearchRule
from backend.app.discovery.catalog import DiscoverySource
from backend.app.discovery.collectors import CollectOutcome, LoginBrowserCollector
from backend.app.discovery.extract import RawJobCard
from backend.app.discovery.service import DiscoveryService
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.policy.redaction import RedactionGuard
from backend.app.registry.service import CompanyRegistryService


class _StubBrowserCollector:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []
        self.closed = False

    def collect(
        self,
        source: DiscoverySource,
        url: str,
        *,
        limit: int,
        note: str = "",
    ) -> CollectOutcome:
        self.calls.append(
            {"source_id": source.id, "url": url, "limit": limit, "note": note}
        )
        card = RawJobCard(
            company_name="示例公司",
            title="后端开发工程师",
            location="深圳",
            batch_name="",
            external_id="CC1",
            apply_url="https://www.zhaopin.com/jobdetail/CC1.htm",
        )
        return CollectOutcome("ok", f"找到 1 条岗位{note}", (card,))

    def close(self) -> None:
        self.closed = True


def test_service_uses_browser_rule_url_and_city_fallback(tmp_path: Path) -> None:
    db = SQLiteDatabase(tmp_path / "business.sqlite")
    run_migrations(db)
    cfg = AppConfig(app_data_dir=tmp_path / "app-data")
    stub = _StubBrowserCollector()
    service = DiscoveryService(
        registry=CompanyRegistryService(db),
        redaction=RedactionGuard(),
        config=cfg,
        browser_collector=stub,  # type: ignore[arg-type]
    )
    try:
        res = service.search(keyword="后端", city="深圳", source_ids=["zhaopin"], limit=5)
        assert res["total"] == 1
        assert res["items"][0]["title"] == "后端开发工程师"
        assert res["sources"][0]["status"] == "ok"
        call = stub.calls[-1]
        assert call["url"] == (
            "https://www.zhaopin.com/jobs/?kw=%E5%90%8E%E7%AB%AF&jl=765"
        )
        assert call["note"] == ""

        # Unknown city + keyword: search keyword nationwide and add a fallback note.
        res_unknown = service.search(
            keyword="后端", city="不存在的城市", source_ids=["zhaopin"], limit=5
        )
        assert res_unknown["sources"][0]["status"] == "ok"
        call_unknown = stub.calls[-1]
        assert call_unknown["url"] == (
            "https://www.zhaopin.com/jobs/?kw=%E5%90%8E%E7%AB%AF"
        )
        assert "未识别城市" in str(call_unknown["note"])
        assert "未识别城市" in res_unknown["sources"][0]["message"]

        # Unknown city without keyword: guidance instead of opening the browser.
        before = len(stub.calls)
        res_city_only = service.search(city="不存在的城市", source_ids=["zhaopin"])
        assert len(stub.calls) == before
        assert res_city_only["total"] == 0
        assert res_city_only["sources"][0]["status"] == "empty"
        assert "暂不支持城市" in res_city_only["sources"][0]["message"]

        # 51job and Liepin rules also build site-specific city-coded URLs.
        service.search(keyword="后端", city="深圳", source_ids=["51job"], limit=5)
        assert stub.calls[-1]["url"] == (
            "https://we.51job.com/pc/search?keyword=%E5%90%8E%E7%AB%AF"
            "&searchType=2&jobArea=040000"
        )
        service.search(keyword="后端", city="深圳", source_ids=["liepin"], limit=5)
        assert stub.calls[-1]["url"] == (
            "https://www.liepin.com/zhaopin/?key=%E5%90%8E%E7%AB%AF&dqs=050090"
        )
    finally:
        service.close()
        assert stub.closed is True


def test_login_browser_collector_uses_rule_extraction(tmp_path: Path, monkeypatch) -> None:
    requests_seen: list[tuple[str, str]] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server API
            requests_seen.append(("GET", self.path))
            body = """
            <html><body>
              <div class="job-card" data-id="job-100" data-title="后端开发工程师"
                   data-company="示例科技" data-location="深圳·南山区">
                <a href="/job/100.html">查看详情</a>
              </div>
              <div class="job-card" data-id="job-200" data-title="前端开发工程师"
                   data-company="示例网络" data-location="深圳·福田区">
                <a href="/job/200.html">查看详情</a>
              </div>
            </body></html>
            """.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    rule = BrowserSearchRule(
        base_url=f"{base}/search",
        params=(("kw", "{keyword}"), ("city", "{city}")),
        city_codes=(("深圳", "sz"),),
        wait_selectors=(".job-card",),
        extract_js="""() => [...document.querySelectorAll('.job-card')].map((c) => ({
          title: c.dataset.title,
          company: c.dataset.company,
          location: c.dataset.location,
          url: c.querySelector('a').getAttribute('href'),
          external_id: c.dataset.id
        }))""",
    )
    monkeypatch.setitem(browser_rules._RULES, "test-rule", rule)
    source = DiscoverySource(
        id="test-rule",
        name="测试规则渠道",
        group="login",
        access_mode="browser",
        login_requirement="required",
        homepage=base,
        browser_rule="test-rule",
    )
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        discovery_browser_wait_ms=100,
        discovery_browser_headless=True,
        discovery_min_interval_seconds=0.0,
    )
    collector = LoginBrowserCollector(
        config=cfg,
        headless=True,
        wait_ms=100,
        allow_loopback=True,
    )
    try:
        outcome = collector.collect(
            source,
            rule.build_url("后端", "深圳"),
            limit=5,
            note="（未识别城市「示例」，已按关键词检索全部城市）",
        )
    finally:
        collector.close()
        server.shutdown()
        server.server_close()

    assert outcome.status == "ok"
    assert len(outcome.cards) == 2
    assert outcome.cards[0].title == "后端开发工程师"
    assert outcome.cards[0].company_name == "示例科技"
    assert outcome.cards[0].location == "深圳·南山区"
    assert outcome.cards[0].external_id == "job-100"
    assert outcome.cards[0].apply_url == f"{base}/job/100.html"
    assert "未识别城市" in outcome.message
    # Only a read-only GET navigation happened; never a form POST/click.
    assert requests_seen == [("GET", "/search?kw=%E5%90%8E%E7%AB%AF&city=sz")]


def _serve_html(html: str, seen_paths: list[str]):
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server API
            seen_paths.append(self.path)
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


_RULE_EXTRACT_JS = """() => [...document.querySelectorAll('.job-card')].map((c) => ({
  title: c.dataset.title,
  company: c.dataset.company,
  location: c.dataset.location,
  url: c.querySelector('a').getAttribute('href'),
  external_id: c.dataset.id
}))"""


def _card_html(external_id: str, title: str) -> str:
    return (
        f'<div class="job-card" data-id="{external_id}" data-title="{title}" '
        'data-company="示例公司" data-location="深圳">'
        f'<a href="/job/{external_id}.html">查看</a></div>'
    )


def test_login_browser_collector_clicks_whitelisted_next_page(
    tmp_path: Path, monkeypatch
) -> None:
    seen_paths: list[str] = []
    page2_cards = _card_html("job-3", "岗位三") + _card_html("job-4", "岗位四")
    html = (
        "<html><body>"
        '<div class="page-container">'
        + _card_html("job-1", "岗位一")
        + _card_html("job-2", "岗位二")
        + "</div>"
        '<button class="next-btn" type="button">下一页</button>'
        "<script>"
        f"const page2 = {json.dumps(page2_cards, ensure_ascii=False)};"
        "let page = 1;"
        "const btn = document.querySelector('.next-btn');"
        "btn.addEventListener('click', () => {"
        "  if (page === 1) {"
        "    page = 2;"
        "    document.querySelector('.page-container').innerHTML = page2;"
        "    btn.disabled = true;"
        "  }"
        "});"
        "</script></body></html>"
    )
    server, base = _serve_html(html, seen_paths)
    rule = BrowserSearchRule(
        base_url=f"{base}/search",
        params=(("kw", "{keyword}"),),
        wait_selectors=(".page-container",),
        extract_js=_RULE_EXTRACT_JS,
        next_page_selector=".next-btn",
        max_pages=5,
    )
    monkeypatch.setitem(browser_rules._RULES, "paged-rule", rule)
    source = DiscoverySource(
        id="paged-rule",
        name="分页规则渠道",
        group="login",
        access_mode="browser",
        login_requirement="required",
        homepage=base,
        browser_rule="paged-rule",
    )
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        discovery_browser_wait_ms=30,
        discovery_browser_headless=True,
        discovery_min_interval_seconds=0.0,
    )
    collector = LoginBrowserCollector(
        config=cfg, headless=True, wait_ms=30, allow_loopback=True
    )
    try:
        outcome = collector.collect(source, rule.build_url("后端", ""), limit=10)
    finally:
        collector.close()
        server.shutdown()
        server.server_close()
    assert outcome.status == "ok"
    assert [c.title for c in outcome.cards] == ["岗位一", "岗位二", "岗位三", "岗位四"]
    assert [c.external_id for c in outcome.cards] == ["job-1", "job-2", "job-3", "job-4"]
    assert len(seen_paths) == 1


def test_login_browser_collector_adds_partial_login_gate_note(
    tmp_path: Path, monkeypatch
) -> None:
    seen_paths: list[str] = []
    html = (
        "<html><body><div class='page-container'>"
        + _card_html("job-1", "岗位一")
        + '<div class="job-list-login-gate">登录查看更多相关职位</div>'
        + "</div></body></html>"
    )
    server, base = _serve_html(html, seen_paths)
    rule = BrowserSearchRule(
        base_url=f"{base}/search",
        params=(("kw", "{keyword}"),),
        wait_selectors=(".page-container",),
        extract_js=_RULE_EXTRACT_JS,
        partial_gate_selector=".job-list-login-gate",
        partial_gate_note="（未登录仅展示前 20 条，登录后可查看更多）",
    )
    monkeypatch.setitem(browser_rules._RULES, "gated-rule", rule)
    source = DiscoverySource(
        id="gated-rule",
        name="部分门禁渠道",
        group="login",
        access_mode="browser",
        login_requirement="required",
        homepage=base,
        browser_rule="gated-rule",
    )
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        discovery_browser_wait_ms=30,
        discovery_browser_headless=True,
        discovery_min_interval_seconds=0.0,
    )
    collector = LoginBrowserCollector(
        config=cfg, headless=True, wait_ms=30, allow_loopback=True
    )
    try:
        outcome = collector.collect(source, rule.build_url("后端", ""), limit=10)
    finally:
        collector.close()
        server.shutdown()
        server.server_close()
    assert outcome.status == "ok"
    assert len(outcome.cards) == 1
    assert "登录后可查看更多" in outcome.message
