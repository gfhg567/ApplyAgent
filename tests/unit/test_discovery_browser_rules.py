"""Unit tests for browser-source search URL builders and DOM extraction rules."""

from __future__ import annotations

from playwright.sync_api import sync_playwright

from backend.app.discovery.browser_rules import (
    get_browser_rule,
    normalize_rule_cards,
)


def test_browser_rule_url_builders_translate_city_codes_and_skip_unknown() -> None:
    zhaopin = get_browser_rule("zhaopin")
    assert zhaopin is not None
    assert zhaopin.city_code("深圳市") == "765"
    assert (
        zhaopin.build_url("后端", "深圳市")
        == "https://www.zhaopin.com/jobs/?kw=%E5%90%8E%E7%AB%AF&jl=765"
    )
    assert (
        zhaopin.build_url("后端", "")
        == "https://www.zhaopin.com/jobs/?kw=%E5%90%8E%E7%AB%AF"
    )
    assert zhaopin.build_url("", "深圳") == "https://www.zhaopin.com/jobs/?jl=765"
    assert (
        zhaopin.build_url("后端", "不存在的城市")
        == "https://www.zhaopin.com/jobs/?kw=%E5%90%8E%E7%AB%AF"
    )

    job51 = get_browser_rule("51job")
    assert job51 is not None
    assert (
        job51.build_url("后端", "深圳")
        == "https://we.51job.com/pc/search?keyword=%E5%90%8E%E7%AB%AF"
        "&searchType=2&jobArea=040000"
    )
    assert (
        job51.build_url("", "北京市")
        == "https://we.51job.com/pc/search?searchType=2&jobArea=010000"
    )

    liepin = get_browser_rule("liepin")
    assert liepin is not None
    assert liepin.build_url("后端", "深圳") == (
        "https://www.liepin.com/zhaopin/?key=%E5%90%8E%E7%AB%AF&dqs=050090"
    )
    assert liepin.build_url("后端", "北京") == (
        "https://www.liepin.com/zhaopin/?key=%E5%90%8E%E7%AB%AF&dqs=010"
    )
    assert (
        liepin.build_url("后端", "不存在的城市")
        == "https://www.liepin.com/zhaopin/?key=%E5%90%8E%E7%AB%AF"
    )
    assert get_browser_rule(None) is None
    assert get_browser_rule("missing") is None


def test_browser_rule_pagination_and_login_gate_metadata() -> None:
    job51 = get_browser_rule("51job")
    assert job51 is not None
    assert job51.next_page_selector == ".el-pagination .btn-next"
    assert job51.max_pages == 10

    zhaopin = get_browser_rule("zhaopin")
    assert zhaopin is not None
    assert zhaopin.next_page_selector == ""
    assert zhaopin.max_pages == 1
    assert zhaopin.partial_gate_selector == ".job-list-login-gate"
    assert "登录后可查看更多" in zhaopin.partial_gate_note


def test_normalize_rule_cards_sanitizes_links_dedupes_and_limits() -> None:
    items: list[object] = [
        {
            "title": "  后端开发\u0007 工程师 ",
            "company": "示例科技",
            "location": "深圳·南山区",
            "batch": "",
            "url": "https://www.zhaopin.com/jobdetail/CC123.htm?x=1#frag",
            "external_id": "CC123",
        },
        {
            # Same URL without fragment counts as duplicate.
            "title": "重复岗位",
            "company": "重复公司",
            "url": "https://www.zhaopin.com/jobdetail/CC123.htm?x=1",
        },
        {
            "title": "内网岗位",
            "url": "http://192.168.1.5/job/1.html",
        },
        {
            "title": "脚本链接",
            "url": "javascript:alert(1)",
        },
        {"title": "", "url": "https://www.zhaopin.com/jobdetail/empty.htm"},
        "not-a-dict",
        {
            # Relative URL, missing company/external id, long location trimmed.
            "title": "相对链接岗位",
            "url": "/job/456.html",
            "location": "x" * 200,
        },
    ]
    cards = normalize_rule_cards(
        items,
        base_url="https://www.zhaopin.com/jobs/",
        limit=5,
        allow_loopback=False,
    )
    assert len(cards) == 2
    first = cards[0]
    assert first.title == "后端开发 工程师"
    assert first.company_name == "示例科技"
    assert first.location == "深圳·南山区"
    assert first.external_id == "CC123"
    assert first.apply_url == "https://www.zhaopin.com/jobdetail/CC123.htm?x=1"
    second = cards[1]
    assert second.title == "相对链接岗位"
    assert second.company_name == "企业待确认"
    assert second.apply_url == "https://www.zhaopin.com/job/456.html"
    assert second.external_id == "456"
    assert len(second.location) == 120

    # Limit caps the result count; non-list input yields nothing.
    assert len(
        normalize_rule_cards(items, base_url="https://www.zhaopin.com/", limit=1)
    ) == 1
    assert normalize_rule_cards(None, base_url="https://www.zhaopin.com/", limit=5) == ()


