"""Read-only extraction rules for login-type recruitment sources in the visible browser.

Each rule knows how to build the site's search URL (translating Chinese city names to the
site's own city codes) and how to read job cards from the rendered page. Rules only read
the DOM and page-embedded public state; they never click, fill inputs, scroll popups or
submit anything. If a rule yields no usable cards the collector falls back to the generic
HTML extractor, so site redesigns degrade gracefully instead of crashing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urljoin

from backend.app.discovery.extract import (
    RawJobCard,
    clean_text,
    is_safe_public_url,
)

_ZHAOPIN_CITY_CODES: tuple[tuple[str, str], ...] = (
    ("北京", "530"),
    ("上海", "538"),
    ("广州", "763"),
    ("深圳", "765"),
    ("杭州", "653"),
    ("成都", "801"),
    ("南京", "635"),
    ("武汉", "736"),
    ("西安", "854"),
    ("苏州", "639"),
    ("天津", "531"),
    ("重庆", "551"),
    ("长沙", "749"),
    ("郑州", "719"),
    ("青岛", "703"),
    ("厦门", "682"),
    ("济南", "702"),
    ("合肥", "664"),
    ("宁波", "654"),
    ("东莞", "779"),
    ("珠海", "766"),
    ("佛山", "768"),
    ("无锡", "636"),
    ("大连", "600"),
    ("沈阳", "599"),
    ("哈尔滨", "622"),
    ("长春", "613"),
    ("昆明", "831"),
    ("贵阳", "822"),
    ("南宁", "785"),
    ("海口", "799"),
    ("石家庄", "565"),
    ("太原", "576"),
    ("南昌", "691"),
    ("温州", "655"),
    ("嘉兴", "656"),
    ("绍兴", "658"),
    ("泉州", "685"),
    ("烟台", "707"),
    ("徐州", "637"),
    ("常州", "638"),
    ("惠州", "773"),
    ("中山", "780"),
    ("福州", "681"),
)

_51JOB_CITY_CODES: tuple[tuple[str, str], ...] = (
    ("北京", "010000"),
    ("上海", "020000"),
    ("广州", "030200"),
    ("深圳", "040000"),
    ("杭州", "080200"),
    ("成都", "090200"),
    ("南京", "070200"),
    ("武汉", "180200"),
    ("西安", "200200"),
    ("苏州", "070300"),
    ("天津", "050000"),
    ("重庆", "060000"),
    ("长沙", "190200"),
    ("郑州", "170200"),
    ("青岛", "120300"),
    ("厦门", "110300"),
    ("济南", "120200"),
    ("合肥", "150200"),
    ("宁波", "080300"),
    ("东莞", "030800"),
    ("珠海", "030500"),
    ("佛山", "030600"),
    ("无锡", "070400"),
    ("大连", "230300"),
    ("沈阳", "230200"),
    ("哈尔滨", "220200"),
    ("长春", "240200"),
    ("昆明", "250200"),
    ("贵阳", "260200"),
    ("南宁", "140200"),
    ("海口", "100200"),
    ("石家庄", "160200"),
    ("太原", "210200"),
    ("南昌", "130200"),
    ("温州", "080400"),
    ("嘉兴", "080700"),
    ("绍兴", "080500"),
    ("泉州", "110400"),
    ("烟台", "120400"),
    ("徐州", "071100"),
    ("常州", "070500"),
    ("惠州", "030300"),
    ("中山", "030700"),
    ("福州", "110200"),
)

# 51job detail URLs include the city pinyin slug: https://jobs.51job.com/shenzhen/<id>.html
_51JOB_CITY_PINYIN: dict[str, str] = {
    "北京": "beijing",
    "上海": "shanghai",
    "广州": "guangzhou",
    "深圳": "shenzhen",
    "杭州": "hangzhou",
    "成都": "chengdu",
    "南京": "nanjing",
    "武汉": "wuhan",
    "西安": "xian",
    "苏州": "suzhou",
    "天津": "tianjin",
    "重庆": "chongqing",
    "长沙": "changsha",
    "郑州": "zhengzhou",
    "青岛": "qingdao",
    "厦门": "xiamen",
    "济南": "jinan",
    "合肥": "hefei",
    "宁波": "ningbo",
    "东莞": "dongguan",
    "珠海": "zhuhai",
    "佛山": "foshan",
    "无锡": "wuxi",
    "大连": "dalian",
    "沈阳": "shenyang",
    "哈尔滨": "harbin",
    "长春": "changchun",
    "昆明": "kunming",
    "贵阳": "guiyang",
    "南宁": "nanning",
    "海口": "haikou",
    "石家庄": "shijiazhuang",
    "太原": "taiyuan",
    "南昌": "nanchang",
    "温州": "wenzhou",
    "嘉兴": "jiaxing",
    "绍兴": "shaoxing",
    "泉州": "quanzhou",
    "烟台": "yantai",
    "徐州": "xuzhou",
    "常州": "changzhou",
    "惠州": "huizhou",
    "中山": "zhongshan",
    "福州": "fuzhou",
}

# Verified from public Liepin city codes (three-digit short codes used by dqs).
_LIEPIN_CITY_CODES: tuple[tuple[str, str], ...] = (
    ("北京", "010"),
    ("上海", "020"),
    ("广州", "030"),
    ("深圳", "040"),
    ("杭州", "080"),
    ("成都", "090"),
    ("南京", "060"),
    ("苏州", "070"),
    ("重庆", "050"),
    ("武汉", "180"),
    ("长沙", "230"),
    ("西安", "240"),
    ("天津", "280"),
)

_ZHAOPIN_EXTRACT_JS = r"""() => {
  const clean = (v) => (typeof v === 'string' ? v : '').replace(/\s+/g, ' ').trim();
  const script = [...document.querySelectorAll('script')].find(
    (el) => el.textContent.trim().startsWith('__INITIAL_STATE__=')
  );
  if (!script) return [];
  const raw = script.textContent.trim().slice('__INITIAL_STATE__='.length).replace(/;\s*$/, '');
  let state = null;
  try { state = JSON.parse(raw); } catch (e) { return []; }
  const list = state && Array.isArray(state.positionList) ? state.positionList : [];
  return list.map((it) => {
    const area = [it.workCity, it.cityDistrict, it.streetName].map(clean).filter(Boolean).join(' ');
    const url = typeof it.positionURL === 'string' && it.positionURL
      ? it.positionURL
      : (typeof it.positionUrl === 'string' ? it.positionUrl : '');
    return {
      title: clean(it.name),
      company: clean(it.companyName),
      location: area,
      batch: '',
      url: url,
      external_id: clean(String(it.number || it.jobId || '')),
    };
  });
}"""

_51JOB_EXTRACT_JS = r"""() => {
  const CITY_PINYIN = __CITY_PINYIN__;
  const clean = (v) => (typeof v === 'string' ? v : '').replace(/\s+/g, ' ').trim();
  const txt = (card, sel) => {
    const el = card.querySelector(sel);
    return el ? clean(el.innerText || el.textContent || '') : '';
  };
  const out = [];
  const seen = new Set();
  for (const card of document.querySelectorAll('.joblist-item')) {
    let data = {};
    const holder = card.querySelector('[sensorsname="JobShortExposure"], [sensorsdata]');
    if (holder) {
      try { data = JSON.parse(holder.getAttribute('sensorsdata') || '{}'); } catch (e) { data = {}; }
    }
    const jobId = clean(String(data.jobId || ''));
    if (!jobId) continue;
    const title = clean(data.jobTitle) || txt(card, '.jname, .job-name');
    if (!title) continue;
    const area = clean(data.jobArea) || txt(card, '.area');
    const city = area.split('·')[0] || '';
    const slug = CITY_PINYIN[city] || 'all';
    const url = 'https://jobs.51job.com/' + slug + '/' + jobId + '.html';
    if (seen.has(url)) continue;
    seen.add(url);
    out.push({
      title: title,
      company: txt(card, '.cname, .company'),
      location: area,
      batch: '',
      url: url,
      external_id: jobId,
    });
  }
  return out;
}""".replace("__CITY_PINYIN__", json.dumps(_51JOB_CITY_PINYIN, ensure_ascii=False))

_LIEPIN_EXTRACT_JS = r"""() => {
  const clean = (v) => (typeof v === 'string' ? v : '').replace(/\s+/g, ' ').trim();
  const txt = (root, sel) => {
    if (!root) return '';
    const el = root.querySelector(sel);
    return el ? clean(el.innerText || el.textContent || '') : '';
  };
  const out = [];
  const seen = new Set();
  const add = (title, company, place, url) => {
    title = clean(title);
    if (!title || !url) return;
    let parsed;
    try { parsed = new URL(url, window.location.href); } catch (e) { return; }
    if (!/(^|\.)liepin\.com$/i.test(parsed.hostname) || !parsed.pathname.startsWith('/job/')) return;
    const absolute = parsed.href.split('#')[0];
    if (seen.has(absolute)) return;
    seen.add(absolute);
    out.push({
      title: title,
      company: clean(company),
      location: clean(place),
      batch: '',
      url: absolute,
      external_id: '',
    });
  };
  for (const card of document.querySelectorAll('.job-card-wrapper, .job-list-box li, .job-card')) {
    const link = card.querySelector('a.job-detail-link, a[href*="/job/"]');
    if (!link) continue;
    const href = link.href || link.getAttribute('href') || '';
    const title = txt(card, '.job-title, [class*="job-title"]')
      || clean(link.getAttribute('title') || link.innerText || '');
    const company = txt(card, '.company-name, [class*="company"] a') || txt(card, '[class*="company"]');
    const place = txt(card, '.job-dq-box, [class*="job-dq"], [class*="dq"], [class*="area"], [class*="location"]');
    add(title, company, place, href);
  }
  if (!out.length) {
    for (const link of document.querySelectorAll('a[href*="/job/"]')) {
      const href = link.href || link.getAttribute('href') || '';
      let box = link;
      for (let i = 0; i < 5 && box.parentElement; i++) {
        box = box.parentElement;
        if (box.querySelector('.company-name, [class*="company"], [class*="job-dq"], [class*="salary"]')) break;
      }
      const title = clean(link.innerText || link.getAttribute('title') || '');
      const company = txt(box, '.company-name, [class*="company"] a') || txt(box, '.company-name');
      const place = txt(box, '.job-dq-box, [class*="job-dq"], [class*="dq"], [class*="area"]');
      add(title, company, place, href);
    }
  }
  return out;
}"""


@dataclass(frozen=True)
class BrowserSearchRule:
    base_url: str
    params: tuple[tuple[str, str], ...] = ()
    city_codes: tuple[tuple[str, str], ...] = ()
    wait_selectors: tuple[str, ...] = ()
    extract_js: str = "() => []"

    def city_code(self, city: str) -> str:
        normalized = (city or "").strip()
        if normalized.endswith("市"):
            normalized = normalized[:-1]
        for name, code in self.city_codes:
            if name == normalized:
                return code
        return ""

    def build_url(self, keyword: str, city: str) -> str:
        code = self.city_code(city)
        query: list[tuple[str, str]] = []
        for name, template in self.params:
            try:
                value = template.format(keyword=keyword.strip(), city=code).strip()
            except (KeyError, IndexError, ValueError):
                value = template.strip()
            if value:
                query.append((name, value))
        if not query:
            return self.base_url
        return f"{self.base_url}?{urlencode(query)}"


_RULES: dict[str, BrowserSearchRule] = {
    "zhaopin": BrowserSearchRule(
        base_url="https://www.zhaopin.com/jobs/",
        params=(("kw", "{keyword}"), ("jl", "{city}")),
        city_codes=_ZHAOPIN_CITY_CODES,
        wait_selectors=(".job-card", ".job-list-panel"),
        extract_js=_ZHAOPIN_EXTRACT_JS,
    ),
    "51job": BrowserSearchRule(
        base_url="https://we.51job.com/pc/search",
        params=(
            ("keyword", "{keyword}"),
            ("searchType", "2"),
            ("jobArea", "{city}"),
        ),
        city_codes=_51JOB_CITY_CODES,
        wait_selectors=(".joblist-item",),
        extract_js=_51JOB_EXTRACT_JS,
    ),
    "liepin": BrowserSearchRule(
        base_url="https://www.liepin.com/zhaopin/",
        params=(("key", "{keyword}"), ("dqs", "{city}")),
        city_codes=_LIEPIN_CITY_CODES,
        wait_selectors=(".job-list-box", ".job-card-wrapper", "a[href*='/job/']"),
        extract_js=_LIEPIN_EXTRACT_JS,
    ),
}


def get_browser_rule(name: str | None) -> BrowserSearchRule | None:
    if not name:
        return None
    return _RULES.get(name)


def normalize_rule_cards(
    items: object,
    *,
    base_url: str,
    limit: int,
    allow_loopback: bool = False,
) -> tuple[RawJobCard, ...]:
    """Validate and sanitize raw card dicts returned by a browser rule's JS extractor."""
    if not isinstance(items, list) or limit <= 0:
        return ()
    cards: list[RawJobCard] = []
    seen: set[str] = set()
    for item in items:
        if len(cards) >= limit:
            break
        if not isinstance(item, dict):
            continue
        title = clean_text(item.get("title"), 200)
        if not title:
            continue
        raw_url = item.get("url")
        if not isinstance(raw_url, str) or not raw_url.strip():
            continue
        try:
            absolute = urljoin(base_url, raw_url.strip()).split("#", 1)[0]
        except ValueError:
            continue
        if (
            not absolute
            or len(absolute) > 2048
            or absolute in seen
            or not is_safe_public_url(absolute, allow_loopback=allow_loopback)
        ):
            continue
        seen.add(absolute)
        external_id: Any = item.get("external_id")
        ext_text = (
            clean_text(str(external_id), 120)
            if isinstance(external_id, (str, int)) and not isinstance(external_id, bool)
            else ""
        )
        if not ext_text:
            tail = absolute.rstrip("/").rsplit("/", 1)[-1]
            ext_text = clean_text(tail.split(".", 1)[0], 120)
        cards.append(
            RawJobCard(
                company_name=clean_text(item.get("company"), 200) or "企业待确认",
                title=title,
                location=clean_text(item.get("location"), 120),
                batch_name=clean_text(item.get("batch"), 120),
                external_id=ext_text,
                apply_url=absolute,
            )
        )
    return tuple(cards)
