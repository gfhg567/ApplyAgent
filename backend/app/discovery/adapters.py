"""Verified read-only source adapters for real recruitment sites.

Each adapter calls a site's own public read-only search/list endpoint and maps the response
into normalized ``RawJobCard`` values. They never log in, persist cookies, click or submit
anything. Tests inject an ``httpx.MockTransport``; live verification runs against the real
sites outside pytest.
"""

from __future__ import annotations

import re
from typing import Any, Callable
from urllib.parse import urlencode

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
_MAX_PAGES = 3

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
                    cards.append(
                        RawJobCard(
                            company_name=clean_text(item.get("recName"), 200)
                            or "企业待确认",
                            title=title,
                            location=clean_text(item.get("areaCodeName"), 120),
                            batch_name="",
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
                    category_id = item.get("CategoryId")
                    jc = (
                        str(category_id)
                        if category_id not in (None, "")
                        else str(categories[0])
                    )
                    query = urlencode(
                        {
                            "hideAll": "true",
                            "jc": clean_text(jc, 8),
                            "ClassificationTwo": classification_two,
                            "jobAdId": item_id,
                        }
                    )
                    apply_url = f"{base}/custom/xq?{query}"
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


AdapterFn = Callable[..., CollectOutcome]

_ADAPTERS: dict[str, AdapterFn] = {
    "nowcoder": _search_nowcoder,
    "ncss": _search_ncss,
    "beisen_zhiye": _search_beisen_zhiye,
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
