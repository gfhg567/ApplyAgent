"""Deterministic skill/requirement lexicon and keyword extraction for career analysis."""

from __future__ import annotations

import re

SKILL_GROUPS: dict[str, tuple[str, ...]] = {
    "编程语言": (
        "Python",
        "Java",
        "Go",
        "C++",
        "C#",
        "JavaScript",
        "TypeScript",
        "Rust",
        "Kotlin",
        "Swift",
        "PHP",
        "Scala",
        "Ruby",
        "Shell",
    ),
    "框架与工程": (
        "FastAPI",
        "Django",
        "Flask",
        "Spring Boot",
        "React",
        "Vue",
        "Angular",
        "Node.js",
        "Next.js",
        "Express",
        "MyBatis",
        "Dubbo",
        "gRPC",
        "微服务",
        "分布式",
        "高并发",
        "高可用",
        "消息队列",
        "Kafka",
        "RabbitMQ",
        "RocketMQ",
        "云原生",
        "Docker",
        "Kubernetes",
        "Linux",
        "Git",
        "Nginx",
        "CI/CD",
    ),
    "数据库": (
        "MySQL",
        "PostgreSQL",
        "Oracle",
        "SQL Server",
        "SQL",
        "Redis",
        "MongoDB",
        "Elasticsearch",
        "ClickHouse",
        "HBase",
        "SQLite",
    ),
    "计算机基础": (
        "数据结构",
        "算法",
        "计算机网络",
        "操作系统",
        "数据库原理",
        "编译原理",
        "设计模式",
    ),
    "数据与AI": (
        "机器学习",
        "深度学习",
        "PyTorch",
        "TensorFlow",
        "Scikit-learn",
        "自然语言处理",
        "计算机视觉",
        "大模型",
        "RAG",
        "Agent",
        "提示词",
        "微调",
        "数据分析",
        "Pandas",
        "NumPy",
        "Spark",
        "Hadoop",
        "Flink",
        "Hive",
        "推荐系统",
        "搜索排序",
        "风控",
    ),
    "测试与质量": (
        "自动化测试",
        "单元测试",
        "接口测试",
        "性能测试",
        "Selenium",
        "Playwright",
        "Pytest",
        "JMeter",
        "测试用例",
    ),
    "产品与软技能": (
        "需求分析",
        "产品设计",
        "原型设计",
        "Axure",
        "沟通能力",
        "团队协作",
        "项目管理",
        "学习能力",
        "责任心",
        "英语",
        "CET-4",
        "CET-6",
        "雅思",
        "托福",
    ),
}

# alias (lowercase) -> canonical display term in SKILL_GROUPS
TERM_ALIASES: dict[str, str] = {
    "k8s": "Kubernetes",
    "golang": "Go",
    "js": "JavaScript",
    "ts": "TypeScript",
    "postgres": "PostgreSQL",
    "cpp": "C++",
    "llm": "大模型",
    "大语言模型": "大模型",
    "nlp": "自然语言处理",
    "cv": "计算机视觉",
    "ml": "机器学习",
    "springboot": "Spring Boot",
    "node": "Node.js",
    "nodejs": "Node.js",
    "spring": "Spring Boot",
    "kube": "Kubernetes",
    "提示工程": "提示词",
}

DEGREE_RANK: dict[str, int] = {"大专": 1, "本科": 2, "硕士": 3, "博士": 4}
_DEGREE_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("博士", ("博士", "phd", "doctor")),
    ("硕士", ("硕士", "研究生", "master")),
    ("本科", ("本科", "学士", "bachelor")),
    ("大专", ("大专", "专科", "associate")),
)

CITIES: tuple[str, ...] = (
    "北京",
    "上海",
    "深圳",
    "广州",
    "杭州",
    "成都",
    "南京",
    "武汉",
    "西安",
    "苏州",
    "厦门",
    "长沙",
    "合肥",
    "郑州",
    "重庆",
    "天津",
    "青岛",
    "宁波",
    "无锡",
    "珠海",
    "佛山",
    "东莞",
    "香港",
    "新加坡",
    "远程",
)

_GENERIC_STOPWORDS = {
    "and",
    "the",
    "for",
    "with",
    "you",
    "are",
    "our",
    "will",
    "team",
    "job",
    "work",
    "role",
    "duty",
    "duties",
    "ability",
    "skills",
    "skill",
    "experience",
    "related",
    "requirements",
    "responsibility",
    "responsibilities",
    "preferred",
    "plus",
    "etc",
    "from",
    "that",
    "this",
    "have",
    "has",
    "can",
    "all",
    "not",
    "able",
    "good",
    "strong",
    "familiar",
    "knowledge",
    "development",
    "developer",
    "engineer",
    "engineering",
    "years",
    "year",
    "degree",
    "computer",
    "science",
    "software",
    "using",
    "based",
}

