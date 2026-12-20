"""Official LangGraph StateGraph Hybrid Agent (S03-06 / 08_Agent §1-§7 / ADR-008).

Combines:
- Official LangGraph `StateGraph` + `SqliteSaver` (`checkpoints.sqlite`) + `interrupt()`/`Command`.
- Deterministic-first semantic field mapping for known standard fields.
- Pluggable sanitized `BasePlannerProvider` (`FakeReplayProvider` offline or `OpenAICompatibleProvider`
  when user configures a provider) for unrecognized/complex controls via `ContextBuilder`.
- Independent `verify_ready_for_review()` gate rejecting premature `ready_for_review`.
- Physical separation of final submission (NEVER inside the Agent graph!).
"""

from __future__ import annotations

import re
from typing import Callable

from langgraph.graph import END, StateGraph
from langgraph.types import Command, interrupt

from backend.app.agent.state import AgentState, assert_state_sanitized, initial_agent_state
from backend.app.browser.page_signals import (
    application_field_elements,
    find_add_entry_control,
    find_expand_control,
    is_landing_or_search_page,
    is_search_like_element,
)
from backend.app.browser.tools import BrowserTools, pick_choice_label
from backend.app.config import AppConfig
from backend.app.domain.exceptions import ApplyAgentError, PolicyDeniedError
from backend.app.domain.models import (
    ClickArgs,
    FillArgs,
    NavigateArgs,
    ObservedElement,
    PageKind,
    PageObservation,
    SafeClickIntent,
    SelectArgs,
    UploadArgs,
    VerifyFieldArgs,
)
from backend.app.domain.state_machine import TaskState
from backend.app.memory.profile_entries import (
    ProfileFillContext,
    attachment_category_for,
    entry_field_for,
    section_kind,
)
from backend.app.persistence.checkpoints import LangGraphCheckpointManager
from backend.app.persistence.repositories import TaskRecord, TaskStore
from backend.app.policy.fixtures import FixtureValueResolver
from backend.app.policy.redaction import RedactionGuard
from backend.app.providers.base import BasePlannerProvider
from backend.app.providers.context_builder import ContextBuilder, FactRefSummary
from backend.app.providers.schemas import (
    ActionPlan,
    AskHumanAction,
    ClickToolCall,
    FillToolCall,
    NavigateToolCall,
    ObserveToolCall,
    ReadyForReviewAction,
    SelectToolCall,
    StopAction,
    UploadToolCall,
    VerifyFieldToolCall,
    parse_action_plan,
    verify_ready_for_review,
)
from backend.app.tasks.agent_activity import FIELD_LABELS_ZH
from backend.app.tasks.executor import SEMANTIC_FIELD_MAP, ExecutionOutcome
from backend.app.tasks.review import ReviewManager
from backend.app.tasks.site_experience import SiteExperienceService

_CAPTCHA_FIELD_RE = re.compile(
    r"(验证码|图形码|校验码|短信码|手机验证码|captcha|verification\s*code|verifycode|vcode|smscode|sms\s*code)",
    re.IGNORECASE,
)
_SMS_SEND_HINT_RE = re.compile(r"(短信|手机|发送验证码|获取验证码|重新发送|重新获取|sms|phone)", re.IGNORECASE)
_SMS_CODE_META_RE = re.compile(r"(短信|手机|sms|phone|mobile)", re.IGNORECASE)
_VERIFICATION_SEND_BTN_RE = re.compile(
    r"(发送验证码|获取验证码|重新发送|重新获取|获取短信验证码|发送短信|发送动态码|获取动态码)",
    re.IGNORECASE,
)
_VERIFICATION_SEND_EXCLUDE_RE = re.compile(
    r"(登录|注册|提交|确认|确定|下一步|继续|login|sign\s*in|submit|confirm|register)",
    re.IGNORECASE,
)
_PHONE_INPUT_RE = re.compile(r"(手机|电话|phone|mobile|tel)", re.IGNORECASE)
_EMAIL_INPUT_RE = re.compile(r"(邮箱|电子邮件|e-?mail|mailbox)", re.IGNORECASE)
_GENERIC_SELECT_OPTION_RE = re.compile(r"^(其他|其它|other)", re.IGNORECASE)
_AVAILABLE_OPTIONS_RE = re.compile(r"页面可选项：([^）]+)")


def parse_available_options(message: str) -> list[str]:
    """Extract the option labels embedded in a custom-select failure message, if any."""
    matched = _AVAILABLE_OPTIONS_RE.search(message or "")
    if not matched:
        return []
    return [part.strip() for part in matched.group(1).split("、") if part.strip()]


def detect_takeover_interaction(
    obs: PageObservation, req_kind: str
) -> tuple[str, str, str]:
    """Classify a login/captcha pause into (interaction, field_label, question).

    interaction:
    - 'sms_code': page exposes a text verification-code input that can be filled with a
      user-provided one-time code (never solved/bypassed automatically; code is transient);
    - 'manual': user must complete login/image-captcha in the visible browser, then confirm.
    """
    if req_kind == "login":
        return (
            "manual",
            "网站登录",
            "请在可见网页中完成登录（扫码或账号登录），完成后点击「我已完成」",
        )
    code_input: ObservedElement | None = None
    for el in obs.elements:
        if not el.visible or el.disabled or el.is_submit_like:
            continue
        if el.role in ("button", "link", "file_input"):
            continue
        meta = " ".join(filter(None, [el.label, el.name_attr, el.section_hint]))
        if _CAPTCHA_FIELD_RE.search(meta):
            code_input = el
            break
    has_send_button = any(
        el.visible
        and not el.disabled
        and el.role in ("button", "link")
        and _SMS_SEND_HINT_RE.search(el.label or "")
        for el in obs.elements
    )
    has_phone_input = any(
        el.visible
        and el.tag in ("input", "textarea")
        and _SMS_CODE_META_RE.search(" ".join(filter(None, [el.label, el.name_attr])))
        for el in obs.elements
    )
    sms_label_hint = code_input is not None and bool(
        _SMS_CODE_META_RE.search(
            " ".join(filter(None, [code_input.label, code_input.name_attr]))
        )
    )
    if code_input is not None and (has_send_button or has_phone_input or sms_label_hint):
        label = (code_input.label or "短信验证码").strip()[:40]
        if "码" not in label:
            label = "短信验证码"
        has_email_input = any(
            el.visible
            and el.tag in ("input", "textarea")
            and _EMAIL_INPUT_RE.search(" ".join(filter(None, [el.label, el.name_attr])))
            for el in obs.elements
        )
        receive_via = "邮箱" if has_email_input and not has_phone_input else "手机"
        return (
            "sms_code",
            label,
            f"请输入{receive_via}收到的验证码（{label}），验证码仅用于本次页面填写，不会保存到记忆或日志",
        )
    return (
        "manual",
        "验证码/安全校验",
        "页面需要完成验证码或安全校验，请在可见网页中完成后点击「我已完成」",
    )


def detect_verification_controls(obs: PageObservation) -> dict[str, object]:
    """Return safe UI metadata for SMS-code sending (never extracts phone numbers/codes).

    {"can_send": bool, "send_label": str | None, "has_phone_input": bool}
    """
    send_label: str | None = None
    for el in obs.elements:
        if not el.visible or el.disabled or el.is_submit_like:
            continue
        if el.role not in ("button", "link"):
            continue
        label = " ".join((el.label or "").split())
        if not label or len(label) > 40:
            continue
        if not _VERIFICATION_SEND_BTN_RE.search(label):
            continue
        if _VERIFICATION_SEND_EXCLUDE_RE.search(label):
            continue
        send_label = label
        break
    has_phone_input = False
    for el in obs.elements:
        if not el.visible or el.disabled:
            continue
        if el.role in ("button", "link", "file_input"):
            continue
        if el.tag not in ("input", "textarea") and el.role not in ("textbox", "combobox"):
            continue
        if (el.input_type or "").lower() in (
            "hidden",
            "password",
            "checkbox",
            "radio",
            "file",
            "submit",
            "button",
        ):
            continue
        meta = " ".join(filter(None, [el.label, el.name_attr]))
        if _PHONE_INPUT_RE.search(meta):
            has_phone_input = True
            break
    return {
        "can_send": send_label is not None,
        "send_label": send_label,
        "has_phone_input": has_phone_input,
    }


# Open-ended/subjective question hints used only when the deterministic profile map is absent.
_OPEN_QUESTION_HINT = re.compile(
    r"(自我评价|自我介绍|个人优势|优势特长|为什么|为何|申请理由|求职动机|职业规划|"
    r"兴趣爱好|特长|获奖情况|项目经历|实习经历|工作经历|补充说明|其他说明|备注|开放题|"
    r"请描述|请简述|请说明|谈谈|motivation|cover\s*letter|self.?introduction|why\b|describe)",
    re.IGNORECASE,
)


