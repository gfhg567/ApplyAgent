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

from backend.app.agent.form_blocks import (
    format_stage_linked_hints,
    group_observation_blocks,
)
from backend.app.agent.state import AgentState, assert_state_sanitized, initial_agent_state
from backend.app.browser.page_signals import (
    application_field_elements,
    detect_regional_portal_hint,
    find_add_entry_control,
    find_all_add_entry_controls,
    find_expand_control,
    is_landing_or_search_page,
    is_non_form_page,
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
    SensitivityLevel,
    UploadArgs,
    VerifyFieldArgs,
)
from backend.app.memory.resolver import is_sensitive_field_key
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
from backend.app.tasks.executor import SEMANTIC_FIELD_MAP, ExecutionOutcome, match_semantic_field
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
_NON_EDU_NEIGHBOR_RE = re.compile(
    r"(项目|实习|工作|公司|单位|职位|岗位|职责|经历描述|亲属|家庭成员|获奖|奖项|社团|实践)"
)
_EDU_NEIGHBOR_RE = re.compile(r"(学校|院校|专业|学历|学位|学习形式|培养方式|university|major|degree)", re.IGNORECASE)
_SENSITIVE_ELEMENT_RE = re.compile(
    r"(密码|password|身份证|证件号|id_?number|手机|电话|phone|mobile|银行卡|bank|验证码|captcha|sms_?code)",
    re.IGNORECASE,
)
_DATE_LIKE_LABEL_RE = re.compile(
    r"(时间|日期|年月|出生|毕业时间|入学|入职|离职|获奖时间|发表时间|date|time)",
    re.IGNORECASE,
)
_NON_DATE_PLACEHOLDER_VALUES = frozenset(
    {"无", "没有", "暂无", "无经历", "不适用", "n/a", "na", "none", "null", "-", "--", "无。"}
)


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
        job_context: dict[str, str] | None = None,
        fill_context_refresher: Callable[[TaskRecord], ProfileFillContext | None] | None = None,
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
            redaction=redaction, max_chars=36_000 if self._config.real_site_pilot else 12_000
        )
        self._field_map = dict(field_map) if field_map is not None else dict(SEMANTIC_FIELD_MAP)
        self._fill_context = fill_context
        self._explicit_fact_refs = list(available_fact_refs) if available_fact_refs is not None else None
        self._review_button_labels = review_button_labels
        self._next_button_labels = next_button_labels
        self._on_event_hook = on_event_hook
        self._site_experience = site_experience
        self._job_context: dict[str, str] = dict(job_context or {})
        self._fill_context_refresher = fill_context_refresher

        # Runtime-only in-memory cache of live PageObservation (NEVER serialized into checkpoints.sqlite!)
        self._live_obs: dict[str, PageObservation] = {}
        # Loop guard for safe expand/add-entry buttons (task_id -> normalized labels already clicked)
        self._clicked_safe_controls: dict[str, set[str]] = {}
        # Runtime-only in-memory cache of holistic AI form-field mappings keyed by
        # (task_id, page_fingerprint, resolved_human_sig)
        self._ai_page_plans: dict[tuple[str, str, str], dict[str, dict[str, object]]] = {}
        self._ai_page_queried: set[tuple[str, str, str]] = set()
        self._ai_page_tail_queried: set[tuple[str, str, str]] = set()
        self._page_analysis_cache: dict[tuple[str, str], dict[str, object]] = {}
        # Runtime-only cache of read-only peeked dropdown options (task_id, dom_uid) -> options
        self._peeked_options: dict[tuple[str, str], list[str]] = {}
        self._peeked_attempted: set[tuple[str, str]] = set()
        # Runtime-only pending plain-text fill batch and post-fill observation reuse flag
        self._pending_fill_batch: dict[str, list[tuple[ObservedElement, str, str, str | None]]] = {}
        self._skip_next_observe: dict[str, bool] = {}
        # Runtime-only post-fill AI auditor state (at most 1 audit call per task+page_fingerprint)
        self._ai_page_audited: set[tuple[str, str]] = set()
        self._ai_audit_fixes: dict[tuple[str, str], list[dict[str, object]]] = {}
        self._audit_overridden_uids: set[tuple[str, str]] = set()
        self._removed_empty_blocks: set[tuple[str, str]] = set()
        self._reflected_failed_uids: set[tuple[str, str]] = set()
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

    def _profile_entry_count(self, kind: str) -> int:
        """Return how many distinct confirmed/resume entries exist for a section kind."""
        prefix_by_kind = {
            "education": "edu_",
            "family": "family_",
            "work": "work_",
            "project": "proj_",
            "campus": "campus_",
            "paper": "paper_",
            "award": "award_",
            "language": "lang_",
        }
        pref = prefix_by_kind.get(kind)
        entities: set[str] = set()
        if self._fill_context is not None and pref:
            for bindings in self._fill_context.entries.values():
                for binding in bindings:
                    if binding.entity_key.startswith(pref):
                        entities.add(binding.entity_key)
        count = len(entities)
        if count >= 2:
            return count
        second_keys = {
            "education": {"edu_school_2", "edu_major_2"},
            "family": {"family_name_2", "family_phone_2"},
            "work": {"work_experience_2"},
            "project": {"project_experience_2"},
            "award": {"award_2"},
        }.get(kind, set())
        for key, (_field, ref) in self._field_map.items():
            if key in second_keys and ref and self._resolver.has_field(ref):
                return max(count, 2)
        return count

    def _dom_entry_count(self, obs: PageObservation, kind: str) -> int:
        """Estimate how many repeated blocks are currently visible in the DOM for `kind`."""
        anchor_fields = {
            "education": {"university", "major"},
            "family": {"family_name", "family_relation"},
            "work": {"company", "work_experience"},
            "project": {"project_name", "project_experience"},
            "campus": {"organization", "role", "duty"},
            "paper": {"title", "summary"},
            "award": {"award_name", "competition", "award"},
            "language": {"language", "certificate"},
        }.get(kind, set())
        counts: dict[str, int] = {}
        for el in obs.elements:
            if not el.visible or el.disabled or el.role in ("button", "link"):
                continue
            if section_kind(el.section_hint) != kind:
                continue
            fk = self._entry_field_for_element(el, kind)
            if fk and fk in anchor_fields:
                counts[fk] = counts.get(fk, 0) + 1
        return max(counts.values(), default=0)

    def _infer_add_button_kind(self, obs: PageObservation, btn: ObservedElement) -> str | None:
        kind = section_kind(btn.label) or section_kind(btn.section_hint)
        if kind is not None:
            return kind
        # Fallback: scan backwards in DOM order for nearest form element's section_hint
        pos = next((i for i, e in enumerate(obs.elements) if e.element_id == btn.element_id), -1)
        if pos > 0:
            for idx in range(pos - 1, max(-1, pos - 12), -1):
                prev = obs.elements[idx]
                if prev.section_hint:
                    k = section_kind(prev.section_hint)
                    if k is not None:
                        return k
        return None

    def _safe_auxiliary_control_plan(
        self, task_id: str, obs: PageObservation
    ) -> ClickToolCall | None:
        """Click safe expand/add-entry controls when profile has more entries than DOM rows."""
        # Never blindly click "展开更多" on non-form pages (e.g., job detail pages).
        if not application_field_elements(obs):
            return None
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
        for add_el in find_all_add_entry_controls(obs):
            kind = self._infer_add_button_kind(obs, add_el)
            if kind is None:
                continue
            prof_count = min(self._profile_entry_count(kind), 4)
            if prof_count < 2:
                continue
            dom_count = self._dom_entry_count(obs, kind)
            if dom_count >= prof_count:
                continue
            # Track per-kind + current dom_count so we can add row 2 (and row 3 if needed) without looping!
            click_token = f"add:{kind}:dom={dom_count}"
            if click_token in clicked:
                continue
            clicked.add(click_token)
            return ClickToolCall(
                tool="click",
                arguments=ClickArgs(
                    observation_id=obs.observation_id,
                    element_id=add_el.element_id,
                    intent=SafeClickIntent.ADD_ENTRY,
                ),
                rationale=f"添加第 {dom_count + 1} 段「{kind}」经历条目（档案共 {prof_count} 段）",
            )
        return None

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
        return match_semantic_field(el, self._field_map)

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
            if item.input_type in ("custom_radio", "radio", "checkbox") and kind in (
                "work",
                "project",
                "campus",
                "paper",
                "award",
                "language",
                "family",
            ):
                continue
            if (
                kind in ("work", "project", "award")
                and item.tag == "input"
                and item.input_type not in ("custom_select", "custom_radio")
                and el.tag == "textarea"
            ):
                continue
            if self._entry_field_for_element(item, kind) == entry_field:
                occurrence += 1
        return occurrence

    _EDUCATION_ENTRY_FIELDS = (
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
    )

    def _education_entities(self) -> list[str]:
        """Ordered education entities (edu_1, edu_2, ...) present in the fill context."""
        if self._fill_context is None:
            return []
        keys: set[str] = set()
        for field_key in self._EDUCATION_ENTRY_FIELDS:
            for binding in self._fill_context.entries.get(field_key, []) or []:
                if re.fullmatch(r"edu_\d+", binding.entity_key):
                    keys.add(binding.entity_key)
        return sorted(keys, key=lambda key: int(key.split("_")[1]))

    def _resolve_entry_binding(
        self, obs: PageObservation, el: ObservedElement
    ) -> tuple[str, str] | None:
        if self._fill_context is None or not self._fill_context.entries:
            return None
        kind = section_kind(el.section_hint)
        if kind is not None:
            # Never bind narrative/entry text fields onto boolean radio/checkbox controls
            # (e.g. "是否有项目经历" custom_radio with 是/否).
            if el.input_type in ("custom_radio", "radio", "checkbox") and kind in (
                "work",
                "project",
                "campus",
                "paper",
                "award",
                "language",
                "family",
            ):
                return None
            field_key = self._entry_field_for_element(el, kind)
            if field_key is None:
                return None
            kind_prefix = {
                "education": "edu_",
                "family": "family_",
                "work": "work_",
                "project": "proj_",
                "campus": "campus_",
                "paper": "paper_",
                "award": "award_",
                "language": "lang_",
            }.get(kind, "")
            bindings = [
                b
                for b in (self._fill_context.entries.get(field_key) or [])
                if not kind_prefix or b.entity_key.startswith(kind_prefix)
            ]
            if not bindings and kind == "project" and field_key == "project_name":
                bindings = [
                    b
                    for b in (self._fill_context.entries.get("project_experience") or [])
                    if b.entity_key.startswith("proj_")
                ]
            elif not bindings and kind == "award" and field_key == "award_name":
                bindings = [
                    b
                    for b in (self._fill_context.entries.get("award") or [])
                    if b.entity_key.startswith("award_")
                ]
            if not bindings:
                return None
            # For single-line <input> fields inside narrative sections (e.g. 项目名称 alongside
            # 项目描述 <textarea>), skip multi-line experience blobs so AI extracts the clean title
            # instead of triggering a single-line newline POLICY_DENIED.
            if (
                kind in ("work", "project", "award")
                and el.tag == "input"
                and el.input_type not in ("custom_select", "custom_radio")
            ):
                if any(
                    self._resolver.has_field(b.ref)
                    and ("\n" in self._resolver.resolve_field(b.ref).value or "\r" in self._resolver.resolve_field(b.ref).value)
                    for b in bindings
                ):
                    return None
            index = self._entry_occurrence(obs, el, kind, field_key)
            if kind == "education":
                # Bind by education entity order so missing values on one row (e.g. an
                # in-progress master's end date) never shift the next row's value.
                entities = self._education_entities()
                if index < len(entities):
                    entity_key = entities[index]
                    binding = next((b for b in bindings if b.entity_key == entity_key), None)
                    if binding is not None:
                        return binding.unique_key, binding.ref
                return None
            if index < len(bindings):
                binding = bindings[index]
                return binding.unique_key, binding.ref
            return None
        # No section heading in the DOM: repeated known labels (e.g. multiple 学校/专业 rows)
        # map to profile entries in DOM order instead of asking the human for each occurrence.
        label = (el.label or "").strip()
        if not label:
            return None
        base_key, _ = self._resolve_semantic(el)
        bindings = self._fill_context.entries.get(base_key)
        edu_field = entry_field_for("education", label)
        is_edu_date = edu_field in ("start_date", "graduation_date")
        if is_edu_date:
            bindings = [
                b
                for b in (self._fill_context.entries.get(edu_field or "") or [])
                if b.entity_key.startswith("edu_")
            ]
            if bindings:
                base_key = edu_field or base_key
        if not bindings:
            return None

        def _is_non_edu_context(target: ObservedElement) -> bool:
            visible_fields = [
                it
                for it in obs.elements
                if not it.disabled and it.visible and it.role not in ("button", "link")
            ]
            pos = next(
                (i for i, it in enumerate(visible_fields) if it.element_id == target.element_id),
                -1,
            )
            if pos < 0:
                return False
            # Scan backwards first (the closest preceding section/row labels identify the block)
            for dist in range(1, 5):
                idx = pos - dist
                if idx < 0:
                    break
                meta = f"{visible_fields[idx].label or ''} {visible_fields[idx].name_attr or ''}"
                if _EDU_NEIGHBOR_RE.search(meta):
                    return False
                if _NON_EDU_NEIGHBOR_RE.search(meta):
                    return True
            return False

        if is_edu_date and _is_non_edu_context(el):
            return None

        appearance = 0
        total = 0
        for item in obs.elements:
            if item.disabled or not item.visible or item.role in ("button", "link"):
                continue
            if (item.label or "").strip() != label:
                continue
            if is_edu_date and _is_non_edu_context(item):
                continue
            total += 1
            if item.element_id == el.element_id:
                appearance = total - 1
        if total <= 1:
            return None
        if is_edu_date and base_key in ("start_date", "graduation_date"):
            entities = self._education_entities()
            if appearance < len(entities):
                binding = next(
                    (b for b in bindings if b.entity_key == entities[appearance]), None
                )
                if binding is not None:
                    return binding.unique_key, binding.ref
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

    def _safe_fact_preview(self, field_key: str, value: str, sensitivity: str) -> str:
        if sensitivity in ("private", "secret") or is_sensitive_field_key(field_key):
            return "[SENSITIVE_MASKED]"
        return self._redaction.sanitize_text((value or "")[:240])

    def _resume_full_text(self, *, max_chars: int = 4500) -> str:
        getter = getattr(self._resolver, "resume_full_text", None)
        if not callable(getter):
            return ""
        try:
            raw = str(getter(max_chars=max_chars) or "")
            return self._redaction.sanitize_text(raw)[:max_chars]
        except Exception:
            return ""

    def _build_safe_fact_refs(self, task_id: str) -> list[FactRefSummary]:
        """Assemble sanitized FactRefSummary list for ContextBuilder (ZERO raw private/secret plaintext!)."""
        if self._explicit_fact_refs is not None:
            return list(self._explicit_fact_refs)

        seen_refs: set[str] = set()
        summaries: list[FactRefSummary] = []
        for field_key, ref in self._field_map.values():
            if not ref or ref in seen_refs:
                continue
            if field_key in ("resume_file", "photo") or ref.startswith("vault:attachment:"):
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
                summaries.append(
                    FactRefSummary(
                        ref=ref,
                        field_key=field_key,
                        label=FIELD_LABELS_ZH.get(field_key, field_key),
                        sensitivity=field.sensitivity.value,
                        masked_preview=self._safe_fact_preview(
                            field_key, field.value, field.sensitivity.value
                        ),
                    )
                )
        # Also include task-resolved human answers
        for req in self._store.list_human_requests(task_id, status="resolved"):
            if req.answer_ref and req.answer_ref not in seen_refs and self._resolver.has_field(req.answer_ref):
                field = self._resolver.resolve_field(req.answer_ref)
                seen_refs.add(req.answer_ref)
                summaries.append(
                    FactRefSummary(
                        ref=req.answer_ref,
                        field_key=req.field_key,
                        label=req.field_label or FIELD_LABELS_ZH.get(req.field_key, req.field_key),
                        sensitivity=field.sensitivity.value,
                        masked_preview=self._safe_fact_preview(
                            req.field_key, field.value, field.sensitivity.value
                        ),
                    )
                )
        # Include ALL confirmed profile fields (including skills/projects/awards not in field_map)
        list_profile_facts = getattr(self._resolver, "list_confirmed_profile_facts", None)
        if callable(list_profile_facts):
            try:
                for ref, field_key, sensitivity, preview in list_profile_facts():
                    if ref in seen_refs:
                        continue
                    seen_refs.add(ref)
                    base_key = field_key.split(".")[-1]
                    summaries.append(
                        FactRefSummary(
                            ref=ref,
                            field_key=field_key,
                            label=FIELD_LABELS_ZH.get(base_key, field_key),
                            sensitivity=sensitivity,
                            masked_preview=(
                                "[SENSITIVE_MASKED]"
                                if sensitivity != "public" or is_sensitive_field_key(field_key)
                                else self._redaction.sanitize_text(preview)
                            ),
                        )
                    )
            except Exception:
                pass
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
                    summaries.append(
                        FactRefSummary(
                            ref=binding.ref,
                            field_key=f"{binding.entity_key}.{entry_field}",
                            label=FIELD_LABELS_ZH.get(entry_field, entry_field),
                            sensitivity=field.sensitivity.value,
                            masked_preview=self._safe_fact_preview(
                                entry_field, field.value, field.sensitivity.value
                            ),
                        )
                    )
            for category, att_refs in self._fill_context.attachments.items():
                for unique_key, att_ref in att_refs:
                    if not att_ref or att_ref in seen_refs:
                        continue
                    try:
                        att = self._resolver.resolve_attachment(att_ref)
                        seen_refs.add(att_ref)
                        summaries.append(
                            FactRefSummary(
                                ref=att_ref,
                                field_key=unique_key,
                                label=f"附件({category})",
                                sensitivity="private",
                                masked_preview=f"attachment:{att.display_name}",
                            )
                        )
                    except Exception:
                        continue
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
                            masked_preview=(
                                "[SENSITIVE_MASKED]"
                                if sensitivity != "public" or is_sensitive_field_key(field_key)
                                else self._redaction.sanitize_text(preview)
                            ),
                        )
                    )
            except Exception:
                pass
        # Include resume-grounded public refs (education periods, experiences, skills) so the planner
        # can fill fields directly from the uploaded resume instead of asking the user.
        list_resume_refs = getattr(self._resolver, "list_resume_fact_refs", None)
        if callable(list_resume_refs):
            try:
                for ref, field_key, label, sensitivity, preview in list_resume_refs():
                    if ref in seen_refs:
                        continue
                    seen_refs.add(ref)
                    summaries.append(
                        FactRefSummary(
                            ref=ref,
                            field_key=field_key,
                            label=label,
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
            and not key.endswith(":STALE_OBSERVATION")
            for key in failure_counts
        )

    @staticmethod
    def _is_invalid_date_fill(el: ObservedElement, value: str) -> bool:
        label = (el.label or "").strip()
        if not label or not _DATE_LIKE_LABEL_RE.search(label):
            return False
        norm = (value or "").strip().lower()
        return norm in _NON_DATE_PLACEHOLDER_VALUES

    @staticmethod
    def _attachment_compatible_with_element(el: ObservedElement, att: object) -> bool:
        meta = f"{el.label or ''} {el.name_attr or ''} {el.section_hint or ''}".lower()
        mime = str(getattr(att, "mime", "") or "").lower()
        purpose = str(getattr(att, "purpose", "") or "").lower()
        name = str(getattr(att, "display_name", "") or "").lower()
        is_image = mime.startswith("image/") or "photo" in purpose or name.endswith((".jpg", ".jpeg", ".png", ".webp", ".bmp"))
        is_pdf_resume = mime == "application/pdf" or purpose == "resume"
        wants_photo = any(k in meta for k in ("证件照", "照片", "头像", "photo", "avatar", "寸照"))
        wants_resume = any(k in meta for k in ("简历", "resume", "cv")) and not wants_photo
        if wants_resume and is_image:
            return False
        if wants_photo and is_pdf_resume:
            return False
        return True

    def _fallback_attachment_ref_for_element(self, el: ObservedElement) -> str | None:
        """Resolve a compatible authorized vault attachment when field_map had no explicit ref."""
        fn = getattr(self._resolver, "resolve_default_attachment_ref", None)
        if not callable(fn):
            return None
        meta = f"{el.label or ''} {el.name_attr or ''} {el.section_hint or ''}".lower()
        wants_photo = any(k in meta for k in ("证件照", "照片", "头像", "photo", "avatar", "寸照"))
        wants_resume = any(k in meta for k in ("简历", "resume", "cv")) and not wants_photo
        kind = "photo" if wants_photo else ("resume" if wants_resume else "")
        if not kind:
            return None
        ref = fn(kind)
        if not ref:
            return None
        try:
            att = self._resolver.resolve_attachment(ref)
        except Exception:
            return None
        return ref if self._attachment_compatible_with_element(el, att) else None

    def _lookup_learned_option(
        self,
        *,
        origin: str,
        field_label: str,
        source_value: str,
        field_key: str,
    ) -> str | None:
        if self._site_experience is None:
            return None
        lookup = getattr(self._site_experience, "lookup_option_mapping", None)
        if not callable(lookup):
            return None
        try:
            return lookup(
                origin=origin,
                field_label=field_label,
                source_value=source_value,
                field_key=field_key,
            )
        except Exception:
            return None

    def _stage_link_hints(self) -> list[str]:
        profile = getattr(self._resolver, "_profile", None)
        if profile is None:
            return []
        try:
            return format_stage_linked_hints(profile, redaction=self._redaction)
        except Exception:
            return []

    def _profile_negates_section(self, kind: str) -> bool:
        """Return True when the confirmed profile explicitly marks a section as absent ('否')."""
        flag_map = {
            "work": "has_internship",
            "campus": "has_campus_experience",
            "project": "has_project_experience",
            "paper": "has_publications",
            "award": "has_awards",
        }
        flag_key = flag_map.get(kind)
        if not flag_key:
            return False
        for cand_ref in (f"live:{flag_key}", f"profile:self:{flag_key}"):
            if not self._resolver.has_field(cand_ref):
                continue
            try:
                val = str(self._resolver.resolve_field(cand_ref).value or "").strip().lower()
                if val in ("否", "无", "没有", "no", "false", "0"):
                    return True
            except Exception:
                pass
        return False

    def _maybe_remove_empty_section_plan(
        self, task: TaskRecord, obs: PageObservation
    ) -> ActionPlan | None:
        """Delete an empty optional section block with required fields when profile says '否'."""
        if not self._config.real_site_pilot:
            return None
        for blk in group_observation_blocks(obs):
            if not blk.section_kind or not blk.remove_buttons:
                continue
            if not blk.is_completely_empty or not blk.required_unfilled:
                continue
            if not self._profile_negates_section(blk.section_kind):
                continue
            rem_btn = blk.remove_buttons[0]
            guard_key = (task.id, rem_btn.dom_uid)
            if guard_key in self._removed_empty_blocks:
                continue
            self._removed_empty_blocks.add(guard_key)
            self._emit_ai_fill_event(
                task.id,
                f"remove_empty:{blk.section_kind}",
                blk.section_label,
                f"档案标注无{blk.section_label}，自动删除空白必填块",
            )
            self._remember_site(
                obs.origin,
                f"empty_section_remove:{blk.section_kind}",
                "section_strategy",
                f"无「{blk.section_label}」时可点击「{rem_btn.label}」移除默认空白块",
                {"section_kind": blk.section_kind, "button": rem_btn.label},
            )
            return ClickToolCall(
                tool="click",
                arguments=ClickArgs(
                    observation_id=obs.observation_id,
                    element_id=rem_btn.element_id,
                    intent=SafeClickIntent.REMOVE_ENTRY,
                ),
                rationale=f"档案标注无{blk.section_label}，删除空白必填块",
            )
        return None

    def _reflect_failed_action_plan(
        self,
        task: TaskRecord,
        obs: PageObservation,
        state: AgentState,
    ) -> ActionPlan | None:
        """1-shot failure reflection micro-loop: adapt format/option once before escalating."""
        if not self._config.real_site_pilot:
            return None
        recent = list(state.get("recent_results") or [])
        if not recent:
            return None
        for el in obs.elements:
            if el.disabled or el.is_submit_like or not el.visible or el.filled:
                continue
            if el.role in ("button", "link", "checkbox", "file_input") or is_search_like_element(el):
                continue
            if self._is_sensitive_element(el):
                continue
            guard_key = (task.id, el.dom_uid)
            if guard_key in self._reflected_failed_uids:
                continue
            fkey, default_ref = self._semantic_field_key(obs, el)
            last_fail = next(
                (
                    r
                    for r in reversed(recent)
                    if r.get("field_key") == fkey and r.get("status") not in ("ok", "verified")
                ),
                None,
            )
            if last_fail is None:
                continue
            val_ref = self._lookup_value_ref(task.id, fkey, default_ref) or str(
                last_fail.get("value_ref") or ""
            ).strip()
            if not val_ref or not self._resolver.has_field(val_ref):
                continue
            try:
                resolved_field = self._resolver.resolve_field(val_ref)
            except Exception:
                continue
            if resolved_field.sensitivity.value != "public":
                continue
            attempted = str(resolved_field.value or "").strip()
            if not attempted:
                continue

            self._reflected_failed_uids.add(guard_key)
            label = (el.label or fkey).strip()
            err_msg = str(last_fail.get("message") or "")
            val_err = str(el.validation_error or "")

            # Fast deterministic format adaptation (YYYY-MM-DD -> YYYY-MM, strip cm/kg/万)
            adapted: str | None = None
            adapt_reason = ""
            m_ymd = re.fullmatch(r"(\d{4})-(\d{2})-\d{2}", attempted)
            if m_ymd and _DATE_LIKE_LABEL_RE.search(label):
                adapted = f"{m_ymd.group(1)}-{m_ymd.group(2)}"
                adapt_reason = "调整日期格式为 YYYY-MM 重试"
            else:
                m_unit = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(cm|kg|厘米|公斤|千克|万|万元|元|分)", attempted, re.IGNORECASE)
                if m_unit:
                    adapted = m_unit.group(1)
                    adapt_reason = "去除单位仅保留纯数字重试"

            if adapted and adapted != attempted:
                ref = f"reflect:{task.id}:{el.dom_uid}"
                self._resolver.register_field(
                    ref, adapted, sensitivity=SensitivityLevel.PUBLIC, label=label
                )
                self._emit_ai_fill_event(task.id, fkey, label, adapt_reason)
                return FillToolCall(
                    tool="fill",
                    arguments=FillArgs(
                        observation_id=obs.observation_id,
                        element_id=el.element_id,
                        value_ref=ref,
                    ),
                    rationale=f"失败反思修正：{label}（{adapt_reason}）",
                )

            reflector = getattr(self._provider, "reflect_action_failure", None)
            if not callable(reflector):
                continue
            opts = [o.label for o in el.options[:25]] or list(
                self._peeked_options.get((task.id, el.dom_uid)) or ()
            )[:25]
            try:
                res = reflector(
                    field_label=label,
                    section_hint=el.section_hint or "",
                    attempted_value=attempted[:120],
                    error_message=err_msg[:180],
                    validation_error=val_err[:140],
                    available_options=opts or None,
                )
            except Exception:
                res = None
            if not isinstance(res, dict):
                continue
            act = str(res.get("action") or "").lower()
            reason = self._redaction.sanitize_text(str(res.get("reason") or "调整策略重试"))[:100]
            if act == "retry_option":
                opt_lbl = str(res.get("option") or "").strip()
                if opt_lbl and (not opts or opt_lbl in opts):
                    ref = f"reflect:{task.id}:{el.dom_uid}"
                    self._resolver.register_field(
                        ref, opt_lbl, sensitivity=SensitivityLevel.PUBLIC, label=label
                    )
                    self._emit_ai_fill_event(task.id, fkey, label, f"反思重选：{reason}")
                    if el.tag == "select":
                        matched = next((o for o in el.options if o.label == opt_lbl), None)
                        if matched is not None:
                            return SelectToolCall(
                                tool="select",
                                arguments=SelectArgs(
                                    observation_id=obs.observation_id,
                                    element_id=el.element_id,
                                    option_id=matched.option_id,
                                ),
                                rationale=f"AI匹配选项：{opt_lbl}（{reason}）",
                            )
                    return FillToolCall(
                        tool="fill",
                        arguments=FillArgs(
                            observation_id=obs.observation_id,
                            element_id=el.element_id,
                            value_ref=ref,
                            option_label=opt_lbl,
                        ),
                        rationale=f"AI匹配选项：{opt_lbl}（{reason}）",
                    )
            elif act == "retry_value":
                new_val = str(res.get("value") or "").strip()
                if (
                    new_val
                    and new_val != attempted
                    and not self._redaction.find_leaks(new_val)
                    and not self._is_invalid_date_fill(el, new_val)
                ):
                    ref = f"reflect:{task.id}:{el.dom_uid}"
                    self._resolver.register_field(
                        ref, new_val, sensitivity=SensitivityLevel.PUBLIC, label=label
                    )
                    self._emit_ai_fill_event(task.id, fkey, label, f"反思修正：{reason}")
                    return FillToolCall(
                        tool="fill",
                        arguments=FillArgs(
                            observation_id=obs.observation_id,
                            element_id=el.element_id,
                            value_ref=ref,
                        ),
                        rationale=f"失败反思修正：{label}（{reason}）",
                    )
        return None

    def _has_manual_takeover_for(self, task_id: str, field_key: str) -> bool:
        try:
            for req in self._store.list_human_requests(task_id, status="resolved"):
                if req.field_key == field_key and str(req.answer_ref or "").startswith("takeover:"):
                    return True
        except Exception:
            return False
        return False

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

            if (not el.filled or el.validation_error) and self._field_automation_failed(failure_counts, field_key):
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
                # Respect manual takeover or AI-audited corrections so read-back never reverts them.
                if not el.validation_error and (
                    self._has_manual_takeover_for(task_id, field_key)
                    or (task_id, el.dom_uid) in self._audit_overridden_uids
                ):
                    continue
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
                upload_ref = default_ref or self._fallback_attachment_ref_for_element(el)
                if upload_ref:
                    return (
                        UploadToolCall(
                            tool="upload",
                            arguments=UploadArgs(
                                observation_id=obs.observation_id,
                                element_id=el.element_id,
                                attachment_ref=upload_ref,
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

            try:
                resolved_val_check = self._resolver.resolve_field(val_ref).value
            except Exception:
                resolved_val_check = ""
            if self._is_invalid_date_fill(el, resolved_val_check):
                if el.required and missing_known_required is None:
                    missing_known_required = (field_key, label or el.element_id)
                continue

            if el.input_type in ("custom_select", "custom_radio"):
                learned_opt = self._lookup_learned_option(
                    origin=obs.origin,
                    field_label=label,
                    source_value=resolved_val_check,
                    field_key=field_key,
                )
                return (
                    FillToolCall(
                        tool="fill",
                        arguments=FillArgs(
                            observation_id=obs.observation_id,
                            element_id=el.element_id,
                            value_ref=val_ref,
                            option_label=learned_opt,
                        ),
                        rationale=(
                            f"命中站点经验选择 {field_key} -> {learned_opt}"
                            if learned_opt
                            else f"选择自定义控件 {field_key}"
                        ),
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

            if el.tag == "input":
                try:
                    resolved_val = self._resolver.resolve_field(val_ref).value
                except Exception:
                    resolved_val = ""
                if "\n" in resolved_val or "\r" in resolved_val:
                    if el.required and missing_known_required is None:
                        missing_known_required = (field_key, label or el.element_id)
                    if self._config.real_site_pilot:
                        has_unmapped_unfilled = True
                    continue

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

    def _candidate_public_background(self, task_id: str) -> list[str]:
        """Collect sanitized public-only background facts (school/degree/major/year/city) for eligibility analysis."""
        public_keys = {
            "school",
            "university",
            "college",
            "degree",
            "education",
            "major",
            "graduation_year",
            "grad_year",
            "graduation_date",
            "city",
            "preferred_city",
            "work_city",
            "target_city",
            "current_city",
        }
        items: list[str] = []
        seen: set[str] = set()
        try:
            refs = self._build_safe_fact_refs(task_id)
        except Exception:
            refs = []
        for ref in refs:
            if ref.sensitivity != "public":
                continue
            if is_sensitive_field_key(ref.field_key):
                continue
            key_low = (ref.field_key or "").lower()
            if not any(pk in key_low for pk in public_keys):
                continue
            val = (ref.masked_preview or "").strip()
            if not val or val == "[SENSITIVE_MASKED]":
                continue
            line = self._redaction.sanitize_text(f"{ref.label or ref.field_key}：{val}")[:100]
            if line not in seen:
                seen.add(line)
                items.append(line)
        if len(items) < 3:
            excerpt = self._resume_full_text(max_chars=400).strip()
            if excerpt:
                items.append(f"简历摘要：{excerpt[:360]}")
        return items[:10]

    def _emit_page_analysis_event(
        self, task_id: str, *, headline: str, summary: str, warn: bool
    ) -> None:
        try:
            self._store.append_event(
                task_id=task_id,
                event_type="action.verified",
                payload={
                    "operation": "ai_page_analysis",
                    "action_key": "ai_page_analysis:page",
                    "headline": self._redaction.sanitize_text(headline)[:60],
                    "summary": self._redaction.sanitize_text(summary)[:220],
                    "warn": bool(warn),
                    "status": "verified",
                },
            )
        except Exception:
            pass

    def _analyze_page_for_human_handoff(
        self,
        task: TaskRecord,
        obs: PageObservation,
        *,
        default_label: str,
        default_question: str,
    ) -> tuple[str, str]:
        """Use LLM (with deterministic regional-portal fallback) to explain non-form/login/mismatch pages."""
        cache_key = (task.id, obs.page_fingerprint)
        result = self._page_analysis_cache.get(cache_key)
        analyzer = (
            getattr(self._provider, "analyze_page_situation", None)
            if self._provider is not None
            else None
        )
        if result is None and callable(analyzer):
            visible_actions = [
                self._redaction.sanitize_text((el.label or "").strip())[:48]
                for el in obs.elements
                if el.visible and el.role in ("button", "link") and (el.label or "").strip()
            ][:25]
            visible_fields = [
                self._redaction.sanitize_text((el.label or el.name_attr or "").strip())[:48]
                for el in obs.elements
                if el.visible and el.role not in ("button", "link") and (el.label or el.name_attr)
            ][:20]
            try:
                raw_res = analyzer(
                    origin=obs.origin,
                    url_path=obs.url_path,
                    title=obs.title,
                    page_kind=obs.page_kind.value,
                    page_text_excerpt=obs.page_text_excerpt,
                    visible_actions=visible_actions,
                    visible_field_labels=visible_fields,
                    target_job=dict(self._job_context or {}),
                    candidate_background=self._candidate_public_background(task.id),
                )
                if isinstance(raw_res, dict) and raw_res.get("analysis"):
                    result = raw_res
                    self._page_analysis_cache[cache_key] = result
            except Exception:
                result = None

        if isinstance(result, dict):
            headline = self._redaction.sanitize_text(str(result.get("headline") or default_label))[:48]
            analysis = self._redaction.sanitize_text(str(result.get("analysis") or ""))[:360]
            suggested = self._redaction.sanitize_text(str(result.get("suggested_action") or ""))[:180]
            mismatch = (not bool(result.get("eligibility_ok", True))) or str(
                result.get("situation") or ""
            ) in ("eligibility_mismatch", "wrong_portal", "job_unavailable")
            prefix = "⚠️ " if mismatch else ""
            question = f"{prefix}{analysis}"
            if suggested:
                question = f"{question}\n建议：{suggested}"
            self._emit_page_analysis_event(
                task.id,
                headline=headline,
                summary=f"{headline}：{analysis}"[:200],
                warn=mismatch,
            )
            return headline or default_label, question[:500]

        regional_hint = detect_regional_portal_hint(obs)
        if regional_hint:
            headline = f"检测到地方/院校限定平台（{regional_hint[:18]}）"
            question = (
                f"⚠️ 当前页面似乎属于地方或高校专用就业平台（检测到「{regional_hint}」），"
                "通常仅限该省/该校学生使用学号登录，且可能不是目标企业的官方直投网申表单。"
                "如果你不符合该平台身份要求，建议直接取消此任务，改去企业官网/牛客/BOSS投递；"
                "如果符合条件，请在左侧浏览器完成登录并进入具体表单后点击「我已完成」。"
            )
            self._emit_page_analysis_event(
                task.id,
                headline=headline,
                summary=f"{headline}：可能限本省/本校学生登录，请核实是否适用",
                warn=True,
            )
            return headline, question

        return default_label, default_question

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

        # Reuse fresh post-fill observation when available to eliminate redundant full-DOM scans.
        reused_obs = None
        if self._skip_next_observe.pop(task.id, False):
            cand = getattr(self._tools, "current_observation", None)
            if cand is not None and cand.page_kind == PageKind.APPLICATION_FORM:
                reused_obs = cand
        obs = reused_obs if reused_obs is not None else self._tools.observe_settled(
            timeout_ms=4000 if not state["navigated"] else 3000
        )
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
            fallback_label = "打开职位申请表单页面"
            fallback_question = (
                "当前页面看起来是网站首页或职位搜索页，不是职位申请表单。"
                "请在可见浏览器中打开该职位的申请表单页面，然后点击「我已完成」。"
            )
            if self._config.real_site_pilot:
                label, question = self._analyze_page_for_human_handoff(
                    task,
                    obs,
                    default_label=fallback_label,
                    default_question=fallback_question,
                )
            else:
                label, question = fallback_label, fallback_question
            updates.update(
                {
                    "pending_request_kind": "unsupported_control",
                    "pending_field_key": "portal_open_form",
                    "pending_field_label": label,
                    "pending_question": question,
                    "pending_suggestion": None,
                    "pending_interaction": "manual",
                    "pending_sms_controls": None,
                    "next_route": "human",
                }
            )
        elif obs.page_kind in (PageKind.LOGIN, PageKind.CAPTCHA):
            req_k = "captcha" if obs.page_kind == PageKind.CAPTCHA else "login"
            interaction, label, question = detect_takeover_interaction(obs, req_k)
            if req_k == "login" and interaction == "manual" and (
                self._config.real_site_pilot or detect_regional_portal_hint(obs) is not None
            ):
                label, question = self._analyze_page_for_human_handoff(
                    task,
                    obs,
                    default_label=label,
                    default_question=question,
                )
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
        elif (
            self._config.real_site_pilot
            and is_non_form_page(obs)
            and (any(el.visible for el in obs.elements) or bool(obs.page_text_excerpt))
        ):
            # Real-site job detail / redirect / regional portal page with ZERO visible form fields:
            # NEVER mark as "ready_for_review"! Analyze with LLM and ask user how to proceed.
            default_label = "当前是职位详情/非填表页，请先进入网申表单"
            default_question = (
                "当前页面未检测到可填写的简历表单（看起来是职位详情页或平台跳转页），"
                "助手尚未填写任何内容。请在左侧浏览器核对岗位来源与投递入口，"
                "如确认要投递请先点进具体申请表单页再点击「我已完成」；如入口不适用建议直接取消任务。"
            )
            label, question = self._analyze_page_for_human_handoff(
                task,
                obs,
                default_label=default_label,
                default_question=default_question,
            )
            updates.update(
                {
                    "pending_request_kind": "unsupported_control",
                    "pending_field_key": "portal_open_form",
                    "pending_field_label": label,
                    "pending_question": question,
                    "pending_suggestion": None,
                    "pending_interaction": "manual",
                    "pending_sms_controls": None,
                    "next_route": "human",
                }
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
        if target_el.input_type in ("custom_select", "custom_radio"):
            if latest is None or latest.get("status") != "error":
                return None, None
            options = [
                part.strip()
                for part in str(latest.get("options") or "").split("、")
                if part.strip()
            ]
            if not options and target_el.options:
                options = [opt.label for opt in target_el.options if (opt.label or "").strip()]
            failure_message = str(latest.get("message") or "")
        elif target_el.role == "combobox" and target_el.options:
            options = [opt.label for opt in target_el.options if (opt.label or "").strip()]
            failure_message = "用户的确认值不在页面下拉选项中"
        else:
            return None, None
        if not options:
            return None, None
        value_ref = self._lookup_value_ref(task.id, field_key, default_ref)
        if value_ref is None and latest is not None:
            candidate_ref = str(latest.get("value_ref") or "").strip()
            if candidate_ref and self._resolver.has_field(candidate_ref):
                value_ref = candidate_ref
        if value_ref is None:
            return None, None
        try:
            field = self._resolver.resolve_field(value_ref)
        except Exception:
            return None, None
        if field.sensitivity.value != "public":
            # Never send private/secret values to the model for option matching.
            return None, None
        resume_facts: list[str] = []
        get_rf = getattr(self._resolver, "resume_context_facts", None)
        if callable(get_rf):
            try:
                resume_facts = [self._redaction.sanitize_text(str(x))[:180] for x in get_rf(limit=8)]
            except Exception:
                resume_facts = []
        try:
            try:
                decision = chooser(
                    field_label=field_label,
                    current_value=field.value,
                    options=options[:40],
                    failure_message=failure_message[:200],
                    known_facts=resume_facts or None,
                )
            except TypeError:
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
        if target_el.input_type in ("custom_select", "custom_radio"):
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
        # Ground the model in the resume first (education periods, experiences). These are
        # sanitized public facts parsed from the user's own uploaded resume.
        resume_context = getattr(self._resolver, "resume_context_facts", None)
        if callable(resume_context):
            try:
                for line in resume_context(limit=10):
                    safe_line = self._redaction.sanitize_text(str(line))[:240]
                    if safe_line and safe_line not in facts:
                        facts.append(safe_line)
            except Exception:
                pass
        try:
            for fact in self._build_safe_fact_refs(task.id):
                preview = fact.masked_preview or ""
                if fact.sensitivity in ("private", "secret"):
                    preview = "[SENSITIVE_MASKED]"
                if fact.label:
                    line = f"{fact.label}：{preview}"
                    if line not in facts:
                        facts.append(line)
        except Exception:
            pass
        try:
            result = suggester(
                field_label=field_label,
                field_key=field_key,
                known_facts=facts[:24],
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

    @staticmethod
    def _is_sensitive_element(el: ObservedElement) -> bool:
        if (el.input_type or "").lower() == "password":
            return True
        meta = " ".join(filter(None, [el.label, el.name_attr]))
        return bool(_SENSITIVE_ELEMENT_RE.search(meta))

    def _emit_ai_fill_event(self, task_id: str, field_key: str, field_label: str, reason: str) -> None:
        try:
            self._store.append_event(
                task_id=task_id,
                event_type="action.started",
                payload={
                    "action_key": f"ai_fill:{field_key}",
                    "operation": "ai_fill",
                    "field_label": self._redaction.sanitize_text(field_label)[:120],
                    "reason": self._redaction.sanitize_text(reason)[:120],
                },
            )
        except Exception:
            pass

    def _ai_page_mapping_plan(
        self,
        task: TaskRecord,
        obs: PageObservation,
        state: AgentState,
    ) -> tuple[ActionPlan | None, dict[str, object] | None]:
        """Holistically map all unfilled fields on the page via the configured LLM.

        Uses one sanitized model call per (task_id, page_fingerprint), caches decisions by
        ``dom_uid``, executes all grounded fills/selects/uploads first, and only falls back to
        ``ask_human`` for genuinely missing required facts.
        """
        mapper = getattr(self._provider, "map_form_fields", None)
        if not callable(mapper):
            return None, None

        resolved_reqs = self._store.list_human_requests(task.id, status="resolved")
        resolved_sig = ",".join(req.id for req in resolved_reqs[-20:])
        cache_key = (task.id, obs.page_fingerprint, resolved_sig)
        failure_counts = state["failure_counts"]

        # Collect visible form controls in DOM order with block/entry context for stage alignment.
        obs_blocks = group_observation_blocks(obs)
        block_info_by_id: dict[str, tuple[int, str]] = {}
        for blk in obs_blocks:
            hint = blk.summary_hint(self._redaction)
            b_summary = f"{blk.section_label}#{blk.entry_index}" + (f"({hint})" if hint else "")
            for blk_el in (*blk.fields, *blk.file_inputs):
                block_info_by_id[blk_el.element_id] = (blk.entry_index, b_summary[:80])
        compact_elements: list[dict[str, object]] = []
        unfilled_eligible: list[ObservedElement] = []
        el_by_id: dict[str, ObservedElement] = {}
        for el in obs.elements:
            if el.disabled or el.is_submit_like:
                continue
            label = (el.label or "").strip()
            if not el.visible and not (el.role == "file_input" and label):
                continue
            if el.role in ("button", "link", "checkbox") or is_search_like_element(el):
                continue
            el_by_id[el.element_id] = el
            field_key, _ = self._semantic_field_key(obs, el)
            failed = self._field_automation_failed(failure_counts, field_key)
            entry: dict[str, object] = {
                "element_id": el.element_id,
                "label": self._redaction.sanitize_text(label)[:120],
                "role": el.role,
                "required": bool(el.required),
                "filled": bool(el.filled),
            }
            if el.element_id in block_info_by_id:
                e_idx, b_sum = block_info_by_id[el.element_id]
                entry["entry_index"] = e_idx
                entry["block_summary"] = b_sum
            if el.name_attr:
                entry["name_attr"] = self._redaction.sanitize_text(el.name_attr)[:80]
            if el.input_type:
                entry["input_type"] = el.input_type
            if el.section_hint:
                entry["section_hint"] = self._redaction.sanitize_text(el.section_hint)[:60]
            if el.filled and el.masked_preview:
                entry["preview"] = self._redaction.sanitize_text(el.masked_preview)[:80]
            if el.validation_error:
                entry["validation_error"] = self._redaction.sanitize_text(el.validation_error)[:120]
            if not el.filled:
                dom_opts = [
                    self._redaction.sanitize_text(opt.label)[:80]
                    for opt in el.options[:25]
                    if (opt.label or "").strip()
                ]
                peeked = self._peeked_options.get((task.id, el.dom_uid)) or []
                effective_opts = dom_opts or [self._redaction.sanitize_text(x)[:80] for x in peeked[:25]]
                if effective_opts:
                    entry["options"] = effective_opts
            compact_elements.append(entry)
            if not el.filled and not failed:
                unfilled_eligible.append(el)

        if not unfilled_eligible:
            return None, None

        def _collect_user_answers() -> list[dict[str, str]]:
            out: list[dict[str, str]] = []
            for req in resolved_reqs[-12:]:
                ans_ref = str(req.answer_ref or "")
                if not ans_ref or ans_ref.startswith("takeover:") or not self._resolver.has_field(ans_ref):
                    continue
                try:
                    resolved_field = self._resolver.resolve_field(ans_ref)
                except Exception:
                    continue
                if resolved_field.sensitivity.value != "public" or is_sensitive_field_key(req.field_key):
                    continue
                q_text = str((req.question_schema or {}).get("question") or "")
                out.append(
                    {
                        "field": self._redaction.sanitize_text(req.field_label or req.field_key)[:80],
                        "question": self._redaction.sanitize_text(q_text)[:180],
                        "answer": self._redaction.sanitize_text(resolved_field.value)[:600],
                    }
                )
            return out

        def _invoke_mapper(target_elements: list[dict[str, object]]) -> dict[str, dict[str, object]]:
            fact_summaries = self._build_safe_fact_refs(task.id)
            fact_dicts = [
                {
                    "ref": f.ref,
                    "field_key": f.field_key,
                    "label": self._redaction.sanitize_text(f.label),
                    "sensitivity": f.sensitivity,
                    "preview": self._redaction.sanitize_text(f.masked_preview),
                }
                for f in fact_summaries
            ]
            resume_text = self._resume_full_text(max_chars=4500)
            user_answers = _collect_user_answers()
            structured_resume = None
            get_structured = getattr(self._resolver, "structured_resume_json", None)
            if callable(get_structured):
                try:
                    structured_resume = get_structured(self._provider)
                except Exception:
                    structured_resume = None
            job_ctx = dict(self._job_context)
            if obs.title and "page_title" not in job_ctx:
                job_ctx["page_title"] = self._redaction.sanitize_text(obs.title)[:100]
            display_job_title = (
                f"{job_ctx.get('company_name', '')} {job_ctx.get('job_title', '')}".strip()
                or self._redaction.sanitize_text(task.job_ref)[:120]
            )
            kwargs: dict[str, object] = {
                "job_title": display_job_title[:120],
                "page_path": obs.url_path,
                "elements": target_elements,
                "fact_refs": fact_dicts,
                "resume_text": resume_text,
                "recent_results": list(state["recent_results"])[-6:],
            }
            if user_answers:
                kwargs["user_answers"] = user_answers
            if structured_resume:
                kwargs["structured_resume"] = structured_resume
            if job_ctx:
                kwargs["job_context"] = job_ctx
            stage_links = self._stage_link_hints()
            if stage_links:
                kwargs["stage_links"] = stage_links
            try:
                try:
                    raw_decisions = mapper(**kwargs)
                except TypeError:
                    kwargs.pop("stage_links", None)
                    kwargs.pop("structured_resume", None)
                    kwargs.pop("job_context", None)
                    raw_decisions = mapper(**kwargs)
            except PolicyDeniedError:
                if not self._config.real_site_pilot:
                    raise
                raw_decisions = []
            except (ApplyAgentError, Exception):
                raw_decisions = []
            mapped: dict[str, dict[str, object]] = {}
            for dec in raw_decisions or []:
                if not isinstance(dec, dict):
                    continue
                target_el = el_by_id.get(str(dec.get("element_id") or ""))
                if target_el is None:
                    continue
                mapped[target_el.dom_uid] = dec
            return mapped

        if cache_key not in self._ai_page_queried:
            self._ai_page_queried.add(cache_key)
            self._ai_page_plans[cache_key] = _invoke_mapper(compact_elements)

        page_decisions = self._ai_page_plans.get(cache_key) or {}
        # If a very long form omitted some required tail fields from the first response, run one
        # focused follow-up pass for just those undecided elements plus their immediate context.
        undecided_required = [
            el for el in unfilled_eligible if el.required and el.dom_uid not in page_decisions
        ]
        if undecided_required and cache_key not in self._ai_page_tail_queried:
            self._ai_page_tail_queried.add(cache_key)
            undecided_ids = {el.element_id for el in undecided_required}
            tail_elements = [
                entry
                for entry in compact_elements
                if entry["element_id"] in undecided_ids or entry.get("filled")
            ]
            extra = _invoke_mapper(tail_elements[-45:])
            if extra:
                merged = dict(page_decisions)
                merged.update(extra)
                self._ai_page_plans[cache_key] = merged
                page_decisions = merged
        if not page_decisions:
            return None, None

        # Pass 0: Prioritize boolean section-gate radios (是否有实习经历 / 是否有校园经历 ...)
        # so answering "否" collapses irrelevant sections before filling or questioning child fields.
        gate_ordered = sorted(
            unfilled_eligible,
            key=lambda item: (
                0
                if item.input_type == "custom_radio"
                and re.search(r"^(是否|有无)", (item.label or "").strip())
                else 1
            ),
        )

        # Pass 1a: Collect ready plain <input>/<textarea> AI fills for fast batch execution (real-site).
        if self._config.real_site_pilot and callable(getattr(self._tools, "fill_batch", None)):
            first_gate = next(
                (
                    el
                    for el in gate_ordered
                    if el.input_type == "custom_radio"
                    and re.search(r"^(是否|有无)", (el.label or "").strip())
                    and (page_decisions.get(el.dom_uid) or {}).get("action") in ("use_option", "fill_value", "use_ref")
                ),
                None,
            )
            if first_gate is None:
                plain_batch: list[tuple[ObservedElement, str, str, str | None]] = []
                for el in gate_ordered:
                    if el.tag not in ("input", "textarea") or el.role == "file_input":
                        continue
                    if el.input_type in ("custom_select", "custom_radio", "checkbox", "radio", "file"):
                        continue
                    dec = page_decisions.get(el.dom_uid)
                    if not dec:
                        continue
                    action = str(dec.get("action") or "").lower()
                    field_key, _ = self._semantic_field_key(obs, el)
                    label = (el.label or field_key).strip()
                    reason = self._redaction.sanitize_text(str(dec.get("reason") or ""))[:120]
                    if action == "use_ref":
                        ref = str(dec.get("value_ref") or "").strip()
                        if not ref or not self._resolver.has_field(ref):
                            continue
                        try:
                            val = self._resolver.resolve_field(ref).value
                        except Exception:
                            continue
                        if el.tag == "input" and ("\n" in val or "\r" in val):
                            continue
                        plain_batch.append((el, field_key, ref, reason or "匹配已确认资料"))
                    elif action == "fill_value":
                        raw_val = str(dec.get("value") or "").strip()
                        evidence = str(dec.get("evidence") or "").strip()
                        if not raw_val or not evidence:
                            continue
                        if self._is_sensitive_element(el) or self._redaction.find_leaks(raw_val):
                            continue
                        if self._is_invalid_date_fill(el, raw_val):
                            continue
                        if el.tag == "input":
                            raw_val = " ".join(raw_val.splitlines()).strip()
                            if not raw_val:
                                continue
                        ai_ref = f"ai:{task.id}:{el.dom_uid}"
                        self._resolver.register_field(
                            ai_ref,
                            raw_val,
                            sensitivity=SensitivityLevel.PUBLIC,
                            label=label,
                        )
                        plain_batch.append((el, field_key, ai_ref, reason or "从简历/资料提取"))
                if len(plain_batch) >= 2:
                    self._pending_fill_batch[task.id] = plain_batch
                    return "__BATCH_FILL__", None  # type: ignore[return-value]

        # Pass 1: Execute all grounded fill/select/upload actions BEFORE interrupting for ask_human.
        for el in gate_ordered:
            dec = page_decisions.get(el.dom_uid)
            if not dec:
                continue
            action = str(dec.get("action") or "").lower()
            if action in ("skip", "ask_human"):
                continue
            field_key, _ = self._semantic_field_key(obs, el)
            label = (el.label or field_key).strip()
            reason = self._redaction.sanitize_text(str(dec.get("reason") or ""))[:120]

            if action == "use_ref":
                ref = str(dec.get("value_ref") or "").strip()
                if not ref:
                    continue
                if el.role == "file_input":
                    try:
                        att = self._resolver.resolve_attachment(ref)
                    except Exception:
                        continue
                    if not self._attachment_compatible_with_element(el, att):
                        continue
                    self._emit_ai_fill_event(task.id, field_key, label, reason or "匹配已上传附件")
                    return (
                        UploadToolCall(
                            tool="upload",
                            arguments=UploadArgs(
                                observation_id=obs.observation_id,
                                element_id=el.element_id,
                                attachment_ref=ref,
                            ),
                            rationale=f"AI匹配附件：{label}" + (f"（{reason}）" if reason else ""),
                        ),
                        None,
                    )
                if not self._resolver.has_field(ref):
                    continue
                if el.tag == "select":
                    target_val = self._resolver.resolve_field(ref).value
                    matched_label = pick_choice_label(target_val, [o.label for o in el.options])
                    matched = next((o for o in el.options if o.label == matched_label), None)
                    if matched is None and el.required:
                        matched = next(
                            (o for o in el.options if _GENERIC_SELECT_OPTION_RE.match((o.label or "").strip())),
                            None,
                        )
                    if matched is None:
                        continue
                    self._emit_ai_fill_event(task.id, field_key, label, reason or "匹配已确认资料")
                    return (
                        SelectToolCall(
                            tool="select",
                            arguments=SelectArgs(
                                observation_id=obs.observation_id,
                                element_id=el.element_id,
                                option_id=matched.option_id,
                            ),
                            rationale=f"AI匹配字段：{label}" + (f"（{reason}）" if reason else ""),
                        ),
                        None,
                    )
                self._emit_ai_fill_event(task.id, field_key, label, reason or "匹配已确认资料")
                return (
                    FillToolCall(
                        tool="fill",
                        arguments=FillArgs(
                            observation_id=obs.observation_id,
                            element_id=el.element_id,
                            value_ref=ref,
                        ),
                        rationale=f"AI匹配字段：{label}" + (f"（{reason}）" if reason else ""),
                    ),
                    None,
                )

            if action == "use_option":
                option = str(dec.get("option") or "").strip()
                dom_opt_labels = [o.label for o in el.options if (o.label or "").strip()]
                peeked_opt_labels = list(self._peeked_options.get((task.id, el.dom_uid)) or ())
                available_opt_labels = dom_opt_labels or peeked_opt_labels
                if not option or option not in available_opt_labels:
                    continue
                matched_opt = next((o for o in el.options if o.label == option), None)
                if el.tag == "select":
                    if matched_opt is None:
                        continue
                    self._emit_ai_fill_event(task.id, field_key, label, reason or f"选择 {option}")
                    return (
                        SelectToolCall(
                            tool="select",
                            arguments=SelectArgs(
                                observation_id=obs.observation_id,
                                element_id=el.element_id,
                                option_id=matched_opt.option_id,
                            ),
                            rationale=f"AI匹配选项：{option}" + (f"（{reason}）" if reason else ""),
                        ),
                        None,
                    )
                if el.input_type in ("custom_select", "custom_radio"):
                    ai_ref = f"ai:{task.id}:{el.dom_uid}"
                    self._resolver.register_field(
                        ai_ref,
                        option,
                        sensitivity=SensitivityLevel.PUBLIC,
                        label=label,
                    )
                    self._emit_ai_fill_event(task.id, field_key, label, reason or f"选择 {option}")
                    return (
                        FillToolCall(
                            tool="fill",
                            arguments=FillArgs(
                                observation_id=obs.observation_id,
                                element_id=el.element_id,
                                value_ref=ai_ref,
                                option_label=option,
                            ),
                            rationale=f"AI匹配选项：{option}" + (f"（{reason}）" if reason else ""),
                        ),
                        None,
                    )

            if action == "fill_value":
                raw_val = str(dec.get("value") or "").strip()
                evidence = str(dec.get("evidence") or "").strip()
                if not raw_val or not evidence:
                    continue
                if el.role == "file_input" or self._is_sensitive_element(el):
                    continue
                if self._redaction.find_leaks(raw_val):
                    continue
                if self._is_invalid_date_fill(el, raw_val):
                    continue
                if el.tag == "input":
                    raw_val = " ".join(raw_val.splitlines()).strip()
                    if not raw_val:
                        continue
                if el.tag == "select":
                    matched_label = pick_choice_label(raw_val, [o.label for o in el.options])
                    matched = next((o for o in el.options if o.label == matched_label), None)
                    if matched is None and el.required:
                        matched = next(
                            (o for o in el.options if _GENERIC_SELECT_OPTION_RE.match((o.label or "").strip())),
                            None,
                        )
                    if matched is None:
                        continue
                    self._emit_ai_fill_event(task.id, field_key, label, reason or "从简历/资料提取")
                    return (
                        SelectToolCall(
                            tool="select",
                            arguments=SelectArgs(
                                observation_id=obs.observation_id,
                                element_id=el.element_id,
                                option_id=matched.option_id,
                            ),
                            rationale=f"AI提取并选择：{label}" + (f"（{reason}）" if reason else ""),
                        ),
                        None,
                    )
                ai_ref = f"ai:{task.id}:{el.dom_uid}"
                self._resolver.register_field(
                    ai_ref,
                    raw_val,
                    sensitivity=SensitivityLevel.PUBLIC,
                    label=label,
                )
                self._emit_ai_fill_event(task.id, field_key, label, reason or "从简历/资料提取")
                return (
                    FillToolCall(
                        tool="fill",
                        arguments=FillArgs(
                            observation_id=obs.observation_id,
                            element_id=el.element_id,
                            value_ref=ai_ref,
                        ),
                        rationale=f"AI提取填写：{label}" + (f"（{reason}）" if reason else ""),
                    ),
                    None,
                )

        # Pass 2: Return AI-drafted ask_human only for genuinely missing REQUIRED fields.
        for el in unfilled_eligible:
            if not el.required:
                continue
            dec = page_decisions.get(el.dom_uid)
            if not dec or str(dec.get("action") or "").lower() != "ask_human":
                continue
            field_key, _ = self._semantic_field_key(obs, el)
            label = (el.label or field_key).strip()
            question = str(dec.get("question") or "").strip()
            suggestion = str(dec.get("suggested_answer") or "").strip()
            if question:
                return None, self._human_missing_update(
                    field_key,
                    label,
                    question=question,
                    suggestion=suggestion or None,
                )

        return None, None

    _SECTION_CLUSTER_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
        (
            "校园经历/学生工作",
            re.compile(r"(组织层级|担任职务|在校职务|校内职务|学生工作|学生干部|社团|工作职责|主要成果|校园经历|校内经历)", re.IGNORECASE),
        ),
        (
            "实习/工作经历",
            re.compile(r"(单位名称|公司名称|实习单位|实习内容|工作内容|实习职位|所在部门)", re.IGNORECASE),
        ),
        (
            "项目经历",
            re.compile(r"(项目名称|项目角色|项目描述|项目职责|项目成果)", re.IGNORECASE),
        ),
        (
            "获奖经历",
            re.compile(r"(获奖时间|奖项类型|奖项级别|奖项等级|奖项名称|竞赛名称|获奖经历)", re.IGNORECASE),
        ),
        (
            "语言能力",
            re.compile(r"(语言类型|语种|掌握程度|听说|读写|证书类型|外语水平|英语等级)", re.IGNORECASE),
        ),
        (
            "教育经历",
            re.compile(r"(学校名称|毕业院校|专业名称|学历|学位|学习形式|成绩排名|GPA)", re.IGNORECASE),
        ),
    )

    def _infer_missing_section_name(self, el: ObservedElement) -> str | None:
        hint = (el.section_hint or "").strip()
        if (
            hint
            and len(hint) <= 20
            and not re.search(r"^(是否|有无|请填写|请选择)", hint)
            and hint not in ("个人信息", "基本信息", "求职意向", "其他信息")
        ):
            return hint
        label = (el.label or "").strip()
        for cluster_name, pattern in self._SECTION_CLUSTER_RULES:
            if pattern.search(label):
                return cluster_name
        return None

    _SKIP_PEEK_LABEL_RE = re.compile(
        r"(时间|日期|年月|出生|户口|籍贯|出生地|意向.*地点|工作地点|城市|地区|省|市|地址)",
        re.IGNORECASE,
    )

    def _collect_deterministic_plain_fills(
        self,
        task_id: str,
        obs: PageObservation,
        field_progress: dict[str, str] | None,
        failure_counts: dict[str, int] | None,
    ) -> list[tuple[ObservedElement, str, str, str | None]]:
        """Collect all ready deterministic plain <input>/<textarea> fills for fast batch execution."""
        ready: list[tuple[ObservedElement, str, str, str | None]] = []
        seen_uids: set[str] = set()
        for el in obs.elements:
            if el.disabled or el.is_submit_like or not el.visible or el.filled:
                continue
            if el.tag not in ("input", "textarea") or el.role in ("button", "link", "checkbox", "radio", "file_input", "combobox"):
                continue
            if el.input_type in ("custom_select", "custom_radio", "checkbox", "radio", "file"):
                continue
            if is_search_like_element(el) or el.dom_uid in seen_uids:
                continue
            field_key, default_ref = self._semantic_field_key(obs, el)
            if self._field_automation_failed(failure_counts, field_key):
                continue
            val_ref = self._lookup_value_ref(task_id, field_key, default_ref)
            if val_ref is None:
                continue
            try:
                val = self._resolver.resolve_field(val_ref).value
            except Exception:
                continue
            if el.tag == "input" and ("\n" in val or "\r" in val):
                continue
            if self._is_invalid_date_fill(el, val):
                continue
            seen_uids.add(el.dom_uid)
            ready.append((el, field_key, val_ref, None))
        return ready

    def _peek_unopened_required_dropdowns(
        self, task: TaskRecord, obs: PageObservation, state: AgentState
    ) -> bool:
        """Read-only option peek for up to 8 unopened required custom_select dropdowns."""
        peeker = getattr(self._tools, "peek_custom_select_options", None)
        if not callable(peeker):
            return False
        failure_counts = state["failure_counts"]
        discovered_any = False
        peeked_now = 0
        for el in obs.elements:
            if peeked_now >= 8:
                break
            if el.disabled or el.is_submit_like or not el.visible or el.filled or not el.required:
                continue
            if el.input_type != "custom_select" or el.options:
                continue
            label = (el.label or "").strip()
            if not label or self._SKIP_PEEK_LABEL_RE.search(label):
                continue
            key = (task.id, el.dom_uid)
            if key in self._peeked_attempted:
                continue
            fkey, _ = self._semantic_field_key(obs, el)
            if self._field_automation_failed(failure_counts, fkey):
                continue
            self._peeked_attempted.add(key)
            peeked_now += 1
            try:
                opts = peeker(obs.observation_id, el.element_id)
            except Exception:
                opts = []
            if opts:
                self._peeked_options[key] = list(opts)[:25]
                discovered_any = True
        return discovered_any

    def _format_missing_label_with_options(
        self, task_id: str, el: ObservedElement, label: str
    ) -> str:
        opts = [o.label for o in el.options if (o.label or "").strip()] or list(
            self._peeked_options.get((task_id, el.dom_uid)) or ()
        )
        if opts:
            preview = "/".join(opts[:6]) + ("等" if len(opts) > 6 else "")
            return f"{label}（可选：{preview}）"
        return label

    def _batch_section_human_update(
        self,
        task: TaskRecord,
        obs: PageObservation,
        state: AgentState,
        target_field_key: str,
    ) -> dict[str, object] | None:
        """Consolidate ALL remaining missing required fields on the page into ONE summary prompt.

        - If 1 section has >=2 missing required fields -> single-section consolidated prompt
          (`section_batch:<section>`).
        - If >=2 sections across the page have missing required fields -> ONE whole-page summary
          prompt (`page_batch:<fp>`) so the user answers everything in one natural-language reply!
        """
        if not self._config.real_site_pilot:
            return None
        if not callable(getattr(self._provider, "map_form_fields", None)):
            return None
        failure_counts = state["failure_counts"]
        groups: dict[str, list[tuple[str, str, ObservedElement]]] = {}
        last_section: str | None = None
        total_missing = 0

        for el in obs.elements:
            if el.disabled or el.is_submit_like or not el.visible:
                continue
            if el.role in ("button", "link", "checkbox", "file_input") or is_search_like_element(el):
                continue
            sec = self._infer_missing_section_name(el)
            if sec is not None:
                last_section = sec
            if el.filled or not el.required:
                continue
            fkey, _ = self._semantic_field_key(obs, el)
            if self._field_automation_failed(failure_counts, fkey):
                continue
            label = (el.label or fkey).strip()
            effective_sec = sec
            if effective_sec is None and label in ("开始时间", "结束时间", "起始时间", "截止时间"):
                effective_sec = last_section
            if not effective_sec:
                raw_hint = (el.section_hint or "").strip()
                effective_sec = (
                    raw_hint
                    if raw_hint and len(raw_hint) <= 16 and not re.search(r"^(是否|有无)", raw_hint)
                    else "其他必填项"
                )
            groups.setdefault(effective_sec, []).append((fkey, label, el))
            total_missing += 1

        if total_missing < 2:
            return None

        resolved = self._store.list_human_requests(task.id, status="resolved")
        resolved_keys = {req.field_key for req in resolved}

        # Case A: All missing required fields belong to ONE section -> crisp single-section prompt.
        if len(groups) == 1:
            only_sec, members = next(iter(groups.items()))
            batch_key = f"section_batch:{only_sec}"
            if batch_key in resolved_keys:
                return None
            formatted: list[str] = []
            for _, lbl, el in members:
                item = self._format_missing_label_with_options(task.id, el, lbl)
                if item not in formatted:
                    formatted.append(item)
            labels_preview = "、".join(formatted[:8])
            question = (
                f"「{only_sec}」还需要补充 {len(members)} 个必填项（{labels_preview}）。"
                f"你可以直接用一句话告诉我这段经历的大致信息，我会自动拆分填进对应栏位；"
                f"如果没有这段经历，直接回复「无」即可。"
            )
            safe_label = self._redaction.sanitize_text(f"{only_sec}（{len(members)}项）")[:120]
            try:
                self._store.append_event(
                    task_id=task.id,
                    event_type="action.started",
                    payload={
                        "action_key": f"ai_question:{batch_key}",
                        "operation": "ai_question",
                        "field_label": safe_label,
                        "question": self._redaction.sanitize_text(question)[:180],
                    },
                )
            except Exception:
                pass
            return self._human_missing_update(
                batch_key,
                safe_label,
                question=question,
                suggestion="无",
            )

        # Case B: Multiple sections across the page have gaps -> ONE whole-page summary card!
        page_batch_key = f"page_batch:{obs.page_fingerprint[:12]}"
        if page_batch_key in resolved_keys:
            return None
        lines: list[str] = []
        for idx, (sec_name, members) in enumerate(groups.items(), start=1):
            formatted_items: list[str] = []
            for _, lbl, el in members:
                item = self._format_missing_label_with_options(task.id, el, lbl)
                if item not in formatted_items:
                    formatted_items.append(item)
            lines.append(f"{idx}. 【{sec_name}】" + "、".join(formatted_items[:6]))
        summary_body = "；".join(lines[:6])
        question = (
            f"本页其余字段已全部自动填完，还剩 {len(groups)} 处（共 {total_missing} 项）需要你确认——"
            f"你可以直接用一段话打包回复，没有某段经历写「无」即可：{summary_body}"
        )
        safe_label = self._redaction.sanitize_text(f"本页待补充（{total_missing}项）")[:120]
        try:
            self._store.append_event(
                task_id=task.id,
                event_type="action.started",
                payload={
                    "action_key": f"ai_question:{page_batch_key}",
                    "operation": "ai_question",
                    "field_label": safe_label,
                    "question": self._redaction.sanitize_text(question)[:180],
                },
            )
        except Exception:
            pass
        return self._human_missing_update(
            page_batch_key,
            safe_label,
            question=question,
            suggestion=None,
        )

    def _failed_widget_human_update(
        self,
        task: TaskRecord,
        obs: PageObservation,
        state: AgentState,
        field_key: str,
        field_label: str,
    ) -> dict[str, object] | None:
        """Distinguish a UI control failure on an ALREADY-KNOWN value from a missing user fact.

        Prevents infinite loops where a broken date/region picker repeatedly asks the user to
        confirm a fact already present in their profile/resume.
        """
        if not self._field_automation_failed(state["failure_counts"], field_key):
            return None
        latest: dict[str, str] | None = None
        for item in reversed(state["recent_results"]):
            if item.get("field_key") == field_key and item.get("status") != "ok":
                latest = item
                break
        target_el = next(
            (
                el
                for el in obs.elements
                if not el.disabled
                and not el.is_submit_like
                and not el.filled
                and self._semantic_field_key(obs, el)[0] == field_key
            ),
            None,
        )
        default_ref = self._semantic_field_key(obs, target_el)[1] if target_el is not None else None
        val_ref = self._lookup_value_ref(task.id, field_key, default_ref)
        if val_ref is None and latest is not None:
            cand_ref = str(latest.get("value_ref") or "").strip()
            if cand_ref and self._resolver.has_field(cand_ref):
                val_ref = cand_ref
        if val_ref is None:
            return None
        try:
            field = self._resolver.resolve_field(val_ref)
        except Exception:
            return None

        safe_label = self._redaction.sanitize_text(field_label or field_key)[:240]
        is_public = (
            field.sensitivity.value == "public" and not is_sensitive_field_key(field_key)
        )
        safe_val = self._redaction.sanitize_text(field.value)[:80] if is_public else ""
        opts = str(latest.get("options") or "").strip() if latest else ""
        if opts:
            # Dropdown/radio had real options that neither rules nor AI could match: ask user to pick.
            if safe_val:
                question = (
                    f"页面「{safe_label}」的可选项为：{opts}，当前资料值「{safe_val}」无法自动匹配，"
                    f"请从上述选项中回复最符合的一项。"
                )
            else:
                question = f"页面「{safe_label}」的可选项为：{opts}，请从上述选项中选择并回复一项。"
            return self._human_missing_update(field_key, safe_label, question=question)

        # Custom widget (e.g. calendar / region cascader / non-standard control) failed even though
        # we ALREADY have the user's value: ask for one-click manual completion in the browser.
        if safe_val:
            question = (
                f"已查到「{safe_label}」的资料值为「{safe_val}」，但页面上的自定义控件未能自动填入。"
                f"请在可见浏览器中手动选择或填写该项，完成后点击「我已完成」。"
            )
        else:
            question = (
                f"已查到「{safe_label}」的资料，但页面上的自定义控件未能自动填入。"
                f"请在可见浏览器中手动填写该项，完成后点击「我已完成」。"
            )
        return {
            "pending_request_kind": "unsupported_control",
            "pending_field_key": field_key,
            "pending_field_label": safe_label,
            "pending_question": self._redaction.sanitize_text(question)[:300],
            "pending_suggestion": None,
            "pending_interaction": "manual",
            "pending_sms_controls": None,
            "next_route": "human",
        }

    def _refresh_fill_context(self, task: TaskRecord) -> None:
        if self._fill_context_refresher is not None:
            try:
                refreshed = self._fill_context_refresher(task)
                if refreshed is not None:
                    self._fill_context = refreshed
            except Exception:
                pass

    def _ai_audit_filled_form_plan(
        self,
        task: TaskRecord,
        obs: PageObservation,
        state: AgentState,
    ) -> ActionPlan | None:
        """Post-fill AI Form Auditor: inspects all filled controls on the page once after
        rules + AI filling finish, fixing unit/format errors, misplacements, or validation issues.
        """
        if not self._config.real_site_pilot:
            return None
        # First verify no required file_input (e.g. 简历附件 / 证件照) was silently missed!
        for f_el in obs.elements:
            if f_el.role != "file_input" or f_el.disabled or f_el.filled or not f_el.required:
                continue
            fkey_f, default_f = self._semantic_field_key(obs, f_el)
            if self._field_automation_failed(state["failure_counts"], fkey_f):
                continue
            att_ref = default_f or self._fallback_attachment_ref_for_element(f_el)
            if att_ref:
                self._emit_ai_fill_event(
                    task.id, fkey_f, (f_el.label or "附件上传").strip(), "复核补传必填附件"
                )
                return UploadToolCall(
                    tool="upload",
                    arguments=UploadArgs(
                        observation_id=obs.observation_id,
                        element_id=f_el.element_id,
                        attachment_ref=att_ref,
                    ),
                    rationale=f"复核补传必填附件：{f_el.label or fkey_f}",
                )

        auditor = getattr(self._provider, "audit_filled_form", None)
        if not callable(auditor):
            return None

        audit_key = (task.id, obs.page_fingerprint)
        obs_blocks = group_observation_blocks(obs)
        block_info_by_id: dict[str, tuple[int, str]] = {}
        for blk in obs_blocks:
            hint = blk.summary_hint(self._redaction)
            b_sum = f"{blk.section_label}#{blk.entry_index}" + (f"({hint})" if hint else "")
            for blk_el in blk.fields:
                block_info_by_id[blk_el.element_id] = (blk.entry_index, b_sum[:80])
        el_by_id: dict[str, ObservedElement] = {}
        compact_elements: list[dict[str, object]] = []
        filled_count = 0
        for el in obs.elements:
            if el.disabled or el.is_submit_like or not el.visible:
                continue
            if el.role in ("button", "link", "checkbox", "file_input") or is_search_like_element(el):
                continue
            el_by_id[el.element_id] = el
            sensitive = self._is_sensitive_element(el)
            preview = "[SENSITIVE_MASKED]" if sensitive else self._redaction.sanitize_text(el.masked_preview or "")[:120]
            if el.filled:
                filled_count += 1
            entry: dict[str, object] = {
                "element_id": el.element_id,
                "label": self._redaction.sanitize_text((el.label or "").strip())[:100],
                "role": el.role,
                "required": bool(el.required),
                "filled": bool(el.filled),
                "preview": preview,
            }
            if el.element_id in block_info_by_id:
                e_idx, b_sum = block_info_by_id[el.element_id]
                entry["entry_index"] = e_idx
                entry["block_summary"] = b_sum
            if el.section_hint:
                entry["section_hint"] = self._redaction.sanitize_text(el.section_hint)[:60]
            if el.input_type:
                entry["input_type"] = el.input_type
            if el.validation_error:
                entry["validation_error"] = self._redaction.sanitize_text(el.validation_error)[:120]
            opts = [
                self._redaction.sanitize_text(o.label)[:60]
                for o in el.options[:25]
                if (o.label or "").strip()
            ] or list(self._peeked_options.get((task.id, el.dom_uid)) or ())[:25]
            if opts:
                entry["options"] = opts
            compact_elements.append(entry)

        if audit_key not in self._ai_page_audited:
            if filled_count < 2:
                return None
            self._ai_page_audited.add(audit_key)
            fact_dicts = [
                {
                    "ref": f.ref,
                    "field_key": f.field_key,
                    "label": self._redaction.sanitize_text(f.label),
                    "sensitivity": f.sensitivity,
                    "preview": self._redaction.sanitize_text(f.masked_preview),
                }
                for f in self._build_safe_fact_refs(task.id)
            ]
            structured_resume = None
            get_structured = getattr(self._resolver, "structured_resume_json", None)
            if callable(get_structured):
                try:
                    structured_resume = get_structured(None)
                except Exception:
                    structured_resume = None
            try:
                fixes = auditor(
                    job_context=dict(self._job_context) or None,
                    page_path=obs.url_path,
                    elements=compact_elements,
                    fact_refs=fact_dicts,
                    structured_resume=structured_resume,
                    resume_text=self._resume_full_text(max_chars=3000),
                )
            except Exception:
                fixes = []
            queued: list[dict[str, object]] = []
            for fx in fixes or []:
                if not isinstance(fx, dict):
                    continue
                target_el = el_by_id.get(str(fx.get("element_id") or ""))
                if target_el is None or self._is_sensitive_element(target_el):
                    continue
                # Only audit ALREADY-FILLED controls; unfilled/failed fields belong to human handoff!
                if not target_el.filled:
                    continue
                fkey_cand, _ = self._semantic_field_key(obs, target_el)
                if self._field_automation_failed(state["failure_counts"], fkey_cand):
                    continue
                if self._has_manual_takeover_for(task.id, fkey_cand):
                    continue
                val = str(fx.get("value") or "").strip()
                if not val or self._redaction.find_leaks(val):
                    continue
                if self._is_invalid_date_fill(target_el, val):
                    continue
                # Never let auditor replace an already-filled valid YYYY-MM date with '至今'
                if (
                    val in ("至今", "目前", "现在")
                    and re.search(r"\d{4}[-/.年]\d{1,2}", str(target_el.masked_preview or ""))
                ):
                    continue
                queued.append(
                    {
                        "dom_uid": target_el.dom_uid,
                        "action": str(fx.get("action") or "fix_value"),
                        "value": val,
                        "reason": self._redaction.sanitize_text(str(fx.get("reason") or ""))[:120],
                    }
                )
            self._ai_audit_fixes[audit_key] = queued
            if not queued:
                try:
                    self._store.append_event(
                        task_id=task.id,
                        event_type="action.started",
                        payload={
                            "action_key": f"ai_audit_ok:{obs.page_fingerprint[:12]}",
                            "operation": "ai_audit_ok",
                            "summary": f"共复核 {filled_count} 项，无错填",
                        },
                    )
                except Exception:
                    pass
                return None

        pending = self._ai_audit_fixes.get(audit_key) or []
        el_by_uid = {el.dom_uid: el for el in el_by_id.values()}
        while pending:
            fx = pending.pop(0)
            target_el = el_by_uid.get(str(fx.get("dom_uid") or ""))
            if target_el is None or self._is_sensitive_element(target_el):
                continue
            action = str(fx.get("action") or "fix_value").lower()
            val = str(fx.get("value") or "").strip()
            reason = str(fx.get("reason") or "").strip()
            if not val or self._redaction.find_leaks(val):
                continue
            fkey, _ = self._semantic_field_key(obs, target_el)
            label = (target_el.label or fkey).strip()
            if target_el.tag == "input":
                val = " ".join(val.splitlines()).strip()
                if not val:
                    continue
            self._audit_overridden_uids.add((task.id, target_el.dom_uid))
            try:
                self._store.append_event(
                    task_id=task.id,
                    event_type="action.started",
                    payload={
                        "action_key": f"ai_audit_fix:{fkey}",
                        "operation": "ai_audit_fix",
                        "field_label": self._redaction.sanitize_text(label)[:120],
                        "reason": reason,
                    },
                )
            except Exception:
                pass
            if action == "fix_option" or target_el.tag == "select" or target_el.input_type in ("custom_select", "custom_radio"):
                dom_opts = [o.label for o in target_el.options if (o.label or "").strip()]
                peeked = list(self._peeked_options.get((task.id, target_el.dom_uid)) or ())
                all_opts = dom_opts or peeked
                if target_el.tag == "select":
                    matched_lbl = val if val in dom_opts else pick_choice_label(val, dom_opts)
                    matched_opt = next((o for o in target_el.options if o.label == matched_lbl), None)
                    if matched_opt is None:
                        continue
                    return SelectToolCall(
                        tool="select",
                        arguments=SelectArgs(
                            observation_id=obs.observation_id,
                            element_id=target_el.element_id,
                            option_id=matched_opt.option_id,
                        ),
                        rationale=f"AI复核修正：{label}" + (f"（{reason}）" if reason else ""),
                    )
                if target_el.input_type in ("custom_select", "custom_radio"):
                    chosen = val if (not all_opts or val in all_opts) else (pick_choice_label(val, all_opts) or val)
                    ref = f"ai_audit:{task.id}:{target_el.dom_uid}"
                    self._resolver.register_field(
                        ref, chosen, sensitivity=SensitivityLevel.PUBLIC, label=label
                    )
                    return FillToolCall(
                        tool="fill",
                        arguments=FillArgs(
                            observation_id=obs.observation_id,
                            element_id=target_el.element_id,
                            value_ref=ref,
                            option_label=chosen if chosen in all_opts else None,
                        ),
                        rationale=f"AI复核修正：{label}" + (f"（{reason}）" if reason else ""),
                    )
            ref = f"ai_audit:{task.id}:{target_el.dom_uid}"
            self._resolver.register_field(
                ref, val, sensitivity=SensitivityLevel.PUBLIC, label=label
            )
            return FillToolCall(
                tool="fill",
                arguments=FillArgs(
                    observation_id=obs.observation_id,
                    element_id=target_el.element_id,
                    value_ref=ref,
                ),
                rationale=f"AI复核修正：{label}" + (f"（{reason}）" if reason else ""),
            )
        return None

    def _plan_node_body(self, state: AgentState) -> dict[str, object]:
        task = self._store.get_task(state["task_id"])
        obs = self._live_obs[task.id]

        # 0. Fast batch execution for multiple ready deterministic plain text fields (real-site).
        if self._config.real_site_pilot and callable(getattr(self._tools, "fill_batch", None)):
            det_batch = self._collect_deterministic_plain_fills(
                task.id, obs, state["field_progress"], state["failure_counts"]
            )
            if len(det_batch) >= 2:
                self._pending_fill_batch[task.id] = det_batch
                return {
                    "plan_action_json": "__BATCH_FILL__",
                    "next_route": "execute",
                }

        # 1. Deterministic-first planning for high-confidence standard fields
        det_plan, has_unmapped, missing_req = self._deterministic_plan(
            task.id, obs, state["field_progress"], state["failure_counts"]
        )
        if det_plan is not None:
            return {
                "plan_action_json": det_plan.model_dump_json(),
                "next_route": "execute",
            }

        # 1-clean. If an optional section (e.g. 实习经历) is explicitly absent in the profile
        # but the page renders an empty required block with a safe '删除' button, remove it first!
        remove_empty_plan = self._maybe_remove_empty_section_plan(task, obs)
        if remove_empty_plan is not None:
            return {
                "plan_action_json": remove_empty_plan.model_dump_json(),
                "next_route": "execute",
            }

        # 1-reflect. 1-shot failure reflection micro-loop before escalating a failed widget.
        reflect_plan = self._reflect_failed_action_plan(task, obs, state)
        if reflect_plan is not None:
            return {
                "plan_action_json": reflect_plan.model_dump_json(),
                "next_route": "execute",
            }

        # 1a. AI option analysis: when any failed required select/dropdown/radio exposed real
        # page options that did not literally match, let the model pick the semantic equivalent.
        human_question_hint: str | None = None
        if self._provider is not None:
            option_candidates: list[tuple[str, str]] = []
            if missing_req is not None:
                option_candidates.append(missing_req)
            for el in obs.elements:
                if el.disabled or el.is_submit_like or not el.visible or el.filled or not el.required:
                    continue
                if el.role not in ("combobox",) and el.input_type not in ("custom_select", "custom_radio"):
                    continue
                fkey, _ = self._semantic_field_key(obs, el)
                pair = (fkey, (el.label or el.element_id).strip())
                if pair not in option_candidates:
                    option_candidates.append(pair)
            for cand_req in option_candidates:
                llm_option_plan, hint = self._llm_option_match_plan(
                    task, obs, state, cand_req
                )
                if llm_option_plan is not None:
                    return {
                        "plan_action_json": llm_option_plan.model_dump_json(),
                        "next_route": "execute",
                    }
                if hint and cand_req == missing_req and human_question_hint is None:
                    human_question_hint = hint

        # 1b. Holistic AI form-field mapping: resolve ALL remaining unfilled fields directly from
        # confirmed profile facts, structured resume, JD context, and user notes BEFORE asking.
        ai_ask_update: dict[str, object] | None = None
        if self._provider is not None:
            ai_plan, ai_ask_update = self._ai_page_mapping_plan(task, obs, state)
            if ai_plan == "__BATCH_FILL__":
                return {
                    "plan_action_json": "__BATCH_FILL__",
                    "next_route": "execute",
                }
            if ai_plan is not None:
                return {
                    "plan_action_json": ai_plan.model_dump_json(),
                    "next_route": "execute",
                }

            # 1b-peek: Peek real options of remaining unopened required custom_select dropdowns
            # (e.g. 奖项级别/奖项类型/语言类型/组织层级) so AI can auto-match them before asking!
            if self._config.real_site_pilot and callable(
                getattr(self._tools, "peek_custom_select_options", None)
            ):
                if self._peek_unopened_required_dropdowns(task, obs, state):
                    for ck in list(self._ai_page_queried):
                        if ck[0] == task.id and ck[1] == obs.page_fingerprint:
                            self._ai_page_queried.discard(ck)
                            self._ai_page_tail_queried.discard(ck)
                    ai_plan2, ai_ask_update2 = self._ai_page_mapping_plan(task, obs, state)
                    if ai_plan2 == "__BATCH_FILL__":
                        return {
                            "plan_action_json": "__BATCH_FILL__",
                            "next_route": "execute",
                        }
                    if ai_plan2 is not None:
                        return {
                            "plan_action_json": ai_plan2.model_dump_json(),
                            "next_route": "execute",
                        }
                    if ai_ask_update2 is not None:
                        ai_ask_update = ai_ask_update2

        def _human_update_for_missing(
            fkey: str, flabel: str, *, fallback_question: str | None = None
        ) -> dict[str, object]:
            widget_update = self._failed_widget_human_update(
                task, obs, state, fkey, flabel
            )
            if widget_update is not None:
                return widget_update
            batch_update = self._batch_section_human_update(
                task, obs, state, fkey
            )
            if batch_update is not None:
                return batch_update
            if ai_ask_update is not None and ai_ask_update.get("pending_field_key") == fkey:
                return ai_ask_update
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

        # 1c. Safe expand/add-entry controls: click '+ 添加' for multi-entry sections (e.g. 硕士+本科)
        # even if another unrelated section still has a missing optional/required field!
        aux_plan = self._safe_auxiliary_control_plan(task.id, obs)
        if aux_plan is not None:
            return {
                "plan_action_json": aux_plan.model_dump_json(),
                "next_route": "execute",
            }

        # 2. Pluggable sanitized LLM Planner fallback (offline FakeReplayProvider / complex actions).
        # Skip when holistic map_form_fields already ran and produced an explicit ask_human or no
        # further fills on a real-site form, to avoid redundant/distracted planner calls.
        if (
            has_unmapped
            and self._provider is not None
            and ai_ask_update is None
            and not callable(getattr(self._provider, "map_form_fields", None))
        ):
            ctx = self._context_builder.build(
                task_id=task.id,
                job_title=task.job_ref,
                allowed_origin=task.allowed_origin,
                observation=obs,
                fact_refs=self._build_safe_fact_refs(task.id),
                recent_results=list(state["recent_results"]),
                site_experience_summary=self._site_experience_notes(task.allowed_origin),
                resume_excerpt=self._resume_full_text(max_chars=4000),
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

        # 2b. Post-fill AI Form Auditor: check rule+AI filled fields once before review or human handoff.
        if self._provider is not None:
            audit_plan = self._ai_audit_filled_form_plan(task, obs, state)
            if audit_plan is not None:
                return {
                    "plan_action_json": audit_plan.model_dump_json(),
                    "next_route": "execute",
                }

        # 3. Missing required fact (never guess!) -> model-drafted follow-up -> human interrupt
        if missing_req is not None:
            fkey, flabel = missing_req
            return _human_update_for_missing(fkey, flabel)
        if ai_ask_update is not None:
            return ai_ask_update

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

        if raw_plan == "__BATCH_FILL__":
            batch_items = self._pending_fill_batch.pop(task_id, None) or []
            if not batch_items:
                return {"next_route": "observe"}
            acts = []
            for el, fkey, vref, ai_reason in batch_items:
                if ai_reason:
                    self._emit_ai_fill_event(task_id, fkey, (el.label or fkey).strip(), ai_reason)
                act = self._store.record_action_intent(
                    task_id=task_id,
                    action_key=f"fill:{fkey}",
                    operation="fill",
                    observation_id=obs.observation_id,
                    page_fingerprint=obs.page_fingerprint,
                    field_ref=vref,
                )
                acts.append((act, el, fkey, vref))
            batch_results = self._tools.fill_batch(
                obs.observation_id,
                [(el.element_id, vref) for _, el, _, vref in acts],
            )
            progress = dict(state["field_progress"])
            fcounts = dict(state["failure_counts"])
            recent = list(state["recent_results"])[-5:]
            any_ok = False
            for (act, el, fkey, vref), (_, _, res) in zip(acts, batch_results):
                j_status = "verified" if res.status == "ok" else ("denied" if res.status == "denied" else "failed")
                self._store.record_action_outcome(
                    act.id,
                    status=j_status,
                    evidence=res.model_dump(),
                    observation_id=res.observation_id,
                )
                self._emit_hook("after_tool_confirmed", {"task_id": task_id, "op": "fill", "status": j_status})
                progress[fkey] = j_status
                if res.status == "ok":
                    any_ok = True
                    for fk_key in list(fcounts):
                        if fk_key.startswith((f"fill:{fkey}:", f"select:{fkey}:", f"upload:{fkey}:")):
                            fcounts.pop(fk_key, None)
                else:
                    fk = f"fill:{fkey}:{res.code}"
                    fcounts[fk] = fcounts.get(fk, 0) + 1
                    for ck, cmap in self._ai_page_plans.items():
                        if ck[0] == task_id and ck[1] == obs.page_fingerprint:
                            cmap.pop(el.dom_uid, None)
                recent = recent[-5:]
                recent.append(
                    {
                        "op": "fill",
                        "field_key": fkey,
                        "status": res.status,
                        "code": res.code,
                        "value_ref": self._redaction.sanitize_text(vref)[:120],
                        "message": self._redaction.sanitize_text(res.safe_message)[:200],
                    }
                )
            if any_ok:
                self._skip_next_observe[task_id] = True
            return {
                "field_progress": progress,
                "failure_counts": fcounts,
                "recent_results": recent,
                "action_budget": max(0, state["action_budget"] - max(1, (len(acts) + 2) // 3)),
                "no_progress_count": 0 if any_ok else state["no_progress_count"] + 1,
                "last_tool_status": "ok" if any_ok else "error",
                "last_tool_code": "FIELD_VERIFIED" if any_ok else "BATCH_FILL_FAILED",
                "next_route": "observe",
            }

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
        if field_ref:
            recent_entry["value_ref"] = self._redaction.sanitize_text(field_ref)[:120]
        if res.status != "ok" and isinstance(plan, (FillToolCall, SelectToolCall, UploadToolCall)):
            failed_el = next(
                (e for e in obs.elements if e.element_id == plan.arguments.element_id),
                None,
            )
            if failed_el is not None:
                for ck, cached_map in self._ai_page_plans.items():
                    if ck[0] == task_id and ck[1] == obs.page_fingerprint:
                        cached_map.pop(failed_el.dom_uid, None)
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
            if op == "fill":
                self._skip_next_observe[task_id] = True
            if str(plan.rationale or "").startswith("AI匹配选项") and isinstance(plan, FillToolCall) and plan.arguments.option_label:
                target_el_opt = obs.get_element(plan.arguments.element_id)
                src_val = ""
                try:
                    if field_ref and self._resolver.has_field(field_ref):
                        rf = self._resolver.resolve_field(field_ref)
                        if rf.sensitivity.value == "public":
                            src_val = str(rf.value or "")[:40]
                except Exception:
                    src_val = ""
                if (
                    self._site_experience is not None
                    and hasattr(self._site_experience, "remember_option_mapping")
                    and target_el_opt is not None
                ):
                    try:
                        self._site_experience.remember_option_mapping(
                            origin=obs.origin,
                            field_label=(target_el_opt.label or field_key)[:40],
                            source_value=src_val,
                            option_label=plan.arguments.option_label[:60],
                            section_hint=target_el_opt.section_hint or "",
                        )
                    except Exception:
                        pass
                else:
                    self._remember_site(
                        obs.origin,
                        f"option:{field_key[:40]}",
                        "option_map",
                        f"字段「{field_key[:32]}」在该站点对应选项「{plan.arguments.option_label[:40]}」",
                        {"field_key": field_key[:40], "option": plan.arguments.option_label[:40]},
                    )
            if op in ("fill", "select", "upload"):
                for fk_key in list(fcounts):
                    if (
                        fk_key.startswith(
                            (f"fill:{field_key}:", f"select:{field_key}:", f"upload:{field_key}:")
                        )
                        or fk_key.endswith(":STALE_OBSERVATION")
                    ):
                        fcounts.pop(fk_key, None)
            updates: dict[str, object] = {
                "field_progress": progress,
                "failure_counts": fcounts,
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
            stale_vals = [
                v for k, v in state["failure_counts"].items() if k.endswith(":STALE_OBSERVATION")
            ]
            max_field_stale = max(stale_vals, default=0)
            total_stale = sum(stale_vals)
            max_total_stale = 25 if self._config.real_site_pilot else self._config.max_same_failure_retries
            if (
                max_field_stale <= self._config.max_same_failure_retries
                and total_stale <= max_total_stale
            ):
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
        for ck in [k for k in self._ai_page_plans if k[0] == task.id]:
            self._ai_page_plans.pop(ck, None)
        for ck in [k for k in self._ai_page_queried if k[0] == task.id]:
            self._ai_page_queried.discard(ck)
        for ck in [k for k in self._ai_page_tail_queried if k[0] == task.id]:
            self._ai_page_tail_queried.discard(ck)
        for ck in [k for k in self._ai_page_audited if k[0] == task.id]:
            self._ai_page_audited.discard(ck)
        self._refresh_fill_context(task)

        # Upon resume, immediately re-observe the live page (08_Agent §4).
        # If the browser context was recreated (restart / browser closed), the page must be
        # navigated again first before re-observing.
        resume_budget = (
            max(int(state["action_budget"]), max(self._config.max_actions_per_page, 300))
            if self._config.real_site_pilot
            else state["action_budget"]
        )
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
            "action_budget": resume_budget,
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
        self._refresh_fill_context(task)
        if task.state == TaskState.QUEUED:
            task = self._store.claim_task(
                task.id,
                lease_owner=lease_owner,
                expected_revision=task.revision,
            )
        elif task.state != TaskState.RUNNING:
            return ExecutionOutcome(task=task)

        action_budget = (
            max(self._config.max_actions_per_page, 300)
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
            resume_updates: dict[str, object] = {}
            if navigate_on_start:
                # Fresh browser context (restart / browser was closed): mark the page as
                # un-navigated so the resumed human node routes through initialize -> navigate
                # before re-observing (07_DB §11 browser-closed recovery), and replenish the
                # per-run action budget since the entire form must be re-filled after reload.
                resume_updates["navigated"] = False
                resume_updates["action_budget"] = action_budget
            elif self._config.real_site_pilot:
                resume_updates["action_budget"] = action_budget
            if resume_updates:
                self._graph.update_state(lg_config, resume_updates)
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
    job_context_provider: Callable[[TaskRecord], dict[str, str]] | None = None,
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
            job_context = (
                job_context_provider(task) if job_context_provider is not None else None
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
                job_context=job_context,
                fill_context_refresher=fill_context_provider,
            )
            agents_by_task[task.id] = (ctx, agent)
        return agent.run_until_review_or_wait(
            task.id,
            lease_owner=lease_owner,
            navigate_on_start=navigate_on_start,
        )

    return _runner
