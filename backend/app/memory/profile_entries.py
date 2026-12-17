"""Bindings from confirmed multi-entry profile data and attachments to form autofill refs."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from backend.app.memory.profile_service import ProfileService
from backend.app.vault.service import PrivateVaultService

_ENTRY_SPECS: dict[str, tuple[str, tuple[str, ...]]] = {
    "education": (
        "edu",
        ("university", "major", "degree", "academic_degree", "study_form", "graduation_date"),
    ),
    "family": (
        "family",
        ("family_relation", "family_name", "family_employer", "family_phone"),
    ),
    "work": ("work", ("work_experience",)),
    "project": ("proj", ("project_experience",)),
    "award": ("award", ("award",)),
}

SECTION_HINT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "family",
        ("家庭成员", "家庭主要成员", "主要家庭成员", "家庭成员信息", "亲属", "社会关系", "family"),
    ),
    ("education", ("教育经历", "教育背景", "学历信息", "教育信息", "education")),
    ("work", ("实习经历", "工作经历", "职业经历", "工作经验", "work", "internship")),
    ("project", ("项目经历", "项目经验", "科研经历", "project")),
    ("award", ("获奖情况", "获奖经历", "荣誉奖项", "获奖记录", "award")),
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
        "毕业时间": "graduation_date",
        "毕业年月": "graduation_date",
        "graduation_date": "graduation_date",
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
        "实习/工作经历": "work_experience",
        "实习经历": "work_experience",
        "工作经历": "work_experience",
        "工作内容": "work_experience",
        "工作描述": "work_experience",
        "经历描述": "work_experience",
    },
    "project": {
        "项目/科研经历": "project_experience",
        "项目经历": "project_experience",
        "项目经验": "project_experience",
        "项目名称": "project_experience",
        "项目描述": "project_experience",
        "科研经历": "project_experience",
    },
    "award": {
        "获奖情况": "award",
        "获奖记录": "award",
        "获奖经历": "award",
        "获奖名称": "award",
        "奖项": "award",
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


def entry_field_for(kind: str, text: str | None) -> str | None:
    if not text:
        return None
    value = text.strip().lower()
    if not value:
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