class HybridLangGraphAgent:
    """Compiled LangGraph agent executing deterministic-first + pluggable sanitized LLM planning."""

    def __init__(
        self,
        *,
        store: TaskStore,
        tools: BrowserTools,
        resolver: FixtureValueResolver,
        review_manager: ReviewManager,
        checkpoint_manager: LangGraphCheckpointManager,
        redaction: RedactionGuard,
        config: AppConfig | None = None,
        provider: BasePlannerProvider | None = None,
        field_map: dict[str, tuple[str, str]] | None = None,
        fill_context: ProfileFillContext | None = None,
        available_fact_refs: list[FactRefSummary] | None = None,
        review_button_labels: tuple[str, ...] = ("前往审核", "审核", "预览", "Review", "Preview"),
        next_button_labels: tuple[str, ...] = (
            "下一步",
            "下一页",
            "继续",
            "Next",
            "Continue",
        ),
        on_event_hook: Callable[[str, dict[str, object]], None] | None = None,
        site_experience: SiteExperienceService | None = None,
    ) -> None:
        self._store = store
        self._tools = tools
        self._resolver = resolver
        self._review_manager = review_manager
        self._cp_mgr = checkpoint_manager
        self._redaction = redaction
        self._config = config or AppConfig()
        self._provider = provider
        self._context_builder = ContextBuilder(
            redaction=redaction, max_chars=12_000 if self._config.real_site_pilot else 10_000
        )
        self._field_map = dict(field_map) if field_map is not None else dict(SEMANTIC_FIELD_MAP)
        self._fill_context = fill_context
        self._explicit_fact_refs = list(available_fact_refs) if available_fact_refs is not None else None
        self._review_button_labels = review_button_labels
        self._next_button_labels = next_button_labels
        self._on_event_hook = on_event_hook
        self._site_experience = site_experience

        # Runtime-only in-memory cache of live PageObservation (NEVER serialized into checkpoints.sqlite!)
        self._live_obs: dict[str, PageObservation] = {}
        # Loop guard for safe expand/add-entry buttons (task_id -> normalized labels already clicked)
        self._clicked_safe_controls: dict[str, set[str]] = {}
        self._graph = self._compile_graph()

    def _emit_hook(self, name: str, payload: dict[str, object]) -> None:
        if self._on_event_hook is not None:
            self._on_event_hook(name, payload)

    # --- Local site experience helpers (sanitized structural hints only) ---

    @staticmethod
    def _safe_control_key(el: ObservedElement) -> str:
        return " ".join((el.label or "").split())[:60]

    def _remember_site(
        self,
        origin: str,
        key: str,
        kind: str,
        summary: str,
        payload: dict[str, object] | None = None,
    ) -> None:
        if self._site_experience is None or not origin:
            return
        try:
            self._site_experience.remember(
                origin=origin,
                experience_key=key,
                kind=kind,
                summary=summary,
                payload=payload,
            )
        except Exception:
            pass

    def _site_experience_notes(self, origin: str) -> str:
        if self._site_experience is None or not origin:
            return ""
        try:
            return self._site_experience.format_for_context(origin, limit=8)
        except Exception:
            return ""

    def _profile_has_extra_entry(self, kind: str) -> bool:
        """Whether confirmed profile data contains more than one entry for a section kind."""
        fields_by_kind = {
            "education": {
                "university",
                "major",
                "degree",
                "academic_degree",
                "study_form",
                "graduation_date",
            },
            "family": {"family_relation", "family_name", "family_employer", "family_phone"},
            "work": {"work_experience"},
            "project": {"project_experience"},
            "award": {"award"},
        }.get(kind, set())
        if self._fill_context is not None:
            entities: set[str] = set()
            for field_key, bindings in self._fill_context.entries.items():
                if field_key in fields_by_kind:
                    for binding in bindings:
                        entities.add(binding.entity_key)
            if len(entities) >= 2:
                return True
        second_keys = {
            "education": {"edu_school_2", "edu_major_2"},
            "family": {"family_name_2", "family_phone_2"},
            "work": {"work_experience_2"},
            "project": {"project_experience_2"},
            "award": {"award_2"},
        }.get(kind, set())
        for key, (_field, ref) in self._field_map.items():
            if key in second_keys and ref and self._resolver.has_field(ref):
                return True
        return False

    def _safe_auxiliary_control_plan(
        self, task_id: str, obs: PageObservation
    ) -> ClickToolCall | None:
        """Click safe expand/add-entry controls at most once per label to reveal hidden fields."""
        clicked = self._clicked_safe_controls.setdefault(task_id, set())
        expand = find_expand_control(obs)
        if expand is not None and self._safe_control_key(expand) not in clicked:
            clicked.add(self._safe_control_key(expand))
            return ClickToolCall(
                tool="click",
                arguments=ClickArgs(
                    observation_id=obs.observation_id,
                    element_id=expand.element_id,
                    intent=SafeClickIntent.EXPAND_SECTION,
                ),
                rationale=f"展开更多内容「{(expand.label or '')[:24]}」",
            )
        add_el = find_add_entry_control(obs)
        if add_el is None or self._safe_control_key(add_el) in clicked:
            return None
        kind = section_kind(add_el.label)
        if kind is None or not self._profile_has_extra_entry(kind):
            return None
        clicked.add(self._safe_control_key(add_el))
        return ClickToolCall(
            tool="click",
            arguments=ClickArgs(
                observation_id=obs.observation_id,
                element_id=add_el.element_id,
                intent=SafeClickIntent.ADD_ENTRY,
            ),
            rationale=f"添加更多「{(add_el.label or '')[:24]}」经历条目",
        )

    def _remember_review_experience(self, task: TaskRecord, obs: PageObservation) -> None:
        fields = application_field_elements(obs)
        custom_count = sum(
            1 for el in fields if (el.input_type or "") in ("custom_select", "custom_radio")
        )
        form_label = task.form_type or obs.page_kind.value
        self._remember_site(
            task.allowed_origin,
            f"form_shape:{form_label}",
            "form",
            f"该站点可自动填写并生成审核清单（表单类型 {form_label}，当前页可填写字段 {len(fields)} 个）",
            {
                "form_type": task.form_type,
                "page_kind": obs.page_kind.value,
                "field_count": len(fields),
                "custom_controls": custom_count,
                "step_index": obs.step_index,
                "total_steps": obs.total_steps,
            },
        )

    def _resolve_semantic(self, el: ObservedElement) -> tuple[str, str | None]:
        if el.name_attr and el.name_attr in self._field_map:
            return self._field_map[el.name_attr]
        label = (el.label or "").strip()
        if label in self._field_map:
            return self._field_map[label]
        for key, pair in self._field_map.items():
            if key and key in label:
                return pair
        fallback_key = el.name_attr or el.label or el.element_id
        return fallback_key, None

    def _entry_field_for_element(self, el: ObservedElement, kind: str) -> str | None:
        return entry_field_for(kind, el.name_attr) or entry_field_for(kind, el.label)

    def _entry_occurrence(
        self, obs: PageObservation, el: ObservedElement, kind: str, entry_field: str
    ) -> int:
        occurrence = 0
        for item in obs.elements:
            if item.element_id == el.element_id:
                return occurrence
            if item.disabled or not item.visible or item.role in ("button", "link"):
                continue
            if section_kind(item.section_hint) != kind:
                continue
            if self._entry_field_for_element(item, kind) == entry_field:
                occurrence += 1
        return occurrence

    def _resolve_entry_binding(
        self, obs: PageObservation, el: ObservedElement
    ) -> tuple[str, str] | None:
        if self._fill_context is None or not self._fill_context.entries:
            return None
        kind = section_kind(el.section_hint)
        if kind is not None:
            field_key = self._entry_field_for_element(el, kind)
            if field_key is None:
                return None
            bindings = self._fill_context.entries.get(field_key)
            if not bindings:
                return None
            index = self._entry_occurrence(obs, el, kind, field_key)
            if index < len(bindings):
                binding = bindings[index]
                return binding.unique_key, binding.ref
            return None
        # No section heading in the DOM: repeated known labels (e.g. multiple 学校/专业 rows)
        # map to profile entries in DOM order instead of asking the human for each occurrence.
        base_key, _ = self._resolve_semantic(el)
        bindings = self._fill_context.entries.get(base_key)
        if not bindings:
            return None
        label = (el.label or "").strip()
        if not label:
            return None
        appearance = 0
        total = 0
        for item in obs.elements:
            if item.disabled or not item.visible or item.role in ("button", "link"):
                continue
            if (item.label or "").strip() != label:
                continue
            total += 1
            if item.element_id == el.element_id:
                appearance = total - 1
        if total <= 1:
            return None
        if appearance < len(bindings):
            binding = bindings[appearance]
            return binding.unique_key, binding.ref
        return None

    def _attachment_category_for_element(self, el: ObservedElement) -> str | None:
        for text in (el.label, el.name_attr, el.section_hint):
            category = attachment_category_for(text)
            if category is not None:
                return category
        return None

    def _resolve_attachment_binding(
        self, obs: PageObservation, el: ObservedElement
    ) -> tuple[str, str] | None:
        if self._fill_context is None or not self._fill_context.attachments:
            return None
        category = self._attachment_category_for_element(el)
        if category is None:
            return None
        refs = self._fill_context.attachments.get(category)
        if not refs:
            return None
        occurrence = 0
        for item in obs.elements:
            if item.element_id == el.element_id:
                break
            if item.role != "file_input" or item.disabled:
                continue
            if self._attachment_category_for_element(item) == category:
                occurrence += 1
        if occurrence < len(refs):
            return refs[occurrence]
        return None

    def _semantic_field_key(
        self, obs: PageObservation, el: ObservedElement
    ) -> tuple[str, str | None]:
        if el.role == "file_input":
            field_key, default_ref = self._resolve_semantic(el)
            if default_ref is None:
                binding = self._resolve_attachment_binding(obs, el)
                if binding is not None:
                    return binding
        else:
            binding = self._resolve_entry_binding(obs, el)
            if binding is not None:
                return binding
            field_key, default_ref = self._resolve_semantic(el)
        label = (el.label or "").strip()
        if self._config.real_site_pilot and label:
            count = sum(
                1
                for item in obs.elements
                if item.visible and not item.disabled and (item.label or "").strip() == label
            )
            if count > 1:
                return f"{field_key}#{el.element_id}", None
        return field_key, default_ref

    def _looks_like_open_question(self, el: ObservedElement) -> bool:
        """Heuristic for subjective/optional prompts that AI may draft or ask the human about."""
        label = (el.label or "").strip()
        if not label or el.role != "textbox":
            return False
        return bool(_OPEN_QUESTION_HINT.search(label))

    def _lookup_value_ref(
        self, task_id: str, field_key: str, default_ref: str | None
    ) -> str | None:
        resolved_reqs = self._store.list_human_requests(task_id, status="resolved")
        for req in reversed(resolved_reqs):
            if req.field_key == field_key and req.answer_ref:
                if self._resolver.has_field(req.answer_ref):
                    return req.answer_ref
        if default_ref and self._resolver.has_field(default_ref):
            return default_ref
        if default_ref is None:
            # Reuse profile-scoped memory auto-learned from earlier human answers for the same
            # field key (e.g. an open question or site-specific field answered before).
            live_ref = f"live:{field_key}"
            if self._resolver.has_field(live_ref):
                return live_ref
        return None

    def _build_safe_fact_refs(self, task_id: str) -> list[FactRefSummary]:
        """Assemble sanitized FactRefSummary list for ContextBuilder (ZERO raw private/secret plaintext!)."""
        if self._explicit_fact_refs is not None:
            return list(self._explicit_fact_refs)

        seen_refs: set[str] = set()
        summaries: list[FactRefSummary] = []
        for field_key, ref in self._field_map.values():
            if ref in seen_refs:
                continue
            if field_key == "resume_file":
                try:
                    att = self._resolver.resolve_attachment(ref)
                    seen_refs.add(ref)
                    summaries.append(
                        FactRefSummary(
                            ref=ref,
                            field_key=field_key,
                            label=FIELD_LABELS_ZH.get(field_key, field_key),
                            sensitivity="private",
                            masked_preview=f"attachment:{att.display_name}",
                        )
                    )
                except Exception:
                    pass
                continue
            if self._resolver.has_field(ref):
                field = self._resolver.resolve_field(ref)
                seen_refs.add(ref)
                preview = (
                    "[SENSITIVE_MASKED]"
                    if field.sensitivity.value in ("private", "secret")
                    else self._redaction.sanitize_text(field.value[:40])
                )
                summaries.append(
                    FactRefSummary(
                        ref=ref,
                        field_key=field_key,
                        label=FIELD_LABELS_ZH.get(field_key, field_key),
                        sensitivity=field.sensitivity.value,
                        masked_preview=preview,
                    )
                )
        # Also include task-resolved human answers
        for req in self._store.list_human_requests(task_id, status="resolved"):
            if req.answer_ref and req.answer_ref not in seen_refs and self._resolver.has_field(req.answer_ref):
                field = self._resolver.resolve_field(req.answer_ref)
                seen_refs.add(req.answer_ref)
                preview = (
                    "[SENSITIVE_MASKED]"
                    if field.sensitivity.value in ("private", "secret")
                    else self._redaction.sanitize_text(field.value[:40])
                )
                summaries.append(
                    FactRefSummary(
                        ref=req.answer_ref,
                        field_key=req.field_key,
                        label=req.field_label or FIELD_LABELS_ZH.get(req.field_key, req.field_key),
                        sensitivity=field.sensitivity.value,
                        masked_preview=preview,
                    )
                )
        # Include multi-entry profile bindings (education/family/work/project/award) as safe refs
        # so AI can map unfamiliar labels to the same confirmed entries deterministic fill uses.
        if self._fill_context is not None:
            for entry_field, bindings in self._fill_context.entries.items():
                for binding in bindings:
                    if not binding.ref or binding.ref in seen_refs:
                        continue
                    try:
                        field = self._resolver.resolve_field(binding.ref)
                    except Exception:
                        continue
                    seen_refs.add(binding.ref)
                    preview = (
                        "[SENSITIVE_MASKED]"
                        if field.sensitivity.value in ("private", "secret")
                        else self._redaction.sanitize_text(field.value[:40])
                    )
                    summaries.append(
                        FactRefSummary(
                            ref=binding.ref,
                            field_key=f"{binding.entity_key}.{entry_field}",
                            label=FIELD_LABELS_ZH.get(entry_field, entry_field),
                            sensitivity=field.sensitivity.value,
                            masked_preview=preview,
                        )
                    )
        # Include profile-scoped confirmed memories so AI can map unknown fields to facts the
        # user confirmed previously (only opaque refs + masked previews, never private plaintext).
        list_memory_facts = getattr(self._resolver, "list_confirmed_memory_facts", None)
        if callable(list_memory_facts):
            try:
                for ref, field_key, sensitivity, preview in list_memory_facts():
                    if ref in seen_refs:
                        continue
                    seen_refs.add(ref)
                    summaries.append(
                        FactRefSummary(
                            ref=ref,
                            field_key=field_key,
                            label=FIELD_LABELS_ZH.get(field_key, field_key),
                            sensitivity=sensitivity,
                            masked_preview=self._redaction.sanitize_text(preview),
                        )
                    )
            except Exception:
                pass
        return summaries

    def _find_next_nav_button(
        self, obs: PageObservation
    ) -> tuple[ObservedElement, SafeClickIntent] | None:
        for el in obs.elements:
            if el.role != "button" or el.is_submit_like or el.disabled or not el.visible:
                continue
            if any(lbl in el.label for lbl in self._review_button_labels):
                return el, SafeClickIntent.REVIEW_FORM
            if any(lbl in el.label for lbl in self._next_button_labels):
                return el, SafeClickIntent.NEXT_STEP
        return None

    @staticmethod
    def _field_automation_failed(
        failure_counts: dict[str, int] | None, field_key: str
    ) -> bool:
        if not failure_counts:
            return False
        return any(
            key.startswith((f"fill:{field_key}:", f"select:{field_key}:", f"upload:{field_key}:"))
            for key in failure_counts
        )

    def _deterministic_plan(
        self,
        task_id: str,
        obs: PageObservation,
        field_progress: dict[str, str] | None = None,
        failure_counts: dict[str, int] | None = None,
    ) -> tuple[ActionPlan | None, bool, tuple[str, str] | None]:
        """Attempt deterministic next-action selection.

        Returns (plan_or_None, has_unmapped_unfilled_element, missing_known_required_tuple).
        """
        has_unmapped_unfilled = False
        missing_known_required: tuple[str, str] | None = None

        for el in obs.elements:
            if el.disabled or el.is_submit_like:
                continue
            label = (el.label or "").strip()
            # Hidden Phoenix/Beisen file inputs live inside visible form items.
            if not el.visible and not (el.role == "file_input" and label):
                continue
            if el.role in ("button", "link"):
                continue
            # Site-level search box is not an application field.
            if is_search_like_element(el):
                continue

            # Agreement checkbox
            if el.role == "checkbox":
                if not el.filled and el.required:
                    return (
                        ClickToolCall(
                            tool="click",
                            arguments=ClickArgs(
                                observation_id=obs.observation_id,
                                element_id=el.element_id,
                                intent=SafeClickIntent.TOGGLE_CHECKBOX,
                            ),
                            rationale="勾选必填同意声明复选框",
                        ),
                        False,
                        None,
                    )
                continue

            # Duplicate labels in complex ATS forms (姓名/学历/开始时间/...) must not be
            # auto-filled from a single profile fact; ask the human for each occurrence.
            field_key, default_ref = self._semantic_field_key(obs, el)

            if self._field_automation_failed(failure_counts, field_key):
                # Repeated tool-level failure (e.g. dropdown has no matching option): never
                # overwrite/guess; hand the field to the human instead of failing the task.
                if el.required and missing_known_required is None:
                    missing_known_required = (field_key, label or el.element_id)
                if not self._config.real_site_pilot:
                    has_unmapped_unfilled = True
                continue

            if el.role == "file_input" and el.filled:
                continue

            if el.filled:
                # Already-filled value on page (draft / recovery / restart): read-back verify it
                # against the confirmed fact instead of blindly trusting the page (07_DB §11).
                if default_ref is None:
                    continue
                existing_ref = self._lookup_value_ref(task_id, field_key, default_ref)
                if existing_ref is None:
                    continue
                status = (field_progress or {}).get(field_key)
                if status == "verified":
                    continue
                if status != "failed":
                    return (
                        VerifyFieldToolCall(
                            tool="verify_field",
                            arguments=VerifyFieldArgs(
                                observation_id=obs.observation_id,
                                element_id=el.element_id,
                                value_ref=existing_ref,
                            ),
                            rationale=f"回读比对已填写字段 {field_key}",
                        ),
                        False,
                        None,
                    )
                # Previous read-back verification failed -> fall through and overwrite with fact.

            # File upload control
            if el.role == "file_input":
                if default_ref:
                    return (
                        UploadToolCall(
                            tool="upload",
                            arguments=UploadArgs(
                                observation_id=obs.observation_id,
                                element_id=el.element_id,
                                attachment_ref=default_ref,
                            ),
                            rationale=f"上传授权附件 {field_key}",
                        ),
                        False,
                        None,
                    )
                if self._config.real_site_pilot:
                    # Upload controls without an approved attachment are left for the human.
                    continue
                has_unmapped_unfilled = True
                if el.required and missing_known_required is None:
                    missing_known_required = (field_key, el.label)
                continue

            # Known semantic key in field_map vs. previously supplied task-scoped human answer.
            val_ref: str | None = None
            if default_ref is not None:
                val_ref = self._lookup_value_ref(task_id, field_key, default_ref)
                if val_ref is None:
                    if el.required and missing_known_required is None:
                        missing_known_required = (field_key, label or el.element_id)
                    continue
            else:
                val_ref = self._lookup_value_ref(task_id, field_key, None)
                if val_ref is None:
                    if self._config.real_site_pilot:
                        # Required unknown fields and open-ended questions are delegated to the
                        # configured (cloud) LLM planner for fact mapping / draft suggestions.
                        # Other optional unknown fields stay blank to avoid flooding the inbox.
                        if el.required or self._looks_like_open_question(el):
                            has_unmapped_unfilled = True
                        if el.required and missing_known_required is None:
                            missing_known_required = (field_key, label or el.element_id)
                    else:
                        has_unmapped_unfilled = True
                        if el.required and missing_known_required is None:
                            missing_known_required = (field_key, el.label)
                    continue

            if el.input_type in ("custom_select", "custom_radio"):
                return (
                    FillToolCall(
                        tool="fill",
                        arguments=FillArgs(
                            observation_id=obs.observation_id,
                            element_id=el.element_id,
                            value_ref=val_ref,
                        ),
                        rationale=f"选择自定义控件 {field_key}",
                    ),
                    False,
                    None,
                )

            if el.role == "combobox":
                target_val = self._resolver.resolve_field(val_ref).value
                matched_label = pick_choice_label(target_val, [opt.label for opt in el.options])
                matched = next(
                    (opt for opt in el.options if opt.label == matched_label),
                    None,
                )
                if matched is None:
                    if el.required:
                        # Enumerated required select with a catch-all "其他": when the confirmed
                        # value is not listed (e.g. 2028届 vs 2025届/2026届/其他), "其他" is the
                        # only truthful category instead of ping-ponging the question to the user.
                        generic = next(
                            (
                                opt
                                for opt in el.options
                                if _GENERIC_SELECT_OPTION_RE.match((opt.label or "").strip())
                            ),
                            None,
                        )
                        if generic is not None:
                            return (
                                SelectToolCall(
                                    tool="select",
                                    arguments=SelectArgs(
                                        observation_id=obs.observation_id,
                                        element_id=el.element_id,
                                        option_id=generic.option_id,
                                    ),
                                    rationale=f"选择已知下拉字段 {field_key}（原值不在选项内，选择其他）",
                                ),
                                False,
                                None,
                            )
                    if el.required and missing_known_required is None:
                        missing_known_required = (field_key, label or el.element_id)
                    if self._config.real_site_pilot:
                        # Let AI choose semantically among the observed options (real-site only).
                        has_unmapped_unfilled = True
                    continue
                return (
                    SelectToolCall(
                        tool="select",
                        arguments=SelectArgs(
                            observation_id=obs.observation_id,
                            element_id=el.element_id,
                            option_id=matched.option_id,
                        ),
                        rationale=f"选择已知下拉字段 {field_key}",
                    ),
                    False,
                    None,
                )

            return (
                FillToolCall(
                    tool="fill",
                    arguments=FillArgs(
                        observation_id=obs.observation_id,
                        element_id=el.element_id,
                        value_ref=val_ref,
                    ),
                    rationale=f"填写已知确认字段 {field_key}",
                ),
                False,
                None,
            )

        return None, has_unmapped_unfilled, missing_known_required

    # --- LangGraph Nodes (08_Agent §4) ---

    def _node_initialize(self, state: AgentState) -> dict[str, object]:
        task = self._store.get_task(state["task_id"])
        if hasattr(self._resolver, "bind_context"):
            self._resolver.bind_context(task_id=task.id, job_id=task.job_ref)  # type: ignore[attr-defined]
        if state["navigated"]:
            return {"next_route": "observe"}

        act = self._store.record_action_intent(
            task_id=task.id,
            action_key=f"navigate:{task.apply_url_ref}",
            operation="navigate",
            field_ref=task.apply_url_ref,
        )
        res = self._tools.navigate(NavigateArgs(approved_url_ref=task.apply_url_ref))
        self._store.record_action_outcome(
            act.id,
            status="verified" if res.status == "ok" else ("denied" if res.status == "denied" else "failed"),
            evidence=res.model_dump(),
            observation_id=res.observation_id,
        )
        if res.status != "ok":
            return {
                "last_error_code": res.code,
                "last_tool_status": res.status,
                "last_tool_code": res.code,
                "next_route": "stop_failed",
            }
        return {"navigated": True, "next_route": "observe"}

    def _node_observe(self, state: AgentState) -> dict[str, object]:
        task = self._store.get_task(state["task_id"])
        # Honor cooperative pause/cancel at safe action boundary (07_DB §6)
        if task.control_request == "pause":
            self._store.transition_state(
                task.id,
                expected_revision=task.revision,
                target_state=TaskState.PAUSED,
                clear_lease=True,
            )
            return {"done": True, "next_route": "end"}
        if task.control_request == "cancel":
            self._store.transition_state(
                task.id,
                expected_revision=task.revision,
                target_state=TaskState.CANCELLED,
                clear_lease=True,
            )
            return {"done": True, "next_route": "end"}

        if state["action_budget"] <= 0:
            return {"last_error_code": "ACTION_BUDGET_EXCEEDED", "next_route": "stop_failed"}
        if state["no_progress_count"] >= self._config.max_no_progress_steps:
            return {"last_error_code": "NO_PROGRESS", "next_route": "stop_failed"}

        # Wait briefly if a SPA is re-rendering after navigation or human takeover.
        obs = self._tools.observe_settled(timeout_ms=4000 if not state["navigated"] else 3000)
        self._live_obs[task.id] = obs

        # Record already-uploaded file attachment ref if present on page
        used_att = list(state["used_attachment_refs"])
        for el in obs.elements:
            if el.role == "file_input" and el.filled:
                _, dref = self._semantic_field_key(obs, el)
                if dref and dref not in used_att:
                    used_att.append(dref)

        updates: dict[str, object] = {
            "observation_id": obs.observation_id,
            "page_fingerprint": obs.page_fingerprint,
            "page_kind": obs.page_kind.value,
            "used_attachment_refs": used_att,
            "plan_action_json": None,
            "pending_sms_controls": None,
        }

        if is_landing_or_search_page(obs):
            # Never treat a homepage/search portal as an application form: ask the user to open
            # the real job application page in the visible browser and confirm.
            updates.update(
                {
                    "pending_request_kind": "unsupported_control",
                    "pending_field_key": "portal_open_form",
                    "pending_field_label": "打开职位申请表单页面",
                    "pending_question": (
                        "当前页面看起来是网站首页或职位搜索页，不是职位申请表单。"
                        "请在可见浏览器中打开该职位的申请表单页面，然后点击「我已完成」。"
                    ),
                    "pending_suggestion": None,
                    "pending_interaction": "manual",
                    "pending_sms_controls": None,
                    "next_route": "human",
                }
            )
        elif obs.page_kind in (PageKind.LOGIN, PageKind.CAPTCHA):
            req_k = "captcha" if obs.page_kind == PageKind.CAPTCHA else "login"
            interaction, label, question = detect_takeover_interaction(obs, req_k)
            sms_controls: dict[str, object] | None = None
            if interaction == "sms_code":
                controls = detect_verification_controls(obs)
                raw_label = controls.get("send_label")
                sms_controls = {
                    "can_send": bool(controls.get("can_send")),
                    "send_label": (
                        self._redaction.sanitize_text(str(raw_label))[:40]
                        if raw_label
                        else None
                    ),
                    "has_phone_input": bool(controls.get("has_phone_input")),
                }
            updates.update(
                {
                    "pending_request_kind": req_k,
                    "pending_field_key": f"portal_{req_k}",
                    "pending_field_label": label,
                    "pending_question": question,
                    "pending_suggestion": None,
                    "pending_interaction": interaction,
                    "pending_sms_controls": sms_controls,
                    "next_route": "human",
                }
            )
            self._remember_site(
                task.allowed_origin,
                f"auth:{req_k}",
                "auth",
                (
                    "该站点申请前需要本人登录（助手不会代填账号密码）"
                    if req_k == "login"
                    else "该站点可能触发验证码或安全校验，需要本人完成"
                ),
                {"kind": req_k},
            )
        elif obs.page_kind == PageKind.REVIEW_PAGE:
            updates["next_route"] = "review"
        else:
            updates["next_route"] = "plan"

        assert_state_sanitized(updates, self._redaction)
        return updates

    def _node_plan(self, state: AgentState) -> dict[str, object]:
        updates = self._plan_node_body(state)
        # Validate ALL plan updates (including model-supplied rationale) before LangGraph persists them.
        assert_state_sanitized(updates, self._redaction)
        return updates

    def _human_missing_update(
        self,
        field_key: str,
        field_label: str,
        *,
        question: str | None = None,
        suggestion: str | None = None,
    ) -> dict[str, object]:
        safe_label = self._redaction.sanitize_text(field_label or field_key)[:240]
        safe_question = self._redaction.sanitize_text(question or field_label or field_key)[:300]
        safe_suggestion = (
            self._redaction.sanitize_text(suggestion)[:2000] if suggestion else None
        )
        return {
            "pending_request_kind": "missing_field",
            "pending_field_key": field_key,
            "pending_field_label": safe_label,
            "pending_question": safe_question,
            "pending_suggestion": safe_suggestion,
            "pending_sms_controls": None,
            "next_route": "human",
        }

    def _canonical_ask_field_key(
        self,
        obs: PageObservation,
        plan: AskHumanAction,
        missing_req: tuple[str, str] | None,
    ) -> str:
        """Map model-provided field_key/field_label onto the deterministic semantic key.

        Ensures the human answer can be matched and filled after LangGraph resumes, even if the
        model used the visible label instead of the element name_attr (or invented a key).
        """
        semantic_keys: list[str] = []
        by_alias: dict[str, list[str]] = {}
        for item in obs.elements:
            if item.disabled or item.is_submit_like:
                continue
            key, _ = self._semantic_field_key(obs, item)
            if not key:
                continue
            if key not in semantic_keys:
                semantic_keys.append(key)
            for alias in (item.name_attr, item.label):
                cleaned = (alias or "").strip()
                if not cleaned:
                    continue
                bucket = by_alias.setdefault(cleaned, [])
                if key not in bucket:
                    bucket.append(key)
        raw = (plan.field_key or "").strip()
        if raw in semantic_keys:
            return raw
        label = (plan.field_label or "").strip()
        for candidate in (raw, label):
            if not candidate:
                continue
            matches = by_alias.get(candidate)
            if not matches:
                continue
            if missing_req is not None and missing_req[0] in matches:
                return missing_req[0]
            if len(matches) == 1:
                return matches[0]
        if missing_req is not None:
            return missing_req[0]
        return raw or label or "unknown_field"

    def _llm_option_match_plan(
        self,
        task: TaskRecord,
        obs: PageObservation,
        state: AgentState,
        missing_req: tuple[str, str],
    ) -> tuple[FillToolCall | SelectToolCall | None, str | None]:
        """Ask the model to match a confirmed public fact to one of the page's real options.

        Returns ``(plan_or_none, ask_human_question)``; the question is set when the model
        explicitly asked for a human follow-up instead of choosing an option.
        """
        chooser = getattr(self._provider, "choose_option", None)
        if not callable(chooser):
            return None, None
        field_key, field_label = missing_req
        target_el: ObservedElement | None = None
        default_ref: str | None = None
        for el in obs.elements:
            if el.disabled or el.is_submit_like or not el.visible or el.filled:
                continue
            candidate_key, candidate_ref = self._semantic_field_key(obs, el)
            if candidate_key == field_key:
                target_el = el
                default_ref = candidate_ref
                break
        if target_el is None:
            return None, None
        latest: dict[str, str] | None = None
        for item in reversed(state["recent_results"]):
            if item.get("field_key") == field_key:
                latest = item
                break
        if latest is not None and latest.get("ai_option") == "1":
            # A model-picked option already failed for this field: fall back to the human.
            return None, None
        options: list[str] = []
        failure_message = ""
        if target_el.input_type == "custom_select":
            if latest is None or latest.get("status") != "error":
                return None, None
            options = [
                part.strip()
                for part in str(latest.get("options") or "").split("、")
                if part.strip()
            ]
            failure_message = str(latest.get("message") or "")
        elif target_el.role == "combobox" and target_el.options:
            options = [opt.label for opt in target_el.options if (opt.label or "").strip()]
            failure_message = "用户的确认值不在页面下拉选项中"
        else:
            return None, None
        if not options:
            return None, None
        value_ref = self._lookup_value_ref(task.id, field_key, default_ref)
        if value_ref is None:
            return None, None
        try:
            field = self._resolver.resolve_field(value_ref)
        except Exception:
            return None, None
        if field.sensitivity.value != "public":
            # Never send private/secret values to the model for option matching.
            return None, None
        try:
            decision = chooser(
                field_label=field_label,
                current_value=field.value,
                options=options[:40],
                failure_message=failure_message[:200],
            )
        except (ApplyAgentError, PolicyDeniedError):
            return None, None
        except Exception:
            return None, None
        if not isinstance(decision, dict):
            return None, None
        action = str(decision.get("action") or "").strip().lower()
        if action == "ask_human":
            question = self._redaction.sanitize_text(
                str(decision.get("question") or "")
            ).strip()[:300]
            return None, question or None
        if action != "choose":
            return None, None
        chosen = str(decision.get("option") or "").strip()
        if chosen not in options:
            return None, None
        reason = self._redaction.sanitize_text(str(decision.get("reason") or ""))[:120]
        rationale = f"AI匹配选项：{chosen}" + (f"（{reason}）" if reason else "")
        try:
            self._store.append_event(
                task_id=task.id,
                event_type="action.started",
                payload={
                    "action_key": f"ai_option:{field_key}",
                    "operation": "ai_option",
                    "field_label": self._redaction.sanitize_text(field_label)[:120],
                    "chosen": self._redaction.sanitize_text(chosen)[:80],
                    "reason": reason,
                },
            )
        except Exception:
            pass
        if target_el.input_type == "custom_select":
            return (
                FillToolCall(
                    tool="fill",
                    arguments=FillArgs(
                        observation_id=obs.observation_id,
                        element_id=target_el.element_id,
                        value_ref=value_ref,
                        option_label=chosen,
                    ),
                    rationale=rationale[:240],
                ),
                None,
            )
        matched_option = next(
            (opt for opt in target_el.options if opt.label == chosen), None
        )
        if matched_option is None:
            return None, None
        return (
            SelectToolCall(
                tool="select",
                arguments=SelectArgs(
                    observation_id=obs.observation_id,
                    element_id=target_el.element_id,
                    option_id=matched_option.option_id,
                ),
                rationale=rationale[:240],
            ),
            None,
        )

    def _llm_missing_field_update(
        self,
        task: TaskRecord,
        obs: PageObservation,
        missing_req: tuple[str, str],
        *,
        question_hint: str | None = None,
    ) -> dict[str, object] | None:
        """Let the model draft a friendly follow-up question (and grounded suggestion) for a gap."""
        field_key, field_label = missing_req
        if question_hint:
            return self._human_missing_update(
                field_key, field_label, question=question_hint
            )
        suggester = getattr(self._provider, "suggest_missing_field", None)
        if not callable(suggester):
            return None
        facts: list[str] = []
        try:
            for fact in self._build_safe_fact_refs(task.id):
                preview = fact.masked_preview or ""
                if fact.sensitivity in ("private", "secret"):
                    preview = "[SENSITIVE_MASKED]"
                if fact.label:
                    facts.append(f"{fact.label}：{preview}")
        except Exception:
            facts = []
        try:
            result = suggester(
                field_label=field_label,
                field_key=field_key,
                known_facts=facts[:12],
                page_path=obs.url_path,
            )
        except (ApplyAgentError, PolicyDeniedError):
            return None
        except Exception:
            return None
        if not isinstance(result, dict):
            return None
        question = self._redaction.sanitize_text(str(result.get("question") or ""))[:300]
        if not question:
            return None
        suggestion = self._redaction.sanitize_text(
            str(result.get("suggested_answer") or "")
        )[:2000]
        try:
            self._store.append_event(
                task_id=task.id,
                event_type="action.started",
                payload={
                    "action_key": f"ai_question:{field_key}",
                    "operation": "ai_question",
                    "field_label": self._redaction.sanitize_text(field_label)[:120],
                    "question": question[:160],
                },
            )
        except Exception:
            pass
        return self._human_missing_update(
            field_key,
            field_label,
            question=question,
            suggestion=suggestion or None,
        )

    def _plan_node_body(self, state: AgentState) -> dict[str, object]:
        task = self._store.get_task(state["task_id"])
        obs = self._live_obs[task.id]

        # 1. Deterministic-first planning
        det_plan, has_unmapped, missing_req = self._deterministic_plan(
            task.id, obs, state["field_progress"], state["failure_counts"]
        )
        if det_plan is not None:
            return {
                "plan_action_json": det_plan.model_dump_json(),
                "next_route": "execute",
            }

        # 1a. AI option analysis: when a required select/dropdown has real page options but
        # the confirmed value did not literally match any of them, let the configured model
        # reason about semantic equivalence / category fallback before interrupting the human.
        human_question_hint: str | None = None
        if missing_req is not None and self._provider is not None:
            llm_option_plan, human_question_hint = self._llm_option_match_plan(
                task, obs, state, missing_req
            )
            if llm_option_plan is not None:
                return {
                    "plan_action_json": llm_option_plan.model_dump_json(),
                    "next_route": "execute",
                }

        def _human_update_for_missing(
            fkey: str, flabel: str, *, fallback_question: str | None = None
        ) -> dict[str, object]:
            drafted = self._llm_missing_field_update(
                task,
                obs,
                (fkey, flabel),
                question_hint=human_question_hint,
            )
            if drafted is not None:
                return drafted
            if fallback_question:
                return self._human_missing_update(
                    fkey, flabel, question=fallback_question
                )
            return self._human_missing_update(fkey, flabel)

        # 1b. Safe expand/add-entry controls reveal hidden sections/fields before concluding.
        if missing_req is None:
            aux_plan = self._safe_auxiliary_control_plan(task.id, obs)
            if aux_plan is not None:
                return {
                    "plan_action_json": aux_plan.model_dump_json(),
                    "next_route": "execute",
                }

        # 2. Pluggable sanitized LLM Planner for unmapped/unknown controls and open questions.
        # Deterministic known-field mapping always runs first; the model is only consulted for
        # fields that cannot be resolved from confirmed facts, or when real-site AI mode needs
        # semantic option matching / a subjective answer draft for human review.
        if has_unmapped and self._provider is not None:
            ctx = self._context_builder.build(
                task_id=task.id,
                job_title=task.job_ref,
                allowed_origin=task.allowed_origin,
                observation=obs,
                fact_refs=self._build_safe_fact_refs(task.id),
                recent_results=list(state["recent_results"]),
                site_experience_summary=self._site_experience_notes(task.allowed_origin),
            )
            plan: ActionPlan | None = None
            try:
                plan = self._provider.plan_next_action(ctx)
            except (ApplyAgentError, PolicyDeniedError) as exc:
                if not self._config.real_site_pilot:
                    return {
                        "last_error_code": exc.code,
                        "last_tool_status": "denied" if isinstance(exc, PolicyDeniedError) else "error",
                        "last_tool_code": exc.code,
                        "no_progress_count": state["no_progress_count"] + 1,
                        "next_route": "recover",
                    }
                # Real-site resilience: a model outage/denial must not block deterministic flow.
                if missing_req is not None:
                    fkey, flabel = missing_req
                    return _human_update_for_missing(fkey, flabel)
                plan = None

            if isinstance(plan, AskHumanAction):
                fkey = plan.field_key
                if self._config.real_site_pilot:
                    fkey = self._canonical_ask_field_key(obs, plan, missing_req)
                if missing_req is not None and fkey != missing_req[0]:
                    # A filled field's exact value vs a stated preference mismatch (e.g. a
                    # single-option job location) can distract the model into re-asking an
                    # already-resolved field while another required field is still missing.
                    # Prefer asking about the actually missing field instead.
                    target_filled = any(
                        (not el.disabled)
                        and el.filled
                        and self._semantic_field_key(obs, el)[0] == fkey
                        for el in obs.elements
                    )
                    if target_filled:
                        return _human_update_for_missing(*missing_req)
                label = (plan.field_label or "").strip() or plan.question or fkey
                return {
                    "pending_request_kind": plan.request_kind,
                    "pending_field_key": fkey,
                    "pending_field_label": self._redaction.sanitize_text(label)[:240],
                    "pending_question": self._redaction.sanitize_text(plan.question)[:300],
                    "pending_suggestion": (
                        self._redaction.sanitize_text(plan.suggested_answer)[:2000]
                        if plan.suggested_answer
                        else None
                    ),
                    "next_route": "human",
                }
            if isinstance(plan, StopAction):
                if self._config.real_site_pilot and missing_req is not None:
                    fkey, flabel = missing_req
                    return _human_update_for_missing(fkey, flabel)
                return {
                    "last_error_code": plan.reason_code,
                    "next_route": "stop_failed",
                }
            if isinstance(plan, ReadyForReviewAction):
                # Independent deterministic gate (08_Agent §7 / A02): NEVER trust model's ready_for_review blindly!
                ready_ok, reasons = verify_ready_for_review(obs)
                if not ready_ok:
                    recent = list(state["recent_results"])[-4:]
                    recent.append(
                        {
                            "event": "ready_for_review_rejected",
                            "reason": "; ".join(reasons)[:180],
                        }
                    )
                    if self._config.real_site_pilot and missing_req is not None:
                        fkey, flabel = missing_req
                        update = _human_update_for_missing(
                            fkey,
                            flabel,
                            fallback_question="; ".join(reasons)[:180],
                        )
                        update["recent_results"] = recent
                        return update
                    return {
                        "recent_results": recent,
                        "last_error_code": "PREMATURE_READY_FOR_REVIEW",
                        "last_tool_status": "error",
                        "last_tool_code": "PREMATURE_READY_FOR_REVIEW",
                        "no_progress_count": state["no_progress_count"] + 1,
                        "next_route": "recover",
                    }
                if obs.page_kind == PageKind.MULTI_STEP_FORM or self._config.real_site_pilot:
                    nav = self._find_next_nav_button(obs)
                    if nav is not None:
                        btn_el, btn_intent = nav
                        click_plan = ClickToolCall(
                            tool="click",
                            arguments=ClickArgs(
                                observation_id=obs.observation_id,
                                element_id=btn_el.element_id,
                                intent=btn_intent,
                            ),
                            rationale="多步表单进入下一步或审核页",
                        )
                        return {
                            "plan_action_json": click_plan.model_dump_json(),
                            "next_route": "execute",
                        }
                return {"next_route": "review"}

            if plan is not None:
                # Real-site guard: never let the model skip unresolved required fields by
                # clicking next/review while deterministic planning still reports a gap.
                if (
                    self._config.real_site_pilot
                    and missing_req is not None
                    and isinstance(plan, ClickToolCall)
                    and plan.arguments.intent
                    in (SafeClickIntent.NEXT_STEP, SafeClickIntent.REVIEW_FORM)
                ):
                    fkey, flabel = missing_req
                    return _human_update_for_missing(fkey, flabel)
                # Strictly validated ToolCallAction
                return {
                    "plan_action_json": plan.model_dump_json(),
                    "next_route": "execute",
                }

        # 3. Missing required fact (never guess!) -> model-drafted follow-up -> human interrupt
        if missing_req is not None:
            fkey, flabel = missing_req
            return _human_update_for_missing(fkey, flabel)

        # Never treat an unrecognized/empty page as ready for review.
        if obs.page_kind == PageKind.UNKNOWN and not any(el.visible for el in obs.elements):
            return {
                "last_error_code": "PAGE_NOT_RECOGNIZED",
                "last_tool_status": "error",
                "last_tool_code": "PAGE_NOT_RECOGNIZED",
                "next_route": "stop_failed",
            }

        # 4. All required fields satisfied -> advance multi-step or enter review
        ready_ok, _ = verify_ready_for_review(obs)
        if ready_ok:
            # Real sites don't carry mock page-kind attributes: a visible non-submit
            # 下一步/继续/预览 button is the multi-step progression signal there too.
            if obs.page_kind == PageKind.MULTI_STEP_FORM or self._config.real_site_pilot:
                nav = self._find_next_nav_button(obs)
                if nav is not None:
                    btn_el, btn_intent = nav
                    click_plan = ClickToolCall(
                        tool="click",
                        arguments=ClickArgs(
                            observation_id=obs.observation_id,
                            element_id=btn_el.element_id,
                            intent=btn_intent,
                        ),
                        rationale="多步表单进入下一步或审核页",
                    )
                    return {
                        "plan_action_json": click_plan.model_dump_json(),
                        "next_route": "execute",
                    }
            return {"next_route": "review"}

        return {
            "last_error_code": "NO_PROGRESS",
            "no_progress_count": state["no_progress_count"] + 1,
            "next_route": "recover",
        }

    def _node_execute(self, state: AgentState) -> dict[str, object]:
        task_id = state["task_id"]
        obs = self._live_obs[task_id]
        raw_plan = state["plan_action_json"]
        if not raw_plan:
            return {"last_error_code": "EMPTY_PLAN", "next_route": "recover"}

        plan: ActionPlan = parse_action_plan(raw_plan)
        if isinstance(plan, ObserveToolCall):
            return {"action_budget": state["action_budget"] - 1, "next_route": "observe"}

        # Determine journal metadata (field_progress key MUST match planner's semantic key).
        field_key = "action"
        field_ref: str | None = None
        if isinstance(plan, FillToolCall):
            el = next((e for e in obs.elements if e.element_id == plan.arguments.element_id), None)
            field_key = (
                self._semantic_field_key(obs, el)[0] if el is not None else plan.arguments.element_id
            )
            field_ref = plan.arguments.value_ref
            op = "fill"
        elif isinstance(plan, SelectToolCall):
            el = next((e for e in obs.elements if e.element_id == plan.arguments.element_id), None)
            field_key = (
                self._semantic_field_key(obs, el)[0] if el is not None else plan.arguments.element_id
            )
            op = "select"
        elif isinstance(plan, UploadToolCall):
            el = next((e for e in obs.elements if e.element_id == plan.arguments.element_id), None)
            field_key = (
                self._semantic_field_key(obs, el)[0] if el is not None else plan.arguments.element_id
            )
            field_ref = plan.arguments.attachment_ref
            op = "upload"
        elif isinstance(plan, ClickToolCall):
            field_key = f"{plan.arguments.intent.value}:{plan.arguments.element_id}"
            op = "click"
        elif isinstance(plan, NavigateToolCall):
            field_key = plan.arguments.approved_url_ref
            field_ref = plan.arguments.approved_url_ref
            op = "navigate"
        elif isinstance(plan, VerifyFieldToolCall):
            el = next((e for e in obs.elements if e.element_id == plan.arguments.element_id), None)
            field_key = (
                self._semantic_field_key(obs, el)[0] if el is not None else plan.arguments.element_id
            )
            field_ref = plan.arguments.value_ref
            op = "verify_field"
        else:
            return {"last_error_code": "INVALID_TOOL_PLAN", "next_route": "stop_failed"}

        # Intent-first journal logging (07_DB §4)
        act = self._store.record_action_intent(
            task_id=task_id,
            action_key=f"{op}:{field_key}",
            operation=op,
            observation_id=obs.observation_id,
            page_fingerprint=obs.page_fingerprint,
            field_ref=field_ref,
        )

        if isinstance(plan, FillToolCall):
            res = self._tools.fill(plan.arguments)
        elif isinstance(plan, SelectToolCall):
            res = self._tools.select(plan.arguments)
        elif isinstance(plan, UploadToolCall):
            res = self._tools.upload(plan.arguments)
        elif isinstance(plan, ClickToolCall):
            res = self._tools.click(plan.arguments)
        elif isinstance(plan, NavigateToolCall):
            res = self._tools.navigate(plan.arguments)
        else:
            res = self._tools.verify_field(plan.arguments)

        j_status = "verified" if res.status == "ok" else ("denied" if res.status == "denied" else "failed")
        self._store.record_action_outcome(
            act.id,
            status=j_status,
            evidence=res.model_dump(),
            observation_id=res.observation_id,
        )
        self._emit_hook("after_tool_confirmed", {"task_id": task_id, "op": op, "status": j_status})
        if isinstance(plan, ClickToolCall) and res.status == "ok":
            clicked_el = next(
                (e for e in obs.elements if e.element_id == plan.arguments.element_id),
                None,
            )
            if clicked_el is not None:
                label = " ".join((clicked_el.label or "").split())[:40]
                intent = plan.arguments.intent
                if label and intent in (
                    SafeClickIntent.NEXT_STEP,
                    SafeClickIntent.PREV_STEP,
                    SafeClickIntent.REVIEW_FORM,
                ):
                    desc = {
                        SafeClickIntent.NEXT_STEP: "翻到下一步/下一页",
                        SafeClickIntent.PREV_STEP: "返回上一步",
                        SafeClickIntent.REVIEW_FORM: "进入审核/预览页",
                    }[intent]
                    self._remember_site(
                        obs.origin,
                        f"nav:{intent.value}:{label}",
                        "navigation",
                        f"「{label}」按钮可用于{desc}",
                        {"intent": intent.value, "label": label},
                    )
                elif label and intent in (
                    SafeClickIntent.EXPAND_SECTION,
                    SafeClickIntent.ADD_ENTRY,
                ):
                    desc = (
                        "展开更多内容"
                        if intent == SafeClickIntent.EXPAND_SECTION
                        else "添加经历条目"
                    )
                    self._remember_site(
                        obs.origin,
                        f"control:{intent.value}:{label}",
                        "control",
                        f"「{label}」按钮可用于{desc}",
                        {"intent": intent.value, "label": label},
                    )

        progress = dict(state["field_progress"])
        progress[field_key] = j_status
        used_att = list(state["used_attachment_refs"])
        if isinstance(plan, UploadToolCall) and res.status == "ok":
            if plan.arguments.attachment_ref not in used_att:
                used_att.append(plan.arguments.attachment_ref)

        recent = list(state["recent_results"])[-5:]
        recent_entry: dict[str, str] = {
            "op": op,
            "field_key": field_key,
            "status": res.status,
            "code": res.code,
            "message": self._redaction.sanitize_text(res.safe_message)[:320],
        }
        available_options = parse_available_options(res.safe_message)
        if available_options:
            recent_entry["options"] = self._redaction.sanitize_text(
                "、".join(available_options)
            )[:200]
        if isinstance(plan, FillToolCall) and plan.arguments.option_label:
            recent_entry["option_label"] = self._redaction.sanitize_text(
                plan.arguments.option_label
            )[:80]
        if str(plan.rationale or "").startswith("AI匹配选项"):
            recent_entry["ai_option"] = "1"
        recent.append(recent_entry)

        fcounts = dict(state["failure_counts"])
        if res.status == "ok":
            updates: dict[str, object] = {
                "field_progress": progress,
                "used_attachment_refs": used_att,
                "recent_results": recent,
                "action_budget": state["action_budget"] - 1,
                "no_progress_count": 0,
                "last_tool_status": res.status,
                "last_tool_code": res.code,
                "last_error_code": None,
                "next_route": "observe",
            }
        else:
            fk = f"{op}:{field_key}:{res.code}"
            fcounts[fk] = fcounts.get(fk, 0) + 1
            updates = {
                "field_progress": progress,
                "used_attachment_refs": used_att,
                "recent_results": recent,
                "action_budget": state["action_budget"] - 1,
                "failure_counts": fcounts,
                "last_tool_status": res.status,
                "last_tool_code": res.code,
                "last_error_code": res.code,
                "next_route": "recover",
            }
        assert_state_sanitized(updates, self._redaction)
        return updates

    def _node_recover(self, state: AgentState) -> dict[str, object]:
        code = state["last_tool_code"] or state["last_error_code"] or "UNKNOWN_ERROR"
        if state["last_tool_status"] == "denied":
            return {"last_error_code": code, "next_route": "stop_failed"}

        # Retry STALE_OBSERVATION cleanly via re-observe within budget (08_Agent §10)
        if code == "STALE_OBSERVATION":
            stale_retries = sum(v for k, v in state["failure_counts"].items() if "STALE_OBSERVATION" in k)
            if stale_retries <= self._config.max_same_failure_retries:
                return {"next_route": "observe"}
            return {"last_error_code": code, "next_route": "stop_failed"}

        # Check per-failure retry limit
        max_fail = max(state["failure_counts"].values(), default=0)
        if max_fail > self._config.max_same_failure_retries:
            return {"last_error_code": code, "next_route": "stop_failed"}

        if state["no_progress_count"] >= self._config.max_no_progress_steps:
            return {"last_error_code": code, "next_route": "stop_failed"}

        return {
            "no_progress_count": state["no_progress_count"] + 1,
            "next_route": "observe",
        }

    def _node_human(self, state: AgentState) -> dict[str, object]:
        task = self._store.get_task(state["task_id"])
        req_kind = state["pending_request_kind"] or "missing_field"
        field_key = state["pending_field_key"] or "unknown_field"
        field_label = state["pending_field_label"] or field_key

        interaction = str(state.get("pending_interaction") or "").strip()
        if not interaction:
            interaction = "manual" if req_kind in ("login", "captcha") else "text"
        # Stable business key prevents duplicate human_requests when LangGraph replays this node! (08_Agent §4)
        # Human requests are scoped to the observation:
        # - LangGraph interrupt() replay during Command(resume=...) keeps the same observation_id,
        #   so it reuses the same request and never creates duplicates;
        # - after resuming and re-observing, if the same field still needs a human (e.g. the
        #   answer did not match a dropdown option), a NEW pending request is opened instead of
        #   reusing the already-resolved one, which would silently strand the task in RUNNING.
        if state["observation_id"]:
            request_key = f"{req_kind}:{field_key}:{state['observation_id']}"
        else:
            request_key = f"{req_kind}:{field_key}"
        question = str(state.get("pending_question") or field_label or "").strip()
        suggestion = str(state.get("pending_suggestion") or "").strip()
        question_schema: dict[str, object] = {}
        if question:
            question_schema["question"] = question
        if suggestion:
            question_schema["suggested_answer"] = suggestion
        question_schema["interaction"] = interaction
        raw_sms_controls = state.get("pending_sms_controls")
        if interaction == "sms_code" and isinstance(raw_sms_controls, dict):
            raw_label = raw_sms_controls.get("send_label")
            question_schema["sms_controls"] = {
                "can_send": bool(raw_sms_controls.get("can_send")),
                "send_label": (
                    self._redaction.sanitize_text(str(raw_label))[:40]
                    if raw_label
                    else None
                ),
                "has_phone_input": bool(raw_sms_controls.get("has_phone_input")),
            }
        req = self._store.create_or_get_human_request(
            task_id=task.id,
            request_key=request_key,
            kind=req_kind,
            field_key=field_key,
            field_label=field_label,
            required=True,
            question_schema=question_schema or None,
        )
        # On LangGraph interrupt() replay during Command(resume=...), req is ALREADY 'resolved' —
        # NEVER re-transition the resumed RUNNING task back into WAITING_HUMAN! (08_Agent §4)
        if req.status == "pending" and task.state == TaskState.RUNNING:
            self._store.transition_state(
                task.id,
                expected_revision=task.revision,
                target_state=TaskState.WAITING_HUMAN,
                clear_lease=True,
            )

        # Pause LangGraph execution cleanly via official interrupt(); resumes on Command(resume=...)
        interrupt(
            {
                "request_id": req.id,
                "kind": req_kind,
                "field_key": field_key,
                "field_label": field_label,
            }
        )

        # A fresh human answer supersedes earlier automation failures for this field: clear its
        # failure counters so the deterministic planner retries once with the new value instead
        # of treating the field as permanently failed and asking again in a loop.
        failure_counts = dict(state["failure_counts"])
        for key in list(failure_counts):
            if key.startswith(
                (f"fill:{field_key}:", f"select:{field_key}:", f"upload:{field_key}:")
            ):
                failure_counts.pop(key, None)
        field_progress = dict(state["field_progress"])
        if field_progress.get(field_key) == "failed":
            field_progress.pop(field_key, None)

        # Upon resume, immediately re-observe the live page (08_Agent §4).
        # If the browser context was recreated (restart / browser closed), the page must be
        # navigated again first before re-observing.
        return {
            "pending_request_id": None,
            "pending_field_key": None,
            "pending_field_label": None,
            "pending_request_kind": None,
            "pending_question": None,
            "pending_suggestion": None,
            "pending_interaction": None,
            "pending_sms_controls": None,
            "no_progress_count": 0,
            "failure_counts": failure_counts,
            "field_progress": field_progress,
            "next_route": "initialize" if not state["navigated"] else "observe",
        }

    def _node_review(self, state: AgentState) -> dict[str, object]:
        task = self._store.get_task(state["task_id"])
        obs = self._live_obs[task.id]
        if obs.page_kind != PageKind.REVIEW_PAGE:
            ready_ok, _ = verify_ready_for_review(obs)
            if not ready_ok:
                return {
                    "last_error_code": "INCOMPLETE_FORM_AT_REVIEW",
                    "next_route": "stop_failed",
                }
        snap = self._review_manager.create_snapshot(
            task, obs, attachment_refs=list(state["used_attachment_refs"])
        )
        self._remember_review_experience(task, obs)
        if task.state == TaskState.RUNNING:
            self._store.transition_state(
                task.id,
                expected_revision=task.revision,
                target_state=TaskState.REVIEW,
                clear_lease=True,
            )
        return {
            "review_id": snap.id,
            "review_revision": snap.revision,
            "done": True,
            "next_route": "end",
        }

    def _node_stop_failed(self, state: AgentState) -> dict[str, object]:
        task = self._store.get_task(state["task_id"])
        if task.state == TaskState.RUNNING:
            self._store.transition_state(
                task.id,
                expected_revision=task.revision,
                target_state=TaskState.FAILED,
                error_code=state["last_error_code"] or "AGENT_STOPPED",
                clear_lease=True,
            )
        return {"done": True, "next_route": "end"}

    def _route_selector(self, state: AgentState) -> str:
        nxt = state["next_route"]
        return END if nxt == "end" else nxt

    def _compile_graph(self):
        builder = StateGraph(AgentState)
        builder.add_node("initialize", self._node_initialize)
        builder.add_node("observe", self._node_observe)
        builder.add_node("plan", self._node_plan)
        builder.add_node("execute", self._node_execute)
        builder.add_node("recover", self._node_recover)
        builder.add_node("human", self._node_human)
        builder.add_node("review", self._node_review)
        builder.add_node("stop_failed", self._node_stop_failed)

        builder.set_entry_point("initialize")
        builder.add_conditional_edges(
            "initialize",
            self._route_selector,
            {"observe": "observe", "stop_failed": "stop_failed", END: END},
        )
        builder.add_conditional_edges(
            "observe",
            self._route_selector,
            {
                "plan": "plan",
                "human": "human",
                "review": "review",
                "stop_failed": "stop_failed",
                END: END,
            },
        )
        builder.add_conditional_edges(
            "plan",
            self._route_selector,
            {
                "execute": "execute",
                "human": "human",
                "review": "review",
                "recover": "recover",
                "stop_failed": "stop_failed",
                END: END,
            },
        )
        builder.add_conditional_edges(
            "execute",
            self._route_selector,
            {"observe": "observe", "recover": "recover", "stop_failed": "stop_failed", END: END},
        )
        builder.add_conditional_edges(
            "recover",
            self._route_selector,
            {"observe": "observe", "stop_failed": "stop_failed", END: END},
        )
        builder.add_conditional_edges(
            "human",
            self._route_selector,
            {"observe": "observe", "initialize": "initialize"},
        )
        builder.add_edge("review", END)
        builder.add_edge("stop_failed", END)
        return builder.compile(checkpointer=self._cp_mgr.saver)

    def run_until_review_or_wait(
        self,
        task_id: str,
        *,
        lease_owner: str = "worker-1",
        navigate_on_start: bool = True,
        resume_payload: dict[str, object] | None = None,
    ) -> ExecutionOutcome:
        """Invoke or resume the LangGraph workflow up to review, waiting_human, or terminal state."""
        task = self._store.get_task(task_id)
        if task.state == TaskState.QUEUED:
            task = self._store.claim_task(
                task.id,
                lease_owner=lease_owner,
                expected_revision=task.revision,
            )
        elif task.state != TaskState.RUNNING:
            return ExecutionOutcome(task=task)

        action_budget = (
            max(self._config.max_actions_per_page, 200)
            if self._config.real_site_pilot
            else self._config.max_actions_per_page
        )
        lg_config = {
            "configurable": {"thread_id": task.thread_id},
            "recursion_limit": max(50, action_budget * 6),
        }
        snapshot = self._graph.get_state(lg_config)
        # Only a real persisted interrupt() may be resumed via Command(resume=...).
        # A crashed mid-run checkpoint also has non-empty snapshot.next but NO interrupts;
        # sending Command(resume=...) there would be consumed by interrupt() on replay and
        # silently bypass human-in-the-loop (08_Agent §4). Such runs restart from a fresh state.
        pending_interrupts = (
            tuple(getattr(snapshot, "interrupts", ()) or ()) if snapshot is not None else ()
        )

        if snapshot is not None and pending_interrupts:
            if navigate_on_start:
                # Fresh browser context (restart / browser was closed): mark the page as
                # un-navigated so the resumed human node routes through initialize -> navigate
                # before re-observing (07_DB §11 browser-closed recovery).
                self._graph.update_state(lg_config, {"navigated": False})
            result = self._graph.invoke(
                Command(resume=resume_payload or {"resumed": True}),
                config=lg_config,
            )
        else:
            init_state = initial_agent_state(
                task_id=task.id,
                thread_id=task.thread_id,
                action_budget=action_budget,
                navigated=not navigate_on_start,
            )
            result = self._graph.invoke(init_state, config=lg_config)

        cp_id = self._cp_mgr.get_latest_checkpoint_id(task.thread_id)
        self._store.update_checkpoint_ref(task.id, cp_id)

        final_task = self._store.get_task(task.id)
        latest_rev = (
            self._store.get_latest_review(task.id)
            if final_task.state == TaskState.REVIEW
            else None
        )
        pending_reqs = (
            self._store.list_human_requests(task.id, status="pending")
            if final_task.state == TaskState.WAITING_HUMAN
            else []
        )
        used_att = tuple(result.get("used_attachment_refs", [])) if isinstance(result, dict) else ()
        return ExecutionOutcome(
            task=final_task,
            review_snapshot=latest_rev,
            pending_request_id=pending_reqs[0].id if pending_reqs else None,
            used_attachment_refs=used_att,
        )


