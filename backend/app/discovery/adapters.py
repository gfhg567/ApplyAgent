"""Verified read-only source adapters for real recruitment sites.

Each adapter calls a site's own public read-only search/list endpoint and maps the response
into normalized ``RawJobCard`` values. They never log in, persist cookies, click or submit
anything. Tests inject an ``httpx.MockTransport``; live verification runs against the real
sites outside pytest.
"""

from __future__ import annotations

import re
from typing import Any, Callable
from urllib.parse import urlencode, urlsplit

import httpx

from backend.app.discovery.catalog import DiscoverySource
from backend.app.discovery.collectors import CollectOutcome
from backend.app.discovery.extract import RawJobCard, clean_text

_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_BASE_HEADERS = {
    "User-Agent": _DEFAULT_USER_AGENT,
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
}
_MAX_PAGES = 8

# 24365 (NCSS) official jobs-list API uses 6-digit area codes for city filtering.
_NCSS_CITY_CODES: dict[str, str] = {
    "北京": "110000",
    "上海": "310000",
    "天津": "120000",
    "重庆": "500000",
    "广州": "440100",
    "深圳": "440300",
    "杭州": "330100",
    "成都": "510100",
    "郑州": "410100",
    "武汉": "420100",
    "西安": "610100",
    "南京": "320100",
    "苏州": "320500",
    "长沙": "430100",
    "厦门": "350200",
    "福州": "350100",
    "青岛": "370200",
    "济南": "370100",
    "合肥": "340100",
    "宁波": "330200",
    "无锡": "320200",
    "大连": "210200",
    "沈阳": "210100",
    "哈尔滨": "230100",
    "长春": "220100",
    "昆明": "530100",
    "贵阳": "520100",
    "南宁": "450100",
    "海口": "460100",
    "石家庄": "130100",
    "太原": "140100",
    "南昌": "360100",
    "珠海": "440400",
    "佛山": "440600",
    "东莞": "441900",
    "惠州": "441300",
    "中山": "442000",
    "温州": "330300",
    "嘉兴": "330400",
    "绍兴": "330600",
    "泉州": "350500",
    "烟台": "370600",
    "徐州": "320300",
    "常州": "320400",
}

_BEISEN_DISPLAY_FIELDS = [
    "Category",
    "Kind",
    "LocId",
    "Org",
    "HeadCount",
    "Station",
    "EndTime",
    "PostDate",
    "Salary",
    "ClassificationOne",
    "ClassificationTwo",
]
_BEISEN_PORTAL_ID_RE = re.compile(r'"PortalId"\s*:\s*"([0-9a-fA-F-]{36})"')


def _new_client(
    timeout_s: float,
    transport: httpx.BaseTransport | None,
    headers: dict[str, str],
) -> httpx.Client:
    return httpx.Client(
        timeout=timeout_s,
        follow_redirects=True,
        headers=headers,
        trust_env=False,
        transport=transport,
    )


