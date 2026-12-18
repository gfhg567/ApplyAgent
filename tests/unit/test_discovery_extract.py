"""Unit tests for read-only discovery parsing, login-gate detection and source catalog."""

from __future__ import annotations

from backend.app.config import AppConfig
from backend.app.discovery.catalog import (
    DiscoverySource,
    build_catalog,
    default_search_source_ids,
)
from backend.app.discovery.collectors import detect_login_gate
from backend.app.discovery.extract import extract_cards, is_safe_public_url

_PUBLIC_SOURCE = DiscoverySource(
    id="sample",
    name="示例公开来源",
    group="public",
    access_mode="http",
    login_requirement="none",
    homepage="https://careers.example.com/",
)


def test_catalog_covers_mainstream_public_login_and_ats_sources() -> None:
    sources = build_catalog(AppConfig())
    by_id = {s.id: s for s in sources}
    for expected in (
        "yingjiesheng",
        "nowcoder",
        "iguopin",
        "ncss",
        "gaoxiaojob",
        "campus_career",
        "boss",
        "zhaopin",
        "51job",
        "liepin",
        "shixiseng",
        "lagou",
        "beisen",
        "beisen-cmhk",
        "beisen-sany",
        "beisen-chinacuc",
        "beisen-govee",
        "moka",
        "dayee",
        "nowcoder_ats",
        "zhilian_ats",
        "51job_ats",
        "self_hosted",
    ):
        assert expected in by_id, f"missing discovery source {expected}"

    # Login-gated mainstream sources must use the visible browser + required login.
    for login_id in ("boss", "zhaopin", "51job", "liepin", "shixiseng", "lagou"):
        src = by_id[login_id]
        assert src.group == "login"
        assert src.access_mode == "browser"
        assert src.login_requirement == "required"
        assert src.searchable
    # Zhaopin, 51job and Liepin have dedicated DOM extraction rules.
    for rule_id in ("zhaopin", "51job", "liepin"):
        assert by_id[rule_id].browser_rule == rule_id
        assert by_id[rule_id].search_url_template is None
    assert by_id["boss"].browser_rule is None

    # Verified real adapters: nowcoder, 24365 (ncss), Beisen tenants and live-verified
    # Zhaopin / 51job browser extraction rules.
    assert {src.id for src in sources if src.verified} == {
        "nowcoder",
        "ncss",
        "beisen-cmhk",
        "beisen-sany",
        "beisen-chinacuc",
        "beisen-govee",
        "zhaopin",
        "51job",
    }
    assert by_id["nowcoder"].access_mode == "http"
    assert by_id["nowcoder"].adapter == "nowcoder"
    assert by_id["ncss"].adapter == "ncss"
    assert by_id["beisen-cmhk"].adapter == "beisen_zhiye"
    assert by_id["beisen-cmhk"].group == "ats"
    # Additional Beisen tenants rely on portal-id auto discovery and cover campus + intern.
    for tenant_id in ("beisen-sany", "beisen-chinacuc", "beisen-govee"):
        assert by_id[tenant_id].adapter == "beisen_zhiye"
        assert by_id[tenant_id].group == "ats"
        assert by_id[tenant_id].option("portal_id") is None
    assert by_id["beisen-sany"].option("category_ids") == (2, 3)
    assert by_id["beisen-chinacuc"].option("category_ids") == (2, 3)
    assert by_id["beisen-govee"].option("category_ids") == (2,)
    # Zhaopin and 51job extraction rules were verified against live pages; Liepin is
    # currently blocked by IP security verification so it stays honestly unverified.
    assert by_id["zhaopin"].verified is True
    assert by_id["51job"].verified is True
    for login_id in ("liepin", "boss", "shixiseng", "lagou"):
        assert by_id[login_id].verified is False
    assert by_id["yingjiesheng"].verified is False
    assert by_id["beisen"].verified is False
    assert "mock-ats" not in by_id
    assert "mock-ats-login" not in by_id

    # Production defaults use the verified real adapters; login/browser channels stay opt-in.
    defaults = default_search_source_ids(sources)
    assert defaults == [
        "nowcoder",
        "ncss",
        "beisen-cmhk",
        "beisen-sany",
        "beisen-chinacuc",
        "beisen-govee",
    ]
    for login_id in ("boss", "zhaopin", "51job", "liepin"):
        assert login_id not in defaults
    assert "yingjiesheng" not in defaults


def test_catalog_adds_verified_mock_sources_and_prefers_them_as_default() -> None:
    cfg = AppConfig(discovery_mock_base_url="http://127.0.0.1:18080")
    sources = build_catalog(cfg)
    by_id = {s.id: s for s in sources}
    assert by_id["mock-ats"].verified is True
    assert by_id["mock-ats"].access_mode == "http"
    assert by_id["mock-ats-login"].verified is True
    assert by_id["mock-ats-login"].login_requirement == "required"
    assert by_id["mock-ats-login"].access_mode == "browser"
    assert default_search_source_ids(sources) == ["mock-ats"]


def test_extract_jsonld_jobposting_and_sanitizes_untrusted_fields() -> None:
    html = """
    <html><head>
    <script type="application/ld+json">
    {"@context":"https://schema.org","@graph":[
      {"@type":"JobPosting","title":"  后端开发工程师\\u0007  ","url":"https://careers.example.com/jobs/1001",
       "hiringOrganization":{"@type":"Organization","name":"示例科技"},
       "jobLocation":{"address":{"addressLocality":"深圳","addressRegion":"广东"}},
       "identifier":{"value":"J-1001"}},
      {"@type":"JobPosting","title":"内网岗位","url":"http://192.168.1.5/jobs/2",
       "hiringOrganization":{"name":"危险公司"}}
    ]}
    </script>
    </head><body></body></html>
    """
    result = extract_cards(
        html,
        base_url="https://careers.example.com/search?q=后端",
        source=_PUBLIC_SOURCE,
        limit=10,
        allow_loopback=False,
    )
    assert len(result.cards) == 1
    card = result.cards[0]
    assert card.title == "后端开发工程师"
    assert card.company_name == "示例科技"
    assert card.location == "深圳 广东"
    assert card.external_id == "J-1001"
    assert card.apply_url == "https://careers.example.com/jobs/1001"
    assert result.dropped_invalid_urls == 1


