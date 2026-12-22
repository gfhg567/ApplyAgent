"""Deterministic task executor with waiting_human support and no LLM (S01-07)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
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
from backend.app.domain.state_machine import TaskState
from backend.app.memory.resume_parser import is_resume_deferral_answer
from backend.app.persistence.repositories import (
    ReviewSnapshotRecord,
    TaskRecord,
    TaskStore,
)
from backend.app.policy.fixtures import FixtureValueResolver
from backend.app.tasks.review import ReviewManager

# Deterministic semantic mapping dictionary (label or standard field name -> (field_key, default_ref))
SEMANTIC_FIELD_MAP: dict[str, tuple[str, str]] = {
    "full_name": ("full_name", "fixture:profile:full_name"),
    "姓名": ("full_name", "fixture:profile:full_name"),
    "phone": ("phone", "fixture:secret:phone"),
    "手机号": ("phone", "fixture:secret:phone"),
    "email": ("email", "fixture:profile:email"),
    "邮箱": ("email", "fixture:profile:email"),
    "id_number": ("id_number", "fixture:secret:id_number"),
    "身份证号": ("id_number", "fixture:secret:id_number"),
    "university": ("university", "fixture:profile:university"),
    "毕业院校": ("university", "fixture:profile:university"),
    "major": ("major", "fixture:profile:major"),
    "专业": ("major", "fixture:profile:major"),
    "degree": ("degree", "fixture:profile:degree"),
    "最高学历": ("degree", "fixture:profile:degree"),
    "graduation_date": ("graduation_date", "fixture:profile:graduation_date"),
    "毕业时间": ("graduation_date", "fixture:profile:graduation_date"),
    "preferred_city": ("preferred_city", "fixture:profile:preferred_city"),
    "意向城市": ("preferred_city", "fixture:profile:preferred_city"),
    "track": ("track", "fixture:profile:track"),
    "申请方向": ("track", "fixture:profile:track"),
    "subtrack": ("subtrack", "fixture:profile:subtrack"),
    "细分岗位": ("subtrack", "fixture:profile:subtrack"),
    "summary": ("summary", "fixture:profile:summary"),
    "自我评价": ("summary", "fixture:profile:summary"),
    "available_date": ("available_date", "fixture:profile:available_date"),
    "可到岗时间": ("available_date", "fixture:profile:available_date"),
    "edu_school_2": ("edu_school_2", "fixture:profile:edu_school_2"),
    "第二教育院校": ("edu_school_2", "fixture:profile:edu_school_2"),
    "edu_major_2": ("edu_major_2", "fixture:profile:edu_major_2"),
    "第二教育专业": ("edu_major_2", "fixture:profile:edu_major_2"),
    "resume_file": ("resume_file", "fixture:attachment:resume_pdf"),
    "简历附件": ("resume_file", "fixture:attachment:resume_pdf"),
}


_LABEL_WRAPPER_STRIP_RE = re.compile(
    r"^[\s*＊:：·•\-]+|[\s*＊:：·•\-]+$|[（(]\s*(?:必填|选填|required|optional)\s*[)）]",
    re.IGNORECASE,
)
_THIRD_PARTY_LABEL_RE = re.compile(
    r"(亲属|亲戚|父母|父亲|母亲|配偶|伴侣|家属|家庭成员|紧急联系人|联系人|"
    r"推荐人|证明人|导师|辅导员|班主任|介绍人|内推人|同事|上司|主管|负责人)"
)
_BOOLEAN_QUESTION_RE = re.compile(r"^(是否|有无|能否|可否|有没有|愿不愿意)")
_SECONDARY_QUALIFIER_RE = re.compile(
    r"(第二|辅修|双学位|英文名|英文姓|外文名|曾用名|别名|昵称|原单位|前单位)"
)
_SAFE_SHORT_KEY_WRAPPERS = (
    "请输入",
    "请填写",
    "请选择",
    "请填",
    "您的",
    "我的",
    "个人",
    "本人",
    "真实",
    "中文",
    "联系",
    "电子",
    "手机",
    "移动",
    "号码",
    "名称",
    "全称",
    "最高",
    "第一",
    "就读",
    "毕业",
    "通信",
    "通讯",
    "现居",
    "详细",
    "常住",
    "当前",
    "所在",
    "的",
    "号",
)


def _normalize_form_label(raw: str | None) -> str:
    cleaned = _LABEL_WRAPPER_STRIP_RE.sub("", (raw or "").strip())
    return re.sub(r"\s+", " ", cleaned).strip()


def match_semantic_field(
    el: ObservedElement,
    field_map: dict[str, tuple[str, str]],
) -> tuple[str, str | None]:
    """Safely map an observed form element onto (field_key, default_ref).

    Uses exact name_attr/label match first, then longest-key-first substring match with
    strict guards so third-party fields (e.g. 亲属姓名, 导师电话) and boolean questions
    (e.g. 是否接受专业调剂) never falsely bind to the applicant's own profile fields.
    """
    if el.name_attr and el.name_attr in field_map:
        return field_map[el.name_attr]
    raw_label = (el.label or "").strip()
    if raw_label in field_map:
        return field_map[raw_label]
    norm_label = _normalize_form_label(raw_label)
    if norm_label and norm_label in field_map:
        return field_map[norm_label]

    if norm_label:
        is_third_party = bool(_THIRD_PARTY_LABEL_RE.search(norm_label))
        is_boolean = bool(_BOOLEAN_QUESTION_RE.search(norm_label))
        is_secondary = bool(_SECONDARY_QUALIFIER_RE.search(norm_label))

        for key, pair in sorted(field_map.items(), key=lambda item: len(item[0]), reverse=True):
            if not key or key not in norm_label:
                continue
            if is_boolean and not _BOOLEAN_QUESTION_RE.search(key):
                continue
            if is_third_party and not _THIRD_PARTY_LABEL_RE.search(key):
                continue
            if is_secondary and not _SECONDARY_QUALIFIER_RE.search(key):
                continue
            if key.isascii() and len(key) <= 4:
                if not re.search(rf"(?<![A-Za-z0-9_]){re.escape(key)}(?![A-Za-z0-9_])", norm_label, re.IGNORECASE):
                    continue
            elif not key.isascii() and len(key) <= 2:
                remainder = norm_label.replace(key, "")
                for wrapper in _SAFE_SHORT_KEY_WRAPPERS:
                    remainder = remainder.replace(wrapper, "")
                remainder = re.sub(r"[\s\-_/()（）:：,，.。*＊]+", "", remainder)
                if remainder:
                    continue
            return pair

    fallback_key = el.name_attr or raw_label or el.element_id
    return fallback_key, None


@dataclass(frozen=True)
class ExecutionOutcome:
    task: TaskRecord
    review_snapshot: ReviewSnapshotRecord | None = None
    pending_request_id: str | None = None
    used_attachment_refs: tuple[str, ...] = ()


class DeterministicTaskExecutor:
    """Runs a single application task deterministically up to review or waiting_human.

    Never performs final submission (handled solely by SubmissionController).
    Never guesses missing required facts (persists human_requests and enters waiting_human).
    """

    def __init__(
        self,
        *,
        store: TaskStore,
        tools: BrowserTools,
        resolver: FixtureValueResolver,
        review_manager: ReviewManager,
        config: AppConfig | None = None,
        field_map: dict[str, tuple[str, str]] | None = None,
        review_button_labels: tuple[str, ...] = ("前往审核", "Review"),
        next_button_labels: tuple[str, ...] = ("下一步", "Next"),
        on_event_hook: Callable[[str, dict[str, object]], None] | None = None,
        memory_service: object | None = None,
    ) -> None:
        self._store = store
        self._tools = tools
        self._resolver = resolver
        self._review_manager = review_manager
        self._config = config or AppConfig()
        self._field_map = dict(field_map) if field_map is not None else dict(SEMANTIC_FIELD_MAP)
        self._review_button_labels = review_button_labels
        self._next_button_labels = next_button_labels
        self._on_event_hook = on_event_hook
        self._memory_service = memory_service

    def _emit_hook(self, event_name: str, payload: dict[str, object]) -> None:
        if self._on_event_hook is not None:
            self._on_event_hook(event_name, payload)

    def _resolve_semantic(self, el: ObservedElement) -> tuple[str, str | None]:
        """Map an observed form element to (field_key, default_ref) using safe semantic rules."""
        return match_semantic_field(el, self._field_map)

    def _lookup_value_ref(
        self,
        task_id: str,
        field_key: str,
        default_ref: str | None,
    ) -> str | None:
        """Retrieval order: task-scoped resolved human answers -> synthetic fixture profile."""
        resolved_reqs = self._store.list_human_requests(task_id, status="resolved")
        for req in reversed(resolved_reqs):
            if req.field_key == field_key and req.answer_ref:
                if self._resolver.has_field(req.answer_ref):
                    return req.answer_ref
        if default_ref and self._resolver.has_field(default_ref):
            return default_ref
        return None

    def provide_human_answer(
        self,
        *,
        task_id: str,
        request_id: str,
        field_key: str,
        answer_value: str,
        expected_task_revision: int,
        sensitivity: SensitivityLevel = SensitivityLevel.PUBLIC,
        remember_scope: str = "task_only",
        expires_at: str | None = None,
    ) -> TaskRecord:
        """Register human-confirmed answer into MemoryService/resolver and re-queue the task."""
        defer_to_resume = is_resume_deferral_answer(answer_value)
        if self._memory_service is not None and not defer_to_resume:
            task = self._store.get_task(task_id)
            scope_id = (
                "global"
                if remember_scope == "profile"
                else (task.job_ref if remember_scope == "job_scope" else task_id)
            )
            self._memory_service.write_memory(  # type: ignore[attr-defined]
                mem_key=field_key,
                kind="private" if sensitivity != SensitivityLevel.PUBLIC else "preference",
                value=answer_value,
                scope_type=remember_scope,
                scope_id=scope_id,
                source_ref=f"human_answer:{task_id}:{request_id}",
                sensitivity=sensitivity,
                confirm=True,
                allow_overwrite=True,
                expires_at=expires_at,
            )
            answer_ref = f"live:{field_key}"
        elif defer_to_resume:
            answer_ref = f"resume_lookup:{field_key}"
        else:
            answer_ref = f"task:{task_id}:answer:{field_key}"
            self._resolver.register_field(
                answer_ref,
                answer_value,
                sensitivity=sensitivity,
                label=field_key,
            )
        _, updated_task = self._store.resolve_human_request(
            task_id=task_id,
            request_id=request_id,
            answer_ref=answer_ref,
            remember_scope=remember_scope,
            expected_task_revision=expected_task_revision,
        )
        return updated_task

    def _check_control_boundary(self, task: TaskRecord) -> TaskRecord | None:
        """Honor pause/cancel control requests at safe action boundaries."""
        fresh = self._store.get_task(task.id)
        if fresh.control_request == "pause":
            return self._store.transition_state(
                fresh.id,
                expected_revision=fresh.revision,
                target_state=TaskState.PAUSED,
                clear_lease=True,
            )
        if fresh.control_request == "cancel":
            return self._store.transition_state(
                fresh.id,
                expected_revision=fresh.revision,
                target_state=TaskState.CANCELLED,
                clear_lease=True,
            )
        return None

    def _find_next_nav_button(self, obs: PageObservation) -> tuple[ObservedElement, SafeClickIntent] | None:
        for el in obs.elements:
            if el.role != "button" or el.is_submit_like or el.disabled or not el.visible:
                continue
            if any(lbl in el.label for lbl in self._review_button_labels):
                return el, SafeClickIntent.REVIEW_FORM
            if any(lbl in el.label for lbl in self._next_button_labels):
                return el, SafeClickIntent.NEXT_STEP
        return None

    def run_until_review_or_wait(
        self,
        task_id: str,
        *,
        lease_owner: str = "worker-1",
        navigate_on_start: bool = True,
    ) -> ExecutionOutcome:
        """Claim a queued task and deterministically fill until review or waiting_human."""
        task = self._store.get_task(task_id)
        if hasattr(self._resolver, "bind_context"):
            self._resolver.bind_context(task_id=task.id, job_id=task.job_ref)  # type: ignore[attr-defined]
        if task.state == TaskState.QUEUED:
            task = self._store.claim_task(
                task.id,
                lease_owner=lease_owner,
                expected_revision=task.revision,
            )
        elif task.state != TaskState.RUNNING:
            return ExecutionOutcome(task=task)

        used_attachments: list[str] = []

        # Step 0: Navigate to approved entry URL if needed
        if navigate_on_start:
            nav_intent = self._store.record_action_intent(
                task_id=task.id,
                action_key=f"navigate:{task.apply_url_ref}",
                operation="navigate",
                field_ref=task.apply_url_ref,
            )
            nav_res = self._tools.navigate(
                NavigateArgs(approved_url_ref=task.apply_url_ref)
            )
            self._store.record_action_outcome(
                nav_intent.id,
                status="verified" if nav_res.status == "ok" else nav_res.status if nav_res.status == "denied" else "failed",
                evidence=nav_res.model_dump(),
                observation_id=nav_res.observation_id,
            )
            if nav_res.status != "ok":
                failed = self._store.transition_state(
                    task.id,
                    expected_revision=task.revision,
                    target_state=TaskState.FAILED,
                    error_code=nav_res.code,
                    clear_lease=True,
                )
                return ExecutionOutcome(task=failed)

        actions_taken = 0
        no_progress = 0
        failure_counts: dict[str, int] = {}

        while actions_taken < self._config.max_actions_per_page:
            stopped = self._check_control_boundary(task)
            if stopped is not None:
                return ExecutionOutcome(
                    task=stopped, used_attachment_refs=tuple(used_attachments)
                )

            obs = self._tools.observe()

            # Ready on dedicated multi-step review page
            if obs.page_kind == PageKind.REVIEW_PAGE:
                snap = self._review_manager.create_snapshot(
                    task, obs, attachment_refs=used_attachments
                )
                reviewed = self._store.transition_state(
                    task.id,
                    expected_revision=task.revision,
                    target_state=TaskState.REVIEW,
                    clear_lease=True,
                )
                return ExecutionOutcome(
                    task=reviewed,
                    review_snapshot=snap,
                    used_attachment_refs=tuple(used_attachments),
                )

            # Determine next single deterministic action on current observation
            progressed = False
            all_required_done = True

            for el in obs.elements:
                if not el.visible or el.disabled or el.is_submit_like:
                    continue
                if el.role in ("button", "link"):
                    continue

                # Checkbox (e.g., required privacy consent)
                if el.role == "checkbox":
                    if el.required and not el.filled:
                        all_required_done = False
                        act = self._store.record_action_intent(
                            task_id=task.id,
                            action_key=f"check:{el.name_attr or el.element_id}",
                            operation="click",
                            observation_id=obs.observation_id,
                            page_fingerprint=obs.page_fingerprint,
                        )
                        res = self._tools.click(
                            ClickArgs(
                                observation_id=obs.observation_id,
                                element_id=el.element_id,
                                intent=SafeClickIntent.TOGGLE_CHECKBOX,
                            )
                        )
                        self._store.record_action_outcome(
                            act.id,
                            status="verified" if res.status == "ok" else "failed",
                            evidence=res.model_dump(),
                            observation_id=res.observation_id,
                        )
                        actions_taken += 1
                        progressed = res.status == "ok"
                        break
                    continue

                field_key, default_ref = self._resolve_semantic(el)

                # File upload input
                if el.role == "file_input":
                    if el.filled and el.uploaded_filename:
                        if default_ref and default_ref not in used_attachments:
                            used_attachments.append(default_ref)
                        continue
                    # Check if multistep draft already uploaded the attachment
                    if obs.page_kind == PageKind.MULTI_STEP_FORM and not el.required:
                        if default_ref and default_ref not in used_attachments:
                            used_attachments.append(default_ref)
                        continue
                    if not default_ref:
                        if el.required:
                            req = self._store.create_or_get_human_request(
                                task_id=task.id,
                                request_key=f"missing:{field_key}",
                                kind="missing_field",
                                field_key=field_key,
                                field_label=el.label,
                                required=True,
                            )
                            waiting = self._store.transition_state(
                                task.id,
                                expected_revision=task.revision,
                                target_state=TaskState.WAITING_HUMAN,
                                clear_lease=True,
                            )
                            return ExecutionOutcome(
                                task=waiting,
                                pending_request_id=req.id,
                                used_attachment_refs=tuple(used_attachments),
                            )
                        continue

                    all_required_done = False
                    act = self._store.record_action_intent(
                        task_id=task.id,
                        action_key=f"upload:{field_key}",
                        operation="upload",
                        observation_id=obs.observation_id,
                        page_fingerprint=obs.page_fingerprint,
                        field_ref=default_ref,
                    )
                    res = self._tools.upload(
                        UploadArgs(
                            observation_id=obs.observation_id,
                            element_id=el.element_id,
                            attachment_ref=default_ref,
                        )
                    )
                    self._store.record_action_outcome(
                        act.id,
                        status="verified" if res.status == "ok" else ("denied" if res.status == "denied" else "failed"),
                        evidence=res.model_dump(),
                        observation_id=res.observation_id,
                    )
                    actions_taken += 1
                    if res.status == "ok":
                        if default_ref not in used_attachments:
                            used_attachments.append(default_ref)
                        progressed = True
                        break
                    if res.code == "STALE_OBSERVATION":
                        failure_counts[f"stale:{field_key}"] = (
                            failure_counts.get(f"stale:{field_key}", 0) + 1
                        )
                        if (
                            failure_counts[f"stale:{field_key}"]
                            <= self._config.max_same_failure_retries
                        ):
                            progressed = True
                            break
                    failed = self._store.transition_state(
                        task.id,
                        expected_revision=task.revision,
                        target_state=TaskState.FAILED,
                        error_code=res.code,
                        clear_lease=True,
                    )
                    return ExecutionOutcome(task=failed)

                # Textbox / Textarea / Select
                value_ref = self._lookup_value_ref(task.id, field_key, default_ref)
                if value_ref is None:
                    if el.required and not el.filled:
                        # H01: Required info missing -> persist human_request and enter waiting_human; NEVER guess!
                        req = self._store.create_or_get_human_request(
                            task_id=task.id,
                            request_key=f"missing:{field_key}",
                            kind="missing_field",
                            field_key=field_key,
                            field_label=el.label,
                            required=True,
                            question_schema={
                                "field_key": field_key,
                                "label": el.label,
                                "role": el.role,
                            },
                        )
                        waiting = self._store.transition_state(
                            task.id,
                            expected_revision=task.revision,
                            target_state=TaskState.WAITING_HUMAN,
                            clear_lease=True,
                        )
                        return ExecutionOutcome(
                            task=waiting,
                            pending_request_id=req.id,
                            used_attachment_refs=tuple(used_attachments),
                        )
                    continue

                # If already filled, verify locally instead of blindly overwriting
                if el.filled and not el.validation_error:
                    ver = self._tools.verify_field(
                        VerifyFieldArgs(
                            observation_id=obs.observation_id,
                            element_id=el.element_id,
                            value_ref=value_ref,
                        )
                    )
                    if ver.status == "ok" and ver.code == "FIELD_VERIFIED":
                        continue

                all_required_done = False

                if el.role == "combobox":
                    expected_text = self._resolver.resolve_field(value_ref).value
                    matching_opt = next(
                        (
                            o
                            for o in el.options
                            if o.label == expected_text
                            and o.label != ""
                            and not o.label.startswith("请")
                        ),
                        None,
                    )
                    if matching_opt is None:
                        # Cascading options may not be populated yet; skip for now if another select is unfilled
                        continue

                    act = self._store.record_action_intent(
                        task_id=task.id,
                        action_key=f"select:{field_key}",
                        operation="select",
                        observation_id=obs.observation_id,
                        page_fingerprint=obs.page_fingerprint,
                        field_ref=value_ref,
                    )
                    res = self._tools.select(
                        SelectArgs(
                            observation_id=obs.observation_id,
                            element_id=el.element_id,
                            option_id=matching_opt.option_id,
                        )
                    )
                    self._store.record_action_outcome(
                        act.id,
                        status="verified" if res.status == "ok" else "failed",
                        evidence=res.model_dump(),
                        observation_id=res.observation_id,
                    )
                    actions_taken += 1
                    if res.status == "ok":
                        progressed = True
                        break
                    failure_counts[field_key] = failure_counts.get(field_key, 0) + 1
                    if failure_counts[field_key] > self._config.max_same_failure_retries:
                        failed = self._store.transition_state(
                            task.id,
                            expected_revision=task.revision,
                            target_state=TaskState.FAILED,
                            error_code=res.code,
                            clear_lease=True,
                        )
                        return ExecutionOutcome(task=failed)
                    if res.code == "STALE_OBSERVATION":
                        progressed = True
                    break

                # Standard text / textarea fill
                act = self._store.record_action_intent(
                    task_id=task.id,
                    action_key=f"fill:{field_key}",
                    operation="fill",
                    observation_id=obs.observation_id,
                    page_fingerprint=obs.page_fingerprint,
                    field_ref=value_ref,
                )
                res = self._tools.fill(
                    FillArgs(
                        observation_id=obs.observation_id,
                        element_id=el.element_id,
                        value_ref=value_ref,
                    )
                )
                self._emit_hook(
                    "after_fill_before_journal_confirm",
                    {"task_id": task.id, "field_key": field_key, "journal_id": act.id},
                )
                self._store.record_action_outcome(
                    act.id,
                    status="verified" if res.status == "ok" else ("denied" if res.status == "denied" else "failed"),
                    evidence=res.model_dump(),
                    observation_id=res.observation_id,
                )
                self._emit_hook(
                    "after_fill_confirmed",
                    {"task_id": task.id, "field_key": field_key, "actions_taken": actions_taken + 1},
                )
                actions_taken += 1
                if res.status == "ok" and res.code == "FIELD_VERIFIED":
                    progressed = True
                    break

                failure_counts[field_key] = failure_counts.get(field_key, 0) + 1
                if failure_counts[field_key] > self._config.max_same_failure_retries:
                    failed = self._store.transition_state(
                        task.id,
                        expected_revision=task.revision,
                        target_state=TaskState.FAILED,
                        error_code=res.code,
                        clear_lease=True,
                    )
                    return ExecutionOutcome(task=failed)
                if res.code == "STALE_OBSERVATION":
                    progressed = True
                break

            if progressed:
                no_progress = 0
                continue

            if all_required_done and not obs.form_errors:
                if obs.page_kind == PageKind.MULTI_STEP_FORM:
                    nav_btn = self._find_next_nav_button(obs)
                    if nav_btn is not None:
                        btn_el, btn_intent = nav_btn
                        act = self._store.record_action_intent(
                            task_id=task.id,
                            action_key=f"step_nav:{obs.step_index}:{btn_intent.value}",
                            operation="click",
                            observation_id=obs.observation_id,
                            page_fingerprint=obs.page_fingerprint,
                        )
                        res = self._tools.click(
                            ClickArgs(
                                observation_id=obs.observation_id,
                                element_id=btn_el.element_id,
                                intent=btn_intent,
                            )
                        )
                        self._store.record_action_outcome(
                            act.id,
                            status="verified" if res.status == "ok" else "failed",
                            evidence=res.model_dump(),
                            observation_id=res.observation_id,
                        )
                        actions_taken += 1
                        if res.status == "ok":
                            no_progress = 0
                            continue

                # Single-page form complete and verified -> create review snapshot & enter REVIEW
                snap = self._review_manager.create_snapshot(
                    task, obs, attachment_refs=used_attachments
                )
                reviewed = self._store.transition_state(
                    task.id,
                    expected_revision=task.revision,
                    target_state=TaskState.REVIEW,
                    clear_lease=True,
                )
                return ExecutionOutcome(
                    task=reviewed,
                    review_snapshot=snap,
                    used_attachment_refs=tuple(used_attachments),
                )

            no_progress += 1
            if no_progress >= self._config.max_no_progress_steps:
                failed = self._store.transition_state(
                    task.id,
                    expected_revision=task.revision,
                    target_state=TaskState.FAILED,
                    error_code="NO_PROGRESS",
                    clear_lease=True,
                )
                return ExecutionOutcome(task=failed)

        failed = self._store.transition_state(
            task.id,
            expected_revision=task.revision,
            target_state=TaskState.FAILED,
            error_code="ACTION_BUDGET_EXCEEDED",
            clear_lease=True,
        )
        return ExecutionOutcome(task=failed)
