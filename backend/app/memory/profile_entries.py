"""Bindings from confirmed multi-entry profile data and attachments to form autofill refs."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from backend.app.memory.profile_service import ProfileService
from backend.app.vault.service import PrivateVaultService

_ENTRY_SPECS: dict[str, tuple[str, tuple[str, ...]]] = {
    "education": (
        "edu",
        (
            "university",
            "major",
            "second_major",
            "degree",
            "academic_degree",
            "study_form",
            "start_date",
            "graduation_date",
            "gpa",
            "rank",
            "research_direction",
        ),
    ),
    "family": (
        "family",
        ("family_relation", "family_name", "family_employer", "family_phone"),
    ),
    "work": ("work", ("company", "department", "role", "start_date", "end_date", "work_experience")),
    "project": ("proj", ("project_name", "role", "start_date", "end_date", "project_experience")),
    "campus": ("campus", ("organization", "org_level", "role", "start_date", "end_date", "duty")),
    "paper": ("paper", ("pub_type", "title", "author_order", "venue_type", "pub_date", "summary")),
    "award": ("award", ("competition", "award_name", "award_type", "award_level", "award_rank", "award_date", "award")),
    "language": ("lang", ("language", "proficiency", "certificate", "score")),
}

SECTION_HINT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "family",
        ("家庭成员", "家庭主要成员", "主要家庭成员", "家庭成员信息", "亲属关系", "社会关系", "family"),
    ),
    ("education", ("教育经历", "教育背景", "学历信息", "教育信息", "education")),
    ("work", ("实习经历", "工作经历", "职业经历", "工作经验", "实习背景", "工作背景", "work", "internship")),
    ("project", ("项目经历", "项目经验", "科研经历", "project")),
    ("campus", ("校园经历", "校内经历", "在校经历", "学生工作", "学生干部", "社团经历", "社团活动", "在校职务", "校内职务", "社会实践", "志愿服务", "组织经历", "campus")),
    ("paper", ("学术成果", "科研成果", "论文", "专利", "发表论文", "publication")),
    ("award", ("获奖情况", "获奖经历", "荣誉奖项", "获奖记录", "竞赛经历", "竞赛获奖", "荣誉奖励", "award")),
    ("language", ("语言能力", "语言水平", "外语能力", "外语水平", "证书", "资格证书", "language")),
)

ENTRY_FIELD_ALIASES: dict[str, dict[str, str]] = {
    "education": {
        "毕业院校": "university",
        "学校名称": "university",
        "就读学校": "university",
        "学校": "university",
        "院校": "university",
        "university": "university",
        "专业名称": "major",
        "专业": "major",
        "major": "major",
        "最高学历": "degree",
        "学历": "degree",
        "degree": "degree",
        "最高学位": "academic_degree",
        "所获学位": "academic_degree",
        "学位": "academic_degree",
        "academic_degree": "academic_degree",
        "学习形式": "study_form",
        "培养方式": "study_form",
        "study_form": "study_form",
        "开始时间": "start_date",
        "起始时间": "start_date",
        "入学时间": "start_date",
        "入学年月": "start_date",
        "开始年月": "start_date",
        "就读起始时间": "start_date",
        "start_date": "start_date",
        "结束时间": "graduation_date",
        "结束年月": "graduation_date",
        "毕业时间": "graduation_date",
        "毕业年月": "graduation_date",
        "毕业日期": "graduation_date",
        "graduation_date": "graduation_date",
        "成绩排名": "rank",
        "专业排名": "rank",
        "班级排名": "rank",
        "排名": "rank",
        "rank": "rank",
        "绩点": "gpa",
        "GPA": "gpa",
        "gpa": "gpa",
        "平均绩点": "gpa",
        "研究方向": "research_direction",
        "课题方向": "research_direction",
        "research_direction": "research_direction",
        "第二专业": "second_major",
        "辅修专业": "second_major",
        "second_major": "second_major",
    },
    "family": {
        "家庭成员关系": "family_relation",
        "与本人关系": "family_relation",
        "关系": "family_relation",
        "称谓": "family_relation",
        "家庭成员姓名": "family_name",
        "成员姓名": "family_name",
        "姓名": "family_name",
        "工作单位及职务": "family_employer",
        "家庭成员工作单位": "family_employer",
        "工作单位": "family_employer",
        "单位": "family_employer",
        "家庭成员电话": "family_phone",
        "联系电话": "family_phone",
        "手机号码": "family_phone",
        "电话": "family_phone",
    },
    "work": {
        "单位名称": "company",
        "公司名称": "company",
        "实习单位": "company",
        "工作单位": "company",
        "所在部门": "department",
        "部门": "department",
        "担任职位": "role",
        "实习职位": "role",
        "职位名称": "role",
        "职位": "role",
        "岗位名称": "role",
        "开始时间": "start_date",
        "起始时间": "start_date",
        "开始年月": "start_date",
        "结束时间": "end_date",
        "截止时间": "end_date",
        "结束年月": "end_date",
        "实习/工作经历": "work_experience",
        "实习经历": "work_experience",
        "实习内容": "work_experience",
        "工作经历": "work_experience",
        "工作内容": "work_experience",
        "工作描述": "work_experience",
        "经历描述": "work_experience",
    },
    "project": {
        "项目名称": "project_name",
        "项目角色": "role",
        "担任角色": "role",
        "开始时间": "start_date",
        "起始时间": "start_date",
        "开始年月": "start_date",
        "结束时间": "end_date",
        "截止时间": "end_date",
        "结束年月": "end_date",
        "项目/科研经历": "project_experience",
        "项目经历": "project_experience",
        "项目经验": "project_experience",
        "项目描述": "project_experience",
        "项目职责": "project_experience",
        "科研经历": "project_experience",
    },
    "campus": {
        "组织名称": "organization",
        "社团名称": "organization",
        "活动名称": "organization",
        "组织层级": "org_level",
        "组织级别": "org_level",
        "担任职务": "role",
        "在校职务名称": "role",
        "校内职务": "role",
        "担任角色": "role",
        "职务名称": "role",
        "职务": "role",
        "开始时间": "start_date",
        "起始时间": "start_date",
        "开始年月": "start_date",
        "结束时间": "end_date",
        "截止时间": "end_date",
        "结束年月": "end_date",
        "工作职责与主要成果": "duty",
        "在校职务描述": "duty",
        "职务描述": "duty",
        "主要职责": "duty",
        "工作职责": "duty",
        "活动描述": "duty",
        "经历描述": "duty",
    },
    "paper": {
        "成果类型": "pub_type",
        "论文名称": "title",
        "成果名称": "title",
        "作者顺序": "author_order",
        "期刊类型": "venue_type",
        "发表时间": "pub_date",
        "论文简介": "summary",
        "成果简介": "summary",
    },
    "award": {
        "竞赛名称": "competition",
        "奖项名称": "award_name",
        "获奖名称": "award_name",
        "奖项类型": "award_type",
        "奖项级别": "award_level",
        "获奖级别": "award_level",
        "奖项等级": "award_rank",
        "获奖时间": "award_date",
        "获奖情况": "award",
        "获奖记录": "award",
        "获奖经历": "award",
        "奖项": "award",
    },
    "language": {
        "语言类型": "language",
        "语种": "language",
        "掌握程度": "proficiency",
        "证书类型": "certificate",
        "证书名称": "certificate",
        "成绩": "score",
        "分数": "score",
    },
}

ATTACHMENT_LABEL_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("transcript", ("成绩单", "成绩表", "学业成绩")),
    ("certificate", ("获奖证书", "荣誉证书", "资格证书", "证书", "证明材料")),
    ("portfolio", ("作品集", "个人作品")),
)

ATTACHMENT_FALLBACK_CATEGORY = "other"
ATTACHMENT_GENERIC_LABELS = ("其他附件", "附件", "补充材料")
_ATTACHMENT_EXCLUDE_KEYWORDS = ("简历", "resume", "证件照", "照片", "头像", "photo")


@dataclass(frozen=True)
class EntryBinding:
    unique_key: str
    field_key: str
    entity_key: str
    ref: str


@dataclass(frozen=True)
class ProfileFillContext:
    entries: dict[str, list[EntryBinding]] = field(default_factory=dict)
    attachments: dict[str, list[tuple[str, str]]] = field(default_factory=dict)


def _entity_index(entity_key: str) -> int:
    if entity_key == "self":
        return 0
    match = re.search(r"_(\d+)$", entity_key)
    return int(match.group(1)) if match else 0


def build_profile_fill_context(
    profile: ProfileService, vault: PrivateVaultService
) -> ProfileFillContext:
    """Collect confirmed multi-entry profile refs and encrypted attachment refs for autofill."""
    active_fields = [item for item in profile.list_fields() if item.get("current_revision_id")]
    entries: dict[str, list[EntryBinding]] = {}
    for kind, (entity_prefix, field_keys) in _ENTRY_SPECS.items():
        pattern = re.compile(rf"^{entity_prefix}_\d{{1,3}}$")
        include_self = kind == "education"
        for field_key in field_keys:
            rows = [
                item
                for item in active_fields
                if item["field_key"] == field_key
                and (
                    pattern.fullmatch(str(item["entity_key"]))
                    or (include_self and item["entity_key"] == "self")
                )
            ]
            # Avoid duplicating a legacy self.* education field when structured edu_* rows exist
            if include_self and any(pattern.fullmatch(str(r["entity_key"])) for r in rows):
                rows = [r for r in rows if str(r["entity_key"]) != "self"]
            rows.sort(key=lambda item: _entity_index(str(item["entity_key"])))
            for row in rows:
                entity_key = str(row["entity_key"])
                entries.setdefault(field_key, []).append(
                    EntryBinding(
                        unique_key=f"{entity_key}.{field_key}",
                        field_key=field_key,
                        entity_key=entity_key,
                        ref=f"profile:{entity_key}:{field_key}",
                    )
                )

    attachments: dict[str, list[tuple[str, str]]] = {}
    for att in vault.list_attachments(purpose_prefix="profile_attachment:"):
        category = att.purpose.split(":", 1)[1] if ":" in att.purpose else "other"
        attachments.setdefault(category, []).append(
            (f"attachment:{category}:{att.id}", att.vault_ref)
        )
    return ProfileFillContext(entries=entries, attachments=attachments)


def merge_resume_education_bindings(
    context: ProfileFillContext, resume_entries: list[dict[str, str]]
) -> ProfileFillContext:
    """Add resume-parsed education fields as fill bindings where profile has no confirmed value.

    Confirmed profile values always win; resume refs (`resume:edu_1:start_date`) fill gaps such as
    education start/end months that older parse versions never extracted.
    """
    if not resume_entries:
        return context
    education_fields = _ENTRY_SPECS["education"][1]
    entries: dict[str, list[EntryBinding]] = {
        key: list(value) for key, value in context.entries.items()
    }
    existing = {
        (binding.entity_key, binding.field_key)
        for bindings in entries.values()
        for binding in bindings
    }
    for item in resume_entries:
        entity_key = str(item.get("entity_key") or "")
        if not re.fullmatch(r"edu_\d{1,3}", entity_key):
            continue
        for field_key in education_fields:
            value = item.get(field_key)
            if not value or (entity_key, field_key) in existing:
                continue
            entries.setdefault(field_key, []).append(
                EntryBinding(
                    unique_key=f"{entity_key}.{field_key}",
                    field_key=field_key,
                    entity_key=entity_key,
                    ref=f"resume:{entity_key}:{field_key}",
                )
            )
            existing.add((entity_key, field_key))
    for bindings in entries.values():
        bindings.sort(key=lambda binding: _entity_index(binding.entity_key))
    return ProfileFillContext(entries=entries, attachments=context.attachments)


def merge_structured_resume_bindings(
    context: ProfileFillContext, structured: dict[str, object] | None
) -> ProfileFillContext:
    """Expose LLM-structured resume entries (campus/work/project/paper/award/language) to rules.

    Confirmed profile entries always take precedence over resume-derived refs.
    """
    if not isinstance(structured, dict) or not structured:
        return context
    entries: dict[str, list[EntryBinding]] = {
        key: list(value) for key, value in context.entries.items()
    }
    existing = {
        (binding.entity_key, binding.field_key)
        for bindings in entries.values()
        for binding in bindings
    }

    def _add(entity_key: str, field_key: str, raw_val: object) -> None:
        val = str(raw_val or "").strip()
        if not val or (entity_key, field_key) in existing:
            return
        entries.setdefault(field_key, []).append(
            EntryBinding(
                unique_key=f"{entity_key}.{field_key}",
                field_key=field_key,
                entity_key=entity_key,
                ref=f"resume:{entity_key}:{field_key}",
            )
        )
        existing.add((entity_key, field_key))

    mapping_specs: tuple[tuple[str, str, dict[str, str]], ...] = (
        (
            "campus_activities",
            "campus",
            {
                "organization": "organization",
                "level": "org_level",
                "role": "role",
                "start_date": "start_date",
                "end_date": "end_date",
                "summary": "duty",
            },
        ),
        (
            "internships",
            "work",
            {
                "company": "company",
                "role": "role",
                "start_date": "start_date",
                "end_date": "end_date",
                "summary": "work_experience",
            },
        ),
        (
            "projects",
            "proj",
            {
                "name": "project_name",
                "role": "role",
                "start_date": "start_date",
                "end_date": "end_date",
                "summary": "project_experience",
            },
        ),
        (
            "publications",
            "paper",
            {
                "type": "pub_type",
                "title": "title",
                "author_order": "author_order",
                "venue_type": "venue_type",
                "date": "pub_date",
                "summary": "summary",
            },
        ),
        (
            "awards",
            "award",
            {
                "competition": "competition",
                "name": "award_name",
                "type": "award_type",
                "level": "award_level",
                "rank": "award_rank",
                "date": "award_date",
            },
        ),
        (
            "languages",
            "lang",
            {
                "language": "language",
                "proficiency": "proficiency",
                "certificate": "certificate",
                "score": "score",
            },
        ),
    )

    for section_key, prefix, field_map in mapping_specs:
        items = structured.get(section_key)
        if not isinstance(items, list):
            continue
        for idx, item in enumerate(items[:5], start=1):
            if not isinstance(item, dict):
                continue
            ekey = f"{prefix}_{idx}"
            for src_key, dst_key in field_map.items():
                _add(ekey, dst_key, item.get(src_key))

    for bindings in entries.values():
        bindings.sort(key=lambda binding: _entity_index(binding.entity_key))
    return ProfileFillContext(entries=entries, attachments=context.attachments)


def section_kind(text: str | None) -> str | None:
    if not text:
        return None
    value = text.strip().lower()
    if not value:
        return None
    for kind, keywords in SECTION_HINT_KEYWORDS:
        if any(keyword.lower() in value for keyword in keywords):
            return kind
    return None


_ENTRY_BOOLEAN_RE = re.compile(
    r"(是否|有无|有否|能否|可否|接受|同意|需要|愿意|是否曾|是否参加)",
    re.IGNORECASE,
)
_ENTRY_SECONDARY_RE = re.compile(
    r"(第二|辅修|双学位|曾用|英文名|英文姓名|别名)",
    re.IGNORECASE,
)


def entry_field_for(kind: str, text: str | None) -> str | None:
    if not text:
        return None
    value = text.strip().lower()
    if not value:
        return None
    if _ENTRY_BOOLEAN_RE.search(value) or _ENTRY_SECONDARY_RE.search(value):
        return None
    aliases = ENTRY_FIELD_ALIASES.get(kind)
    if not aliases:
        return None
    for alias in sorted(aliases, key=len, reverse=True):
        if alias.lower() in value:
            return aliases[alias]
    return None


def attachment_category_for(text: str | None) -> str | None:
    if not text:
        return None
    value = text.strip().lower()
    if not value:
        return None
    if any(keyword in value for keyword in _ATTACHMENT_EXCLUDE_KEYWORDS):
        return None
    for category, keywords in ATTACHMENT_LABEL_ALIASES:
        if any(keyword.lower() in value for keyword in keywords):
            return category
    if any(keyword.lower() in value for keyword in ATTACHMENT_GENERIC_LABELS):
        return ATTACHMENT_FALLBACK_CATEGORY
    return None
