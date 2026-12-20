"""Live ValueResolver backed by PrivateVaultService, ProfileService, and MemoryService (S02-05)."""

from __future__ import annotations

import threading
from pathlib import Path

from backend.app.domain.exceptions import FixtureResolutionError
from backend.app.memory.memory_service import MemoryService
from backend.app.memory.profile_service import ProfileService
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
    "graduation_date",
}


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
        ("expected_salary", "期望薪资"),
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
            if m_task is not None:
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
            if m_job is not None and m_job[2].scope_type == "job_scope":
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

        # 3. Global profile-scoped confirmed memory (non-expired)
        m_global = self._memory.retrieve_exact(
            field_key, task_id=None, job_id=None, now_iso=self._now_iso
        )
        if m_global is not None:
            return FixtureField(
                ref=f"live:{field_key}",
                value=m_global[0],
                sensitivity=m_global[1],
                label=field_key,
            )
        return None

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
            sensitivity = entry.sensitivity.value
            if sensitivity != "public" or entry.value_vault_ref:
                preview = "[SENSITIVE_MASKED]"
            else:
                preview = self._redaction.sanitize_text((entry.value_plain or "")[:40])
            tuples.append((f"live:{entry.mem_key}", entry.mem_key, sensitivity, preview))
        return tuples

    def has_field(self, ref: str) -> bool:
        if ref.startswith("live:"):
            return self._resolve_live_key(ref.removeprefix("live:")) is not None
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
            return (
                self._memory.retrieve_exact(
                    key, task_id=self._task_id, job_id=self._job_id, now_iso=self._now_iso
                )
                is not None
            )
        return super().has_field(ref)

    def resolve_field(self, ref: str) -> FixtureField:
        if ref.startswith("live:"):
            found = self._resolve_live_key(ref.removeprefix("live:"))
            if found is not None:
                return found
            raise FixtureResolutionError(f"No confirmed live value for '{ref}'")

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
            if m is not None:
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