def test_extract_data_cards_and_plain_anchors_dedupes_and_blocks_unsafe_links() -> None:
    html = """
    <html><body>
      <article data-job-card data-job-company="星海科技" data-job-title="前端开发工程师"
        data-job-location="深圳" data-job-batch="2027 校招" data-job-external-id="FE-1">
        <a href="/jobs/fe-1">查看详情</a>
      </article>
      <article data-job-card data-job-company="坏链接公司" data-job-title="危险岗位">
        <a href="http://10.0.0.8/jobs/evil">查看详情</a>
      </article>
      <a href="/about">关于我们</a>
      <a href="javascript:alert(1)">后端岗位</a>
      <a href="/jobs/12345">数据分析师</a>
      <a href="/jobs/12345">重复岗位</a>
    </body></html>
    """
    result = extract_cards(
        html,
        base_url="https://careers.example.com/search",
        source=_PUBLIC_SOURCE,
        limit=10,
        allow_loopback=False,
    )
    urls = [c.apply_url for c in result.cards]
    assert urls == [
        "https://careers.example.com/jobs/fe-1",
        "https://careers.example.com/jobs/12345",
    ]
    assert result.cards[0].company_name == "星海科技"
    assert result.cards[0].batch_name == "2027 校招"
    assert result.cards[0].external_id == "FE-1"
    assert result.cards[1].title == "数据分析师"
    assert result.dropped_invalid_urls == 1


def test_extract_respects_limit_and_loopback_allowance() -> None:
    html = """
    <html><body>
      <article data-job-card data-job-company="本地模拟" data-job-title="后端开发工程师"
        data-job-location="深圳" data-job-batch="2027 校招" data-job-external-id="mock-backend">
        <a href="/discovery/jobs/mock-backend">查看详情</a>
      </article>
    </body></html>
    """
    blocked = extract_cards(
        html,
        base_url="http://127.0.0.1:18080/discovery/jobs?keyword=后端",
        source=_PUBLIC_SOURCE,
        limit=5,
        allow_loopback=False,
    )
    assert blocked.cards == ()
    assert blocked.dropped_invalid_urls == 1

    allowed = extract_cards(
        html,
        base_url="http://127.0.0.1:18080/discovery/jobs?keyword=后端",
        source=_PUBLIC_SOURCE,
        limit=5,
        allow_loopback=True,
    )
    assert len(allowed.cards) == 1
    assert allowed.cards[0].apply_url == "http://127.0.0.1:18080/discovery/jobs/mock-backend"

    two = """
    <article data-job-card data-job-company="A" data-job-title="岗位一"><a href="/jobs/1">x</a></article>
    <article data-job-card data-job-company="B" data-job-title="岗位二"><a href="/jobs/2">x</a></article>
    """
    limited = extract_cards(
        two,
        base_url="https://careers.example.com/",
        source=_PUBLIC_SOURCE,
        limit=1,
        allow_loopback=False,
    )
    assert len(limited.cards) == 1
    assert limited.cards[0].title == "岗位一"


def test_is_safe_public_url_boundaries() -> None:
    assert is_safe_public_url("https://careers.example.com/jobs/1", allow_loopback=False)
    assert not is_safe_public_url("javascript:alert(1)", allow_loopback=False)
    assert not is_safe_public_url("file:///C:/Windows/win.ini", allow_loopback=False)
    assert not is_safe_public_url("https://user:pass@example.com/jobs/1", allow_loopback=False)
    assert not is_safe_public_url("http://127.0.0.1:18080/jobs/1", allow_loopback=False)
    assert not is_safe_public_url("http://localhost:18080/jobs/1", allow_loopback=False)
    assert not is_safe_public_url("http://10.1.2.3/jobs/1", allow_loopback=False)
    assert is_safe_public_url("http://127.0.0.1:18080/jobs/1", allow_loopback=True)


def test_detect_login_gate_conservative_heuristics() -> None:
    assert detect_login_gate("https://www.zhipin.com/web/geek/job?query=x", "<html>岗位列表 登录</html>") == "none"
    assert detect_login_gate("https://www.zhipin.com/web/user/?ka=header-login", "<html></html>") == "login"
    assert detect_login_gate("https://example.com/captcha?next=/jobs", "<html></html>") == "captcha"
    assert (
        detect_login_gate(
            "https://example.com/jobs",
            '<html><form><input type="password" name="pw" /></form></html>',
        )
        == "login"
    )
    assert detect_login_gate("https://example.com/jobs", "<html><h1>请完成安全验证</h1></html>") == "captcha"
    assert (
        detect_login_gate(
            "https://www.zhaopin.com/jobs/",
            "<html><title>Security Verification</title>"
            "<body>Verifying the safety of the connection.</body></html>",
        )
        == "captcha"
    )
    assert detect_login_gate("https://example.com/jobs", "<html><p>请登录后查看岗位详情</p></html>") == "login"
    assert (
        detect_login_gate(
            "http://127.0.0.1:18080/discovery/jobs?require_login=1&keyword=x",
            "<html><h1>本地模拟网申岗位</h1><article data-job-card></article></html>",
        )
        == "none"
    )
