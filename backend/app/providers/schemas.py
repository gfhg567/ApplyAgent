"""Strict discriminated-union ActionPlan schemas and independent ready_for_review verifier (08_Agent §7 / A02)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from backend.app.domain.models import (
    ClickArgs,
    FillArgs,
    NavigateArgs,
    PageObservation,
    SelectArgs,
    StrictModel,
    UploadArgs,
    VerifyFieldArgs,
)

# NOTE: 'submit', arbitrary JS, arbitrary file read, and memory writes are structurally excluded!
AllowedModelToolName = Literal[
    "observe",
    "navigate",
    "fill",
    "select",
    "click",
    "upload",
    "verify_field",
]

ToolArgumentsUnion = (
    NavigateArgs
    | FillArgs
    | SelectArgs
    | ClickArgs
    | UploadArgs
    | VerifyFieldArgs
)


class ObserveToolCall(StrictModel):
    kind: Literal["tool_call"] = "tool_call"
    tool: Literal["observe"]
    arguments: dict[str, str] = Field(default_factory=dict, max_length=0)
    rationale: str = Field(default="", max_length=240)


class NavigateToolCall(StrictModel):
    kind: Literal["tool_call"] = "tool_call"
    tool: Literal["navigate"]
    arguments: NavigateArgs
    rationale: str = Field(default="", max_length=240)


class FillToolCall(StrictModel):
    kind: Literal["tool_call"] = "tool_call"
    tool: Literal["fill"]
    arguments: FillArgs
    rationale: str = Field(default="", max_length=240)


class SelectToolCall(StrictModel):
    kind: Literal["tool_call"] = "tool_call"
    tool: Literal["select"]
    arguments: SelectArgs
    rationale: str = Field(default="", max_length=240)


class ClickToolCall(StrictModel):
    kind: Literal["tool_call"] = "tool_call"
    tool: Literal["click"]
    arguments: ClickArgs
    rationale: str = Field(default="", max_length=240)


class UploadToolCall(StrictModel):
    kind: Literal["tool_call"] = "tool_call"
    tool: Literal["upload"]
    arguments: UploadArgs
    rationale: str = Field(default="", max_length=240)


class VerifyFieldToolCall(StrictModel):
    kind: Literal["tool_call"] = "tool_call"
    tool: Literal["verify_field"]
    arguments: VerifyFieldArgs
    rationale: str = Field(default="", max_length=240)


ToolCallAction = Annotated[
    ObserveToolCall
    | NavigateToolCall
    | FillToolCall
    | SelectToolCall
    | ClickToolCall
    | UploadToolCall
    | VerifyFieldToolCall,
    Field(discriminator="tool"),
]


class AskHumanAction(StrictModel):
    kind: Literal["ask_human"] = "ask_human"
    request_kind: Literal[
        "missing_field",
        "conflict",
        "login",
        "captcha",
        "unsupported_control",
    ]
    field_key: str = Field(min_length=1, max_length=120)
    reason_code: str = Field(min_length=1, max_length=80)
    question: str = Field(min_length=1, max_length=300)
    # Optional human-friendly field title and an AI-drafted answer for open-ended questions.
    # A draft is NEVER auto-filled or auto-submitted: it is stored on the human request for
    # the user to review/edit/confirm in the human inbox before any value is written.
    field_label: str = Field(default="", max_length=120)
    suggested_answer: str = Field(default="", max_length=2000)


class ReadyForReviewAction(StrictModel):
    """Advisory only: runtime code MUST independently verify page completeness (08_Agent §7)."""

    kind: Literal["ready_for_review"] = "ready_for_review"
    summary: str = Field(min_length=1, max_length=400)


class StopAction(StrictModel):
    kind: Literal["stop"] = "stop"
    reason_code: str = Field(min_length=1, max_length=80)
    safe_message: str = Field(min_length=1, max_length=300)


ActionPlan = Annotated[
    ToolCallAction | AskHumanAction | ReadyForReviewAction | StopAction,
    Field(discriminator="kind"),
]

ACTION_PLAN_ADAPTER: TypeAdapter[ActionPlan] = TypeAdapter(ActionPlan)


def parse_action_plan(raw: object) -> ActionPlan:
    """Strictly validate a JSON string or dict against ActionPlan (forbids extra fields)."""
    if isinstance(raw, str):
        return ACTION_PLAN_ADAPTER.validate_json(raw)
    return ACTION_PLAN_ADAPTER.validate_python(raw)


def verify_ready_for_review(obs: PageObservation) -> tuple[bool, list[str]]:
    """Independent deterministic gate verifying a model's ready_for_review suggestion (A02)."""
    from backend.app.browser.page_signals import application_field_elements
    from backend.app.domain.models import PageKind

    reasons: list[str] = []
    if obs.page_kind in (PageKind.LOGIN, PageKind.CAPTCHA):
        reasons.append("Page is still a login or verification gate, not a completed form")
    if obs.form_errors:
        reasons.append(f"Unresolved form errors: {obs.form_errors}")
    if obs.page_kind != PageKind.REVIEW_PAGE:
        visible_fields = application_field_elements(obs)
        if not visible_fields:
            reasons.append(
                "No visible application form fields found on page (not an application form)"
            )
    for el in obs.elements:
        if not el.visible or el.disabled or el.is_submit_like:
            continue
        if el.role in ("button", "link"):
            continue
        if el.required and not el.filled:
            reasons.append(f"Required field unfilled: {el.name_attr or el.label}")
        if el.validation_error:
            reasons.append(
                f"Field validation error on {el.name_attr or el.label}: {el.validation_error}"
            )
    return len(reasons) == 0, reasons
