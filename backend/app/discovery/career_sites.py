"""Curated official campus/internship career portal directory for major Chinese employers.

Used by the AI Chat Agent (`open_career_website` / `discover_company_jobs`) so that when a
user asks "帮我打开蔚来的招聘网站" or "打开字节校招官网", the Agent immediately resolves the
verified official HTTPS career portal instead of guessing or asking the user to copy a URL.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class CareerSiteEntry:
    company: str
    url: str
    alt_url: str = ""
    ats: str = "official"
    aliases: tuple[str, ...] = ()


CAREER_SITES: tuple[CareerSiteEntry, ...] = (
    # --- EV / Auto / Autonomous Driving ---
    CareerSiteEntry(
        company="蔚来",
        url="https://nio.jobs.feishu.cn/campus",
        alt_url="https://campus.nio.com",
        ats="feishu_hire",
        aliases=("蔚来", "蔚来汽车", "上海蔚来", "nio", "weilai"),
    ),
    CareerSiteEntry(
        company="理想汽车",
        url="https://li.jobs.feishu.cn/campus",
        alt_url="https://www.lixiang.com",
        ats="feishu_hire",
        aliases=("理想", "理想汽车", "车和家", "lixiang", "li auto"),
    ),
    CareerSiteEntry(
        company="小鹏汽车",
        url="https://campus.xiaopeng.com",
        ats="official",
        aliases=("小鹏", "小鹏汽车", "xiaopeng", "xpeng"),
    ),
    CareerSiteEntry(
        company="比亚迪",
        url="https://job.byd.com",
        ats="official",
        aliases=("比亚迪", "byd"),
    ),
    CareerSiteEntry(
        company="宁德时代",
        url="https://catl.zhiye.com/campus",
        ats="beisen_zhiye",
        aliases=("宁德时代", "catl"),
    ),
    CareerSiteEntry(
        company="小米",
        url="https://xiaomi.jobs.feishu.cn/campus/position",
        alt_url="https://hr.xiaomi.com/campus",
        ats="feishu_hire",
        aliases=("小米", "小米汽车", "小米集团", "xiaomi", "mi"),
    ),
    CareerSiteEntry(
        company="极氪",
        url="https://zeekr.jobs.feishu.cn/campus",
        ats="feishu_hire",
        aliases=("极氪", "极氪汽车", "zeekr"),
    ),
    CareerSiteEntry(
        company="吉利",
        url="https://campus.geely.com",
        ats="official",
        aliases=("吉利", "吉利汽车", "吉利控股", "geely"),
    ),
    CareerSiteEntry(
        company="地平线",
        url="https://horizon.jobs.feishu.cn/campus",
        ats="feishu_hire",
        aliases=("地平线", "地平线机器人", "horizon"),
    ),
    CareerSiteEntry(
        company="Momenta",
        url="https://momenta.jobs.feishu.cn/campus",
        ats="feishu_hire",
        aliases=("momenta", "初速度"),
    ),
    CareerSiteEntry(
        company="小马智行",
        url="https://pony.jobs.feishu.cn/campus",
        ats="feishu_hire",
        aliases=("小马智行", "pony", "ponyai"),
    ),
    CareerSiteEntry(
        company="文远知行",
        url="https://weride.jobs.feishu.cn/campus",
        ats="feishu_hire",
        aliases=("文远知行", "weride"),
    ),
    # --- Major Tech / Internet ---
    CareerSiteEntry(
        company="字节跳动",
        url="https://jobs.bytedance.com/campus",
        ats="feishu_hire",
        aliases=("字节", "字节跳动", "抖音", "飞书", "火山引擎", "bytedance", "tiktok"),
    ),
    CareerSiteEntry(
        company="腾讯",
        url="https://join.qq.com",
        ats="official",
        aliases=("腾讯", "微信", "tencent", "qq"),
    ),
    CareerSiteEntry(
        company="阿里巴巴",
        url="https://talent.alibaba.com",
        ats="official",
        aliases=("阿里", "阿里巴巴", "淘天", "淘宝", "天猫", "alibaba"),
    ),
    CareerSiteEntry(
        company="阿里云",
        url="https://careers.aliyun.com/campus",
        ats="official",
        aliases=("阿里云", "aliyun"),
    ),
    CareerSiteEntry(
        company="蚂蚁集团",
        url="https://talent.antgroup.com",
        ats="official",
        aliases=("蚂蚁", "蚂蚁集团", "支付宝", "antgroup", "ant"),
    ),
    CareerSiteEntry(
        company="美团",
        url="https://campus.meituan.com",
        ats="official",
        aliases=("美团", "大众点评", "meituan"),
    ),
    CareerSiteEntry(
        company="拼多多",
        url="https://careers.pinduoduo.com/campus",
        ats="official",
        aliases=("拼多多", "pdd", "pinduoduo", "temu"),
    ),
    CareerSiteEntry(
        company="京东",
        url="https://campus.jd.com",
        ats="official",
        aliases=("京东", "jd", "jingdong"),
    ),
    CareerSiteEntry(
        company="百度",
        url="https://talent.baidu.com",
        ats="official",
        aliases=("百度", "baidu"),
    ),
    CareerSiteEntry(
        company="网易",
        url="https://campus.163.com",
        ats="official",
        aliases=("网易", "网易雷火", "网易互娱", "netease", "163"),
    ),
    CareerSiteEntry(
        company="快手",
        url="https://campus.kuaishou.cn",
        ats="official",
        aliases=("快手", "kuaishou"),
    ),
    CareerSiteEntry(
        company="小红书",
        url="https://job.xiaohongshu.com/campus",
        ats="official",
        aliases=("小红书", "xiaohongshu", "rednote"),
    ),
    CareerSiteEntry(
        company="哔哩哔哩",
        url="https://jobs.bilibili.com/campus",
        ats="official",
        aliases=("哔哩哔哩", "b站", "bilibili"),
    ),
    CareerSiteEntry(
        company="滴滴",
        url="https://campus.didiglobal.com",
        ats="official",
        aliases=("滴滴", "滴滴出行", "didi"),
    ),
    CareerSiteEntry(
        company="携程",
        url="https://campus.ctrip.com",
        ats="official",
        aliases=("携程", "ctrip", "trip"),
    ),
    CareerSiteEntry(
        company="得物",
        url="https://poizon.jobs.feishu.cn/campus",
        ats="feishu_hire",
        aliases=("得物", "毒", "poizon", "dewu"),
    ),
    CareerSiteEntry(
        company="华为",
        url="https://career.huawei.com/reccampportal/portal5/campus-recruitment.html",
        ats="official",
        aliases=("华为", "海思", "华为云", "huawei"),
    ),
    CareerSiteEntry(
        company="大疆",
        url="https://we.dji.com/zh-CN/campus",
        ats="official",
        aliases=("大疆", "大疆创新", "dji"),
    ),
    CareerSiteEntry(
        company="米哈游",
        url="https://jobs.mihoyo.com",
        ats="feishu_hire",
        aliases=("米哈游", "mihoyo", "hoyoverse"),
    ),
    CareerSiteEntry(
        company="鹰角网络",
        url="https://jobs.hypergryph.com/campus",
        ats="official",
        aliases=("鹰角", "鹰角网络", "hypergryph"),
    ),
    CareerSiteEntry(
        company="叠纸游戏",
        url="https://papergames.jobs.feishu.cn/campus",
        ats="feishu_hire",
        aliases=("叠纸", "叠纸游戏", "papergames"),
    ),
    CareerSiteEntry(
        company="莉莉丝",
        url="https://lilithgames.jobs.feishu.cn/campus",
        ats="feishu_hire",
        aliases=("莉莉丝", "lilith", "lilithgames"),
    ),
    # --- AI / Foundation Models / Robotics ---
    CareerSiteEntry(
        company="DeepSeek 深度求索",
        url="https://deepseek.jobs.feishu.cn/index",
        ats="feishu_hire",
        aliases=("deepseek", "深度求索", "幻方"),
    ),
    CareerSiteEntry(
        company="月之暗面",
        url="https://moonshot.jobs.feishu.cn/campus",
        ats="feishu_hire",
        aliases=("月之暗面", "kimi", "moonshot"),
    ),
    CareerSiteEntry(
        company="智谱 AI",
        url="https://zhipu.jobs.feishu.cn/campus",
        ats="feishu_hire",
        aliases=("智谱", "智谱ai", "智谱华章", "zhipu"),
    ),
    CareerSiteEntry(
        company="MiniMax",
        url="https://minimax.jobs.feishu.cn/campus",
        ats="feishu_hire",
        aliases=("minimax", "稀宇", "稀宇科技"),
    ),
    CareerSiteEntry(
        company="阶跃星辰",
        url="https://stepfun.jobs.feishu.cn/campus",
        ats="feishu_hire",
        aliases=("阶跃星辰", "阶跃", "stepfun"),
    ),
    CareerSiteEntry(
        company="宇树科技",
        url="https://unitree.jobs.feishu.cn/campus",
        ats="feishu_hire",
        aliases=("宇树", "宇树科技", "unitree"),
    ),
    CareerSiteEntry(
        company="科大讯飞",
        url="https://campus.iflytek.com",
        ats="official",
        aliases=("科大讯飞", "讯飞", "iflytek"),
    ),
    CareerSiteEntry(
        company="商汤科技",
        url="https://sensetime.zhiye.com/campus",
        ats="beisen_zhiye",
        aliases=("商汤", "商汤科技", "sensetime"),
    ),
    # --- Hardware / Telecom / Finance / Manufacturing ---
    CareerSiteEntry(
        company="OPPO",
        url="https://campus.oppo.com",
        ats="official",
        aliases=("oppo", "欧珀"),
    ),
    CareerSiteEntry(
        company="vivo",
        url="https://hr.vivo.com/wt/vivo/web/index/campus",
        ats="official",
        aliases=("vivo", "维沃"),
    ),
    CareerSiteEntry(
        company="荣耀",
        url="https://career.honor.com/SU60ee9e002f9d247b98da489e/pb/school.html",
        ats="official",
        aliases=("荣耀", "honor"),
    ),
    CareerSiteEntry(
        company="中兴通讯",
        url="https://job.zte.com.cn/cn/campus",
        ats="official",
        aliases=("中兴", "中兴通讯", "zte"),
    ),
    CareerSiteEntry(
        company="海康威视",
        url="https://campushr.hikvision.com",
        ats="official",
        aliases=("海康", "海康威视", "hikvision"),
    ),
    CareerSiteEntry(
        company="招商银行",
        url="https://career.cmbchina.com",
        ats="official",
        aliases=("招商银行", "招行", "cmb"),
    ),
    CareerSiteEntry(
        company="招银网络科技",
        url="https://cmbnt.zhiye.com/campus",
        ats="beisen_zhiye",
        aliases=("招银网络", "招银网络科技", "cmbnt"),
    ),
    CareerSiteEntry(
        company="招商局集团",
        url="https://cmhk.zhiye.com/campus",
        ats="beisen_zhiye",
        aliases=("招商局", "cmhk"),
    ),
    CareerSiteEntry(
        company="联想",
        url="https://talent.lenovo.com.cn",
        ats="official",
        aliases=("联想", "lenovo"),
    ),
    CareerSiteEntry(
        company="顺丰",
        url="https://campus.sf-express.com",
        ats="official",
        aliases=("顺丰", "顺丰科技", "sf"),
    ),
    CareerSiteEntry(
        company="美的",
        url="https://careers.midea.com/campus",
        ats="official",
        aliases=("美的", "美的集团", "midea"),
    ),
    CareerSiteEntry(
        company="三一集团",
        url="https://sany.zhiye.com/campus",
        ats="beisen_zhiye",
        aliases=("三一", "三一重工", "三一集团", "sany"),
    ),
    CareerSiteEntry(
        company="Shopee 虾皮",
        url="https://careers.shopee.cn/campus",
        ats="official",
        aliases=("shopee", "虾皮"),
    ),
    CareerSiteEntry(
        company="SHEIN 希音",
        url="https://careers.sheincorp.cn/campus",
        ats="official",
        aliases=("shein", "希音"),
    ),
)

_CORP_SUFFIX_RE = re.compile(
    r"(股份有限公司|有限责任公司|有限公司|科技有限公司|汽车有限公司|网络科技有限公司|信息技术有限公司|集团|股份|科技|汽车|网络|中国|上海|北京|深圳|广州|杭州|成都|南京|苏州|武汉|西安|合肥|\(.*?\)|（.*?）)",
    re.IGNORECASE,
)


def _norm_company(raw: str) -> str:
    text = (raw or "").strip().lower()
    text = re.sub(r"[\s\-_·.,，。/]+", "", text)
    return text


def lookup_company_by_url(url: str) -> CareerSiteEntry | None:
    """Reverse-lookup an official career portal entry from a URL's hostname (e.g. nio.jobs.feishu.cn -> 蔚来)."""
    from urllib.parse import urlsplit

    host = (urlsplit((url or "").strip()).hostname or "").lower()
    if not host:
        return None
    for entry in CAREER_SITES:
        for candidate_url in (entry.url, entry.alt_url):
            if not candidate_url:
                continue
            cand_host = (urlsplit(candidate_url).hostname or "").lower()
            if cand_host and (host == cand_host or host.endswith("." + cand_host)):
                return entry
    return None


def lookup_company_career_site(company_name: str) -> CareerSiteEntry | None:
    """Match a company name (full legal name or short alias) to its official career portal."""
    raw = (company_name or "").strip()
    if not raw:
        return None
    full_norm = _norm_company(raw)
    stripped_norm = _norm_company(_CORP_SUFFIX_RE.sub("", raw))
    candidates = [c for c in (full_norm, stripped_norm) if c]
    if not candidates:
        return None

    # Pass 1: exact alias / canonical name match
    for entry in CAREER_SITES:
        keys = {_norm_company(entry.company)} | {_norm_company(a) for a in entry.aliases}
        if any(c in keys for c in candidates):
            return entry

    # Pass 2: longest alias containment match (handles e.g. "上海蔚来汽车有限公司" -> "蔚来")
    best: tuple[int, CareerSiteEntry] | None = None
    for entry in CAREER_SITES:
        for alias in (entry.company, *entry.aliases):
            an = _norm_company(alias)
            if len(an) < 2:
                continue
            if any((an in c) or (len(c) >= 2 and c in an) for c in candidates):
                score = len(an)
                if best is None or score > best[0]:
                    best = (score, entry)
    return best[1] if best is not None else None