def make_langgraph_worker_runner(
    *,
    store: TaskStore,
    resolver: FixtureValueResolver,
    checkpoint_manager: LangGraphCheckpointManager,
    redaction: RedactionGuard,
    config: AppConfig | None = None,
    provider: BasePlannerProvider | None = None,
    provider_resolver: Callable[[], BasePlannerProvider | None] | None = None,
    field_map_provider: Callable[[TaskRecord], dict[str, tuple[str, str]] | None] | None = None,
    fill_context_provider: Callable[[TaskRecord], ProfileFillContext | None] | None = None,
    site_experience: SiteExperienceService | None = None,
    lease_owner: str = "worker-langgraph",
):
    """Build a TaskPoolWorker-compatible RunnerFn backed by HybridLangGraphAgent."""
    # Cache is keyed by live browser context identity: the Worker closes sessions on terminal
    # states and creates a fresh `ctx` on retry, so a stale cached agent must never be reused.
    agents_by_task: dict[str, tuple[object, HybridLangGraphAgent]] = {}

    def _resolve_provider() -> BasePlannerProvider | None:
        if provider_resolver is not None:
            try:
                return provider_resolver()
            except Exception:
                return provider
        return provider

    def _runner(task: TaskRecord, ctx, navigate_on_start: bool) -> ExecutionOutcome:
        cached = agents_by_task.get(task.id)
        if cached is not None and cached[0] is ctx:
            agent = cached[1]
        else:
            fmap = field_map_provider(task) if field_map_provider is not None else None
            fill_context = (
                fill_context_provider(task) if fill_context_provider is not None else None
            )
            agent = HybridLangGraphAgent(
                store=store,
                tools=ctx.tools,
                resolver=resolver,
                review_manager=ctx.review_manager,
                checkpoint_manager=checkpoint_manager,
                redaction=redaction,
                config=config,
                provider=_resolve_provider(),
                field_map=fmap,
                fill_context=fill_context,
                site_experience=site_experience,
            )
            agents_by_task[task.id] = (ctx, agent)
        return agent.run_until_review_or_wait(
            task.id,
            lease_owner=lease_owner,
            navigate_on_start=navigate_on_start,
        )

    return _runner
