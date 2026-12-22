"""PyMuPDF-based PDF resume parser with page evidence and scanned-PDF detection (S02-03).

Extraction is deliberately conservative: candidates are proposed for user confirmation and
are never auto-confirmed. It understands both explicit label lines (e.g. "姓名: 张三")
and common Chinese resume layouts (header name, contact line, education blocks, section
bodies). Missing values (such as graduation dates) are never invented.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

import pymupdf

from backend.app.domain.models import SensitivityLevel

_MIN_EXTRACTABLE_CHARS = 15


def _label_pattern(labels: str) -> re.Pattern[str]:
    return re.compile(rf"^(?:{labels})\s*(?:[:：]\s*|\s+)(.+)$", re.IGNORECASE)


_SIMPLE_LINE_PATTERNS: list[tuple[str, re.Pattern[str], SensitivityLevel]] = [
    ("full_name", _label_pattern(r"姓名|Name"), SensitivityLevel.PUBLIC),
    (
        "phone",
        _label_pattern(r"手机号码|手机号|联系电话|手机|电话|Phone|Tel|Mobile"),
        SensitivityLevel.PRIVATE,
    ),
    ("email", _label_pattern(r"电子邮箱|邮箱|E-?mail"), SensitivityLevel.PUBLIC),
    (
        "id_number",
        _label_pattern(r"身份证号码|身份证号|身份证|ID\s*Number"),
        SensitivityLevel.SECRET,
    ),
    (
        "preferred_city",
        _label_pattern(r"意向城市|期望工作城市|期望城市|期望工作地点|意向地点|工作地点"),
        SensitivityLevel.PUBLIC,
    ),
    (
        "track",
        _label_pattern(r"求职意向|意向岗位|期望职位|期望岗位|目标岗位|应聘岗位|求职方向|申请方向"),
        SensitivityLevel.PUBLIC,
    ),
    (
        "summary",
        _label_pattern(r"自我评价|个人简介|个人总结|自我介绍|Summary"),
        SensitivityLevel.PUBLIC,
    ),
    ("gender", _label_pattern(r"性别|Gender"), SensitivityLevel.PUBLIC),
    (
        "birth_date",
        _label_pattern(r"出生日期|出生年月|出生年份|生日|Date\s*of\s*Birth"),
        SensitivityLevel.PUBLIC,
    ),
    ("ethnicity", _label_pattern(r"民族|Ethnicity"), SensitivityLevel.PUBLIC),
    ("political_status", _label_pattern(r"政治面貌|Political\s*Status"), SensitivityLevel.PUBLIC),
    ("marital_status", _label_pattern(r"婚姻状况|婚姻状态|婚否|Marital\s*Status"), SensitivityLevel.PUBLIC),
    ("native_place", _label_pattern(r"籍贯|Native\s*Place"), SensitivityLevel.PUBLIC),
    ("birth_place", _label_pattern(r"出生地|Birth\s*Place"), SensitivityLevel.PUBLIC),
    ("nationality", _label_pattern(r"国籍|Nationality"), SensitivityLevel.PUBLIC),
    (
        "emergency_contact_phone",
        _label_pattern(r"紧急联系电话|紧急联系人电话|紧急联系人手机"),
        SensitivityLevel.PRIVATE,
    ),
    (
        "emergency_contact_name",
        _label_pattern(r"紧急联系人|Emergency\s*Contact"),
        SensitivityLevel.PRIVATE,
    ),
    ("wechat", _label_pattern(r"微信号|微信|WeChat"), SensitivityLevel.PRIVATE),
    (
        "address",
        _label_pattern(r"通讯地址|联系地址|现居住地|居住地址|家庭住址|地址|Address"),
        SensitivityLevel.PUBLIC,
    ),
    (
        "expected_salary",
        _label_pattern(r"期望薪资|期望薪酬|期望月薪|期望年薪|薪资要求"),
        SensitivityLevel.PUBLIC,
    ),
    (
        "available_date",
        _label_pattern(r"可到岗时间|到岗时间|预计到岗时间|最快到岗时间|可实习时间"),
        SensitivityLevel.PUBLIC,
    ),
    ("hobbies", _label_pattern(r"兴趣爱好|爱好|Hobbies|Interests"), SensitivityLevel.PUBLIC),
]

_EDU_FIELD_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("university", _label_pattern(r"毕业院校|学校名称|学校|院校|就读学校|就读院校|University")),
    ("major", _label_pattern(r"专业名称|专业|Major")),
    ("degree", _label_pattern(r"最高学历|学历|Degree")),
    ("academic_degree", _label_pattern(r"所获学位|最高学位|学位|Academic\s*Degree")),
    ("study_form", _label_pattern(r"学习形式|培养方式|Study\s*Form")),
    (
        "start_date",
        _label_pattern(r"开始时间|起始时间|入学时间|入学年月|开始年月|就读起始时间|Start\s*Date"),
    ),
    (
        "graduation_date",
        _label_pattern(r"毕业时间|毕业年月|毕业日期|结束时间|结束年月|Graduation\s*Date|End\s*Date"),
    ),
]

_EXP_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("work_experience", _label_pattern(r"实习经历|工作经历|Work\s*Experience")),
    ("project_experience", _label_pattern(r"项目经历|科研经历|Project\s*Experience")),
    ("award", _label_pattern(r"获奖情况|奖项|Award")),
]

_EMAIL_FALLBACK_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_FALLBACK_RE = re.compile(
    r"(?<!\d)(?:\+?86[-\s]?)?(1[3-9]\d)[-\s]?(\d{4})[-\s]?(\d{4})(?!\d)"
)
_ID_NUMBER_FALLBACK_RE = re.compile(
    r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
)


def scrub_sensitive_resume_text(text: str) -> str:
    """Scrub raw mobile phone numbers and 18-digit ID numbers from extracted resume text."""
    cleaned = _PHONE_FALLBACK_RE.sub("[REDACTED:PHONE]", text or "")
    cleaned = _ID_NUMBER_FALLBACK_RE.sub("[REDACTED:ID]", cleaned)
    return cleaned


def extract_pdf_resume_text(pdf_bytes: bytes, *, max_chars: int = 6000) -> str:
    """Extract normalized plain text from a PDF resume with phone/ID identifiers scrubbed."""
    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception:
        return ""
    try:
        lines: list[str] = []
        for idx in range(len(doc)):
            raw = doc[idx].get_text("text") or ""
            for ln in raw.splitlines():
                cleaned = re.sub(r"\s+", " ", ln).strip()
                if cleaned:
                    lines.append(scrub_sensitive_resume_text(cleaned))
    finally:
        doc.close()
    joined = "\n".join(lines).strip()
    return joined[: max(500, max_chars)]
_DATE_RANGE_RE = re.compile(
    r"((?:19|20)?\d{2})\s*[./年\-]\s*(\d{1,2})\s*月?\s*"
    r"[-–—~～至到]+\s*"
    r"((?:19|20)?\d{2})\s*[./年\-]\s*(\d{1,2})\s*月?"
)
# Open-ended ranges such as "2025.09 —至今" / "2023.03-present". Only the start month is
# extracted; the end is intentionally left unknown (never fabricate a graduation date).
_OPEN_DATE_RANGE_RE = re.compile(
    r"((?:19|20)?\d{2})\s*[./年\-]\s*(\d{1,2})\s*月?\s*"
    r"[-–—~～至到]+\s*"
    r"(?:至今|现在|目前|今|在读中?|present|now|current)",
    re.IGNORECASE,
)
_OPEN_END_TOKEN_RE = re.compile(r"^(?:至今|现在|目前|今|在读中?|present|now|current)$", re.IGNORECASE)
_SINGLE_DATE_RE = re.compile(r"((?:19|20)\d{2})\s*[./年\-]\s*(\d{1,2})\s*月?")
_SCHOOL_RE = re.compile(
    r"(?:毕业于|就读于)?([\u4e00-\u9fa5·]{2,20}?(?:大学|学院|学校)|"
    r"[A-Z][A-Za-z.]+(?:\s+[A-Z][A-Za-z.]+){0,3}\s+(?:University|College|Institute))"
)
_DEGREE_RE = re.compile(
    r"(博士研究生|硕士研究生|博士|硕士|研究生|本科|学士|大专|专科|专升本|中专|高中|"
    r"Bachelor|Master|PhD|Doctor)",
    re.IGNORECASE,
)
_GPA_RE = re.compile(r"(?i)(GPA|绩点|排名|/|｜|\||·|•)")
_MAJOR_HINT_RE = re.compile(
    r"(专业|工程|科学|技术|管理|经济|金融|会计|财务|法律|法学|医学|教育|设计|"
    r"计算机|软件|电子|通信|自动化|机械|数学|统计|英语|新闻|传播|人力|市场|营销|"
    r"化学|物理|生物|材料|土木|建筑|国际|贸易|汉语言)"
)

_HEADING_ALIASES: dict[str, tuple[str, ...]] = {
    "education": ("教育经历", "教育背景", "学历背景", "教育情况", "education"),
    "work": (
        "实习经历",
        "工作经历",
        "工作经验",
        "职业经历",
        "实习与工作经历",
        "workexperience",
        "experience",
        "internship",
    ),
    "project": ("项目经历", "项目经验", "科研经历", "projectexperience", "projects"),
    "award": ("获奖情况", "获奖经历", "奖项荣誉", "荣誉奖项", "awards", "honors"),
    "summary": ("自我评价", "个人总结", "个人简介", "自我介绍", "summary", "aboutme"),
    "skills": ("专业技能", "技能特长", "技能清单", "个人技能", "技能", "skills"),
    "hobbies": ("兴趣爱好", "爱好", "hobbies", "interests"),
    "other": (
        "校园经历",
        "社会实践",
        "证书",
        "资格证书",
        "语言能力",
        "其他信息",
        "其他",
        "basicinfo",
        "基本信息",
    ),
}

_NAME_STOPWORDS = (
    "简历",
    "个人",
    "求职",
    "信息",
    "联系",
    "教育",
    "工作",
    "项目",
    "技能",
    "评价",
    "意向",
    "电话",
    "邮箱",
    "地址",
    "出生",
    "resume",
    "curriculum",
    "vitae",
)


@dataclass(frozen=True)
class ExtractedCandidateField:
    field_key: str
    entity_key: str
    value: str
    sensitivity: SensitivityLevel
    page_number: int
    evidence_snippet: str


@dataclass(frozen=True)
class ResumeParseResult:
    parse_status: Literal["parsed", "needs_manual_input", "failed"]
    page_count: int
    total_chars: int
    candidates: list[ExtractedCandidateField] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class _ParseState:
    candidates: list[ExtractedCandidateField] = field(default_factory=list)
    seen_keys: set[tuple[str, str]] = field(default_factory=set)
    seen_self: set[str] = field(default_factory=set)
    edu_idx: int = 0
    current_edu_fields: set[str] = field(default_factory=set)
    last_edu_entity: str | None = None
    last_edu_school: str | None = None
    exp_counts: dict[str, int] = field(
        default_factory=lambda: {"work_experience": 0, "project_experience": 0, "award": 0}
    )
    section: str | None = None
    section_lines: list[str] = field(default_factory=list)
    section_page: int = 1

    def add(
        self,
        *,
        entity_key: str,
        field_key: str,
        value: str,
        sensitivity: SensitivityLevel,
        page_number: int,
        evidence_snippet: str,
    ) -> bool:
        cleaned = value.strip()
        if not cleaned:
            return False
        key = (entity_key, field_key)
        if key in self.seen_keys:
            return False
        self.seen_keys.add(key)
        if entity_key == "self":
            self.seen_self.add(field_key)
        self.candidates.append(
            ExtractedCandidateField(
                field_key=field_key,
                entity_key=entity_key,
                value=cleaned,
                sensitivity=sensitivity,
                page_number=page_number,
                evidence_snippet=_PHONE_FALLBACK_RE.sub("[REDACTED]", evidence_snippet)[:120],
            )
        )
        return True


def _heading_section(line: str) -> str | None:
    raw = line.strip().rstrip(":：").strip()
    if not raw or len(raw) > 24:
        return None
    compact = re.sub(r"\s+", "", raw).lower()
    for section, aliases in _HEADING_ALIASES.items():
        if compact in aliases:
            return section
    return None


def _normalize_phone(raw: str) -> str | None:
    match = _PHONE_FALLBACK_RE.search(raw)
    if not match:
        return None
    return f"{match.group(1)}{match.group(2)}{match.group(3)}"


def _normalize_month(year: str, month: str) -> str:
    y = int(year)
    if y < 100:
        y = 2000 + y if y < 50 else 1900 + y
    m = max(1, min(12, int(month)))
    return f"{y:04d}-{m:02d}"


def _clean_labeled_value(field_key: str, raw: str) -> str:
    if field_key == "phone":
        phone = _normalize_phone(raw)
        if phone:
            return phone
    if field_key == "email":
        match = _EMAIL_FALLBACK_RE.search(raw)
        if match:
            return match.group(0)
    # Stop at common inline delimiters or before the next inline label.
    value = re.split(r"\s{2,}|\s*[|｜;；]\s*", raw.strip(), maxsplit=1)[0].strip()
    value = re.split(
        r"\s+(?=(?:姓名|Name|手机号码|手机号|联系电话|手机|电话|Phone|Tel|邮箱|E-?mail|"
        r"身份证号|求职意向|期望职位|意向城市|期望城市|工作地点)\s*(?:[:：]|\s))",
        value,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    return value.strip(" ,，;；|｜")


def _looks_like_name(line: str) -> str | None:
    text = line.strip()
    if not text or len(text) > 24:
        return None
    if any(ch in text for ch in ":：@/\\|｜") or re.search(r"\d|https?://", text, re.IGNORECASE):
        return None
    lowered = text.lower()
    if any(word in lowered for word in _NAME_STOPWORDS):
        return None
    compact = re.sub(r"\s+", "", text)
    if re.fullmatch(r"[\u4e00-\u9fa5·]{2,5}", compact):
        return compact
    resume_name = re.fullmatch(r"([\u4e00-\u9fa5·]{2,4})(?:的)?(?:个人)?简历", compact)
    if resume_name:
        return resume_name.group(1)
    if re.fullmatch(r"[A-Za-z]+(?: [A-Za-z]+){1,2}", text) and len(text) <= 40:
        return text
    return None


def _parse_education_line(line: str) -> dict[str, str]:
    """Parse a single common education entry line into field values (never invents dates)."""
    raw = line.strip()
    if not raw:
        return {}
    parsed: dict[str, str] = {}
    remainder = raw
    date_match = _DATE_RANGE_RE.search(raw)
    if date_match:
        remainder = remainder.replace(date_match.group(0), " ", 1)
        parsed["start_date"] = _normalize_month(date_match.group(1), date_match.group(2))
        parsed["graduation_date"] = _normalize_month(date_match.group(3), date_match.group(4))
    else:
        open_match = _OPEN_DATE_RANGE_RE.search(raw)
        if open_match:
            remainder = remainder.replace(open_match.group(0), " ", 1)
            parsed["start_date"] = _normalize_month(open_match.group(1), open_match.group(2))
        elif "毕业" in raw:
            single = _SINGLE_DATE_RE.search(raw)
            if single:
                remainder = remainder.replace(single.group(0), " ", 1)
                parsed["graduation_date"] = _normalize_month(single.group(1), single.group(2))

    school_match = _SCHOOL_RE.search(remainder)
    if school_match:
        school = school_match.group(1).strip()
        parsed["university"] = school
        remainder = remainder.replace(school_match.group(0), " ", 1)

    degree_match = _DEGREE_RE.search(remainder)
    if degree_match:
        parsed["degree"] = degree_match.group(1)
        remainder = remainder.replace(degree_match.group(0), " ", 1)

    study_form_match = re.search(r"(全日制|非全日制|自考|成人教育|网络教育)", remainder)
    if study_form_match:
        parsed["study_form"] = study_form_match.group(1)
        remainder = remainder.replace(study_form_match.group(0), " ", 1)

    # Date-only lines (e.g. "2025.09 —至今") must never produce a bogus major.
    cleaned = _GPA_RE.sub(" ", remainder)
    tokens = [tok.strip(" ,，;；:：()（）[]【】-–—") for tok in re.split(r"\s+", cleaned)]
    tokens = [
        tok
        for tok in tokens
        if len(tok) >= 2
        and not re.fullmatch(r"[\d.\-]+", tok)
        and not _OPEN_END_TOKEN_RE.match(tok)
        and re.search(r"[\u4e00-\u9fa5A-Za-z]{2,}", tok)
    ]
    if tokens:
        hinted = next((tok for tok in tokens if _MAJOR_HINT_RE.search(tok)), None)
        parsed["major"] = hinted or tokens[0]
    return parsed


def _line_has_date_range(line: str) -> bool:
    stripped = line.strip()
    return bool(_DATE_RANGE_RE.search(stripped) or _OPEN_DATE_RANGE_RE.search(stripped))


def _is_date_only_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if _DATE_RANGE_RE.fullmatch(stripped) or _OPEN_DATE_RANGE_RE.fullmatch(stripped):
        return True
    without_dates = _OPEN_DATE_RANGE_RE.sub(" ", stripped)
    without_dates = _DATE_RANGE_RE.sub(" ", without_dates)
    without_dates = _SINGLE_DATE_RE.sub(" ", without_dates)
    leftover = re.sub(r"[\s,，;；|｜/\\()（）\[\]【】\-–—~～至到年月日.]+", "", without_dates)
    return not leftover


def _looks_like_entry_title(line: str) -> bool:
    raw = line.strip()
    if not raw or len(raw) > 36 or _line_has_date_range(raw):
        return False
    if raw[0] in "•·*-–—":
        return False
    if re.search(r"[。；;，,]", raw):
        return False
    return bool(re.search(r"[\u4e00-\u9fa5A-Za-z]{2,}", raw))


_RESUME_DEFERRAL_PHRASES = (
    "简历上有",
    "简历里有",
    "简历中有",
    "简历上写",
    "简历写了",
    "看简历",
    "见简历",
    "详见简历",
    "以简历为准",
    "按简历",
)


def is_resume_deferral_answer(value: str) -> bool:
    """Detect meta answers like '简历上有，你自己看' that defer to the resume instead of giving a value."""
    text = re.sub(r"[\s，,。.!！、;；:：~～]+", "", value or "")
    if not text or len(text) > 24:
        return False
    if any(phrase in text for phrase in _RESUME_DEFERRAL_PHRASES):
        return True
    if any(phrase in text for phrase in ("你自己看", "自己看", "你自己找", "自己找", "你自己查", "自己查")):
        return True
    return any(phrase in text for phrase in ("上面有", "上面写")) and "简历" in text


def _flush_section(state: _ParseState) -> None:
    section = state.section
    lines = list(state.section_lines)
    state.section_lines.clear()
    if not section or not lines:
        return
    page = state.section_page
    if section == "summary":
        state.add(
            entity_key="self",
            field_key="summary",
            value=" ".join(lines)[:1000],
            sensitivity=SensitivityLevel.PUBLIC,
            page_number=page,
            evidence_snippet=lines[0],
        )
        return
    if section == "skills":
        state.add(
            entity_key="self",
            field_key="skills",
            value="；".join(lines)[:1000],
            sensitivity=SensitivityLevel.PUBLIC,
            page_number=page,
            evidence_snippet=lines[0],
        )
        return
    if section == "hobbies":
        state.add(
            entity_key="self",
            field_key="hobbies",
            value="；".join(lines)[:500],
            sensitivity=SensitivityLevel.PUBLIC,
            page_number=page,
            evidence_snippet=lines[0],
        )
        return
    if section not in ("work", "project", "award"):
        return
    field_key = {
        "work": "work_experience",
        "project": "project_experience",
        "award": "award",
    }[section]
    prefix = {"work": "work", "project": "proj", "award": "award"}[section]
    entries: list[list[str]] = []
    current: list[str] = []
    for ln in lines:
        if _line_has_date_range(ln) and any(_line_has_date_range(x) for x in current):
            # A second date range marks the next entry. If the previous line looks like the
            # next entry's title, carry it over instead of leaving it in the previous block.
            carry: str | None = None
            if current and _looks_like_entry_title(current[-1]):
                carry = current.pop()
            if current:
                entries.append(current)
            current = [carry, ln] if carry else [ln]
            continue
        current.append(ln)
    if current:
        entries.append(current)
    # Date-only blocks belong to the adjacent experience entry (title/description), not a
    # standalone project/work item of their own.
    merged: list[list[str]] = []
    pending_dates: list[str] = []
    for entry in entries:
        if all(_is_date_only_line(ln) for ln in entry):
            if merged and not any(_line_has_date_range(ln) for ln in merged[-1]):
                merged[-1].extend(entry)
            else:
                pending_dates.extend(entry)
            continue
        if pending_dates:
            entry = pending_dates + entry
            pending_dates = []
        merged.append(entry)
    if pending_dates:
        if merged:
            merged[-1].extend(pending_dates)
        else:
            merged.append(pending_dates)
    entries = merged
    for entry in entries or [lines]:
        value = "\n".join(entry).strip()[:800]
        if not value:
            continue
        state.exp_counts[field_key] += 1
        state.add(
            entity_key=f"{prefix}_{state.exp_counts[field_key]}",
            field_key=field_key,
            value=value,
            sensitivity=SensitivityLevel.PUBLIC,
            page_number=page,
            evidence_snippet=entry[0],
        )


def _extract_inline_fields(state: _ParseState, line: str, page_no: int) -> None:
    """Extract contact / intent values that may share a line with other fields."""
    if "email" not in state.seen_self:
        em = _EMAIL_FALLBACK_RE.search(line)
        if em:
            state.add(
                entity_key="self",
                field_key="email",
                value=em.group(0),
                sensitivity=SensitivityLevel.PUBLIC,
                page_number=page_no,
                evidence_snippet=line,
            )
    if "phone" not in state.seen_self:
        phone = _normalize_phone(line)
        if phone:
            state.add(
                entity_key="self",
                field_key="phone",
                value=phone,
                sensitivity=SensitivityLevel.PRIVATE,
                page_number=page_no,
                evidence_snippet=_PHONE_FALLBACK_RE.sub("[REDACTED]", line),
            )
    if "preferred_city" not in state.seen_self:
        city_match = re.search(
            r"(?:意向城市|期望城市|期望工作城市|期望工作地点|期望地点|意向地点|工作地点)"
            r"\s*[:：]\s*([^\s|｜,，;；]+)",
            line,
        )
        if city_match:
            state.add(
                entity_key="self",
                field_key="preferred_city",
                value=city_match.group(1),
                sensitivity=SensitivityLevel.PUBLIC,
                page_number=page_no,
                evidence_snippet=line,
            )
    if "track" not in state.seen_self:
        track_match = re.search(
            r"(?:求职意向|意向岗位|期望职位|期望岗位|目标岗位|应聘岗位|求职方向|申请方向)"
            r"\s*[:：]\s*([^|｜;；\n]+)",
            line,
        )
        if track_match:
            value = re.split(
                r"\s{2,}|\s+(?=(?:意向城市|期望城市|期望工作地点|期望地点|工作地点|"
                r"电话|手机|邮箱|Email|Phone)\s*[:：])",
                track_match.group(1).strip(),
                maxsplit=1,
                flags=re.IGNORECASE,
            )[0]
            state.add(
                entity_key="self",
                field_key="track",
                value=value,
                sensitivity=SensitivityLevel.PUBLIC,
                page_number=page_no,
                evidence_snippet=line,
            )


def parse_pdf_resume(pdf_bytes: bytes) -> ResumeParseResult:
    """Extract text and structured candidates from a PDF resume with page-level evidence.

    Guarantees:
    - Image-only/scanned PDFs return parse_status='needs_manual_input' with zero fabricated fields.
    - Missing dates remain omitted (never inferred or guessed).
    - Multiple education/work/project entries receive distinct entity_keys (edu_1, edu_2, ...).
    """
    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:
        return ResumeParseResult(
            parse_status="failed",
            page_count=0,
            total_chars=0,
            warnings=[f"Failed to open PDF: {type(exc).__name__}"],
        )

    try:
        page_count = len(doc)
        pages_lines: list[tuple[int, list[str]]] = []
        total_printable = 0

        for idx in range(page_count):
            text = doc[idx].get_text("text") or ""
            stripped_chars = re.sub(r"\s+", "", text)
            total_printable += len(stripped_chars)
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            pages_lines.append((idx + 1, lines))
    finally:
        doc.close()

    if total_printable < _MIN_EXTRACTABLE_CHARS:
        return ResumeParseResult(
            parse_status="needs_manual_input",
            page_count=page_count,
            total_chars=total_printable,
            candidates=[],
            warnings=[
                "PDF contains no reliable extractable text (likely scanned image); manual input required"
            ],
        )

    state = _ParseState()
    header_line_index = 0

    for page_no, lines in pages_lines:
        for line in lines:
            header_line_index += 1

            # 0. Inline contact / intent fields (may share a line with another label)
            _extract_inline_fields(state, line, page_no)

            # 1. Explicit label lines (highest confidence)
            matched_any = False
            for field_key, pat, sens in _SIMPLE_LINE_PATTERNS:
                m = pat.match(line)
                if m:
                    val = _clean_labeled_value(field_key, m.group(1))
                    if val and field_key not in state.seen_self:
                        evidence = (
                            _PHONE_FALLBACK_RE.sub("[REDACTED]", line)
                            if field_key == "phone"
                            else line
                        )
                        state.add(
                            entity_key="self",
                            field_key=field_key,
                            value=val,
                            sensitivity=sens,
                            page_number=page_no,
                            evidence_snippet=evidence,
                        )
                    matched_any = True
                    break
            if matched_any:
                continue

            # 2. Education label lines (multi-block grouping -> edu_1, edu_2, ...)
            for field_key, pat in _EDU_FIELD_PATTERNS:
                m = pat.match(line)
                if m:
                    val = _clean_labeled_value(field_key, m.group(1))
                    if val:
                        if state.edu_idx == 0 or field_key in state.current_edu_fields:
                            state.edu_idx += 1
                            state.current_edu_fields = set()
                            state.last_edu_school = val if field_key == "university" else None
                        state.current_edu_fields.add(field_key)
                        entity_key = f"edu_{state.edu_idx}"
                        state.last_edu_entity = entity_key
                        if field_key == "university":
                            state.last_edu_school = val
                        state.add(
                            entity_key=entity_key,
                            field_key=field_key,
                            value=val,
                            sensitivity=SensitivityLevel.PUBLIC,
                            page_number=page_no,
                            evidence_snippet=line,
                        )
                    matched_any = True
                    break
            if matched_any:
                continue

            # 3. Repeatable work/project/award label lines
            for field_key, pat in _EXP_PATTERNS:
                m = pat.match(line)
                if m:
                    val = _clean_labeled_value(field_key, m.group(1))
                    if val:
                        state.exp_counts[field_key] += 1
                        prefix = {
                            "work_experience": "work",
                            "project_experience": "proj",
                            "award": "award",
                        }[field_key]
                        state.add(
                            entity_key=f"{prefix}_{state.exp_counts[field_key]}",
                            field_key=field_key,
                            value=val,
                            sensitivity=SensitivityLevel.PUBLIC,
                            page_number=page_no,
                            evidence_snippet=line,
                        )
                    matched_any = True
                    break
            if matched_any:
                continue

            # 4. Section headings
            heading = _heading_section(line)
            if heading:
                _flush_section(state)
                state.section = heading
                state.section_page = page_no
                continue

            # 5. Header name heuristic (only near the top of page 1, never inside a section body)
            if (
                page_no == 1
                and header_line_index <= 14
                and "full_name" not in state.seen_self
                and state.section in (None, "other")
            ):
                guessed = _looks_like_name(line)
                if guessed:
                    state.add(
                        entity_key="self",
                        field_key="full_name",
                        value=guessed,
                        sensitivity=SensitivityLevel.PUBLIC,
                        page_number=page_no,
                        evidence_snippet=line,
                    )
                    continue

            # 6. Education entry lines (section-scoped, or obvious school+degree/date line anywhere)
            looks_edu = bool(
                _SCHOOL_RE.search(line)
                and (_DEGREE_RE.search(line) or _DATE_RANGE_RE.search(line) or "毕业" in line)
            )
            if state.section == "education" or looks_edu:
                parsed_edu = _parse_education_line(line)
                if parsed_edu:
                    school = parsed_edu.get("university")
                    entity_key: str | None = None
                    if school:
                        if state.last_edu_entity and state.last_edu_school == school:
                            entity_key = state.last_edu_entity
                        else:
                            if state.edu_idx == 0 or "university" in state.current_edu_fields:
                                state.edu_idx += 1
                            state.current_edu_fields = {"university"}
                            state.last_edu_entity = f"edu_{state.edu_idx}"
                            state.last_edu_school = school
                            entity_key = state.last_edu_entity
                    elif state.last_edu_entity:
                        entity_key = state.last_edu_entity
                    else:
                        state.edu_idx = max(1, state.edu_idx)
                        state.last_edu_entity = f"edu_{state.edu_idx}"
                        entity_key = state.last_edu_entity
                    for fk, fv in parsed_edu.items():
                        state.current_edu_fields.add(fk)
                        state.add(
                            entity_key=entity_key,
                            field_key=fk,
                            value=fv,
                            sensitivity=SensitivityLevel.PUBLIC,
                            page_number=page_no,
                            evidence_snippet=line,
                        )
                continue

            # 7. Buffer narrative sections until the next heading
            if state.section in ("work", "project", "award", "summary", "skills", "hobbies"):
                state.section_lines.append(line)
                continue

    _flush_section(state)

    return ResumeParseResult(
        parse_status="parsed",
        page_count=page_count,
        total_chars=total_printable,
        candidates=state.candidates,
        warnings=[],
    )
