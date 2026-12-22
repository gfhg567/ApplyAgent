"""Live ValueResolver backed by PrivateVaultService, ProfileService, and MemoryService (S02-05)."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

from backend.app.domain.exceptions import FixtureResolutionError
from backend.app.domain.models import SensitivityLevel
from backend.app.memory.memory_service import MemoryService
from backend.app.memory.profile_service import ProfileService
from backend.app.memory.resume_parser import (
    extract_pdf_resume_text,
    is_resume_deferral_answer,
    parse_pdf_resume,
    scrub_sensitive_resume_text,
)
from backend.app.policy.fixtures import (
    FixtureAttachment,
    FixtureField,
    FixtureValueResolver,
)
from backend.app.policy.redaction import RedactionGuard
from backend.app.vault.service import PrivateVaultService

_EDUCATION_KEYS = {
    "university",
    "major",
    "degree",
    "academic_degree",
    "study_form",
    "start_date",
    "graduation_date",
}

_RESUME_FIELD_LABELS = {
    "university": "学校",
    "major": "专业",
    "degree": "学历",
    "academic_degree": "学位",
    "study_form": "学习形式",
    "start_date": "开始时间",
    "graduation_date": "结束时间",
    "work_experience": "实习/工作经历",
    "project_experience": "项目经历",
    "award": "获奖情况",
    "skills": "专业技能",
    "summary": "自我评价",
    "hobbies": "兴趣爱好",
}


_INHERENTLY_SENSITIVE_KEYS = frozenset(
    {
        "phone",
        "id_number",
        "emergency_contact_phone",
        "family_phone",
        "wechat",
        "password",
    }
)
_EPHEMERAL_ELEMENT_KEY_RE = re.compile(r"#e\d+$")


def is_ephemeral_element_key(key: str) -> bool:
    """True for DOM-scoped keys ('开始时间#e25') or batch answers ('section_batch:' / 'page_batch:')."""
    cleaned = (key or "").strip()
    return (
        cleaned.startswith(("section_batch:", "page_batch:"))
        or bool(_EPHEMERAL_ELEMENT_KEY_RE.search(cleaned))
    )


def is_sensitive_field_key(key: str) -> bool:
    """True for keys whose plaintext must always be masked before leaving the local device."""
    base = (key or "").split("#", 1)[0].split(".")[-1].strip().lower()
    return base in _INHERENTLY_SENSITIVE_KEYS


def _entity_number(entity_key: str) -> int:
    matched = re.search(r"(\d+)$", entity_key or "")
    return int(matched.group(1)) if matched else 0


def build_live_field_map(resume_attachment_ref: str) -> dict[str, tuple[str, str]]:
    """Build a semantic field map using 'live:<key>' references + encrypted resume attachment ref."""
    base_keys = [
        ("full_name", "姓名"),
        ("phone", "手机号"),
        ("email", "邮箱"),
        ("id_number", "身份证号"),
        ("gender", "性别"),
        ("birth_date", "出生日期"),
        ("id_type", "证件类型"),
        ("ethnicity", "民族"),
        ("political_status", "政治面貌"),
        ("marital_status", "婚姻状况"),
        ("native_place", "籍贯"),
        ("birth_place", "出生地"),
        ("nationality", "国籍"),
        ("address", "通讯地址"),
        ("wechat", "微信号"),
        ("emergency_contact_name", "紧急联系人"),
        ("emergency_contact_phone", "紧急联系电话"),
        ("university", "毕业院校"),
        ("major", "专业"),
        ("degree", "最高学历"),
        ("academic_degree", "最高学位"),
        ("study_form", "学习形式"),
        ("graduation_date", "毕业时间"),
        ("preferred_city", "意向城市"),
        ("track", "申请方向"),
        ("subtrack", "细分岗位"),
        ("summary", "自我评价"),
        ("hobbies", "兴趣爱好"),
        ("offer_status", "手头Offer情况"),
        ("available_date", "可到岗时间"),
        ("accept_role_adjust", "是否接受岗位调剂"),
        ("accept_city_adjust", "是否接受城市调剂"),
        ("has_internship", "是否有实习经历"),
        ("has_campus_experience", "是否有校园经历"),
        ("has_project_experience", "是否有项目经历"),
        ("has_publications", "是否有论文/专利成果"),
        ("has_awards", "是否有获奖经历"),
        ("referral_code", "内推码"),
        ("expected_salary", "期望薪资"),
        ("height", "身高"),
        ("weight", "体重"),
    ]
    mapping: dict[str, tuple[str, str]] = {}
    for key, zh_label in base_keys:
        ref = f"live:{key}"
        mapping[key] = (key, ref)
        mapping[zh_label] = (key, ref)
    # Common Beisen/Phoenix portal label aliases mapped onto confirmed profile keys.
    aliases = {
        "证件号码": "id_number",
        "最高学历": "degree",
        "学历": "degree",
        "最高学位": "academic_degree",
        "学位": "academic_degree",
        "婚否": "marital_status",
        "学校名称": "university",
        "专业名称": "major",
        "意向工作地点": "preferred_city",
        "预计可到岗日期": "available_date",
        "期望税前年薪（万元）": "expected_salary",
    }
    for zh_alias, key in aliases.items():
        mapping[zh_alias] = (key, f"live:{key}")
    mapping["resume_file"] = ("resume_file", resume_attachment_ref)
    mapping["简历附件"] = ("resume_file", resume_attachment_ref)
    if resume_attachment_ref:
        for resume_alias in ("上传简历", "个人简历", "附件简历", "中文简历", "简历上传", "resume"):
            mapping[resume_alias] = ("resume_file", resume_attachment_ref)
    return mapping


class VaultProfileMemoryResolver(FixtureValueResolver):
    """Resolves value_refs & attachment_refs from live Vault + Profile + Memory (06_TDD §6)."""

    def __init__(
        self,
        *,
        vault: PrivateVaultService,
        profile: ProfileService,
        memory: MemoryService,
        redaction: RedactionGuard,
        fallback_attachment_root: Path | None = None,
    ) -> None:
        super().__init__(
            allowed_attachment_root=(fallback_attachment_root or vault.vault_dir),
            redaction=redaction,
        )
        self._vault = vault
        self._profile = profile
        self._memory = memory
        # Task/job context is per-thread so concurrent task runners cannot clobber
        # each other's scoped memory lookup context.
        self._context_local = threading.local()
        # Latest resume parse snapshot (decrypted lazily from Vault, cached by attachment sha256).
        self._resume_lock = threading.Lock()
        self._resume_cache: tuple[str, dict[str, object]] | None = None

    @property
    def _task_id(self) -> str | None:
        return getattr(self._context_local, "task_id", None)

    @property
    def _job_id(self) -> str | None:
        return getattr(self._context_local, "job_id", None)

    @property
    def _now_iso(self) -> str | None:
        return getattr(self._context_local, "now_iso", None)

    def bind_context(
        self,
        *,
        task_id: str | None = None,
        job_id: str | None = None,
        now_iso: str | None = None,
    ) -> None:
        """Bind active task/job context for scoped memory lookup on the calling thread."""
        self._context_local.task_id = task_id
        self._context_local.job_id = job_id
        self._context_local.now_iso = now_iso

    def _resolve_live_key(self, field_key: str) -> FixtureField | None:
        # 1. Task-scoped or job-scoped confirmed memory (highest priority), plus answers the
        # user just gave for THIS task (even when remembered as profile memory): a fresh human
        # correction (e.g. preferred_city "深圳") must win over an older structured profile value.
        if self._task_id:
            m_task = self._memory.retrieve_exact(
                field_key, task_id=self._task_id, job_id=None, now_iso=self._now_iso
            )
            if m_task is not None and not is_resume_deferral_answer(m_task[0]):
                entry = m_task[2]
                if entry.scope_type == "task_only" or str(entry.source_ref or "").startswith(
                    f"human_answer:{self._task_id}:"
                ):
                    return FixtureField(
                        ref=f"live:{field_key}",
                        value=m_task[0],
                        sensitivity=m_task[1],
                        label=field_key,
                    )
        if self._job_id:
            m_job = self._memory.retrieve_exact(
                field_key, task_id=None, job_id=self._job_id, now_iso=self._now_iso
            )
            if (
                m_job is not None
                and not is_resume_deferral_answer(m_job[0])
                and m_job[2].scope_type == "job_scope"
            ):
                return FixtureField(
                    ref=f"live:{field_key}",
                    value=m_job[0],
                    sensitivity=m_job[1],
                    label=field_key,
                )

        # 2. Latest confirmed structured profile field (self, then edu_1 for education fields)
        p_self = self._profile.get_confirmed_value(
            field_key, entity_key="self", now_iso=self._now_iso
        )
        if p_self is not None:
            return FixtureField(
                ref=f"live:{field_key}",
                value=p_self[0],
                sensitivity=p_self[1],
                label=field_key,
            )
        if field_key in _EDUCATION_KEYS:
            p_edu = self._profile.get_confirmed_value(
                field_key, entity_key="edu_1", now_iso=self._now_iso
            )
            if p_edu is not None:
                return FixtureField(
                    ref=f"live:{field_key}",
                    value=p_edu[0],
                    sensitivity=p_edu[1],
                    label=field_key,
                )

        # 3. Global profile-scoped confirmed memory (non-expired); skip ephemeral #eN DOM keys
        if is_ephemeral_element_key(field_key):
            return None
        m_global = self._memory.retrieve_exact(
            field_key, task_id=None, job_id=None, now_iso=self._now_iso
        )
        if m_global is not None and not is_resume_deferral_answer(m_global[0]):
            return FixtureField(
                ref=f"live:{field_key}",
                value=m_global[0],
                sensitivity=m_global[1],
                label=field_key,
            )
        return None

    def _scrub_for_llm(self, text: str) -> str:
        """Sanitize text before exposing it to any LLM (RedactionGuard + phone/ID + sensitive fields)."""
        cleaned = scrub_sensitive_resume_text(text or "")
        for key in _INHERENTLY_SENSITIVE_KEYS:
            try:
                confirmed = self._profile.get_confirmed_value(
                    key, entity_key="self", now_iso=self._now_iso
                )
            except Exception:
                confirmed = None
            if confirmed and confirmed[0] and len(confirmed[0]) >= 4:
                cleaned = cleaned.replace(confirmed[0], "[REDACTED]")
        return self._redaction.sanitize_text(cleaned)

    def list_confirmed_profile_facts(
        self, *, preview_limit: int = 300
    ) -> list[tuple[str, str, str, str]]:
        """List ALL confirmed profile fields as safe (ref, field_key, sensitivity, preview) tuples.

        Private/secret and inherently sensitive keys are NEVER exposed in plaintext; they still
        appear with opaque refs + '[SENSITIVE_MASKED]' so the planner can bind them via use_ref.
        """
        tuples: list[tuple[str, str, str, str]] = []
        try:
            rows = self._profile.list_fields()
        except Exception:
            return tuples
        for item in rows:
            if not item.get("current_revision_id") or item.get("status") != "confirmed":
                continue
            entity_key = str(item.get("entity_key") or "self")
            field_key = str(item.get("field_key") or "")
            if not field_key or field_key == "photo":
                continue
            ref = f"live:{field_key}" if entity_key == "self" else f"profile:{entity_key}:{field_key}"
            display_key = field_key if entity_key == "self" else f"{entity_key}.{field_key}"
            sensitivity = str(item.get("sensitivity") or "public")
            if sensitivity != "public" or is_sensitive_field_key(field_key):
                preview = "[SENSITIVE_MASKED]"
            else:
                raw_val = str(item.get("masked_value") or "").strip()
                if not raw_val:
                    continue
                preview = self._scrub_for_llm(raw_val)[:preview_limit]
            tuples.append((ref, display_key, sensitivity, preview))
        return tuples

    def list_confirmed_memory_facts(self, *, limit: int = 80) -> list[tuple[str, str, str, str]]:
        """List profile-scoped confirmed memories as safe (ref, key, sensitivity, preview) tuples.

        Private/secret values are NEVER decrypted/exposed here; only an opaque ref + masked preview.
        """
        tuples: list[tuple[str, str, str, str]] = []
        try:
            entries = self._memory.list_memories(status="confirmed", limit=max(1, min(100, limit)))
        except Exception:
            return tuples
        for entry in entries:
            if entry.scope_type != "profile":
                continue
            if is_ephemeral_element_key(entry.mem_key):
                continue
            sensitivity = entry.sensitivity.value
            if (
                sensitivity != "public"
                or entry.value_vault_ref
                or is_sensitive_field_key(entry.mem_key)
            ):
                preview = "[SENSITIVE_MASKED]"
            else:
                if is_resume_deferral_answer(entry.value_plain or ""):
                    continue
                preview = self._scrub_for_llm((entry.value_plain or "")[:240])
            tuples.append((f"live:{entry.mem_key}", entry.mem_key, sensitivity, preview))
        return tuples

    # --- Resume snapshot: parse the user's latest uploaded resume lazily and expose grounded facts ---

    def _build_resume_snapshot(
        self, attachment: object, parsed: object, *, raw_text: str = ""
    ) -> dict[str, object]:
        educations: dict[str, dict[str, str]] = {}
        entries: list[dict[str, str]] = []
        self_facts: dict[str, str] = {}
        for cand in getattr(parsed, "candidates", []) or []:
            if cand.sensitivity.value != "public" or is_sensitive_field_key(cand.field_key):
                continue
            value = self._scrub_for_llm((cand.value or "").strip())
            if not value:
                continue
            entity_key = cand.entity_key
            if entity_key.startswith("edu_"):
                educations.setdefault(entity_key, {})[cand.field_key] = value
            elif entity_key == "self":
                if cand.field_key in ("skills", "summary", "hobbies"):
                    self_facts[cand.field_key] = value
            elif entity_key.startswith(("work_", "proj_", "award_")):
                entries.append(
                    {
                        "entity_key": entity_key,
                        "field_key": cand.field_key,
                        "value": value,
                    }
                )
        education_list = [
            {"entity_key": key, **educations[key]}
            for key in sorted(educations, key=_entity_number)
        ]
        entries.sort(key=lambda item: (_entity_number(item["entity_key"]), item["field_key"]))

        facts: list[str] = []
        for idx, edu in enumerate(education_list, start=1):
            parts = [edu.get("university") or "学校未写明"]
            for key in ("major", "degree", "study_form"):
                if edu.get(key):
                    parts.append(edu[key])
            start = edu.get("start_date")
            end = edu.get("graduation_date")
            if start and end:
                parts.append(f"起止时间 {start} 至 {end}")
            elif start:
                parts.append(f"开始时间 {start}，结束时间未写明（简历标注至今/在读）")
            elif end:
                parts.append(f"结束时间 {end}")
            facts.append("教育经历" + str(idx) + "：" + "｜".join(parts))
        for item in entries[:8]:
            label = _RESUME_FIELD_LABELS.get(item["field_key"], item["field_key"])
            text = re.sub(r"\s+", " ", item["value"]).strip()[:280]
            facts.append(f"简历{label}（{item['entity_key']}）：{text}")
        for key in ("skills", "summary", "hobbies"):
            if self_facts.get(key):
                facts.append(
                    f"简历{_RESUME_FIELD_LABELS.get(key, key)}：{self_facts[key][:300]}"
                )
        safe_full_text = self._scrub_for_llm(raw_text)[:6000] if raw_text else ""
        return {
            "attachment_id": getattr(attachment, "id", ""),
            "display_name": getattr(attachment, "display_name", ""),
            "sha256": str(getattr(attachment, "sha256", "") or ""),
            "educations": education_list,
            "entries": entries,
            "self_facts": self_facts,
            "facts": facts,
            "full_text": safe_full_text,
        }

    def _resume_snapshot(self) -> dict[str, object] | None:
        """Return the parsed snapshot of the latest active resume attachment (cached)."""
        with self._resume_lock:
            try:
                attachments = self._vault.list_attachments(purpose_prefix="resume")
            except Exception:
                return None
            att = next((item for item in attachments if item.purpose == "resume"), None)
            if att is None:
                return None
            cache_key = f"{att.id}:{att.sha256}"
            if self._resume_cache is not None and self._resume_cache[0] == cache_key:
                return self._resume_cache[1]
            try:
                _, data = self._vault.decrypt_attachment_bytes(att.vault_ref)
                parsed = parse_pdf_resume(data)
                raw_text = extract_pdf_resume_text(data, max_chars=9000)
            except Exception:
                return None
            snapshot = self._build_resume_snapshot(att, parsed, raw_text=raw_text)
            self._resume_cache = (cache_key, snapshot)
            return snapshot

    def resolve_default_attachment_ref(self, kind: str = "resume") -> str | None:
        """Resolve the newest active authorized vault attachment_ref for a semantic kind."""
        norm = (kind or "resume").strip().lower()
        try:
            if norm in ("resume", "cv", "简历", "简历附件"):
                atts = self._vault.list_attachments(purpose_prefix="resume")
                for att in atts:
                    if att.purpose == "resume" and getattr(att, "vault_ref", ""):
                        return str(att.vault_ref)
                return None
            if norm in ("photo", "avatar", "证件照", "照片", "头像"):
                confirmed = self._profile.get_confirmed_value("photo", entity_key="self")
                if confirmed is not None and str(confirmed[0]).startswith("vault:attachment:"):
                    return str(confirmed[0])
                atts = self._vault.list_attachments(purpose_prefix="profile_photo")
                if atts and getattr(atts[0], "vault_ref", ""):
                    return str(atts[0].vault_ref)
                return None
            # Profile supplementary attachments (transcript / certificate / language / portfolio / other)
            atts = self._vault.list_attachments(purpose_prefix=f"profile_attachment:{norm}")
            if atts and getattr(atts[0], "vault_ref", ""):
                return str(atts[0].vault_ref)
            all_extra = self._vault.list_attachments(purpose_prefix="profile_attachment:")
            if all_extra and getattr(all_extra[0], "vault_ref", ""):
                return str(all_extra[0].vault_ref)
        except Exception:
            return None
        return None

    def resume_education_entries(self) -> list[dict[str, str]]:
        snapshot = self._resume_snapshot()
        if not snapshot:
            return []
        return [dict(item) for item in snapshot.get("educations", [])]  # type: ignore[arg-type]

    def resume_context_facts(self, *, limit: int = 12) -> list[str]:
        """Sanitized public resume facts (education dates, experiences) for grounded model analysis."""
        snapshot = self._resume_snapshot()
        if not snapshot:
            return []
        return list(snapshot.get("facts", []))[: max(1, limit)]  # type: ignore[arg-type]

    def resume_full_text(self, *, max_chars: int = 4500) -> str:
        """Sanitized plain text of the user's latest resume (zero phone/ID/canary plaintext)."""
        snapshot = self._resume_snapshot()
        if not snapshot:
            return ""
        text = str(snapshot.get("full_text") or "")
        return self._scrub_for_llm(text)[: max(200, max_chars)]

    def structured_resume_json(
        self,
        provider: object | None = None,
        *,
        force_refresh: bool = False,
    ) -> dict[str, object] | None:
        """Return deep LLM-structured resume JSON (sanitized & cached on local disk by resume SHA-256)."""
        snapshot = self._resume_snapshot()
        if not snapshot:
            return None
        sha = str(snapshot.get("sha256") or "").strip()
        raw_text = self.resume_full_text(max_chars=8000).strip()
        if not sha or len(raw_text) < 20:
            return None
        cache_dir = Path(self._vault.vault_dir).parent / "resume_cache"
        cache_path = cache_dir / f"structured-{sha[:16]}.json"
        if not force_refresh and cache_path.exists():
            try:
                loaded = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and loaded:
                    return loaded
            except Exception:
                pass
        extractor = getattr(provider, "extract_resume_structured", None) if provider is not None else None
        if not callable(extractor):
            return None
        try:
            structured = extractor(resume_text=raw_text)
        except Exception:
            return None
        if not isinstance(structured, dict) or not structured:
            return None
        safe_json = self._scrub_for_llm(json.dumps(structured, ensure_ascii=False))
        try:
            parsed_safe = json.loads(safe_json)
        except Exception:
            parsed_safe = structured
        if not isinstance(parsed_safe, dict):
            return None
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps(parsed_safe, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass
        return parsed_safe

    def list_resume_fact_refs(
        self,
    ) -> list[tuple[str, str, str, str, str]]:
        """Expose resume-grounded public refs: (ref, field_key, label, sensitivity, preview)."""
        snapshot = self._resume_snapshot()
        if not snapshot:
            return []
        refs: list[tuple[str, str, str, str, str]] = []
        for edu in snapshot.get("educations", []):  # type: ignore[union-attr]
            entity_key = edu["entity_key"]
            for field_key, value in edu.items():
                if field_key == "entity_key" or not value:
                    continue
                label = _RESUME_FIELD_LABELS.get(field_key, field_key)
                refs.append(
                    (
                        f"resume:{entity_key}:{field_key}",
                        f"{entity_key}.{field_key}",
                        label,
                        "public",
                        self._scrub_for_llm(str(value)[:240]),
                    )
                )
        for item in snapshot.get("entries", []):  # type: ignore[union-attr]
            field_key = item["field_key"]
            label = _RESUME_FIELD_LABELS.get(field_key, field_key)
            refs.append(
                (
                    f"resume:{item['entity_key']}:{field_key}",
                    f"{item['entity_key']}.{field_key}",
                    label,
                    "public",
                    self._scrub_for_llm(item["value"][:240]),
                )
            )
        for key, value in (snapshot.get("self_facts") or {}).items():  # type: ignore[union-attr]
            if not value:
                continue
            label = _RESUME_FIELD_LABELS.get(key, key)
            refs.append(
                (
                    f"resume:self:{key}",
                    f"self.{key}",
                    label,
                    "public",
                    self._scrub_for_llm(str(value)[:240]),
                )
            )
        return refs

    def _resolve_resume_ref(self, entity_key: str, field_key: str) -> str | None:
        snapshot = self._resume_snapshot()
        if not snapshot:
            return None
        if entity_key == "self":
            return str(snapshot.get("self_facts", {}).get(field_key) or "") or None  # type: ignore[union-attr]
        if entity_key.startswith("edu_"):
            for edu in snapshot.get("educations", []):  # type: ignore[union-attr]
                if edu.get("entity_key") == entity_key:
                    value = edu.get(field_key)
                    return str(value) if value else None
            return None
        for item in snapshot.get("entries", []):  # type: ignore[union-attr]
            if item.get("entity_key") == entity_key and item.get("field_key") == field_key:
                return str(item.get("value") or "") or None
        # Fall back to cached deep LLM-structured resume JSON (zero extra LLM calls on read).
        structured = self.structured_resume_json(None)
        if isinstance(structured, dict):
            prefix_map: dict[str, tuple[str, dict[str, str]]] = {
                "campus_": (
                    "campus_activities",
                    {
                        "organization": "organization",
                        "org_level": "level",
                        "role": "role",
                        "start_date": "start_date",
                        "end_date": "end_date",
                        "duty": "summary",
                    },
                ),
                "work_": (
                    "internships",
                    {
                        "company": "company",
                        "role": "role",
                        "start_date": "start_date",
                        "end_date": "end_date",
                        "work_experience": "summary",
                    },
                ),
                "proj_": (
                    "projects",
                    {
                        "project_name": "name",
                        "role": "role",
                        "start_date": "start_date",
                        "end_date": "end_date",
                        "project_experience": "summary",
                    },
                ),
                "paper_": (
                    "publications",
                    {
                        "pub_type": "type",
                        "title": "title",
                        "author_order": "author_order",
                        "venue_type": "venue_type",
                        "pub_date": "date",
                        "summary": "summary",
                    },
                ),
                "award_": (
                    "awards",
                    {
                        "competition": "competition",
                        "award_name": "name",
                        "award_type": "type",
                        "award_level": "level",
                        "award_rank": "rank",
                        "award_date": "date",
                    },
                ),
                "lang_": (
                    "languages",
                    {
                        "language": "language",
                        "proficiency": "proficiency",
                        "certificate": "certificate",
                        "score": "score",
                    },
                ),
            }
            for pref, (sec_key, fmap) in prefix_map.items():
                if entity_key.startswith(pref):
                    idx = _entity_number(entity_key) - 1
                    items = structured.get(sec_key)
                    if isinstance(items, list) and 0 <= idx < len(items):
                        row = items[idx]
                        src_k = fmap.get(field_key)
                        if isinstance(row, dict) and src_k:
                            val = str(row.get(src_k) or "").strip()
                            if val:
                                return val
                    break
        return None

    def has_field(self, ref: str) -> bool:
        if ref.startswith("live:"):
            return self._resolve_live_key(ref.removeprefix("live:")) is not None
        if ref.startswith("resume:"):
            parts = ref.removeprefix("resume:").split(":", 1)
            if len(parts) == 2:
                return self._resolve_resume_ref(parts[0], parts[1]) is not None
            return False
        if ref.startswith("profile:"):
            parts = ref.split(":", 2)
            if len(parts) == 3:
                return (
                    self._profile.get_confirmed_value(
                        parts[2], entity_key=parts[1], now_iso=self._now_iso
                    )
                    is not None
                )
        if ref.startswith("memory:"):
            key = ref.removeprefix("memory:")
            found = self._memory.retrieve_exact(
                key, task_id=self._task_id, job_id=self._job_id, now_iso=self._now_iso
            )
            return found is not None and not is_resume_deferral_answer(found[0])
        return super().has_field(ref)

    def resolve_field(self, ref: str) -> FixtureField:
        if ref.startswith("live:"):
            found = self._resolve_live_key(ref.removeprefix("live:"))
            if found is not None:
                return found
            raise FixtureResolutionError(f"No confirmed live value for '{ref}'")

        if ref.startswith("resume:"):
            parts = ref.removeprefix("resume:").split(":", 1)
            if len(parts) == 2:
                value = self._resolve_resume_ref(parts[0], parts[1])
                if value is not None:
                    return FixtureField(
                        ref=ref,
                        value=value,
                        sensitivity=SensitivityLevel.PUBLIC,
                        label=parts[1],
                    )
            raise FixtureResolutionError(f"Resume value not available: '{ref}'")

        if ref.startswith("profile:"):
            parts = ref.split(":", 2)
            if len(parts) == 3:
                p = self._profile.get_confirmed_value(
                    parts[2], entity_key=parts[1], now_iso=self._now_iso
                )
                if p is not None:
                    return FixtureField(
                        ref=ref, value=p[0], sensitivity=p[1], label=parts[2]
                    )
            raise FixtureResolutionError(f"Profile value not confirmed: '{ref}'")

        if ref.startswith("memory:"):
            key = ref.removeprefix("memory:")
            m = self._memory.retrieve_exact(
                key, task_id=self._task_id, job_id=self._job_id, now_iso=self._now_iso
            )
            if m is not None and not is_resume_deferral_answer(m[0]):
                return FixtureField(ref=ref, value=m[0], sensitivity=m[1], label=key)
            raise FixtureResolutionError(f"Memory value not available: '{ref}'")

        return super().resolve_field(ref)

    def resolve_attachment(self, ref: str) -> FixtureAttachment:
        if ref.startswith("vault:attachment:"):
            att = self._vault.get_attachment(ref)
            return FixtureAttachment(
                ref=att.vault_ref,
                path=self._vault.vault_dir / f"{att.id}.enc",
                display_name=att.display_name,
                mime=att.mime,
                allowed=True,
                sha256=att.sha256,
                size_bytes=att.size_bytes,
            )
        return super().resolve_attachment(ref)

    def read_attachment_payload(self, ref: str) -> dict[str, object]:
        """Decrypt Vault attachment directly into memory for Playwright set_input_files (zero temp files)."""
        if ref.startswith("vault:attachment:"):
            att, data = self._vault.decrypt_attachment_bytes(ref)
            return {
                "name": att.display_name,
                "mimeType": att.mime,
                "buffer": data,
            }
        return super().read_attachment_payload(ref)