_GENERIC_BIGRAM_STOP = {
    "工程",
    "程师",
    "岗位",
    "招聘",
    "校园",
    "校招",
    "实习",
    "高级",
    "初级",
    "中级",
    "专员",
    "经理",
    "助理",
    "技术",
}

_ASCII_TERM_RE = re.compile(r"^[a-z0-9+#./\- ]+$")


def _build_matchers() -> list[tuple[str, str, str]]:
    matchers: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    category_by_display: dict[str, str] = {}
    for category, terms in SKILL_GROUPS.items():
        for term in terms:
            category_by_display[term.lower()] = category
            key = (term.lower(), term)
            if key not in seen:
                seen.add(key)
                matchers.append((term.lower(), term, category))
    for alias, canonical in TERM_ALIASES.items():
        category = category_by_display.get(canonical.lower(), "技能")
        key = (alias.lower(), canonical)
        if key not in seen:
            seen.add(key)
            matchers.append((alias.lower(), canonical, category))
    return matchers


_MATCHERS = _build_matchers()


def term_in_text(term: str, text_lower: str) -> bool:
    """Word-boundary match for ASCII terms and substring match for Chinese terms."""
    cleaned = (term or "").strip().lower()
    if not cleaned:
        return False
    if _ASCII_TERM_RE.fullmatch(cleaned):
        pattern = r"(?<![a-z0-9])" + re.escape(cleaned) + r"(?![a-z0-9])"
        return bool(re.search(pattern, text_lower))
    return cleaned in text_lower


def extract_keywords(text: str, *, limit: int = 20) -> list[dict[str, str]]:
    """Extract canonical skill keywords from free text (order follows lexicon order)."""
    lowered = (text or "").lower()
    if not lowered.strip():
        return []
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for match_term, display, category in _MATCHERS:
        if display in seen:
            continue
        if term_in_text(match_term, lowered):
            seen.add(display)
            found.append({"keyword": display, "category": category})
            if len(found) >= limit:
                break
    return found


def extract_generic_tokens(text: str, *, limit: int = 12) -> list[str]:
    """Fallback ASCII technical tokens when no lexicon keyword is recognized."""
    seen: set[str] = set()
    tokens: list[str] = []
    for match in re.finditer(r"[A-Za-z][A-Za-z0-9+#./-]{2,24}", text or ""):
        token = match.group(0).strip(".-/")
        lowered = token.lower()
        if len(lowered) < 3 or lowered in _GENERIC_STOPWORDS or lowered.isdigit():
            continue
        if lowered in seen:
            continue
        seen.add(lowered)
        tokens.append(token)
        if len(tokens) >= limit:
            break
    return tokens


def extract_required_degree(text: str) -> str | None:
    lowered = (text or "").lower()
    for display, hints in _DEGREE_HINTS:
        if any(term_in_text(hint, lowered) for hint in hints):
            return display
    return None


def normalize_degree(value: str | None) -> str | None:
    if not value:
        return None
    lowered = value.lower()
    for display, hints in _DEGREE_HINTS:
        if any(hint in lowered for hint in hints):
            return display
    return None


def extract_cities(text: str) -> list[str]:
    raw = text or ""
    return [city for city in CITIES if city in raw]


def direction_overlap_score(target_title: str, directions: str) -> int | None:
    """Score 0-100 based on character bigram overlap; None when either side is empty."""
    left = (target_title or "").strip().lower()
    right = (directions or "").strip().lower()
    if not left or not right:
        return None
    if left in right or right in left or any(part and part in left for part in right.split()):
        return 100
    left_grams = _bigrams(left) - _GENERIC_BIGRAM_STOP
    right_grams = _bigrams(right) - _GENERIC_BIGRAM_STOP
    if not left_grams or not right_grams:
        return 30
    common = left_grams & right_grams
    if len(common) >= 3:
        return 100
    if len(common) == 2:
        return 80
    if len(common) == 1:
        return 55
    return 30


def _bigrams(text: str) -> set[str]:
    cleaned = re.sub(r"[^\u4e00-\u9fffa-z0-9]+", "", text)
    grams: set[str] = set()
    for token in re.findall(r"[a-z0-9]+", cleaned):
        if len(token) >= 2:
            grams.add(token)
    for chunk in re.findall(r"[\u4e00-\u9fff]+", cleaned):
        for idx in range(len(chunk) - 1):
            grams.add(chunk[idx : idx + 2])
    return grams
