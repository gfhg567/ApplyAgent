"""Mainstream recruitment-source catalog for read-only job discovery.

Sources are grouped into:
- ``public``: official/public job boards readable without login (HTTP or headless browser).
- ``login``: 登录型来源 that open a visible browser window; the user logs in personally and
  the persistent ``job-discovery`` profile reuses that session. Never auto-login / captcha bypass.
- ``ats``: ATS platforms / company career sites without a unified public search entry
  (metadata only; user opens the official site or maintains the company directory).

Real-site search entries and HTML parsing are heuristic and marked ``verified=False``:
they must be validated against the live sites before being described as supported.
Mock sources (``verified=True``) exist only in local-mock/demo mode for deterministic tests.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from backend.app.config import AppConfig

SourceGroup = Literal["public", "login", "ats"]
AccessMode = Literal["http", "browser"]
LoginRequirement = Literal["none", "optional", "required"]

GROUP_LABELS: dict[str, str] = {
    "public": "免登录公开来源",
    "login": "需登录来源（可见浏览器人工登录）",
    "ats": "ATS 平台与企业官网",
}

_UNVERIFIED_NOTE = (
    "实验性渠道：搜索入口与页面解析规则尚未在真实站点逐项验证，"
    "可能因站点改版、登录墙或反爬而失败；失败时可打开官网自行搜索或直接粘贴岗位链接。"
)


@dataclass(frozen=True)
class DiscoverySource:
    id: str
    name: str
    group: SourceGroup
    access_mode: AccessMode
    login_requirement: LoginRequirement
    homepage: str
    search_url_template: str | None = None
    job_href_pattern: str | None = None
    verified: bool = False
    notes: str = ""
    # Dedicated read-only adapter key (backend.app.discovery.adapters); real sites use adapters
    # after validation instead of the generic HTML heuristic.
    adapter: str | None = None
    adapter_config: tuple[tuple[str, Any], ...] = ()
    # Dedicated DOM extraction rule key for login/browser sources
    # (backend.app.discovery.browser_rules).
    browser_rule: str | None = None

    @property
    def searchable(self) -> bool:
        return bool(self.search_url_template or self.adapter or self.browser_rule)

    def option(self, key: str, default: Any = None) -> Any:
        for k, v in self.adapter_config:
            if k == key:
                return v
        return default

    def to_public_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "group": self.group,
            "group_label": GROUP_LABELS.get(self.group, self.group),
            "access_mode": self.access_mode,
            "login_requirement": self.login_requirement,
            "homepage": self.homepage,
            "searchable": self.searchable,
            "verified": self.verified,
            "notes": self.notes,
        }


BUILTIN_SOURCES: tuple[DiscoverySource, ...] = (
    # --- 免登录公开来源 ---
    DiscoverySource(
        id="yingjiesheng",
        name="应届生求职网",
        group="public",
        access_mode="http",
        login_requirement="none",
        homepage="https://www.yingjiesheng.com/",
        search_url_template="https://s.yingjiesheng.com/search.php?keyword={keyword}",
        notes=_UNVERIFIED_NOTE,
    ),
    DiscoverySource(
        id="nowcoder",
        name="牛客网（校招）",
        group="public",
        access_mode="http",
        login_requirement="none",
        homepage="https://www.nowcoder.com/jobs/school/jobs",
        adapter="nowcoder",
        verified=True,
        notes="已实测：只读调用牛客校招公开检索接口，支持关键词/城市/翻页，返回公司、岗位、城市、届别与官方岗位详情链接。",
    ),
    DiscoverySource(
        id="iguopin",
        name="国聘",
        group="public",
        access_mode="http",
        login_requirement="none",
        homepage="https://www.iguopin.com/",
        search_url_template=None,
        notes="暂无稳定的公开搜索入口，点击可打开官网自行搜索；" + _UNVERIFIED_NOTE,
    ),
    DiscoverySource(
        id="ncss",
        name="24365 国家大学生就业服务平台",
        group="public",
        access_mode="http",
        login_requirement="none",
        homepage="https://job.ncss.cn/student/jobs/index.html",
        adapter="ncss",
        verified=True,
        notes="已实测：只读调用 24365 官网职位列表公开接口，支持关键词与主要城市代码过滤，返回官方职位详情链接。",
    ),
    DiscoverySource(
        id="gaoxiaojob",
        name="高校人才网",
        group="public",
        access_mode="http",
        login_requirement="none",
        homepage="https://www.gaoxiaojob.com/",
        search_url_template=None,
        notes="高校/事业单位招聘信息，暂无稳定公开搜索入口，点击可打开官网自行搜索。",
    ),
    DiscoverySource(
        id="campus_career",
        name="高校就业信息网",
        group="public",
        access_mode="http",
        login_requirement="none",
        homepage="https://www.ncss.cn/",
        search_url_template=None,
        notes="各高校就业信息网入口各不相同，可在官网或目标高校就业网内检索。",
    ),
    # --- 需登录来源（登录型来源：可见浏览器人工登录） ---
    DiscoverySource(
        id="boss",
        name="BOSS直聘",
        group="login",
        access_mode="browser",
        login_requirement="required",
        homepage="https://www.zhipin.com/",
        search_url_template="https://www.zhipin.com/web/geek/job?query={keyword}&city=100010000",
        notes="勾选后会打开可见浏览器窗口，请在窗口中由你本人扫码/验证码登录，再点击「已完成登录，继续搜索」。"
        + _UNVERIFIED_NOTE,
    ),
    DiscoverySource(
        id="zhaopin",
        name="智联招聘",
        group="login",
        access_mode="browser",
        login_requirement="required",
        homepage="https://www.zhaopin.com/",
        browser_rule="zhaopin",
        verified=True,
        notes="已实测：内置智联招聘岗位卡片提取规则（支持关键词与常用城市代码筛选）；"
        "勾选后会打开可见浏览器窗口，如出现登录/安全验证请由你本人完成后再点击"
        "「已完成登录，继续搜索」，全程只读。",
    ),
    DiscoverySource(
        id="51job",
        name="前程无忧",
        group="login",
        access_mode="browser",
        login_requirement="required",
        homepage="https://www.51job.com/",
        browser_rule="51job",
        verified=True,
        notes="已实测：内置前程无忧岗位卡片提取规则（支持关键词与常用城市代码筛选）；"
        "勾选后会打开可见浏览器窗口，如出现登录/安全验证请由你本人完成后再点击"
        "「已完成登录，继续搜索」，全程只读。",
    ),
    DiscoverySource(
        id="liepin",
        name="猎聘",
        group="login",
        access_mode="browser",
        login_requirement="required",
        homepage="https://www.liepin.com/",
        browser_rule="liepin",
        notes="已内置猎聘岗位卡片提取规则（支持关键词与北京/上海/天津/重庆/广州/深圳城市码），"
        "站点存在安全验证与访问限制，读取结果可能需本人完成验证或仅读取当前页；"
        "勾选后会打开可见浏览器窗口，请由你本人完成登录/安全验证后再点击「已完成登录，继续搜索」，全程只读。",
    ),
    DiscoverySource(
        id="shixiseng",
        name="实习僧",
        group="login",
        access_mode="browser",
        login_requirement="required",
        homepage="https://www.shixiseng.com/",
        search_url_template="https://www.shixiseng.com/interns?keyword={keyword}&city={city}",
        notes="实习/校招岗位；勾选后会打开可见浏览器窗口，请由你本人完成登录/验证后继续检索；"
        + _UNVERIFIED_NOTE,
    ),
    DiscoverySource(
        id="lagou",
        name="拉勾",
        group="login",
        access_mode="browser",
        login_requirement="required",
        homepage="https://www.lagou.com/",
        search_url_template="https://www.lagou.com/wn/jobs?kd={keyword}&city={city}",
        notes="勾选后会打开可见浏览器窗口，请由你本人完成登录/验证后继续检索；" + _UNVERIFIED_NOTE,
    ),
    # --- ATS 平台与企业官网（暂无统一公开搜索入口） ---
    DiscoverySource(
        id="beisen",
        name="北森（其他企业租户）",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="https://www.zhiye.com/",
        search_url_template=None,
        notes="各企业使用独立子域（*.zhiye.com），已接入多个企业校招租户（见下方各租户渠道）；适配器支持从租户门户页自动识别配置，补充租户种子即可扩展。",
    ),
    DiscoverySource(
        id="beisen-cmhk",
        name="招商局集团招聘官网（北森）",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="https://cmhk.zhiye.com/custom/xy?hideAll=true",
        adapter="beisen_zhiye",
        adapter_config=(
            ("tenant_base_url", "https://cmhk.zhiye.com"),
            ("portal_id", "7dfc16d8-3645-4b4a-ab75-eb3575bbb1fa"),
            ("category_ids", (2,)),
            ("tenant_name", "招商局集团"),
        ),
        verified=True,
        notes="已实测：只读调用北森招聘门户公开职位接口（招商局集团校招租户），支持关键词、城市筛选与翻页；官方岗位详情页在 cmhk.zhiye.com。后续可按同样方式扩展其他北森企业租户。",
    ),
    DiscoverySource(
        id="beisen-sany",
        name="三一集团招聘官网（北森）",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="https://sany.zhiye.com/",
        adapter="beisen_zhiye",
        adapter_config=(
            ("tenant_base_url", "https://sany.zhiye.com"),
            ("category_ids", (2, 3)),
            ("tenant_name", "三一集团"),
        ),
        verified=True,
        notes="已实测：只读调用北森招聘门户公开职位接口（三一集团校招与实习生租户，门户配置自动识别），支持关键词、城市筛选与翻页；官方岗位详情页在 sany.zhiye.com。",
    ),
    DiscoverySource(
        id="beisen-chinacuc",
        name="中国联合工程招聘官网（北森）",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="https://chinacuc.zhiye.com/",
        adapter="beisen_zhiye",
        adapter_config=(
            ("tenant_base_url", "https://chinacuc.zhiye.com"),
            ("category_ids", (2, 3)),
            ("tenant_name", "中国联合工程有限公司"),
        ),
        verified=True,
        notes="已实测：只读调用北森招聘门户公开职位接口（中国联合工程校招与实习生租户，门户配置自动识别），支持关键词、城市筛选与翻页；官方岗位详情页在 chinacuc.zhiye.com。",
    ),
    DiscoverySource(
        id="beisen-govee",
        name="智岩科技招聘官网（北森）",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="https://govee.zhiye.com/",
        adapter="beisen_zhiye",
        adapter_config=(
            ("tenant_base_url", "https://govee.zhiye.com"),
            ("category_ids", (2,)),
            ("tenant_name", "智岩科技"),
        ),
        verified=True,
        notes="已实测：只读调用北森招聘门户公开职位接口（智岩科技校招租户，门户配置自动识别），支持关键词、城市筛选与翻页；官方岗位详情页在 govee.zhiye.com。",
    ),
    DiscoverySource(
        id="beisen-lixiang",
        name="理想汽车招聘官网（北森）",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="https://lixiang.zhiye.com/",
        adapter="beisen_zhiye",
        adapter_config=(
            ("tenant_base_url", "https://lixiang.zhiye.com"),
            ("category_ids", (2, 3)),
            ("tenant_name", "理想汽车"),
        ),
        verified=False,
        notes="北森通用适配器扩展租户（理想汽车校招/实习），门户配置自动识别；" + _UNVERIFIED_NOTE,
    ),
    DiscoverySource(
        id="beisen-byd",
        name="比亚迪招聘官网（北森）",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="https://byd.zhiye.com/",
        adapter="beisen_zhiye",
        adapter_config=(
            ("tenant_base_url", "https://byd.zhiye.com"),
            ("category_ids", (2, 3)),
            ("tenant_name", "比亚迪"),
        ),
        verified=False,
        notes="北森通用适配器扩展租户（比亚迪校招/实习），门户配置自动识别；" + _UNVERIFIED_NOTE,
    ),
    DiscoverySource(
        id="beisen-hikvision",
        name="海康威视招聘官网（北森）",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="https://hikvision.zhiye.com/",
        adapter="beisen_zhiye",
        adapter_config=(
            ("tenant_base_url", "https://hikvision.zhiye.com"),
            ("category_ids", (2, 3)),
            ("tenant_name", "海康威视"),
        ),
        verified=False,
        notes="北森通用适配器扩展租户（海康威视校招/实习），门户配置自动识别；" + _UNVERIFIED_NOTE,
    ),
    DiscoverySource(
        id="feishu-hire",
        name="飞书招聘（*.jobs.feishu.cn）",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="https://www.feishu.cn/product/hire",
        search_url_template=None,
        notes="已内置飞书招聘（*.jobs.feishu.cn）通用只读适配器；支持直接传入任意企业的飞书校招官网链接自动抓岗。",
    ),
    DiscoverySource(
        id="feishu-bytedance",
        name="字节跳动招聘官网（飞书招聘）",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="https://jobs.bytedance.com/campus/position",
        adapter="feishu_hire",
        adapter_config=(
            ("tenant_base_url", "https://jobs.bytedance.com"),
            ("portal_path", "campus"),
            ("portal_type", 3),
            ("tenant_name", "字节跳动"),
        ),
        verified=False,
        notes="飞书招聘通用适配器（字节跳动校招/实习）；" + _UNVERIFIED_NOTE,
    ),
    DiscoverySource(
        id="feishu-xiaomi",
        name="小米招聘官网（飞书招聘）",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="https://xiaomi.jobs.feishu.cn/campus/position",
        adapter="feishu_hire",
        adapter_config=(
            ("tenant_base_url", "https://xiaomi.jobs.feishu.cn"),
            ("portal_path", "campus"),
            ("portal_type", 2),
            ("tenant_name", "小米"),
        ),
        verified=False,
        notes="飞书招聘通用适配器（小米校招/实习）；" + _UNVERIFIED_NOTE,
    ),
    DiscoverySource(
        id="moka",
        name="Moka（*.mokahr.com）",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="https://www.mokahr.com/",
        search_url_template=None,
        notes="已内置 Moka（*.mokahr.com / app.mokahr.com）通用只读适配器；支持传入任意 Moka 企业校招链接自动抓岗。",
    ),
    DiscoverySource(
        id="dayee",
        name="用友大易",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="https://www.dayee.com/",
        search_url_template=None,
        notes="各企业使用独立招聘站点，无统一搜索入口；请打开目标企业官网或在「企业岗位」维护入口。",
    ),
    DiscoverySource(
        id="nowcoder_ats",
        name="牛客企业招聘站",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="https://www.nowcoder.com/",
        search_url_template=None,
        notes="企业专属牛客招聘页无统一入口；可在企业官网或「企业岗位」维护入口。",
    ),
    DiscoverySource(
        id="zhilian_ats",
        name="智联企业站",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="https://www.zhaopin.com/",
        search_url_template=None,
        notes="企业专属智联招聘主页无统一搜索入口；可在企业官网或「企业岗位」维护入口。",
    ),
    DiscoverySource(
        id="51job_ats",
        name="前程无忧企业站",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="https://www.51job.com/",
        search_url_template=None,
        notes="企业专属前程无忧招聘主页无统一搜索入口；可在企业官网或「企业岗位」维护入口。",
    ),
    DiscoverySource(
        id="self_hosted",
        name="企业校招官网（自建站）",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="",
        search_url_template=None,
        notes="无统一入口；请在「企业岗位」维护企业官网地址，或直接粘贴岗位链接创建投递任务。",
    ),
)


def build_catalog(config: AppConfig) -> list[DiscoverySource]:
    """Return builtin sources plus local mock sources when running in demo/test mode."""
    sources = list(BUILTIN_SOURCES)
    base = (config.discovery_mock_base_url or "").strip().rstrip("/")
    if base:
        sources.extend(
            [
                DiscoverySource(
                    id="mock-ats",
                    name="本地模拟招聘站（免登录）",
                    group="public",
                    access_mode="http",
                    login_requirement="none",
                    homepage=f"{base}/discovery/jobs",
                    search_url_template=f"{base}/discovery/jobs?keyword={{keyword}}&city={{city}}",
                    job_href_pattern=r"/discovery/jobs/[A-Za-z0-9_-]+$",
                    verified=True,
                    notes="本地演示/测试数据：用于验证岗位检索、去重收录与「查看」跳转官方链接流程。",
                ),
                DiscoverySource(
                    id="mock-ats-login",
                    name="本地模拟招聘站（需登录）",
                    group="login",
                    access_mode="browser",
                    login_requirement="required",
                    homepage=f"{base}/discovery/jobs",
                    search_url_template=(
                        f"{base}/discovery/jobs?require_login=1&keyword={{keyword}}&city={{city}}"
                    ),
                    job_href_pattern=r"/discovery/jobs/[A-Za-z0-9_-]+$",
                    verified=True,
                    notes="本地演示/测试数据：需在打开的可见浏览器窗口中由本人完成模拟登录，再继续检索。",
                ),
            ]
        )
    return sources


def default_search_source_ids(sources: list[DiscoverySource]) -> list[str]:
    """Default channels: HTTP public sources; prefer verified ones when present.

    Demo/test mode always prefers verified mock sources so deterministic runs never hit the
    network; production prefers verified real adapters. Browser channels (public SPA or
    login-required) are always explicit opt-in so ordinary searches never pop up windows.
    """
    candidates = [
        s
        for s in sources
        if s.searchable and s.access_mode == "http" and s.login_requirement == "none"
    ]
    mock_verified = [s.id for s in candidates if s.verified and s.id.startswith("mock-")]
    if mock_verified:
        return mock_verified
    verified = [s.id for s in candidates if s.verified]
    if verified:
        return verified
    return [s.id for s in candidates]
