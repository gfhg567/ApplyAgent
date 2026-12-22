"""Strict Pydantic v2 domain models and tool contracts (08_Agent §6)."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    """Base model forbidding unexpected fields."""

    model_config = ConfigDict(extra="forbid")


class SensitivityLevel(StrEnum):
    PUBLIC = "public"
    PRIVATE = "private"
    SECRET = "secret"


class PageKind(StrEnum):
    APPLICATION_FORM = "application_form"
    MULTI_STEP_FORM = "multi_step_form"
    REVIEW_PAGE = "review_page"
    RECEIPT_PAGE = "receipt_page"
    APPLICATIONS_LIST = "applications_list"
    LOGIN = "login"
    CAPTCHA = "captcha"
    UNKNOWN = "unknown"


class SafeClickIntent(StrEnum):
    """Explicitly permitted non-submission click intents (AGENTS.md §3)."""

    NEXT_STEP = "next_step"
    PREV_STEP = "prev_step"
    OPEN_DROPDOWN = "open_dropdown"
    ADD_ENTRY = "add_entry"
    REMOVE_ENTRY = "remove_entry"
    EXPAND_SECTION = "expand_section"
    SAVE_DRAFT = "save_draft"
    NAVIGATE_TAB = "navigate_tab"
    TOGGLE_CHECKBOX = "toggle_checkbox"
    SELECT_RADIO = "select_radio"
    REVIEW_FORM = "review_form"


class OptionDescriptor(StrictModel):
    option_id: str
    label: str
    value_hash: str
    selected: bool = False


class ObservedElement(StrictModel):
    """Sanitized representation of a single interactive DOM element."""

    element_id: str
    label: str
    role: str
    tag: str
    input_type: str | None = None
    name_attr: str | None = None
    required: bool = False
    filled: bool = False
    disabled: bool = False
    visible: bool = True
    validation_error: str | None = None
    options: list[OptionDescriptor] = Field(default_factory=list)
    is_submit_like: bool = False
    value_hash: str | None = None
    masked_preview: str | None = None
    uploaded_filename: str | None = None
    # Sanitized short heading/section context (e.g. "教育经历", "家庭成员")
    section_hint: str | None = None
    # Internal binding attributes (sanitized, never raw secrets)
    dom_uid: str


class PageObservation(StrictModel):
    """Sanitized snapshot of the current page returned by Observer."""

    observation_id: str
    page_kind: PageKind
    origin: str
    url_path: str
    title: str
    step_index: int | None = None
    total_steps: int | None = None
    page_fingerprint: str
    elements: list[ObservedElement] = Field(default_factory=list)
    form_errors: list[str] = Field(default_factory=list)
    # Sanitized visible headings/text excerpt (never raw form values/PII) so the Agent can
    # understand non-form pages (job descriptions, regional/school portals, login notices).
    page_text_excerpt: str = ""
    observed_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def get_element(self, element_id: str) -> ObservedElement | None:
        for el in self.elements:
            if el.element_id == element_id:
                return el
        return None


# --- Tool Argument Contracts (08_Agent §6) ---


class NavigateArgs(StrictModel):
    approved_url_ref: str = Field(min_length=1)


class FillArgs(StrictModel):
    observation_id: str = Field(min_length=1)
    element_id: str = Field(min_length=1)
    value_ref: str = Field(min_length=1)
    option_label: str | None = Field(default=None, max_length=120)


class SelectArgs(StrictModel):
    observation_id: str = Field(min_length=1)
    element_id: str = Field(min_length=1)
    option_id: str = Field(min_length=1)


class ClickArgs(StrictModel):
    observation_id: str = Field(min_length=1)
    element_id: str = Field(min_length=1)
    intent: SafeClickIntent


class UploadArgs(StrictModel):
    observation_id: str = Field(min_length=1)
    element_id: str = Field(min_length=1)
    attachment_ref: str = Field(min_length=1)


class VerifyFieldArgs(StrictModel):
    observation_id: str = Field(min_length=1)
    element_id: str = Field(min_length=1)
    value_ref: str = Field(min_length=1)


# --- Unified Tool Result Contract (08_Agent §6 / SPRINT_01 §4) ---


class ToolResult(StrictModel):
    status: Literal["ok", "error", "denied"]
    code: str
    observation_id: str | None = None
    evidence_ref: str | None = None
    safe_message: str