def _nowcoder_form(fields: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in fields.items():
        if value is None:
            out[key] = ""
        elif isinstance(value, bool):
            out[key] = "true" if value else "false"
        else:
            out[key] = str(value)
    return out


def _search_nowcoder(
    source: DiscoverySource,
    *,
    keyword: str,
    city: str,
    limit: int,
    timeout_s: float,
    transport: httpx.BaseTransport | None,
) -> CollectOutcome:
    _ = source
    normalized_city = city.strip()
    if normalized_city.endswith("市"):
        normalized_city = normalized_city[:-1]
    headers = {
        **_BASE_HEADERS,
        "Accept": "application/json, text/plain, */*",
        "Origin": "https://www.nowcoder.com",
        "Referer": "https://www.nowcoder.com/jobs/school/jobs",
        "X-Requested-With": "XMLHttpRequest",
    }
    page_size = 20
    cards: list[RawJobCard] = []
    seen: set[str] = set()
    total_count = 0
    total_pages = 1
    try:
        with _new_client(timeout_s, transport, headers) as client:
            # Warm public cookies (csrfToken/SERVERID) just like the web job board does.
            try:
                client.get("https://www.nowcoder.com/jobs/school/jobs")
            except httpx.HTTPError:
                pass
            page = 1
            while len(cards) < limit and page <= min(total_pages, _MAX_PAGES):
                payload = {
                    "careerJobId": "",
                    "companyFinancing": None,
                    "jobCity": normalized_city,
                    "graduateYearList": None,
                    "scaleList": None,
                    "page": page,
                    "query": keyword,
                    "random": True,
                    "recommend": False,
                    "recruitType": 1,
                    "salaryMax": None,
                    "salaryMin": None,
                    "salaryType": 2,
                    "pageSize": page_size,
                    "requestFrom": 1,
                    "order": 0,
                    "pageSource": 5001,
                }
                resp = client.post(
                    "https://www.nowcoder.com/np-api/u/job/square-search",
                    data=_nowcoder_form(payload),
                )
                if resp.status_code >= 400:
                    return CollectOutcome("error", f"牛客检索失败（HTTP {resp.status_code}）")
                try:
                    body = resp.json()
                except ValueError:
                    return CollectOutcome(
                        "error", "牛客检索返回异常（可能触发验证或接口已变更）"
                    )
                if not isinstance(body, dict) or body.get("code") != 0:
                    msg = clean_text(body.get("msg") if isinstance(body, dict) else "", 80)
                    return CollectOutcome(
                        "error", f"牛客检索失败{f'（{msg}）' if msg else ''}"
                    )
                data = body.get("data")
                if not isinstance(data, dict):
                    break
                if isinstance(data.get("totalCount"), int):
                    total_count = int(data["totalCount"])
                if isinstance(data.get("totalPage"), int):
                    total_pages = max(1, int(data["totalPage"]))
                items = data.get("datas")
                if not isinstance(items, list) or not items:
                    break
                for entry in items:
                    if len(cards) >= limit:
                        break
                    job = entry.get("data") if isinstance(entry, dict) else None
                    if not isinstance(job, dict):
                        continue
                    raw_id = job.get("id")
                    if isinstance(raw_id, bool) or not isinstance(raw_id, (int, str)):
                        continue
                    job_id = str(raw_id).strip()
                    if not re.fullmatch(r"[0-9]{1,15}", job_id):
                        continue
                    title = clean_text(job.get("jobName"), 200)
                    if not title:
                        continue
                    apply_url = f"https://www.nowcoder.com/jobs/detail/{job_id}"
                    if apply_url in seen:
                        continue
                    seen.add(apply_url)
                    company = ""
                    rec = job.get("recommendInternCompany")
                    if isinstance(rec, dict):
                        company = clean_text(rec.get("companyName"), 200)
                    if not company:
                        company = clean_text(
                            job.get("companyNameText") or job.get("companyName"), 200
                        )
                    city_text = clean_text(job.get("jobCity"), 120)
                    if not city_text:
                        city_list = job.get("jobCityList")
                        if isinstance(city_list, list):
                            city_text = clean_text(
                                "、".join(str(x) for x in city_list if x), 120
                            )
                    grad = clean_text(job.get("graduationYear"), 120)
                    if grad in ("毕业不限", "不限"):
                        grad = ""
                    if not grad:
                        recruit_type = job.get("recruitType")
                        grad = (
                            "校招"
                            if recruit_type == 1
                            else "实习"
                            if recruit_type == 2
                            else ""
                        )
                    cards.append(
                        RawJobCard(
                            company_name=company or "企业待确认",
                            title=title,
                            location=city_text,
                            batch_name=grad,
                            external_id=job_id,
                            apply_url=apply_url,
                        )
                    )
                if len(items) < page_size:
                    break
                page += 1
    except httpx.TimeoutException:
        return CollectOutcome("error", "牛客检索超时")
    except httpx.HTTPError:
        return CollectOutcome("error", "牛客检索网络请求失败")
    except Exception:
        return CollectOutcome("error", "牛客检索失败（响应解析异常）")
    if cards:
        message = f"找到 {len(cards)} 条岗位"
        if total_count > len(cards):
            message += f"（共 {total_count} 条，展示前 {len(cards)} 条）"
        return CollectOutcome("ok", message, tuple(cards))
    return CollectOutcome("empty", "没有找到匹配的岗位")


def _search_ncss(
    source: DiscoverySource,
    *,
    keyword: str,
    city: str,
    limit: int,
    timeout_s: float,
    transport: httpx.BaseTransport | None,
) -> CollectOutcome:
    _ = source
    city_clean = city.strip()
    area_code = ""
    city_note = ""
    if city_clean:
        normalized = city_clean[:-1] if city_clean.endswith("市") else city_clean
        area_code = _NCSS_CITY_CODES.get(normalized, "")
        if not area_code:
            if not keyword:
                return CollectOutcome(
                    "empty", f"暂不支持城市「{city_clean}」筛选，请输入岗位关键词后再检索"
                )
            city_note = f"（未识别城市「{city_clean}」，已按关键词全国检索）"
    headers = {
        **_BASE_HEADERS,
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://job.ncss.cn/student/jobs/index.html",
    }
    page_size = min(20, max(1, limit))
    cards: list[RawJobCard] = []
    seen: set[str] = set()
    try:
        with _new_client(timeout_s, transport, headers) as client:
            page = 1
            while len(cards) < limit and page <= _MAX_PAGES:
                params = {
                    "jobType": "",
                    "areaCode": area_code,
                    "jobName": keyword,
                    "monthPay": "",
                    "industrySectors": "",
                    "property": "",
                    "categoryCode": "",
                    "memberLevel": "",
                    "recruitType": "",
                    "offset": str(page),
                    "limit": str(page_size),
                    "keyUnits": "",
                    "degreeCode": "",
                    "sourcesName": "",
                    "sourcesType": "",
                }
                resp = client.get(
                    "https://job.ncss.cn/student/jobs/jobslist/ajax/", params=params
                )
                if resp.status_code >= 400:
                    return CollectOutcome(
                        "error", f"24365 检索失败（HTTP {resp.status_code}）"
                    )
                try:
                    body = resp.json()
                except ValueError:
                    return CollectOutcome("error", "24365 检索返回异常（接口可能已变更）")
                if not isinstance(body, dict) or not body.get("flag"):
                    return CollectOutcome("error", "24365 检索失败（返回状态异常）")
                data = body.get("data")
                items = data.get("list") if isinstance(data, dict) else None
                if not isinstance(items, list) or not items:
                    break
                for item in items:
                    if len(cards) >= limit:
                        break
                    if not isinstance(item, dict):
                        continue
                    raw_id = item.get("jobId")
                    job_id = (
                        clean_text(raw_id, 80)
                        if isinstance(raw_id, (str, int)) and not isinstance(raw_id, bool)
                        else ""
                    )
                    if not re.fullmatch(r"[A-Za-z0-9_-]{6,80}", job_id):
                        continue
                    title = clean_text(item.get("jobName"), 200)
                    if not title:
                        continue
                    apply_url = (
                        f"https://job.ncss.cn/student/jobs/{job_id}/detail.html"
                    )
                    if apply_url in seen:
                        continue
                    seen.add(apply_url)
                    source_name = clean_text(item.get("sourcesName"), 60)
                    batch_label = ""
                    if source_name:
                        is_regional = bool(
                            re.search(
                                r"(省|大学|学院|高校|职院|专科|就业网|地方|分站)",
                                source_name,
                            )
                        ) and not source_name.startswith(("国家24365", "教育部"))
                        batch_label = (
                            f"来源：{source_name}（可能限本省/本校）"
                            if is_regional
                            else f"来源：{source_name}"
                        )
                    cards.append(
                        RawJobCard(
                            company_name=clean_text(item.get("recName"), 200)
                            or "企业待确认",
                            title=title,
                            location=clean_text(item.get("areaCodeName"), 120),
                            batch_name=batch_label,
                            external_id=job_id,
                            apply_url=apply_url,
                        )
                    )
                if len(items) < page_size:
                    break
                page += 1
    except httpx.TimeoutException:
        return CollectOutcome("error", "24365 检索超时")
    except httpx.HTTPError:
        return CollectOutcome("error", "24365 检索网络请求失败")
    except Exception:
        return CollectOutcome("error", "24365 检索失败（响应解析异常）")
    if cards:
        return CollectOutcome("ok", f"找到 {len(cards)} 条岗位{city_note}", tuple(cards))
    return CollectOutcome("empty", f"没有找到匹配的岗位{city_note}")


def _norm_city_label(value: object) -> str:
    text = clean_text(value, 40)
    for suffix in ("特别行政区", "市"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
            break
    return text.strip()


def _discover_beisen_portal_id(client: httpx.Client, base: str) -> str | None:
    """Read the public portal id embedded in a Beisen tenant homepage."""
    try:
        resp = client.get(f"{base}/")
    except httpx.HTTPError:
        return None
    if resp.status_code >= 400:
        return None
    match = _BEISEN_PORTAL_ID_RE.search(resp.text[:500_000])
    return match.group(1) if match else None


def _resolve_beisen_loc_id(
    client: httpx.Client, base: str, categories: list[int], city: str
) -> tuple[str | None, bool]:
    """Return ``(LocId code string or None, conditions_request_ok)``."""
    try:
        resp = client.post(
            f"{base}/api/Jobad/GetJobAdConditions/",
            json={
                "Category": categories,
                "PageId": "",
                "displayFilters": ["LocId", "ClassificationOne", "ClassificationTwo"],
            },
        )
        if resp.status_code >= 400:
            return None, False
        body = resp.json()
    except (httpx.HTTPError, ValueError, TypeError):
        return None, False
    if not isinstance(body, dict) or body.get("Code") != 200:
        return None, False
    data = body.get("Data")
    if not isinstance(data, list):
        return None, False
    target = _norm_city_label(city)
    loc_group = next(
        (g for g in data if isinstance(g, dict) and g.get("Value") == "LocId"), None
    )
    if not isinstance(loc_group, dict):
        return None, False
    stack: list[Any] = list(loc_group.get("Data") or [])
    while stack:
        node = stack.pop(0)
        if not isinstance(node, dict):
            continue
        text = node.get("Text")
        value = node.get("Value")
        if (
            isinstance(text, str)
            and value is not None
            and not isinstance(value, bool)
            and _norm_city_label(text) == target
        ):
            return str(value), True
        children = node.get("Children")
        if isinstance(children, list):
            stack.extend(children)
    return None, True


def _search_beisen_zhiye(
    source: DiscoverySource,
    *,
    keyword: str,
    city: str,
    limit: int,
    timeout_s: float,
    transport: httpx.BaseTransport | None,
) -> CollectOutcome:
    base = str(source.option("tenant_base_url") or "").strip().rstrip("/")
    tenant_name = str(source.option("tenant_name") or "").strip()
    raw_categories = source.option("category_ids", (2,))
    if isinstance(raw_categories, (list, tuple)):
        categories = [
            int(c)
            for c in raw_categories
            if isinstance(c, (int, str)) and str(c).lstrip("-").isdigit()
        ]
    else:
        categories = []
    if not categories:
        categories = [2]
    if not base.startswith("https://"):
        return CollectOutcome("error", "该企业招聘门户尚未完成适配配置")
    city_clean = city.strip()
    headers = {
        **_BASE_HEADERS,
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": base,
        "Referer": f"{base}/custom/xy?hideAll=true",
    }
    page_size = min(30, max(1, limit))
    cards: list[RawJobCard] = []
    seen: set[str] = set()
    total_count = 0
    city_note = ""
    try:
        with _new_client(timeout_s, transport, headers) as client:
            portal_id = str(source.option("portal_id") or "").strip()
            if not portal_id:
                portal_id = _discover_beisen_portal_id(client, base) or ""
            if not re.fullmatch(r"[A-Za-z0-9-]{8,64}", portal_id):
                return CollectOutcome(
                    "error", "无法识别该企业招聘门户配置（请稍后重试）"
                )
            loc_code: str | None = None
            if city_clean:
                loc_code, conditions_ok = _resolve_beisen_loc_id(
                    client, base, categories, city_clean
                )
                if loc_code is None:
                    if not conditions_ok and not keyword:
                        return CollectOutcome("error", "无法获取该企业门户的城市筛选条件")
                    if not keyword:
                        return CollectOutcome(
                            "empty",
                            f"该企业门户未找到城市「{city_clean}」，请输入岗位关键词后再检索",
                        )
                    city_note = (
                        f"（未匹配城市「{city_clean}」，已按关键词检索全部城市）"
                    )
            page_index = 0
            while len(cards) < limit and page_index < _MAX_PAGES:
                payload: dict[str, Any] = {
                    "Category": categories,
                    "DisplayFields": _BEISEN_DISPLAY_FIELDS,
                    "PageIndex": page_index,
                    "PageSize": page_size,
                    "PortalId": portal_id,
                }
                if keyword:
                    payload["KeyWords"] = keyword
                if loc_code:
                    payload["LocId"] = [loc_code]
                resp = client.post(f"{base}/api/Jobad/GetJobAdPageList", json=payload)
                if resp.status_code >= 400:
                    return CollectOutcome(
                        "error", f"企业招聘门户检索失败（HTTP {resp.status_code}）"
                    )
                try:
                    body = resp.json()
                except ValueError:
                    return CollectOutcome(
                        "error", "企业招聘门户返回异常（接口可能已变更）"
                    )
                if not isinstance(body, dict) or body.get("Code") != 200:
                    code = body.get("Code") if isinstance(body, dict) else None
                    return CollectOutcome(
                        "error",
                        f"企业招聘门户检索失败（Code={clean_text(str(code), 20)}）",
                    )
                if isinstance(body.get("Count"), int):
                    total_count = int(body["Count"])
                items = body.get("Data")
                if not isinstance(items, list) or not items:
                    break
                for item in items:
                    if len(cards) >= limit:
                        break
                    if not isinstance(item, dict):
                        continue
                    item_id = clean_text(item.get("Id"), 64)
                    if not re.fullmatch(r"[A-Za-z0-9-]{8,64}", item_id):
                        continue
                    title = clean_text(item.get("JobAdName"), 200)
                    if not title:
                        continue
                    classification_two = clean_text(
                        item.get("ClassificationTwo"), 120
                    )
                    category_text = clean_text(item.get("Category"), 120)
                    category_id = item.get("CategoryId")
                    is_intern = str(category_id).strip() == "3" or "实习" in category_text
                    detail_path = "intern/detail" if is_intern else "campus/detail"
                    apply_url = f"{base}/{detail_path}?{urlencode({'jobAdId': item_id})}"
                    if apply_url in seen:
                        continue
                    seen.add(apply_url)
                    company = (
                        clean_text(item.get("Org"), 200)
                        or classification_two
                        or tenant_name
                        or "企业待确认"
                    )
                    loc_names = item.get("LocNames")
                    location = ""
                    if isinstance(loc_names, list):
                        location = clean_text(
                            " / ".join(
                                str(x)
                                for x in loc_names
                                if isinstance(x, str) and x.strip()
                            ),
                            120,
                        )
                    raw_external = item.get("JobAdId")
                    external_id = (
                        str(raw_external)
                        if isinstance(raw_external, (int, str))
                        and not isinstance(raw_external, bool)
                        else item_id
                    )
                    cards.append(
                        RawJobCard(
                            company_name=company,
                            title=title,
                            location=location,
                            batch_name=clean_text(item.get("Category"), 120),
                            external_id=clean_text(external_id, 120),
                            apply_url=apply_url,
                        )
                    )
                if len(items) < page_size:
                    break
                page_index += 1
    except httpx.TimeoutException:
        return CollectOutcome("error", "企业招聘门户检索超时")
    except httpx.HTTPError:
        return CollectOutcome("error", "企业招聘门户检索网络请求失败")
    except Exception:
        return CollectOutcome("error", "企业招聘门户检索失败（响应解析异常）")
    if cards:
        message = f"找到 {len(cards)} 条岗位{city_note}"
        if total_count > len(cards):
            message += f"（共 {total_count} 条，展示前 {len(cards)} 条）"
        return CollectOutcome("ok", message, tuple(cards))
    return CollectOutcome("empty", f"没有找到匹配的岗位{city_note}")


_MOKA_ORG_SITE_PATH_RE = re.compile(
    r"/(campus-recruitment|social-recruitment|apply|recruitment)/([A-Za-z0-9_-]+)/([0-9]{2,12})",
    re.IGNORECASE,
)
_MOKA_HTML_ORG_RE = re.compile(r'"orgId"\s*:\s*"([A-Za-z0-9_-]{2,64})"')
_MOKA_HTML_SITE_RE = re.compile(r'"siteId"\s*:\s*"?([0-9]{2,12})"?')


def _search_feishu_hire(
    source: DiscoverySource,
    *,
    keyword: str,
    city: str,
    limit: int,
    timeout_s: float,
    transport: httpx.BaseTransport | None,
) -> CollectOutcome:
    """Read-only adapter for Feishu Hire public career portals (*.jobs.feishu.cn / jobs.bytedance.com)."""
    base = str(source.option("tenant_base_url") or source.homepage or "").strip().rstrip("/")
    tenant_name = str(source.option("tenant_name") or "").strip()
    portal_path = str(source.option("portal_path") or "campus").strip("/")
    portal_type = int(source.option("portal_type", 2) or 2)
    if not base.startswith("https://"):
        return CollectOutcome("error", "该飞书招聘门户配置无效")

    normalized_city = _norm_city_label(city) if city else ""
    headers = {
        **_BASE_HEADERS,
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": base,
        "Referer": f"{base}/{portal_path}/position",
        "website-path": portal_path,
    }
    page_size = min(20, max(1, limit))
    cards: list[RawJobCard] = []
    seen: set[str] = set()
    total_count = 0
    try:
        from urllib.parse import unquote

        with _new_client(timeout_s, transport, headers) as client:
            path_candidates = [portal_path]
            for alt_path in ("campus", "index", "school"):
                if alt_path not in path_candidates:
                    path_candidates.append(alt_path)

            active_path = portal_path
            resp: httpx.Response | None = None
            last_status = 0
            for cand_path in path_candidates:
                active_path = cand_path
                client.headers["Referer"] = f"{base}/{cand_path}/position"
                client.headers["website-path"] = cand_path
                # Bootstrap public session / CSRF token (read-only GET + Feishu csrf/token endpoint)
                csrf_token = ""
                try:
                    boot = client.get(f"{base}/{cand_path}/position")
                    csrf_token = (
                        boot.cookies.get("atsx-csrf-token")
                        or client.cookies.get("atsx-csrf-token")
                        or ""
                    )
                except httpx.HTTPError:
                    pass
                if not csrf_token:
                    try:
                        tok_resp = client.post(f"{base}/api/v1/csrf/token", json={})
                        csrf_token = (
                            tok_resp.cookies.get("atsx-csrf-token")
                            or client.cookies.get("atsx-csrf-token")
                            or ""
                        )
                        if not csrf_token and tok_resp.status_code < 400:
                            tok_body = tok_resp.json()
                            if isinstance(tok_body, dict):
                                tdata = tok_body.get("data")
                                if isinstance(tdata, dict):
                                    csrf_token = str(tdata.get("token") or "")
                    except Exception:
                        pass
                if csrf_token:
                    client.headers["x-csrf-token"] = unquote(csrf_token)

                probe_payload: dict[str, Any] = {
                    "keyword": keyword,
                    "limit": page_size,
                    "offset": 0,
                    "job_category_id_list": [],
                    "tag_id_list": [],
                    "location_code_list": [],
                    "subject_id_list": [],
                    "recruitment_id_list": [],
                    "portal_type": portal_type,
                    "portal_entrance": 1,
                }
                cand_resp = client.post(f"{base}/api/v1/search/job/posts", json=probe_payload)
                last_status = cand_resp.status_code
                if cand_resp.status_code < 400:
                    resp = cand_resp
                    break
                if cand_resp.status_code not in (403, 404, 405):
                    resp = cand_resp
                    break

            if resp is None or resp.status_code >= 400:
                code_num = resp.status_code if resp is not None else last_status
                return CollectOutcome("error", f"飞书招聘门户检索失败（HTTP {code_num}）")

            portal_path = active_path
            offset = 0
            for _page in range(_MAX_PAGES):
                if len(cards) >= limit:
                    break
                if _page > 0:
                    payload: dict[str, Any] = {
                        "keyword": keyword,
                        "limit": page_size,
                        "offset": offset,
                        "job_category_id_list": [],
                        "tag_id_list": [],
                        "location_code_list": [],
                        "subject_id_list": [],
                        "recruitment_id_list": [],
                        "portal_type": portal_type,
                        "portal_entrance": 1,
                    }
                    resp = client.post(f"{base}/api/v1/search/job/posts", json=payload)
                    if resp.status_code >= 400:
                        return CollectOutcome("error", f"飞书招聘门户检索失败（HTTP {resp.status_code}）")
                try:
                    body = resp.json()
                except ValueError:
                    return CollectOutcome("error", "飞书招聘门户返回异常（可能触发校验或接口已变更）")
                if not isinstance(body, dict) or body.get("code") not in (0, 200, None):
                    msg = clean_text(body.get("message") or body.get("msg") or "", 80)
                    return CollectOutcome("error", f"飞书招聘门户检索失败{f'（{msg}）' if msg else ''}")
                data = body.get("data")
                if not isinstance(data, dict):
                    break
                if isinstance(data.get("count"), int):
                    total_count = int(data["count"])
                items = data.get("job_post_list")
                if not isinstance(items, list) or not items:
                    break
                for item in items:
                    if len(cards) >= limit:
                        break
                    if not isinstance(item, dict):
                        continue
                    post_id = clean_text(str(item.get("id") or ""), 80)
                    if not re.fullmatch(r"[A-Za-z0-9_-]{4,80}", post_id):
                        continue
                    title = clean_text(item.get("title"), 200)
                    if not title:
                        continue
                    city_info = item.get("city_info")
                    city_list = item.get("city_list")
                    loc_parts: list[str] = []
                    if isinstance(city_info, dict) and city_info.get("name"):
                        loc_parts.append(str(city_info["name"]))
                    if isinstance(city_list, list):
                        for c_item in city_list:
                            if isinstance(c_item, dict) and c_item.get("name"):
                                nm = str(c_item["name"])
                                if nm not in loc_parts:
                                    loc_parts.append(nm)
                    location = clean_text(" / ".join(loc_parts), 120)
                    if normalized_city and location and normalized_city not in _norm_city_label(location) and normalized_city not in location:
                        continue
                    rec_type = item.get("recruit_type")
                    batch = ""
                    if isinstance(rec_type, dict):
                        batch = clean_text(rec_type.get("name"), 80)
                    company = (
                        tenant_name
                        or clean_text((item.get("job_subject") or {}).get("name") if isinstance(item.get("job_subject"), dict) else "", 120)
                        or "企业待确认"
                    )
                    apply_url = f"{base}/{portal_path}/position/{post_id}/detail"
                    if apply_url in seen:
                        continue
                    seen.add(apply_url)
                    cards.append(
                        RawJobCard(
                            company_name=company,
                            title=title,
                            location=location,
                            batch_name=batch,
                            external_id=post_id,
                            apply_url=apply_url,
                        )
                    )
                if len(items) < page_size:
                    break
                offset += len(items)
    except httpx.TimeoutException:
        return CollectOutcome("error", "飞书招聘门户检索超时")
    except httpx.HTTPError:
        return CollectOutcome("error", "飞书招聘门户网络请求失败")
    except Exception:
        return CollectOutcome("error", "飞书招聘门户检索失败（响应解析异常）")
    if cards:
        msg = f"找到 {len(cards)} 条岗位"
        if total_count > len(cards):
            msg += f"（共 {total_count} 条，展示前 {len(cards)} 条）"
        return CollectOutcome("ok", msg, tuple(cards))
    return CollectOutcome("empty", "没有找到匹配的岗位")


def _search_moka(
    source: DiscoverySource,
    *,
    keyword: str,
    city: str,
    limit: int,
    timeout_s: float,
    transport: httpx.BaseTransport | None,
) -> CollectOutcome:
    """Read-only adapter for Moka public career portals (*.mokahr.com / app.mokahr.com)."""
    base = str(source.option("tenant_base_url") or "https://app.mokahr.com").strip().rstrip("/")
    org_id = str(source.option("org_id") or "").strip()
    site_id = str(source.option("site_id") or "").strip()
    mode = str(source.option("mode") or "campus").strip()
    tenant_name = str(source.option("tenant_name") or "").strip()
    if not base.startswith("https://"):
        return CollectOutcome("error", "该 Moka 招聘门户配置无效")

    normalized_city = _norm_city_label(city) if city else ""
    headers = {
        **_BASE_HEADERS,
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": base,
        "Referer": source.homepage or f"{base}/",
    }
    page_size = min(20, max(1, limit))
    cards: list[RawJobCard] = []
    seen: set[str] = set()
    total_count = 0
    try:
        with _new_client(timeout_s, transport, headers) as client:
            if (not org_id or not site_id) and source.homepage:
                m = _MOKA_ORG_SITE_PATH_RE.search(source.homepage)
                if m:
                    org_id = org_id or m.group(2)
                    site_id = site_id or m.group(3)
                else:
                    try:
                        hp = client.get(source.homepage)
                        if hp.status_code < 400:
                            m_o = _MOKA_HTML_ORG_RE.search(hp.text[:400_000])
                            m_s = _MOKA_HTML_SITE_RE.search(hp.text[:400_000])
                            if m_o:
                                org_id = org_id or m_o.group(1)
                            if m_s:
                                site_id = site_id or m_s.group(1)
                    except httpx.HTTPError:
                        pass
            if not org_id or not site_id:
                return CollectOutcome("error", "无法识别 Moka 门户 orgId/siteId 配置")
            mode_path = "campus-recruitment" if mode == "campus" else "social-recruitment"
            offset = 0
            for _page in range(_MAX_PAGES):
                if len(cards) >= limit:
                    break
                payload: dict[str, Any] = {
                    "orgId": org_id,
                    "siteId": int(site_id) if site_id.isdigit() else site_id,
                    "mode": mode,
                    "keyword": keyword,
                    "limit": page_size,
                    "offset": offset,
                    "needStat": False,
                }
                resp = client.post(f"{base}/api/outer/ats-jc-apply/website/jobs", json=payload)
                if resp.status_code >= 400:
                    return CollectOutcome("error", f"Moka 招聘门户检索失败（HTTP {resp.status_code}）")
                try:
                    body = resp.json()
                except ValueError:
                    return CollectOutcome("error", "Moka 招聘门户返回异常（接口可能已变更）")
                data = body.get("data") if isinstance(body, dict) else None
                if not isinstance(data, dict):
                    break
                if isinstance(data.get("total"), int):
                    total_count = int(data["total"])
                jobs = data.get("jobs")
                if not isinstance(jobs, list) or not jobs:
                    break
                for item in jobs:
                    if len(cards) >= limit:
                        break
                    if not isinstance(item, dict):
                        continue
                    job_id = clean_text(str(item.get("id") or ""), 80)
                    if not re.fullmatch(r"[A-Za-z0-9_-]{4,80}", job_id):
                        continue
                    title = clean_text(item.get("title"), 200)
                    if not title:
                        continue
                    locs = item.get("locations")
                    loc_parts: list[str] = []
                    if isinstance(locs, list):
                        for l_item in locs:
                            if isinstance(l_item, dict):
                                nm = clean_text(l_item.get("city") or l_item.get("address") or l_item.get("name"), 40)
                                if nm and nm not in loc_parts:
                                    loc_parts.append(nm)
                            elif isinstance(l_item, str) and l_item.strip():
                                loc_parts.append(clean_text(l_item, 40))
                    location = clean_text(" / ".join(loc_parts), 120)
                    if normalized_city and location and normalized_city not in _norm_city_label(location) and normalized_city not in location:
                        continue
                    company = (
                        tenant_name
                        or clean_text(item.get("departmentName") or item.get("orgName"), 120)
                        or org_id
                    )
                    apply_url = f"{base}/{mode_path}/{org_id}/{site_id}#/job/{job_id}"
                    if apply_url in seen:
                        continue
                    seen.add(apply_url)
                    cards.append(
                        RawJobCard(
                            company_name=company,
                            title=title,
                            location=location,
                            batch_name=clean_text(item.get("commitment") or ("校招" if mode == "campus" else "社招"), 60),
                            external_id=job_id,
                            apply_url=apply_url,
                        )
                    )
                if len(jobs) < page_size:
                    break
                offset += len(jobs)
    except httpx.TimeoutException:
        return CollectOutcome("error", "Moka 招聘门户检索超时")
    except httpx.HTTPError:
        return CollectOutcome("error", "Moka 招聘门户网络请求失败")
    except Exception:
        return CollectOutcome("error", "Moka 招聘门户检索失败（响应解析异常）")
    if cards:
        msg = f"找到 {len(cards)} 条岗位"
        if total_count > len(cards):
            msg += f"（共 {total_count} 条，展示前 {len(cards)} 条）"
        return CollectOutcome("ok", msg, tuple(cards))
    return CollectOutcome("empty", "没有找到匹配的岗位")


def probe_company_career_url(
    url: str,
    *,
    keyword: str = "",
    city: str = "",
    limit: int = 20,
    timeout_s: float = 10.0,
    transport: httpx.BaseTransport | None = None,
) -> tuple[str, CollectOutcome]:
    """Auto-detect ATS type from ANY company career URL (Beisen / Feishu Hire / Moka) and query it."""
    parsed = urlsplit((url or "").strip())
    host = (parsed.hostname or "").lower()
    scheme = (parsed.scheme or "https").lower()
    if scheme != "https" or not host:
        return "unknown", CollectOutcome("error", "请提供以 https:// 开头的企业官网招聘链接")
    origin = f"{scheme}://{parsed.netloc}"

    if host.endswith(".zhiye.com"):
        src = DiscoverySource(
            id=f"probe-beisen-{host.split('.')[0]}",
            name=f"{host}（北森）",
            group="ats",
            access_mode="http",
            login_requirement="none",
            homepage=url,
            adapter="beisen_zhiye",
            adapter_config=(("tenant_base_url", origin), ("category_ids", (2, 3, 1))),
        )
        return "beisen_zhiye", _search_beisen_zhiye(
            src, keyword=keyword, city=city, limit=limit, timeout_s=timeout_s, transport=transport
        )

    if host.endswith(".jobs.feishu.cn") or host in ("jobs.bytedance.com", "jobs.mihoyo.com"):
        path_parts = [p for p in parsed.path.split("/") if p]
        portal_path = path_parts[0] if path_parts and path_parts[0] in ("campus", "school", "index", "experienced") else "campus"
        src = DiscoverySource(
            id=f"probe-feishu-{host.split('.')[0]}",
            name=f"{host}（飞书招聘）",
            group="ats",
            access_mode="http",
            login_requirement="none",
            homepage=url,
            adapter="feishu_hire",
            adapter_config=(("tenant_base_url", origin), ("portal_path", portal_path)),
        )
        return "feishu_hire", _search_feishu_hire(
            src, keyword=keyword, city=city, limit=limit, timeout_s=timeout_s, transport=transport
        )

    if host.endswith(".mokahr.com") or host == "app.mokahr.com":
        m = _MOKA_ORG_SITE_PATH_RE.search(url)
        cfg: list[tuple[str, Any]] = [("tenant_base_url", origin)]
        if m:
            mode = "campus" if "campus" in m.group(1).lower() else "social"
            cfg.extend([("org_id", m.group(2)), ("site_id", m.group(3)), ("mode", mode)])
        src = DiscoverySource(
            id=f"probe-moka-{host.split('.')[0]}",
            name=f"{host}（Moka）",
            group="ats",
            access_mode="http",
            login_requirement="none",
            homepage=url,
            adapter="moka",
            adapter_config=tuple(cfg),
        )
        return "moka", _search_moka(
            src, keyword=keyword, city=city, limit=limit, timeout_s=timeout_s, transport=transport
        )

    return "generic", CollectOutcome("empty", "该链接不属于内置直连 ATS（北森/飞书/Moka），将尝试通用解析")


AdapterFn = Callable[..., CollectOutcome]

_ADAPTERS: dict[str, AdapterFn] = {
    "nowcoder": _search_nowcoder,
    "ncss": _search_ncss,
    "beisen_zhiye": _search_beisen_zhiye,
    "feishu_hire": _search_feishu_hire,
    "moka": _search_moka,
}


def run_source_adapter(
    source: DiscoverySource,
    *,
    keyword: str,
    city: str,
    limit: int,
    timeout_s: float,
    transport: httpx.BaseTransport | None = None,
) -> CollectOutcome:
    """Dispatch a source to its dedicated read-only adapter."""
    fn = _ADAPTERS.get(source.adapter or "")
    if fn is None:
        return CollectOutcome("error", "该渠道适配器不可用")
    return fn(
        source,
        keyword=keyword,
        city=city,
        limit=limit,
        timeout_s=timeout_s,
        transport=transport,
    )
