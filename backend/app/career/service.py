"""Read-only career analysis: resume/JD matching, resume optimization and job recommendations.

All analysis is derived from user-confirmed public profile fields and public AI memories.
Private/secret fields are never read for analysis; suggestions never invent experience and never
write back to the profile, memory or resume.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from backend.app.career.knowledge import (
    CITIES,
    DEGREE_RANK,
    direction_overlap_score,
    extract_cities,
    extract_generic_tokens,
    extract_keywords,
    extract_required_degree,
    normalize_degree,
    term_in_text,
)
from backend.app.domain.exceptions import ApplyAgentError
from backend.app.policy.redaction import RedactionGuard
from backend.app.tasks.agent_activity import FIELD_LABELS_ZH

MAX_JD_CHARS = 6000
MAX_KEYWORDS = 15

DISCLAIMER = (
    "以上结果仅基于你已确认的个人档案与公开 AI 记忆，未编造任何经历或技能；"
    "请勿在简历中虚构未具备的能力，所有建议仅供你核对后自行决定是否采用。"
)

_DIMENSION_WEIGHTS = {
    "skills": 45,
    "direction": 20,
    "education": 15,
    "location": 10,
    "experience": 10,
}

_EXPERIENCE_HINTS = (
    "实习经历",
    "项目经历",
    "工作经验",
    "科研经历",
    "竞赛",
    "获奖",
    "论文",
    "实践经验",
    "相关经验",
)

_OPTIMIZE_FIELD_ADVICE = {
    "work_experience": "按 STAR 结构改写：情境/任务 → 你的具体行动 → 可验证结果；只写真实做过的内容并补充量化结果。",
    "project_experience": "按 STAR 结构改写：项目背景与目标 → 你的职责与技术方案 → 真实结果；补充你实际使用的技术栈。",
    "summary": "控制在 80-150 字，突出专业背景、核心技能与求职方向，避免空泛形容词。",
    "skills": "按「编程语言 / 框架工具 / 数据库 / 软技能」分类列出现有技能，删除不熟悉的条目。",
}


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clip(text: str, limit: int) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 1)] + "…"


class CareerService:
    """Deterministic career assistant backed by confirmed profile facts and local job registry."""

    def __init__(
        self,
        *,
        store: Any,
        registry: Any,
        profile: Any,
        memory: Any,
        redaction: RedactionGuard,
    ) -> None:
        self._store = store
        self._registry = registry
        self._profile = profile
        self._memory = memory
        self._redaction = redaction

    # --- Candidate facts (public confirmed only; private/secret never read) ---

    def _public_profile_fields(self) -> list[dict[str, str]]:
        try:
            raw_fields = self._profile.list_fields()
        except Exception:
            return []
        out: list[dict[str, str]] = []
        for item in raw_fields:
            if not item.get("current_revision_id") or item.get("status") != "confirmed":
                continue
            sensitivity = str(item.get("sensitivity") or "public")
            value = item.get("masked_value")
            if sensitivity in ("private", "secret") or not value:
                continue
            text = str(value).strip()
            if not text or text == "[SENSITIVE_MASKED]":
                continue
            entity_key = str(item.get("entity_key") or "self")
            if entity_key.startswith("family"):
                continue
            out.append(
                {
                    "field_key": str(item.get("field_key") or ""),
                    "entity_key": entity_key,
                    "value": self._redaction.sanitize_text(text),
                }
            )
        return out

    def _public_memories(self) -> list[dict[str, str]]:
        try:
            entries = self._memory.list_memories(status="confirmed", limit=100)
        except Exception:
            return []
        out: list[dict[str, str]] = []
        for entry in entries:
            # Only profile-scoped public memories apply across jobs; task/job-scoped answers
            # must never leak into generic career matching or recommendations.
            if str(getattr(entry, "scope_type", "") or "") != "profile":
                continue
            sensitivity = getattr(entry.sensitivity, "value", str(entry.sensitivity))
            if sensitivity in ("private", "secret") or getattr(entry, "value_vault_ref", None):
                continue
            value = self._redaction.sanitize_text(str(getattr(entry, "value_plain", "") or "")).strip()
            if not value:
                continue
            out.append(
                {
                    "mem_key": str(entry.mem_key),
                    "scope_type": str(entry.scope_type),
                    "value": value,
                }
            )
        return out

    def _presence_keys(self) -> set[tuple[str, str]]:
        try:
            raw_fields = self._profile.list_fields()
        except Exception:
            return set()
        keys: set[tuple[str, str]] = set()
        for item in raw_fields:
            if item.get("current_revision_id") and item.get("status") == "confirmed":
                keys.add((str(item.get("entity_key") or "self"), str(item.get("field_key") or "")))
        return keys

    def _candidate(self) -> dict[str, Any]:
        fields = self._public_profile_fields()
        memories = self._public_memories()
        combined: dict[str, list[str]] = {}
        for item in fields:
            combined.setdefault(item["field_key"], []).append(item["value"])
        by_key: dict[str, str] = {}
        for key, values in combined.items():
            self_values = [
                item["value"]
                for item in fields
                if item["field_key"] == key and item["entity_key"] == "self"
            ]
            by_key[key] = (self_values[-1] if self_values else values[0]).strip()
        items: list[dict[str, Any]] = []
        for item in fields:
            label = FIELD_LABELS_ZH.get(item["field_key"], item["field_key"])
            items.append(
                {
                    "label": label,
                    "field_key": item["field_key"],
                    "value_lower": item["value"].lower(),
                    "keywords": {
                        kw["keyword"] for kw in extract_keywords(item["value"], limit=40)
                    },
                }
            )
        for memory in memories:
            items.append(
                {
                    "label": f"AI记忆:{memory['mem_key']}",
                    "field_key": memory["mem_key"],
                    "value_lower": memory["value"].lower(),
                    "keywords": {
                        kw["keyword"] for kw in extract_keywords(memory["value"], limit=40)
                    },
                }
            )
        corpus = "\n".join(item["value"] for item in fields) + "\n" + "\n".join(
            memory["value"] for memory in memories
        )
        return {
            "fields": fields,
            "combined": combined,
            "by_key": by_key,
            "memories": memories,
            "items": items,
            "corpus": corpus,
            "corpus_lower": corpus.lower(),
            "presence": self._presence_keys(),
        }

    # --- Target resolution ---

    def _resolve_target(
        self,
        *,
        job_id: str | None = None,
        task_id: str | None = None,
        jd_text: str | None = None,
    ) -> dict[str, Any]:
        safe_jd = self._redaction.sanitize_text(str(jd_text or "").strip())[:MAX_JD_CHARS]
        task = None
        resolved_job_id = (job_id or "").strip() or None
        if task_id:
            try:
                task = self._store.get_task(task_id)
            except ApplyAgentError as exc:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message="找不到对应的投递任务，请确认任务是否仍然存在。",
                    retryable=False,
                ) from exc
            if not resolved_job_id:
                resolved_job_id = task.job_ref
        job = None
        if resolved_job_id:
            try:
                job = self._registry.get_job(resolved_job_id)
            except ApplyAgentError as exc:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message="找不到对应的岗位信息，请重新选择岗位或直接粘贴 JD 文本。",
                    retryable=False,
                ) from exc
        if job is None and not safe_jd:
            raise ApplyAgentError(
                code="INVALID_INPUT",
                safe_message="请选择本地岗位/任务，或粘贴岗位 JD 文本后再分析。",
                retryable=False,
            )
        company = job.company_name if job is not None else ""
        title = job.title if job is not None else ""
        location = (job.location if job is not None else None) or None
        batch_name = (job.batch_name if job is not None else None) or None
        combined_text = "\n".join(
            part
            for part in (title, batch_name or "", location or "", safe_jd)
            if part
        )
        return {
            "task_id": task.id if task is not None else None,
            "job_id": job.id if job is not None else None,
            "company": company,
            "title": title,
            "location": location,
            "batch_name": batch_name,
            "apply_url": job.apply_url if job is not None else None,
            "jd_text": safe_jd,
            "combined_text": combined_text,
            "has_jd": bool(safe_jd),
            "source": "task" if task is not None else ("job" if job is not None else "jd_text"),
        }

    # --- Matching ---

    def _keyword_evidence(
        self, keyword: str, candidate: dict[str, Any], *, fallback_token: bool = False
    ) -> list[str]:
        evidence: list[str] = []
        token_lower = keyword.lower()
        for item in candidate["items"]:
            hit = (
                term_in_text(token_lower, item["value_lower"])
                if fallback_token
                else keyword in item["keywords"]
            )
            if hit and item["label"] not in evidence:
                evidence.append(item["label"])
            if len(evidence) >= 3:
                break
        return evidence

    def _build_match(
        self, target: dict[str, Any], candidate: dict[str, Any]
    ) -> dict[str, Any]:
        combined = target["combined_text"]
        combined_lower = combined.lower()
        keywords = extract_keywords(combined, limit=20)
        used_fallback = False
        if not keywords:
            fallback_tokens = extract_generic_tokens(combined, limit=12)
            keywords = [{"keyword": token, "category": "关键词"} for token in fallback_tokens]
            used_fallback = bool(keywords)

        candidate_kw_set = {
            item["keyword"] for item in extract_keywords(candidate["corpus"], limit=80)
        }
        matched: list[dict[str, Any]] = []
        missing: list[dict[str, Any]] = []
        for kw in keywords:
            display = kw["keyword"]
            if display in candidate_kw_set:
                evidence = self._keyword_evidence(display, candidate)
                if not evidence:
                    evidence = ["个人档案"]
                matched.append(
                    {
                        "keyword": display,
                        "category": kw["category"],
                        "evidence": evidence[:3],
                    }
                )
            elif used_fallback and term_in_text(display.lower(), candidate["corpus_lower"]):
                matched.append(
                    {
                        "keyword": display,
                        "category": kw["category"],
                        "evidence": self._keyword_evidence(
                            display, candidate, fallback_token=True
                        )
                        or ["个人档案"],
                    }
                )
            else:
                missing.append(
                    {
                        "keyword": display,
                        "category": kw["category"],
                        "suggestion": f"如确有「{display}」相关经历或技能，请在确认后补充；请勿虚构。",
                    }
                )

        dimensions: list[dict[str, Any]] = []

        # 1) Skills
        total_kw = len(matched) + len(missing)
        if total_kw > 0:
            skill_score = round(len(matched) / total_kw * 100)
            skills_dim = {
                "key": "skills",
                "label": "技能匹配",
                "score": skill_score,
                "applicable": True,
                "detail": f"识别到 {total_kw} 个岗位关键词，已确认信息命中 {len(matched)} 个",
            }
        else:
            skills_dim = {
                "key": "skills",
                "label": "技能匹配",
                "score": None,
                "applicable": False,
                "detail": "未从岗位描述中识别到明确的技能关键词",
            }
        dimensions.append(skills_dim)

        # 2) Direction
        track = (candidate["by_key"].get("track") or "").strip()
        subtrack = (candidate["by_key"].get("subtrack") or "").strip()
        directions = " ".join(part for part in (track, subtrack) if part)
        title = (target["title"] or "").strip()
        if not directions:
            dimensions.append(
                {
                    "key": "direction",
                    "label": "岗位方向",
                    "score": None,
                    "applicable": False,
                    "detail": "个人档案尚未确认求职方向（申请方向/细分岗位）",
                }
            )
        elif title:
            overlap = direction_overlap_score(title, directions)
            dim_score = overlap if overlap is not None else 30
            dimensions.append(
                {
                    "key": "direction",
                    "label": "岗位方向",
                    "score": dim_score,
                    "applicable": True,
                    "detail": f"岗位「{title}」与你的求职方向「{directions}」"
                    + ("较匹配" if dim_score >= 75 else "相关度一般"),
                }
            )
        else:
            direction_terms = [
                part
                for part in re.split(r"[\s/，,、]+", directions)
                if len(part) >= 2
            ]
            hit = any(term in combined_lower for term in direction_terms)
            dimensions.append(
                {
                    "key": "direction",
                    "label": "岗位方向",
                    "score": 100 if hit else 45,
                    "applicable": True,
                    "detail": (
                        f"JD 中出现了你的求职方向关键词「{directions}」"
                        if hit
                        else f"JD 中暂未出现你的求职方向「{directions}」"
                    ),
                }
            )

        # 3) Education
        required_degree = extract_required_degree(combined)
        candidate_degree: str | None = None
        candidate_rank = 0
        for raw_value in (
            candidate["combined"].get("degree", [])
            + candidate["combined"].get("academic_degree", [])
        ):
            level = normalize_degree(raw_value)
            if level and DEGREE_RANK.get(level, 0) > candidate_rank:
                candidate_degree = level
                candidate_rank = DEGREE_RANK[level]
        if required_degree is not None:
            req_rank = DEGREE_RANK.get(required_degree, 0)
            if candidate_degree is None:
                edu_score = 45
                edu_detail = f"岗位要求「{required_degree}」，个人档案尚未确认最高学历"
            elif candidate_rank >= req_rank:
                edu_score = 100
                edu_detail = f"岗位要求「{required_degree}」，你的最高学历为「{candidate_degree}」，满足要求"
            else:
                edu_score = 40
                edu_detail = (
                    f"岗位要求「{required_degree}」，你的最高学历为「{candidate_degree}」，存在学历门槛差距"
                )
            dimensions.append(
                {
                    "key": "education",
                    "label": "教育背景",
                    "score": edu_score,
                    "applicable": True,
                    "detail": edu_detail,
                }
            )
        else:
            dimensions.append(
                {
                    "key": "education",
                    "label": "教育背景",
                    "score": None,
                    "applicable": False,
                    "detail": "岗位描述未明确学历要求",
                }
            )

        # 4) Location
        preferred_city = (candidate["by_key"].get("preferred_city") or "").strip()
        if not preferred_city:
            for memory in candidate["memories"]:
                if memory["mem_key"] in ("preferred_city", "city", "target_city"):
                    preferred_city = memory["value"].strip()
                    break
        job_location = (target["location"] or "").strip()
        if not job_location:
            cities_in_jd = extract_cities(combined)
            job_location = "、".join(cities_in_jd[:2])
        if not preferred_city:
            dimensions.append(
                {
                    "key": "location",
                    "label": "工作地点",
                    "score": None,
                    "applicable": False,
                    "detail": "个人档案尚未确认意向城市",
                }
            )
        elif not job_location:
            dimensions.append(
                {
                    "key": "location",
                    "label": "工作地点",
                    "score": None,
                    "applicable": False,
                    "detail": "岗位信息未提供工作地点",
                }
            )
        else:
            preferred_cities = [c for c in CITIES if c in preferred_city] or [preferred_city]
            location_match = any(
                city in job_location or job_location in city for city in preferred_cities
            )
            dimensions.append(
                {
                    "key": "location",
                    "label": "工作地点",
                    "score": 100 if location_match else 35,
                    "applicable": True,
                    "detail": (
                        f"岗位地点「{job_location}」与意向城市「{preferred_city}」一致"
                        if location_match
                        else f"岗位地点「{job_location}」与意向城市「{preferred_city}」不同"
                    ),
                }
            )

        # 5) Experience
        needs_experience = any(hint in combined_lower for hint in _EXPERIENCE_HINTS)
        has_experience = any(
            candidate["combined"].get(key)
            for key in ("work_experience", "project_experience", "award")
        )
        if needs_experience:
            dimensions.append(
                {
                    "key": "experience",
                    "label": "经历亮点",
                    "score": 100 if has_experience else 35,
                    "applicable": True,
                    "detail": (
                        "岗位关注经历/项目/获奖，个人档案中已有已确认的相关经历"
                        if has_experience
                        else "岗位关注经历/项目/获奖，个人档案暂未确认相关经历"
                    ),
                }
            )
        else:
            dimensions.append(
                {
                    "key": "experience",
                    "label": "经历亮点",
                    "score": None,
                    "applicable": False,
                    "detail": "岗位描述未明确强调工作/项目经历",
                }
            )

        applicable_dims = [
            dim
            for dim in dimensions
            if dim["applicable"] and isinstance(dim["score"], (int, float))
        ]
        total_weight = sum(_DIMENSION_WEIGHTS[dim["key"]] for dim in applicable_dims)
        if total_weight > 0:
            score = round(
                sum(
                    float(dim["score"]) * _DIMENSION_WEIGHTS[dim["key"]]
                    for dim in applicable_dims
                )
                / total_weight
            )
        else:
            score = 0
        if not target["has_jd"] and total_kw == 0:
            # Job title/location only: avoid claiming a perfect match without a full JD.
            score = min(score, 90)
        level = "high" if score >= 75 else ("medium" if score >= 50 else "low")
        level_label = {
            "high": "高匹配",
            "medium": "中等匹配",
            "low": "匹配度偏低",
        }[level]

        strengths: list[str] = []
        gaps: list[str] = []
        suggestions: list[str] = []

        if matched:
            top_matched = "、".join(item["keyword"] for item in matched[:6])
            strengths.append(f"已确认信息命中 {len(matched)} 个岗位关键词：{top_matched}")
        if required_degree is not None and candidate_degree is not None and candidate_rank >= DEGREE_RANK.get(required_degree, 0):
            strengths.append(f"学历满足岗位要求（{candidate_degree}）")
        location_dim = next(dim for dim in dimensions if dim["key"] == "location")
        if location_dim["applicable"] and location_dim["score"] == 100:
            strengths.append(f"意向城市与岗位地点匹配（{preferred_city}）")
        direction_dim = next(dim for dim in dimensions if dim["key"] == "direction")
        if direction_dim["applicable"] and isinstance(direction_dim["score"], (int, float)) and direction_dim["score"] >= 75:
            strengths.append(f"求职方向与岗位方向匹配（{directions}）")
        if not strengths and not candidate["fields"]:
            gaps.append("个人档案尚未确认任何公开信息，分析结果可能不准确")

        if missing:
            top_missing = "、".join(item["keyword"] for item in missing[:8])
            gaps.append(f"岗位提到但个人档案尚未体现：{top_missing}")
            suggestions.append(
                f"如你确实具备上述缺失关键词对应的能力（{top_missing}），"
                "建议先在「个人档案」中补充真实经历或技能后再用于投递；请勿虚构。"
            )
        if required_degree is not None and candidate_degree is not None and candidate_rank < DEGREE_RANK.get(required_degree, 0):
            gaps.append(f"学历要求差距：岗位要求{required_degree}，当前最高学历{candidate_degree}")
            suggestions.append("如最高学历信息有更新，请在个人档案中补充；不要虚报学历。")
        if required_degree is not None and candidate_degree is None:
            gaps.append("个人档案尚未确认最高学历")
            suggestions.append("请先在「个人档案」补充并确认最高学历与教育经历。")
        if not directions:
            suggestions.append("请先在「个人档案」确认申请方向/细分岗位，以便提升方向匹配判断。")
        if not preferred_city:
            suggestions.append("请先在「个人档案」确认意向城市，便于判断工作地点是否匹配。")
        if location_dim["applicable"] and location_dim["score"] != 100:
            suggestions.append(
                f"该岗位地点为「{job_location}」，与意向城市「{preferred_city}」不同，投递前请确认是否接受。"
            )
        if needs_experience and not has_experience:
            suggestions.append("可在「个人档案」补充真实的项目/实习/竞赛经历，匹配分析会更有依据。")
        if not missing and total_kw > 0:
            strengths.append("岗位关键词已基本被已确认信息覆盖")
        if not suggestions:
            suggestions.append("目前匹配情况良好；投递前请再次核对岗位详情与个人真实情况一致。")

        payload = {
            "ok": True,
            "target": {
                "task_id": target["task_id"],
                "job_id": target["job_id"],
                "company": target["company"],
                "title": target["title"],
                "location": target["location"],
                "batch_name": target["batch_name"],
                "apply_url": target["apply_url"],
                "source": target["source"],
                "has_jd": target["has_jd"],
            },
            "score": int(score),
            "level": level,
            "level_label": level_label,
            "score_note": (
                "基于岗位标题/地点/批次与已确认信息估算（未提供完整 JD）"
                if not target["has_jd"]
                else "基于岗位信息、JD 文本与已确认信息综合评估"
            ),
            "dimensions": dimensions,
            "matched_keywords": matched[:MAX_KEYWORDS],
            "missing_keywords": missing[:MAX_KEYWORDS],
            "education": {
                "required": required_degree,
                "candidate": candidate_degree,
                "match": (
                    None
                    if required_degree is None or candidate_degree is None
                    else candidate_rank >= DEGREE_RANK.get(required_degree, 0)
                ),
            },
            "location": {
                "preferred_city": preferred_city or None,
                "job_location": job_location or None,
                "match": (
                    None
                    if not location_dim["applicable"]
                    else location_dim["score"] == 100
                ),
            },
            "strengths": strengths[:8],
            "gaps": gaps[:8],
            "suggestions": suggestions[:8],
            "disclaimer": DISCLAIMER,
            "generated_at": _iso_now(),
        }
        sanitized = self._redaction.sanitize_payload(payload)
        return sanitized if isinstance(sanitized, dict) else payload

    def match_job(
        self,
        *,
        job_id: str | None = None,
        task_id: str | None = None,
        jd_text: str | None = None,
    ) -> dict[str, Any]:
        target = self._resolve_target(job_id=job_id, task_id=task_id, jd_text=jd_text)
        candidate = self._candidate()
        return self._build_match(target, candidate)

    # --- Resume optimization ---

    def _section_checks(
        self, candidate: dict[str, Any]
    ) -> list[dict[str, Any]]:
        combined = candidate["combined"]
        presence = candidate["presence"]
        self_presence = {key for entity, key in presence if entity == "self"}
        all_presence = {key for _entity, key in presence}

        def has_field(key: str) -> bool:
            return bool(candidate["by_key"].get(key)) or key in all_presence

        def value_len(key: str) -> int:
            return sum(len(v) for v in combined.get(key, []))

        checks: list[dict[str, Any]] = []

        missing_contact = [
            label
            for key, label in (("full_name", "姓名"), ("phone", "手机号"), ("email", "邮箱"))
            if key not in self_presence
        ]
        checks.append(
            {
                "key": "contact",
                "label": "基本信息",
                "status": "todo" if missing_contact else "good",
                "detail": (
                    f"缺少：{'、'.join(missing_contact)}"
                    if missing_contact
                    else "姓名、手机号、邮箱已确认"
                ),
                "advice": "请在「个人档案」补充并确认基本信息，网申表单会自动复用。",
            }
        )

        education_missing: list[str] = []
        for key, label in (
            ("university", "毕业院校"),
            ("major", "专业"),
            ("degree", "最高学历"),
            ("graduation_date", "毕业时间"),
        ):
            if key not in all_presence:
                education_missing.append(label)
        checks.append(
            {
                "key": "education",
                "label": "教育背景",
                "status": "good" if not education_missing else "todo",
                "detail": (
                    "教育背景信息完整"
                    if not education_missing
                    else f"缺少：{'、'.join(education_missing)}"
                ),
                "advice": "请确认毕业院校、专业、最高学历与毕业时间，匹配学历门槛时会用到。",
            }
        )

        summary_len = value_len("summary")
        if summary_len == 0:
            summary_status, summary_detail = "todo", "尚未填写自我评价/个人总结"
        elif summary_len < 20:
            summary_status, summary_detail = "todo", f"当前仅 {summary_len} 字，内容偏短"
        else:
            summary_status, summary_detail = "good", f"已填写 {summary_len} 字"
        checks.append(
            {
                "key": "summary",
                "label": "自我评价",
                "status": summary_status,
                "detail": summary_detail,
                "advice": _OPTIMIZE_FIELD_ADVICE["summary"],
            }
        )

        skills_len = value_len("skills")
        checks.append(
            {
                "key": "skills",
                "label": "技能特长",
                "status": "good" if skills_len > 0 else "todo",
                "detail": (
                    f"已填写 {skills_len} 字" if skills_len > 0 else "尚未填写技能特长"
                ),
                "advice": _OPTIMIZE_FIELD_ADVICE["skills"],
            }
        )

        exp_len = value_len("work_experience") + value_len("project_experience")
        checks.append(
            {
                "key": "experience",
                "label": "实习/项目经历",
                "status": "good" if exp_len > 0 else "todo",
                "detail": (
                    f"已填写 {exp_len} 字" if exp_len > 0 else "尚未填写实习/工作/项目经历"
                ),
                "advice": "如暂无正式实习，可补充课程项目、竞赛或科研经历（仅写真实内容）。",
            }
        )

        resume_uploaded = False
        try:
            resume_uploaded = bool(self._profile.list_resume_versions(limit=1))
        except Exception:
            resume_uploaded = False
        checks.append(
            {
                "key": "resume_file",
                "label": "PDF 简历",
                "status": "good" if resume_uploaded else "todo",
                "detail": "已上传简历版本" if resume_uploaded else "尚未上传 PDF 简历",
                "advice": "可在「我的简历」上传 PDF 简历，系统会识别待确认字段并用于网申附件。",
            }
        )

        direction_missing = [
            label
            for key, label in (("track", "申请方向"), ("subtrack", "细分岗位"))
            if not has_field(key)
        ]
        checks.append(
            {
                "key": "direction",
                "label": "求职方向",
                "status": "good" if not direction_missing else "todo",
                "detail": (
                    "已确认申请方向与细分岗位"
                    if not direction_missing
                    else f"缺少：{'、'.join(direction_missing)}"
                ),
                "advice": "请在「个人档案」确认申请方向与细分岗位，方便岗位推荐与方向匹配。",
            }
        )

        city_missing = not has_field("preferred_city")
        checks.append(
            {
                "key": "location",
                "label": "意向城市",
                "status": "todo" if city_missing else "good",
                "detail": "尚未填意向城市" if city_missing else "已确认意向城市",
                "advice": "请在「个人档案」确认意向城市，便于判断岗位地点匹配。",
            }
        )
        return checks

    def optimize_resume(
        self,
        *,
        job_id: str | None = None,
        task_id: str | None = None,
        jd_text: str | None = None,
    ) -> dict[str, Any]:
        has_target = bool((job_id or "").strip() or task_id or (jd_text or "").strip())
        target = (
            self._resolve_target(job_id=job_id, task_id=task_id, jd_text=jd_text)
            if has_target
            else None
        )
        candidate = self._candidate()
        match = self._build_match(target, candidate) if target is not None else None
        checks = self._section_checks(candidate)

        suggestions: list[dict[str, str]] = []
        for check in checks:
            if check["status"] == "good":
                continue
            priority = "high" if check["key"] in ("contact", "education") else "medium"
            if check["key"] == "resume_file":
                priority = "medium"
            suggestions.append(
                {
                    "priority": priority,
                    "title": f"完善「{check['label']}」",
                    "detail": check["advice"],
                }
            )
        if match is not None:
            missing_kw = [item["keyword"] for item in match["missing_keywords"][:8]]
            if missing_kw:
                suggestions.append(
                    {
                        "priority": "high",
                        "title": "针对目标岗位补充真实关键词",
                        "detail": (
                            f"目标岗位提到但档案未体现：{'、'.join(missing_kw)}。"
                            "如你确实具备相关能力，请在确认后补充到技能或项目经历；不具备的请勿写入。"
                        ),
                    }
                )
            for gap in match["gaps"]:
                if "学历" in gap or "门槛" in gap:
                    suggestions.append(
                        {
                            "priority": "high",
                            "title": "核对学历门槛",
                            "detail": gap + "；请确保档案信息真实，不要虚报学历。",
                        }
                    )
        if any(
            candidate["combined"].get(key)
            for key in ("work_experience", "project_experience")
        ):
            suggestions.append(
                {
                    "priority": "medium",
                    "title": "用 STAR 结构润色经历描述",
                    "detail": "按「背景/任务 → 你的具体行动 → 可验证结果」改写现有经历，量化数据必须真实；可在下方逐项查看提示。",
                }
            )
        priority_order = {"high": 0, "medium": 1, "low": 2}
        suggestions.sort(key=lambda item: priority_order.get(item["priority"], 3))
        suggestions = suggestions[:10]

        bullets: list[dict[str, Any]] = []
        for field_key in ("summary", "work_experience", "project_experience", "skills"):
            values = candidate["combined"].get(field_key)
            if not values:
                continue
            joined = "；".join(values)
            bullets.append(
                {
                    "field_key": field_key,
                    "label": FIELD_LABELS_ZH.get(field_key, field_key),
                    "preview": _clip(joined, 160),
                    "advice": _OPTIMIZE_FIELD_ADVICE.get(
                        field_key, "结合岗位要求突出与目标岗位相关的真实内容。"
                    ),
                }
            )

        draft_summary, draft_fields = self._draft_summary(candidate)
        strengths = list(match["strengths"]) if match is not None else []
        if not strengths:
            present_labels = [
                check["label"] for check in checks if check["status"] == "good"
            ][:5]
            if present_labels:
                strengths.append(f"已确认的信息模块：{'、'.join(present_labels)}")

        payload: dict[str, Any] = {
            "ok": True,
            "target": (
                {
                    "task_id": target["task_id"],
                    "job_id": target["job_id"],
                    "company": target["company"],
                    "title": target["title"],
                    "source": target["source"],
                }
                if target is not None
                else None
            ),
            "readiness": (
                {
                    "score": match["score"],
                    "level": match["level"],
                    "level_label": match["level_label"],
                }
                if match is not None
                else None
            ),
            "matched_keywords": match["matched_keywords"] if match is not None else [],
            "missing_keywords": match["missing_keywords"] if match is not None else [],
            "section_checks": checks,
            "strengths": strengths[:8],
            "suggestions": suggestions,
            "bullets": bullets[:6],
            "draft_summary": draft_summary,
            "draft_summary_source_fields": draft_fields,
            "disclaimer": (
                "以上优化建议仅基于你已确认的个人档案，不会自动修改档案或简历；"
                "draft_summary 仅由已确认事实拼接，请核对后自行复制到个人档案，严禁添加虚构经历。"
            ),
            "generated_at": _iso_now(),
        }
        sanitized = self._redaction.sanitize_payload(payload)
        return sanitized if isinstance(sanitized, dict) else payload

    def _draft_summary(
        self, candidate: dict[str, Any]
    ) -> tuple[str | None, list[str]]:
        by_key = candidate["by_key"]
        sentences: list[str] = []
        used_fields: list[str] = []
        university = (by_key.get("university") or "").strip()
        major = (by_key.get("major") or "").strip()
        degree = (by_key.get("degree") or by_key.get("academic_degree") or "").strip()
        graduation = (by_key.get("graduation_date") or "").strip()
        edu_parts = [part for part in (university, f"{major}专业" if major else "", degree) if part]
        if edu_parts:
            sentence = "".join(edu_parts)
            if graduation:
                sentence += f"，预计{graduation}毕业"
            sentences.append(sentence)
            used_fields.extend(
                key
                for key in ("university", "major", "degree", "graduation_date")
                if by_key.get(key)
            )
        track = (by_key.get("track") or "").strip()
        subtrack = (by_key.get("subtrack") or "").strip()
        if track or subtrack:
            direction = " / ".join(part for part in (track, subtrack) if part)
            sentences.append(f"求职方向为{direction}")
            used_fields.extend(
                key for key in ("track", "subtrack") if by_key.get(key)
            )
        skills_text = _clip(by_key.get("skills") or "", 120)
        if skills_text:
            sentences.append(f"已确认技能特长：{skills_text}")
            used_fields.append("skills")
        experience_labels = [
            FIELD_LABELS_ZH.get(key, key)
            for key in ("work_experience", "project_experience", "award")
            if by_key.get(key)
        ]
        if experience_labels:
            sentences.append(f"已确认经历包括：{'、'.join(experience_labels)}")
            used_fields.extend(
                key
                for key in ("work_experience", "project_experience", "award")
                if by_key.get(key)
            )
        city = (by_key.get("preferred_city") or "").strip()
        if city:
            sentences.append(f"意向工作城市为{city}")
            used_fields.append("preferred_city")
        if len(sentences) < 2:
            return None, []
        return "；".join(sentences) + "。", used_fields

    # --- Job recommendations ---

    def _search_keywords(self, candidate: dict[str, Any]) -> list[str]:
        keywords: list[str] = []
        by_key = candidate["by_key"]

        def add(value: str | None) -> None:
            text = _clip(str(value or ""), 24)
            if text and text not in keywords:
                keywords.append(text)

        add(by_key.get("subtrack"))
        add(by_key.get("track"))
        add(by_key.get("preferred_city"))
        skills_text = by_key.get("skills") or ""
        for token in re.split(r"[，,、;；/|\s]+", skills_text):
            if len(token) >= 2:
                add(token)
            if len(keywords) >= 6:
                break
        for kw in extract_keywords(candidate["corpus"], limit=10):
            if len(keywords) >= 8:
                break
            add(kw["keyword"])
        return keywords[:8]

    def recommend_jobs(self, *, limit: int = 10) -> dict[str, Any]:
        lim = max(1, min(20, int(limit)))
        candidate = self._candidate()
        try:
            jobs = self._registry.list_jobs(limit=100)
        except Exception:
            jobs = []
        try:
            tasks = self._store.list_tasks(limit=100)
        except Exception:
            tasks = []
        task_by_job: dict[str, dict[str, str]] = {}
        for task in tasks:
            if task.job_ref not in task_by_job:
                state = getattr(task.state, "value", str(task.state))
                task_by_job[task.job_ref] = {"task_id": task.id, "state": state}

        scored: list[dict[str, Any]] = []
        for job in jobs:
            target = {
                "task_id": None,
                "job_id": job.id,
                "company": job.company_name,
                "title": job.title,
                "location": job.location,
                "batch_name": job.batch_name,
                "apply_url": job.apply_url,
                "jd_text": "",
                "combined_text": "\n".join(
                    part
                    for part in (job.title, job.batch_name or "", job.location or "")
                    if part
                ),
                "has_jd": False,
                "source": "job",
            }
            match = self._build_match(target, candidate)
            linked = task_by_job.get(job.id)
            scored.append(
                {
                    "job_id": job.id,
                    "company_id": job.company_id,
                    "company_name": job.company_name,
                    "title": job.title,
                    "location": job.location,
                    "batch_name": job.batch_name,
                    "apply_url": job.apply_url,
                    "source": job.source,
                    "observed_at": job.observed_at,
                    "score": match["score"],
                    "level": match["level"],
                    "level_label": match["level_label"],
                    "reasons": match["strengths"][:3],
                    "gaps": match["gaps"][:3],
                    "matched_keywords": [
                        item["keyword"] for item in match["matched_keywords"][:6]
                    ],
                    "already_task_id": linked["task_id"] if linked else None,
                    "already_task_state": linked["state"] if linked else None,
                }
            )
        scored.sort(key=lambda item: (-int(item["score"]), str(item["observed_at"])))
        items = scored[:lim]

        by_key = candidate["by_key"]
        profile_basis = {
            "preferred_city": by_key.get("preferred_city"),
            "track": by_key.get("track"),
            "subtrack": by_key.get("subtrack"),
            "skills": [
                token
                for token in re.split(r"[，,、;；/|\s]+", by_key.get("skills") or "")
                if len(token) >= 2
            ][:8],
        }
        has_basis = bool(
            profile_basis["preferred_city"]
            or profile_basis["track"]
            or profile_basis["subtrack"]
            or profile_basis["skills"]
        )
        if not jobs:
            guidance = (
                "企业岗位库暂无岗位，可先到「企业岗位」导入职位链接，"
                "或在「投递任务中心」新建投递任务。"
            )
        elif not has_basis:
            guidance = (
                "建议先在「个人档案」补充求职方向、意向城市与技能特长，"
                "推荐结果会更有针对性；当前结果仅依据岗位更新时间展示。"
            )
        else:
            guidance = "推荐依据你已确认的个人档案与公开 AI 记忆，仅作参考；投递前请核对岗位详情。"

        payload = {
            "ok": True,
            "items": items,
            "evaluated_count": len(scored),
            "profile_basis": profile_basis,
            "search_keywords": self._search_keywords(candidate),
            "guidance": guidance,
            "disclaimer": DISCLAIMER,
            "generated_at": _iso_now(),
        }
        sanitized = self._redaction.sanitize_payload(payload)
        return sanitized if isinstance(sanitized, dict) else payload
