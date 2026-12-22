"""Unified internal MCP-style Tool Registry and Live In-Place Page Tool Bridge.

Provides a single, clean tool contract for the internal AI agent to inspect and edit
already-open application web pages in place (without reloading or losing filled data),
with mandatory DOM read-back verification and hard submission-blocking guardrails.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from backend.app.agent.form_blocks import (
    format_live_blocks_summary,
    group_observation_blocks,
    resolve_target_element,
)
from backend.app.browser.agent_panel import send_verification_code_in_page
from backend.app.browser.tools import pick_choice_label
from backend.app.domain.models import (
    ClickArgs,
    FillArgs,
    SafeClickIntent,
    SelectArgs,
    SensitivityLevel,
    UploadArgs,
)
from backend.app.domain.state_machine import TaskState
from backend.app.policy.gateway import SUBMIT_TEXT_PATTERN
from backend.app.policy.redaction import RedactionGuard

_SAFE_LIVE_CLICK_INTENTS: dict[str, SafeClickIntent] = {
    "add_entry": SafeClickIntent.ADD_ENTRY,
    "remove_entry": SafeClickIntent.REMOVE_ENTRY,
    "expand_section": SafeClickIntent.EXPAND_SECTION,
    "toggle_checkbox": SafeClickIntent.TOGGLE_CHECKBOX,
    "select_radio": SafeClickIntent.SELECT_RADIO,
    "prev_step": SafeClickIntent.PREV_STEP,
    "next_step": SafeClickIntent.NEXT_STEP,
    "navigate_tab": SafeClickIntent.NAVIGATE_TAB,
}


@dataclass(frozen=True)
class InternalToolSpec:
    """Self-describing internal tool specification (OpenAI function-calling compatible)."""

    name: str
    label_zh: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], dict[str, Any]]
    mutates_page: bool = False

    def as_llm_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class InternalToolRegistry:
    """Central registry for all internal Agent tools (read, live-page edit, profile, discovery)."""

    def __init__(self) -> None:
        self._specs: dict[str, InternalToolSpec] = {}

    def register(self, spec: InternalToolSpec) -> None:
        self._specs[spec.name] = spec

    def has(self, name: str) -> bool:
        return name in self._specs

    def names(self) -> list[str]:
        return list(self._specs.keys())

    def label_for(self, name: str) -> str:
        spec = self._specs.get(name)
        return spec.label_zh if spec is not None else name

    def schemas_for_llm(self) -> list[dict[str, Any]]:
        return [spec.as_llm_schema() for spec in self._specs.values()]

    def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        spec = self._specs.get(name)
        if spec is None:
            return {"ok": False, "error": f"不支持的内部工具：{name}"}
        return spec.handler(args if isinstance(args, dict) else {})


class LivePageToolBridge:
    """In-place live webpage tools bound to the active task's already-open Chromium tab.

    All mutating tools enforce:
    - zero final-submit capability (hard blocked at both bridge and PolicyGateway);
    - zero raw secret/private PII leakage;
    - automatic DOM read-back verification after every mutation;
    - automatic ReviewSnapshot refresh when the task is in REVIEW;
    - restoring human browser interactivity after the edit completes.
    """

    def __init__(
        self,
        *,
        worker: Any,
        store: Any,
        resolver: Any,
        vault: Any,
        profile: Any,
        redaction: RedactionGuard,
        site_experience: Any | None = None,
    ) -> None:
        self._worker = worker
        self._store = store
        self._resolver = resolver
        self._vault = vault
        self._profile = profile
        self._redaction = redaction
        self._site_experience = site_experience

    def _check_mutation_allowed(self, task_id: str) -> tuple[Any | None, str | None]:
        task = self._store.get_task(task_id)
        if task.state == TaskState.SUBMITTING:
            return None, "任务正在提交中，禁止修改当前网页"
        if task.state == TaskState.VERIFYING:
            return (
                None,
                "任务当前处于「提交结果待核验」状态；请先确认网站是否已投递成功（若未投递可先确认转为未投递后再原地修改）。",
            )
        return task, None

    def _restore_human_mode(self, ctx: Any, task: Any) -> None:
        if task.state in (TaskState.REVIEW, TaskState.WAITING_HUMAN, TaskState.FAILED):
            try:
                ctx.session.set_human_input_armed(True)
            except Exception:
                pass

    def _refresh_review_if_needed(self, ctx: Any, task: Any, fresh_obs: Any) -> str | None:
        if task.state != TaskState.REVIEW:
            return None
        try:
            snap = ctx.review_manager.create_snapshot(
                task, fresh_obs, attachment_refs=list(ctx.used_attachment_refs)
            )
            return str(snap.id)
        except Exception:
            return None

    # --- 1. Block-structured live observation ---

    def page_observe(self, task_id: str) -> dict[str, Any]:
        """Return block-grouped real-time structure of the currently open webpage."""

        def _op(ctx: Any) -> dict[str, Any]:
            obs = ctx.tools.observe_settled(timeout_ms=1200)
            blocks = group_observation_blocks(obs)
            block_items: list[dict[str, Any]] = []
            for blk in blocks:
                block_items.append(
                    {
                        "section": blk.section_label,
                        "section_kind": blk.section_kind,
                        "entry_index": blk.entry_index,
                        "summary_hint": blk.summary_hint(self._redaction),
                        "filled_count": blk.filled_count,
                        "field_count": len(blk.fields) + len(blk.file_inputs),
                        "fields": [
                            {
                                "element_id": el.element_id,
                                "label": el.label,
                                "role": el.role,
                                "input_type": el.input_type,
                                "required": el.required,
                                "filled": el.filled,
                                "preview": self._redaction.sanitize_text(el.masked_preview or "")[:80],
                                "validation_error": el.validation_error,
                                "options": [o.label for o in el.options[:15]] if el.options else [],
                            }
                            for el in blk.fields[:25]
                        ],
                        "file_inputs": [
                            {
                                "element_id": el.element_id,
                                "label": el.label,
                                "required": el.required,
                                "filled": el.filled,
                                "uploaded_filename": self._redaction.sanitize_text(
                                    el.uploaded_filename or ""
                                )[:80]
                                if el.uploaded_filename
                                else None,
                            }
                            for el in blk.file_inputs
                        ],
                        "add_buttons": [
                            {"element_id": b.element_id, "label": b.label} for b in blk.add_buttons
                        ],
                        "remove_buttons": [
                            {"element_id": b.element_id, "label": b.label}
                            for b in blk.remove_buttons
                        ],
                    }
                )
            return {
                "ok": True,
                "url": f"{obs.origin}{obs.url_path}",
                "title": self._redaction.sanitize_text(obs.title)[:100],
                "page_kind": obs.page_kind.value,
                "form_errors": [self._redaction.sanitize_text(e)[:100] for e in obs.form_errors[:6]],
                "blocks": block_items,
                "summary_text": format_live_blocks_summary(obs, redaction=self._redaction),
            }

        return self._worker.run_with_live_session(task_id, _op)

    # --- 2. Inspect dropdown / radio options ---

    def page_peek_options(
        self,
        task_id: str,
        *,
        element_id: str = "",
        field_label: str = "",
        section_hint: str = "",
        entry_index: int | None = None,
    ) -> dict[str, Any]:
        """Inspect real available options for a native or custom dropdown/radio control."""

        def _op(ctx: Any) -> dict[str, Any]:
            task = self._store.get_task(task_id)
            ctx.session.set_human_input_armed(False)
            try:
                obs = ctx.tools.observe_settled(timeout_ms=1200)
                chosen, candidates = resolve_target_element(
                    obs,
                    element_id=element_id,
                    field_label=field_label,
                    section_hint=section_hint,
                    entry_index=entry_index,
                    excluded_roles=("button", "link", "file_input"),
                )
                if chosen is None:
                    return {
                        "ok": False,
                        "error": f"未在当前网页定位到目标下拉控件（element_id={element_id!r}, field_label={field_label!r}）",
                        "candidates": candidates,
                    }
                if chosen.options:
                    opts = [self._redaction.sanitize_text(o.label)[:80] for o in chosen.options[:40]]
                else:
                    raw_opts = ctx.tools.peek_custom_select_options(
                        obs.observation_id, chosen.element_id
                    )
                    opts = [self._redaction.sanitize_text(o)[:80] for o in raw_opts[:40]]
                return {
                    "ok": True,
                    "element_id": chosen.element_id,
                    "field_label": chosen.label,
                    "section_hint": chosen.section_hint or "",
                    "options": opts,
                    "option_count": len(opts),
                }
            finally:
                self._restore_human_mode(ctx, task)

        return self._worker.run_with_live_session(task_id, _op)

    # --- 3. Precise in-place field fill / select with DOM read-back verification ---

    def page_fill_field(
        self,
        task_id: str,
        *,
        value: str,
        element_id: str = "",
        field_label: str = "",
        section_hint: str = "",
        entry_index: int | None = None,
        option_label: str = "",
    ) -> dict[str, Any]:
        """Fill or update a single non-sensitive control on the open page and verify read-back."""
        task, denied = self._check_mutation_allowed(task_id)
        if denied or task is None:
            return {"ok": False, "error": denied or "当前任务状态不允许修改网页"}

        clean_val = self._redaction.sanitize_text((value or "").strip())[:1800]
        clean_opt = self._redaction.sanitize_text((option_label or "").strip())[:120]
        if not clean_val and not clean_opt:
            return {"ok": False, "error": "请提供要填入的内容或下拉选项名称"}
        effective_val = clean_val or clean_opt
        if self._redaction.find_leaks(effective_val):
            return {"ok": False, "error": "内容包含受保护的私密信息，禁止通过聊天工具直接明文写入"}

        def _op(ctx: Any) -> dict[str, Any]:
            ctx.session.set_human_input_armed(False)
            try:
                obs = ctx.tools.observe_settled(timeout_ms=1400)
                chosen, candidates = resolve_target_element(
                    obs,
                    element_id=element_id,
                    field_label=field_label,
                    section_hint=section_hint,
                    entry_index=entry_index,
                    excluded_roles=("button", "link", "file_input"),
                )
                if chosen is None:
                    return {
                        "ok": False,
                        "error": f"当前网页未找到目标字段（element_id={element_id!r}, label={field_label!r}, section={section_hint!r}, entry={entry_index}）",
                        "candidates": candidates,
                    }

                edit_ref = f"live_edit:{task_id}:{chosen.dom_uid}"
                self._resolver.register_field(
                    edit_ref,
                    effective_val,
                    sensitivity=SensitivityLevel.PUBLIC,
                    label=chosen.label or field_label or chosen.element_id,
                )

                chosen_option_used: str | None = clean_opt or None
                if chosen.tag == "select" and chosen.options:
                    opt_lbl = pick_choice_label(
                        clean_opt or effective_val, [o.label for o in chosen.options]
                    )
                    opt = next((o for o in chosen.options if o.label == opt_lbl), None)
                    if opt is None:
                        return {
                            "ok": False,
                            "error": f"下拉框「{chosen.label}」没有匹配选项",
                            "element_id": chosen.element_id,
                            "options": [o.label for o in chosen.options[:25]],
                        }
                    chosen_option_used = opt.label
                    res = ctx.tools.select(
                        SelectArgs(
                            observation_id=obs.observation_id,
                            element_id=chosen.element_id,
                            option_id=opt.option_id,
                        )
                    )
                else:
                    # For custom select/radio without an explicit option_label, peek real options
                    # first so we match accurately instead of failing blindly.
                    if (
                        not chosen_option_used
                        and chosen.input_type in ("custom_select", "custom_radio")
                    ):
                        real_opts = [o.label for o in chosen.options] or ctx.tools.peek_custom_select_options(
                            obs.observation_id, chosen.element_id
                        )
                        if real_opts:
                            matched = pick_choice_label(effective_val, real_opts)
                            if matched:
                                chosen_option_used = matched
                        obs = ctx.tools.observe_settled(timeout_ms=800)
                        refound = next(
                            (e for e in obs.elements if e.dom_uid == chosen.dom_uid),
                            chosen,
                        )
                        chosen = refound
                    res = ctx.tools.fill(
                        FillArgs(
                            observation_id=obs.observation_id,
                            element_id=chosen.element_id,
                            value_ref=edit_ref,
                            option_label=chosen_option_used,
                        )
                    )

                if res.status != "ok":
                    out: dict[str, Any] = {
                        "ok": False,
                        "element_id": chosen.element_id,
                        "field_label": chosen.label,
                        "code": res.code,
                        "error": self._redaction.sanitize_text(res.safe_message)[:240],
                    }
                    if chosen.input_type in ("custom_select", "custom_radio"):
                        try:
                            fresh_o = ctx.tools.observe_settled(timeout_ms=600)
                            refound = next(
                                (e for e in fresh_o.elements if e.dom_uid == chosen.dom_uid), None
                            )
                            if refound is not None:
                                opts = ctx.tools.peek_custom_select_options(
                                    fresh_o.observation_id, refound.element_id
                                )
                                if opts:
                                    out["available_options"] = opts[:30]
                        except Exception:
                            pass
                    return out

                # Mandatory post-write DOM verification!
                fresh_obs = ctx.tools.observe_settled(timeout_ms=1000)
                verified_el = next(
                    (e for e in fresh_obs.elements if e.dom_uid == chosen.dom_uid),
                    None,
                )
                observed_preview = (
                    self._redaction.sanitize_text(verified_el.masked_preview or "")[:120]
                    if verified_el is not None
                    else ""
                )
                verified_ok = bool(verified_el is not None and verified_el.filled)
                review_id = self._refresh_review_if_needed(ctx, task, fresh_obs)

                # Learn structured option mapping for this site when a dropdown choice succeeded
                if (
                    verified_ok
                    and chosen_option_used
                    and self._site_experience is not None
                    and hasattr(self._site_experience, "remember_option_mapping")
                ):
                    try:
                        self._site_experience.remember_option_mapping(
                            origin=fresh_obs.origin,
                            field_label=chosen.label or field_label,
                            source_value=effective_val,
                            option_label=chosen_option_used,
                            section_hint=chosen.section_hint or section_hint,
                        )
                    except Exception:
                        pass

                return {
                    "ok": True,
                    "verified": verified_ok,
                    "element_id": verified_el.element_id if verified_el else chosen.element_id,
                    "field_label": chosen.label or field_label,
                    "section_hint": chosen.section_hint or section_hint,
                    "entry_index": entry_index,
                    "written_preview": effective_val[:120],
                    "observed_preview": observed_preview,
                    "validation_error": verified_el.validation_error if verified_el else None,
                    "review_id": review_id,
                    "message": (
                        f"已原地更新「{chosen.label or field_label}」并经实时页面校验生效"
                        if verified_ok
                        else f"已执行写入「{chosen.label or field_label}」，但页面回读显示仍未生效，请检查控件格式或选项"
                    ),
                }
            finally:
                self._restore_human_mode(ctx, task)

        return self._worker.run_with_live_session(task_id, _op)

    # --- 4. In-place attachment upload ---

    def _resolve_attachment_for_upload(
        self, *, kind: str = "resume", attachment_id: str = ""
    ) -> tuple[str | None, str | None, str | None]:
        """Return ``(vault_ref, display_name, error_msg)`` for an authorized vault attachment."""
        if attachment_id:
            try:
                for att in self._vault.list_attachments():
                    if att.id == attachment_id or att.vault_ref == attachment_id:
                        return str(att.vault_ref), str(att.display_name), None
            except Exception:
                pass
            return None, None, f"未找到编号为 {attachment_id} 的本地附件"

        norm = (kind or "resume").strip().lower()
        ref = None
        if hasattr(self._resolver, "resolve_default_attachment_ref"):
            ref = self._resolver.resolve_default_attachment_ref(norm)
        if not ref:
            return None, None, f"本地资料库中未找到类型为「{kind}」的有效附件，请先在「我的资料」上传"
        try:
            att = self._resolver.resolve_attachment(ref)
            return ref, str(att.display_name), None
        except Exception:
            return ref, norm, None

    def page_upload_attachment(
        self,
        task_id: str,
        *,
        kind: str = "resume",
        element_id: str = "",
        field_label: str = "",
        attachment_id: str = "",
    ) -> dict[str, Any]:
        """Upload an authorized local resume/photo/extra attachment directly into the open page."""
        task, denied = self._check_mutation_allowed(task_id)
        if denied or task is None:
            return {"ok": False, "error": denied or "当前任务状态不允许上传附件"}

        vault_ref, display_name, err = self._resolve_attachment_for_upload(
            kind=kind, attachment_id=attachment_id
        )
        if err or not vault_ref:
            return {"ok": False, "error": err or "未找到可上传附件"}

        norm_kind = (kind or "resume").strip().lower()
        is_photo_kind = norm_kind in ("photo", "avatar", "证件照", "照片", "头像")
        is_resume_kind = norm_kind in ("resume", "cv", "简历", "简历附件")

        def _op(ctx: Any) -> dict[str, Any]:
            ctx.session.set_human_input_armed(False)
            try:
                obs = ctx.tools.observe_settled(timeout_ms=1400)
                chosen: Any = None
                if element_id:
                    chosen, _ = resolve_target_element(
                        obs, element_id=element_id, allowed_roles=("file_input",)
                    )
                if chosen is None and field_label:
                    chosen, _ = resolve_target_element(
                        obs, field_label=field_label, allowed_roles=("file_input",)
                    )
                if chosen is None:
                    # Smart selection among all file_inputs on the page by semantic category
                    file_els = [
                        el for el in obs.elements if el.role == "file_input" and not el.disabled
                    ]
                    best_score = -1
                    for el in file_els:
                        meta = f"{el.label or ''} {el.name_attr or ''} {el.section_hint or ''}".lower()
                        wants_photo = any(
                            k in meta for k in ("证件照", "照片", "头像", "photo", "avatar", "寸照")
                        )
                        wants_resume = any(k in meta for k in ("简历", "resume", "cv")) and not wants_photo
                        score = 0
                        if is_resume_kind:
                            if wants_photo:
                                continue
                            score = 100 if wants_resume else (40 if el.required else 15)
                        elif is_photo_kind:
                            if wants_resume:
                                continue
                            score = 100 if wants_photo else 10
                        else:
                            if wants_photo or wants_resume:
                                continue
                            score = 80 if not el.filled else 30
                        if not el.filled:
                            score += 10
                        if score > best_score:
                            best_score = score
                            chosen = el

                if chosen is None:
                    avail = [
                        {"element_id": el.element_id, "label": el.label, "filled": el.filled}
                        for el in obs.elements
                        if el.role == "file_input" and not el.disabled
                    ]
                    return {
                        "ok": False,
                        "error": f"当前网页未找到匹配「{kind}」的文件上传控件",
                        "file_inputs": avail,
                    }

                res = ctx.tools.upload(
                    UploadArgs(
                        observation_id=obs.observation_id,
                        element_id=chosen.element_id,
                        attachment_ref=vault_ref,
                    )
                )
                if res.status != "ok":
                    return {
                        "ok": False,
                        "element_id": chosen.element_id,
                        "field_label": chosen.label,
                        "code": res.code,
                        "error": self._redaction.sanitize_text(res.safe_message)[:220],
                    }

                if vault_ref not in ctx.used_attachment_refs:
                    ctx.used_attachment_refs.append(vault_ref)

                fresh_obs = ctx.tools.observe_settled(timeout_ms=1200)
                verified_el = next(
                    (e for e in fresh_obs.elements if e.dom_uid == chosen.dom_uid),
                    None,
                )
                review_id = self._refresh_review_if_needed(ctx, task, fresh_obs)
                safe_name = self._redaction.sanitize_text(display_name or kind)[:80]
                return {
                    "ok": True,
                    "verified": bool(verified_el is not None and verified_el.filled),
                    "element_id": verified_el.element_id if verified_el else chosen.element_id,
                    "field_label": chosen.label or field_label or "附件上传",
                    "attachment_kind": kind,
                    "review_id": review_id,
                    "message": f"已原地将「{safe_name}」上传至「{chosen.label or '附件上传'}」",
                }
            finally:
                self._restore_human_mode(ctx, task)

        return self._worker.run_with_live_session(task_id, _op)

    # --- 5. Safe non-submit UI interaction click ---

    def page_click_safe(
        self,
        task_id: str,
        *,
        intent: str,
        element_id: str = "",
        label: str = "",
        section_hint: str = "",
        entry_index: int | None = None,
    ) -> dict[str, Any]:
        """Click an explicitly allowed non-submit control (e.g. + 添加, 删除空块, 展开更多)."""
        task, denied = self._check_mutation_allowed(task_id)
        if denied or task is None:
            return {"ok": False, "error": denied or "当前任务状态不允许点击网页控件"}

        safe_intent = _SAFE_LIVE_CLICK_INTENTS.get((intent or "").strip().lower())
        if safe_intent is None:
            return {
                "ok": False,
                "error": f"不支持的点击意图：{intent}（允许：{', '.join(_SAFE_LIVE_CLICK_INTENTS)}）",
            }

        def _op(ctx: Any) -> dict[str, Any]:
            ctx.session.set_human_input_armed(False)
            try:
                obs = ctx.tools.observe_settled(timeout_ms=1200)
                allowed_roles = (
                    ("checkbox",)
                    if safe_intent == SafeClickIntent.TOGGLE_CHECKBOX
                    else ("button", "link", "radio")
                )
                chosen, candidates = resolve_target_element(
                    obs,
                    element_id=element_id,
                    field_label=label,
                    section_hint=section_hint,
                    entry_index=entry_index,
                    allowed_roles=allowed_roles,
                )
                if chosen is None:
                    return {
                        "ok": False,
                        "error": f"当前网页未找到可安全点击的控件（element_id={element_id!r}, label={label!r}）",
                        "candidates": candidates,
                    }
                if chosen.is_submit_like or SUBMIT_TEXT_PATTERN.search(chosen.label or ""):
                    return {
                        "ok": False,
                        "error": "安全拦截：禁止通过 AI 工具点击最终提交/申请按钮",
                    }
                res = ctx.tools.click(
                    ClickArgs(
                        observation_id=obs.observation_id,
                        element_id=chosen.element_id,
                        intent=safe_intent,
                    )
                )
                if res.status != "ok":
                    return {
                        "ok": False,
                        "element_id": chosen.element_id,
                        "code": res.code,
                        "error": self._redaction.sanitize_text(res.safe_message)[:220],
                    }
                fresh_obs = ctx.tools.observe_settled(timeout_ms=1200)
                review_id = self._refresh_review_if_needed(ctx, task, fresh_obs)
                return {
                    "ok": True,
                    "clicked_label": chosen.label,
                    "intent": safe_intent.value,
                    "review_id": review_id,
                    "updated_summary": format_live_blocks_summary(
                        fresh_obs, redaction=self._redaction, max_chars=2400
                    ),
                    "message": f"已点击「{chosen.label}」（{safe_intent.value}）并重新观察页面",
                }
            finally:
                self._restore_human_mode(ctx, task)

        return self._worker.run_with_live_session(task_id, _op)

    def page_send_verification_code(self, task_id: str) -> dict[str, Any]:
        """Click the page's visible 'send/get verification code' control when explicitly requested."""
        task, denied = self._check_mutation_allowed(task_id)
        if denied or task is None:
            return {"ok": False, "error": denied or "当前任务状态不允许点击发送验证码"}

        def _op(ctx: Any) -> dict[str, Any]:
            try:
                return send_verification_code_in_page(ctx.session)
            finally:
                self._restore_human_mode(ctx, task)

        return self._worker.run_with_live_session(task_id, _op)