def test_zhaopin_51job_and_liepin_fixture_extractors() -> None:
    zhaopin_html = """
    <html><body>
      <script>
        __INITIAL_STATE__={"positionList":[
          {"name":"后端开发工程师","companyName":"示例科技","workCity":"深圳",
           "cityDistrict":"南山","streetName":"科技园","number":"CC123J456",
           "positionURL":"https://www.zhaopin.com/jobdetail/CC123J456.htm",
           "salary60":"1-2万"},
          {"name":"全栈工程师","companyName":"第二公司","workCity":"深圳",
           "cityDistrict":"福田",
           "positionURL":"https://www.zhaopin.com/jobdetail/CC999J888.htm"}
        ]}
      </script>
      <div class="job-card"></div>
    </body></html>
    """
    job51_html = """
    <div class="joblist-item">
      <div sensorsname="JobShortExposure"
        sensorsdata="{&quot;jobId&quot;:&quot;174221199&quot;,&quot;jobTitle&quot;:&quot;Java后端开发工程师&quot;,&quot;jobArea&quot;:&quot;深圳·龙华区&quot;}">
        <span class="jname">Java后端开发工程师</span>
        <span class="sal">1-1.5万</span>
        <span class="area">深圳·龙华区</span>
        <span class="cname">示例公司</span>
      </div>
    </div>
    <div class="joblist-item">
      <div sensorsname="JobShortExposure"
        sensorsdata="{&quot;jobId&quot;:&quot;999001&quot;,&quot;jobTitle&quot;:&quot;未知城市岗位&quot;,&quot;jobArea&quot;:&quot;香港&quot;}">
        <span class="cname">另一公司</span>
      </div>
    </div>
    """
    liepin_html = """
    <div class="job-list-box"><div style="margin-bottom: 10px;">
      <div class="_40108OjE3J jobCardPcContainer">
        <a data-nick="job-detail-job-info"
           href="https://www.liepin.com/job/1987351653.shtml?d_sfrom=search_prime&amp;curPage=0">
          <div class="_40108hXUg3 jobDetailBox">
            <div class="_40108ZRrnt jobTitleBox">
              <div class="ellipsis-1" title="招聘AI应用工程师">AI应用工程师</div>
              <div class="_40108FqIpK">
                <span class="_40108vnkqB">【</span>
                <span class="ellipsis-1">深圳-南山区</span>
                <span class="_40108vnkqB">】</span>
              </div>
            </div>
            <span class="_40108qjbMk">15-25k</span>
          </div>
        </a>
        <div class="_40108BUyTz" data-nick="job-detail-company-info">
          <div class="_40108Iqdrx jobCompanyInfoBox">
            <span class="_40108KCzFk companyName ellipsis-1">蜜雪冰城股份有限公司</span>
          </div>
        </div>
      </div>
    </div></div>
    """
    liepin_fallback_html = """
    <div class="result-card">
      <a href="https://www.liepin.com/job/1966666666.shtml">后端工程师</a>
      <span class="company-name">回退公司</span>
      <span class="job-dq-box">北京-海淀</span>
    </div>
    <a href="https://evil.example.com/job/1.shtml">非猎聘链接</a>
    """

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()

        page.set_content(zhaopin_html)
        rule = get_browser_rule("zhaopin")
        assert rule is not None
        cards = normalize_rule_cards(
            page.evaluate(rule.extract_js),
            base_url="https://www.zhaopin.com/jobs/",
            limit=10,
        )
        assert len(cards) == 2
        assert cards[0].title == "后端开发工程师"
        assert cards[0].company_name == "示例科技"
        assert cards[0].location == "深圳 南山 科技园"
        assert cards[0].external_id == "CC123J456"
        assert cards[0].apply_url == (
            "https://www.zhaopin.com/jobdetail/CC123J456.htm"
        )
        assert cards[1].location == "深圳 福田"

        page.set_content(job51_html)
        rule = get_browser_rule("51job")
        assert rule is not None
        cards = normalize_rule_cards(
            page.evaluate(rule.extract_js),
            base_url="https://we.51job.com/pc/search",
            limit=10,
        )
        assert len(cards) == 2
        assert cards[0].title == "Java后端开发工程师"
        assert cards[0].company_name == "示例公司"
        assert cards[0].location == "深圳·龙华区"
        assert cards[0].external_id == "174221199"
        assert cards[0].apply_url == (
            "https://jobs.51job.com/shenzhen/174221199.html"
        )
        assert cards[1].apply_url == "https://jobs.51job.com/all/999001.html"

        page.set_content(liepin_html)
        rule = get_browser_rule("liepin")
        assert rule is not None
        cards = normalize_rule_cards(
            page.evaluate(rule.extract_js),
            base_url="https://www.liepin.com/zhaopin/",
            limit=10,
        )
        assert len(cards) == 1
        assert cards[0].title == "AI应用工程师"
        assert cards[0].company_name == "蜜雪冰城股份有限公司"
        assert cards[0].location == "深圳-南山区"
        assert cards[0].apply_url == (
            "https://www.liepin.com/job/1987351653.shtml"
        )
        assert cards[0].external_id == "1987351653"

        # Anchor-walking fallback when the card wrapper markup changes.
        page.set_content(liepin_fallback_html)
        cards = normalize_rule_cards(
            page.evaluate(rule.extract_js),
            base_url="https://www.liepin.com/zhaopin/",
            limit=10,
        )
        assert len(cards) == 1
        assert cards[0].title == "后端工程师"
        assert cards[0].company_name == "回退公司"
        assert cards[0].location == "北京-海淀"
        browser.close()
