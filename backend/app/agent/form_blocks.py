"""Block-level form perception and education-stage entity cross-linking.

Turns a flat list of ObservedElement controls into structured section/entry blocks
(e.g. ``教育经历 #1 [硕士]``, ``教育经历 #2 [本科]``, ``实习经历 #1 [空白，含删除按钮]``,
``附件上传``) and cross-links profile awards/papers/projects to education stages by
degree keywords and date overlap.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from backend.app.domain.models import ObservedElement, PageObservation
from backend.app.memory.profile_entries import section_kind
from backend.app.policy.redaction import RedactionGuard

_ADD_BUTTON_RE = re.compile(
    r"^[+＋•·\s]*(添加|新增|继续添加|增加|再加一条|add\b)",
    re.IGNORECASE,
)
_REMOVE_BUTTON_RE = re.compile(
    r"^(删除|移除|删除该条|删除本条|删除此项|删除此段|remove|delete)$",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r"\b(20\d{2}|19\d{2})\b")
_MASTER_KW_RE = re.compile(r"(研究生|硕士|硕|博士|博|研一|研二|研三|推免|master|phd)", re.IGNORECASE)
_BACHELOR_KW_RE = re.compile(r"(本科|学士|大一|大二|大三|大四|bachelor|undergraduate)", re.IGNORECASE)


def is_add_entry_button(el: ObservedElement) -> bool:
    if el.role not in ("button", "link") or el.is_submit_like:
        return False
    return bool(_ADD_BUTTON_RE.search((el.label or "").strip()))


def is_remove_entry_button(el: ObservedElement) -> bool:
    if el.role not in ("button", "link") or el.is_submit_like:
        return False
    return bool(_REMOVE_BUTTON_RE.fullmatch((el.label or "").strip()))


@dataclass
class FormBlock:
    """One logical form section or repeated entry block in DOM order."""

    section_label: str
    section_kind: str | None
    entry_index: int  # 1-based within the same section_label / section_kind
    fields: list[ObservedElement] = field(default_factory=list)
    file_inputs: list[ObservedElement] = field(default_factory=list)
    add_buttons: list[ObservedElement] = field(default_factory=list)
    remove_buttons: list[ObservedElement] = field(default_factory=list)

    @property
    def all_controls(self) -> list[ObservedElement]:
        return [*self.fields, *self.file_inputs, *self.add_buttons, *self.remove_buttons]

    @property
    def filled_count(self) -> int:
        return sum(1 for el in (*self.fields, *self.file_inputs) if el.filled)

    @property
    def required_unfilled(self) -> list[ObservedElement]:
        return [el for el in (*self.fields, *self.file_inputs) if el.required and not el.filled]

    @property
    def is_completely_empty(self) -> bool:
        return bool(self.fields) and all(not el.filled for el in self.fields)

    def summary_hint(self, redaction: RedactionGuard | None = None) -> str:
        """Short non-sensitive identity cue for this block (e.g. '星海大学 · 硕士研究生')."""
        cues: list[str] = []
        for el in self.fields:
            if not el.filled or not el.masked_preview:
                continue
            prev = el.masked_preview.strip()
            if not prev or "[REDACTED" in prev or "*" in prev:
                continue
            lbl = (el.label or "").strip()
            if any(
                k in lbl
                for k in (
                    "学校",
                    "专业",
                    "学历",
                    "学位",
                    "公司",
                    "单位",
                    "项目",
                    "组织",
                    "职务",
                    "职位",
                    "奖项",
                    "竞赛",
                    "语言",
                    "论文",
                )
            ):
                safe = redaction.sanitize_text(prev)[:28] if redaction else prev[:28]
                if safe and safe not in cues:
                    cues.append(safe)
            if len(cues) >= 3:
                break
        if cues:
            return " · ".join(cues)
        if self.is_completely_empty:
            return "空白"
        return ""


def _norm_section(raw_hint: str | None, el: ObservedElement) -> tuple[str, str | None]:
    hint = (raw_hint or "").strip()
    kind = section_kind(hint) if hint else None
    if not hint:
        if el.role == "file_input":
            return "附件上传", "attachment"
        return "基本信息与通用字段", None
    return hint, kind


def group_observation_blocks(obs: PageObservation) -> list[FormBlock]:
    """Partition observed elements into logical section/entry blocks in DOM order.

    Detects repeated blocks inside the same section (e.g. two Education blocks both having
    ``学校名称`` / ``开始时间``) and assigns ``entry_index = 1, 2, ...`` cleanly.
    """
    blocks: list[FormBlock] = []
    section_counts: dict[str, int] = {}
    current: FormBlock | None = None
    seen_labels_in_block: set[str] = set()

    def _start_block(sec_label: str, sec_kind: str | None) -> FormBlock:
        nonlocal current, seen_labels_in_block
        key = sec_kind or sec_label
        idx = section_counts.get(key, 0) + 1
        section_counts[key] = idx
        blk = FormBlock(section_label=sec_label, section_kind=sec_kind, entry_index=idx)
        blocks.append(blk)
        current = blk
        seen_labels_in_block = set()
        return blk

    for el in obs.elements:
        if el.disabled or el.is_submit_like:
            continue
        lbl = (el.label or "").strip()
        if not el.visible and not (el.role == "file_input" and lbl):
            continue

        sec_label, sec_kind = _norm_section(el.section_hint, el)

        # Standalone buttons: attach to current block if compatible, else start/find block
        if el.role in ("button", "link"):
            is_add = is_add_entry_button(el)
            is_rem = is_remove_entry_button(el)
            if not is_add and not is_rem:
                continue
            target_blk = current
            btn_kind = section_kind(lbl) or sec_kind
            if target_blk is None or (
                btn_kind is not None and target_blk.section_kind not in (btn_kind, None)
            ):
                # Look back for the latest block matching this section kind
                matched = next(
                    (b for b in reversed(blocks) if btn_kind and b.section_kind == btn_kind),
                    None,
                )
                target_blk = matched or _start_block(sec_label, btn_kind)
            if is_add:
                target_blk.add_buttons.append(el)
            else:
                target_blk.remove_buttons.append(el)
            continue

        if el.role == "file_input":
            if current is None or (
                current.section_label != sec_label
                and current.section_kind != sec_kind
                and sec_label != "基本信息与通用字段"
            ):
                _start_block(sec_label, sec_kind)
            assert current is not None
            current.file_inputs.append(el)
            continue

        # Form input/select/checkbox/radio
        same_section = current is not None and (
            (sec_kind is not None and current.section_kind == sec_kind)
            or (sec_kind is None and current.section_label == sec_label)
        )
        norm_lbl = lbl.lower().replace(" ", "")
        # Seeing an already-seen label inside a repeatable section starts a new entry block (#2, #3...)
        is_repeated_entry = (
            same_section
            and bool(norm_lbl)
            and norm_lbl in seen_labels_in_block
            and sec_kind in ("education", "work", "project", "campus", "award", "paper", "language", "family")
        )
        if not same_section or is_repeated_entry:
            _start_block(sec_label, sec_kind)
        assert current is not None
        current.fields.append(el)
        if norm_lbl:
            seen_labels_in_block.add(norm_lbl)

    return blocks


def element_block_index_map(obs: PageObservation) -> dict[str, tuple[str, str | None, int]]:
    """Map ``element_id -> (section_label, section_kind, entry_index)`` for all controls."""
    mapping: dict[str, tuple[str, str | None, int]] = {}
    for blk in group_observation_blocks(obs):
        for el in blk.all_controls:
            mapping[el.element_id] = (blk.section_label, blk.section_kind, blk.entry_index)
    return mapping


def resolve_target_element(
    obs: PageObservation,
    *,
    element_id: str = "",
    field_label: str = "",
    section_hint: str = "",
    entry_index: int | None = None,
    allowed_roles: tuple[str, ...] | None = None,
    excluded_roles: tuple[str, ...] = (),
) -> tuple[ObservedElement | None, list[dict[str, Any]]]:
    """Locate a single interactive control by exact ``element_id`` or block-scoped label.

    Returns ``(chosen_element_or_None, candidate_summaries)``.
    """
    eid = (element_id or "").strip()
    if eid:
        el = obs.get_element(eid)
        if el is not None and not el.disabled and not el.is_submit_like:
            if allowed_roles and el.role not in allowed_roles:
                return None, []
            if el.role in excluded_roles:
                return None, []
            return el, []

    blocks = group_observation_blocks(obs)
    norm_target = (field_label or "").strip().lower().replace(" ", "")
    norm_sec = (section_hint or "").strip().lower()
    want_kind = section_kind(section_hint) if section_hint else None

    scored: list[tuple[int, ObservedElement, FormBlock]] = []
    for blk in blocks:
        for el in blk.all_controls:
            if el.disabled or el.is_submit_like:
                continue
            if not el.visible and el.role != "file_input":
                continue
            if allowed_roles and el.role not in allowed_roles:
                continue
            if el.role in excluded_roles:
                continue
            if (el.input_type or "").lower() == "password":
                continue

            el_lbl = (el.label or "").strip()
            el_norm = el_lbl.lower().replace(" ", "")
            score = 0
            if norm_target:
                if not el_norm:
                    continue
                if el_norm == norm_target:
                    score += 100
                elif norm_target in el_norm or el_norm in norm_target:
                    score += 70
                else:
                    continue
            else:
                # Allow matching solely by section/role/entry_index (e.g. file_input or delete btn)
                score += 20

            if norm_sec:
                blk_sec_l = blk.section_label.lower()
                el_sec_l = (el.section_hint or "").lower()
                if want_kind and blk.section_kind == want_kind:
                    score += 45
                elif norm_sec in blk_sec_l or blk_sec_l in norm_sec or norm_sec in el_sec_l:
                    score += 40
                else:
                    score -= 35

            if entry_index is not None:
                if blk.entry_index == entry_index:
                    score += 50
                else:
                    score -= 40

            scored.append((score, el, blk))

    if not scored:
        return None, []

    scored.sort(key=lambda item: item[0], reverse=True)
    candidates = [
        {
            "element_id": el.element_id,
            "label": el.label,
            "section": blk.section_label,
            "entry_index": blk.entry_index,
            "role": el.role,
            "filled": el.filled,
            "score": sc,
        }
        for sc, el, blk in scored[:8]
    ]
    if scored[0][0] <= 0:
        return None, candidates
    return scored[0][1], candidates


def format_live_blocks_summary(
    obs: PageObservation,
    *,
    redaction: RedactionGuard,
    max_chars: int = 4200,
) -> str:
    """Format a live PageObservation into a compact, block-structured view for LLMs."""
    blocks = group_observation_blocks(obs)
    total_fields = sum(len(b.fields) + len(b.file_inputs) for b in blocks)
    filled_fields = sum(b.filled_count for b in blocks)
    req_unfilled = [el for b in blocks for el in b.required_unfilled]

    lines: list[str] = [
        f"当前实时页面: {obs.origin}{obs.url_path}（标题: {redaction.sanitize_text(obs.title)[:60]}，类型: {obs.page_kind.value}）",
        f"字段统计: 共 {total_fields} 项，已填 {filled_fields} 项，必填未填 {len(req_unfilled)} 项",
    ]
    if obs.form_errors:
        errs = "；".join(redaction.sanitize_text(e)[:80] for e in obs.form_errors[:5])
        lines.append(f"页面红字报错: {errs}")
    if req_unfilled:
        idx_map = element_block_index_map(obs)
        missing_parts = []
        for el in req_unfilled[:10]:
            sec, _, idx = idx_map.get(el.element_id, ("", None, 1))
            prefix = f"{sec}#{idx}." if sec else ""
            kind_tag = "[文件上传]" if el.role == "file_input" else ""
            missing_parts.append(f"{el.element_id}:{prefix}{el.label}{kind_tag}")
        lines.append("必填未填清单: " + "、".join(missing_parts))

    for blk in blocks:
        hint = blk.summary_hint(redaction)
        title = f"\n[{blk.section_label} #{blk.entry_index}" + (f" · {hint}" if hint else "") + "]"
        lines.append(title)
        for el in blk.fields:
            req = "*" if el.required else ""
            if el.filled:
                prev = redaction.sanitize_text(el.masked_preview or "已填")[:48]
                state_str = f"已填={prev}"
            else:
                state_str = "未填"
            err_str = (
                f" [报错:{redaction.sanitize_text(el.validation_error)[:40]}]"
                if el.validation_error
                else ""
            )
            role_tag = f"({el.input_type or el.role})" if el.role != "textbox" else ""
            lines.append(f"  - {el.element_id} {req}{el.label}{role_tag}: {state_str}{err_str}")
        for el in blk.file_inputs:
            req = "*" if el.required else ""
            if el.filled:
                fname = redaction.sanitize_text(el.uploaded_filename or "已上传")[:48]
                state_str = f"已上传={fname}"
            else:
                state_str = "未上传"
            lines.append(f"  - {el.element_id} {req}{el.label}(附件上传): {state_str}")
        btns: list[str] = []
        for b in blk.add_buttons:
            btns.append(f"{b.element_id}:「{b.label}」(新增条目)")
        for b in blk.remove_buttons:
            btns.append(f"{b.element_id}:「{b.label}」(删除本块)")
        if btns:
            lines.append("  · 可用操作按钮: " + "，".join(btns))

    text = "\n".join(lines)
    if len(text) > max_chars:
        return text[: max_chars - 24] + "\n...（页面较长，已截断）"
    return text


def _extract_years(text: str) -> list[int]:
    return [int(y) for y in _YEAR_RE.findall(text or "")]


def _parse_edu_span(fields: dict[str, str]) -> tuple[int | None, int | None]:
    start_years = _extract_years(fields.get("start_date", ""))
    end_years = _extract_years(fields.get("graduation_date", ""))
    sy = start_years[0] if start_years else None
    ey = end_years[-1] if end_years else None
    return sy, ey


def cross_link_stage_facts(profile: Any) -> dict[str, dict[str, Any]]:
    """Group confirmed education entries and link awards/papers/projects/campus to each stage.

    Uses explicit degree keywords (硕士/研究生 vs 本科/学士) first, then year overlap against
    each education block's ``[start_date, graduation_date]`` range.
    """
    try:
        rows = [
            item
            for item in profile.list_fields()
            if item.get("current_revision_id")
            and item.get("status") == "confirmed"
            and item.get("masked_value") is not None
        ]
    except Exception:
        return {}

    by_entity: dict[str, dict[str, str]] = {}
    for item in rows:
        ent = str(item.get("entity_key") or "self")
        fk = str(item.get("field_key") or "")
        val = str(item.get("masked_value") or "").strip()
        if fk and val and "[REDACTED" not in val:
            by_entity.setdefault(ent, {})[fk] = val

    edu_keys = sorted(
        (k for k in by_entity if re.fullmatch(r"edu_\d+", k)),
        key=lambda k: int(k.split("_")[1]),
    )
    if not edu_keys:
        return {}

    stages: dict[str, dict[str, Any]] = {}
    for ek in edu_keys:
        ef = by_entity[ek]
        sy, ey = _parse_edu_span(ef)
        deg_text = f"{ef.get('degree', '')} {ef.get('academic_degree', '')}"
        is_master = bool(_MASTER_KW_RE.search(deg_text))
        is_bachelor = bool(_BACHELOR_KW_RE.search(deg_text)) and not is_master
        stages[ek] = {
            "entity_key": ek,
            "university": ef.get("university", ""),
            "major": ef.get("major", ""),
            "degree": ef.get("degree", ""),
            "start_date": ef.get("start_date", ""),
            "graduation_date": ef.get("graduation_date", ""),
            "start_year": sy,
            "end_year": ey,
            "is_master": is_master,
            "is_bachelor": is_bachelor,
            "awards": [],
            "papers": [],
            "projects": [],
            "campus": [],
        }

    def _assign_stage(blob: str) -> str | None:
        # 1. Explicit degree wording wins (e.g. "研究生学业奖学金" -> master stage)
        if _MASTER_KW_RE.search(blob):
            for ek in edu_keys:
                if stages[ek]["is_master"]:
                    return ek
        if _BACHELOR_KW_RE.search(blob):
            for ek in edu_keys:
                if stages[ek]["is_bachelor"]:
                    return ek
        # 2. Year overlap fallback
        years = _extract_years(blob)
        if years:
            target_year = max(years)
            best_ek = None
            for ek in edu_keys:
                sy = stages[ek]["start_year"]
                ey = stages[ek]["end_year"]
                if sy is not None and ey is not None and sy <= target_year <= ey:
                    # Boundary year (e.g. 2025 when Bachelor ends 2025-06 & Master starts 2025-09):
                    # prefer earlier-ranked (most recent) edu if year matches start_year
                    if best_ek is None:
                        best_ek = ek
            if best_ek:
                return best_ek
        return None

    for ent, fields in sorted(by_entity.items()):
        if re.fullmatch(r"award_\d+", ent):
            title = fields.get("award_name") or fields.get("award") or fields.get("competition") or ""
            date_s = fields.get("date") or ""
            level = fields.get("level") or ""
            blob = f"{date_s} {title} {level} {fields.get('summary', '')}".strip()
            if not title:
                continue
            target = _assign_stage(blob)
            if target:
                stages[target]["awards"].append(
                    {"entity": ent, "name": title, "date": date_s, "level": level}
                )
        elif re.fullmatch(r"paper_\d+", ent):
            title = fields.get("title") or fields.get("summary") or ""
            date_s = fields.get("date") or ""
            blob = f"{date_s} {title}".strip()
            target = _assign_stage(blob)
            if target and title:
                stages[target]["papers"].append({"entity": ent, "title": title, "date": date_s})
        elif re.fullmatch(r"proj_\d+", ent):
            name = fields.get("project_name") or fields.get("project_experience") or ""
            blob = f"{fields.get('start_date', '')} {fields.get('end_date', '')} {name}".strip()
            target = _assign_stage(blob)
            if target and name:
                stages[target]["projects"].append({"entity": ent, "name": name[:60]})
        elif re.fullmatch(r"campus_\d+", ent):
            org = fields.get("organization") or fields.get("role") or ""
            blob = f"{fields.get('start_date', '')} {fields.get('end_date', '')} {org}".strip()
            target = _assign_stage(blob)
            if target and org:
                stages[target]["campus"].append({"entity": ent, "org": org[:60]})

    return stages


def format_stage_linked_hints(profile: Any, *, redaction: RedactionGuard) -> list[str]:
    """Return concise human/LLM hints tying awards & outputs to each education stage."""
    stages = cross_link_stage_facts(profile)
    if not stages:
        return []
    lines: list[str] = []
    for idx, (ek, st) in enumerate(stages.items(), start=1):
        header = f"教育阶段#{idx}({ek}: {st['university']} {st['degree']} {st['start_date']}~{st['graduation_date']})".strip()
        parts: list[str] = []
        if st["awards"]:
            aw = "、".join(
                f"{a['date'] + ' ' if a['date'] else ''}{a['name']}"
                + (f"({a['level']})" if a["level"] else "")
                for a in st["awards"][:6]
            )
            parts.append(f"对应获奖: {aw}")
        if st["papers"]:
            parts.append(f"对应论文: {len(st['papers'])} 篇")
        if st["campus"]:
            parts.append("对应校园经历: " + "、".join(c["org"] for c in st["campus"][:3]))
        if parts:
            lines.append(redaction.sanitize_text(f"{header} -> " + "；".join(parts))[:260])
    return lines
