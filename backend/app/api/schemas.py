"""Strict Pydantic request/response DTOs for ApplyAgent Local REST API (07_DB §7)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from backend.app.domain.models import SensitivityLevel, StrictModel


class CompanyCreateRequest(StrictModel):
    name: str = Field(min_length=1, max_length=200)
    category: str = Field(min_length=1, max_length=64)
    industry: str = Field(min_length=1, max_length=100)
    career_url: str = Field(min_length=8, max_length=1024)
    source: str = Field(default="manual", min_length=1, max_length=100)
    group_name: str | None = Field(default=None, max_length=200)
    ats_hint: str | None = Field(default=None, max_length=64)


class JobImportRequest(StrictModel):
    company_name: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=200)
    apply_url: str = Field(min_length=8, max_length=2048)
    company_id: str | None = None
    external_id: str | None = Field(default=None, max_length=120)
    batch_name: str | None = Field(default=None, max_length=120)
    location: str | None = Field(default=None, max_length=120)
    source: str = Field(default="manual_url", max_length=64)


class ProfileFieldPatchRequest(StrictModel):
    value: str = Field(min_length=1, max_length=4000)
    expected_revision: int = Field(ge=0)
    sensitivity: SensitivityLevel | None = None
    expires_at: str | None = None


class ProfileFieldUpsertRequest(StrictModel):
    field_key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$", max_length=64)
    entity_key: str = Field(default="self", pattern=r"^[a-z][a-z0-9_]{0,31}$", max_length=32)
    value: str = Field(min_length=1, max_length=4000)
    sensitivity: SensitivityLevel = SensitivityLevel.PUBLIC
    expires_at: str | None = None


class ProfileRevisionConfirmRequest(StrictModel):
    revision_id: str = Field(min_length=1, max_length=120)


class MemoryCreateRequest(StrictModel):
    mem_key: str = Field(min_length=1, max_length=120)
    kind: Literal["profile", "private", "preference", "semantic", "episodic"] = "preference"
    value: str = Field(min_length=1, max_length=4000)
    scope_type: Literal["task_only", "job_scope", "profile"] = "profile"
    scope_id: str = Field(default="global", min_length=1, max_length=120)
    sensitivity: SensitivityLevel = SensitivityLevel.PUBLIC
    expires_at: str | None = None


class MemoryPatchRequest(StrictModel):
    expected_revision: int = Field(ge=1)
    value: str | None = Field(default=None, min_length=1, max_length=4000)
    accept_conflict: bool | None = None
    expires_at: str | None = None


class TaskCreateRequest(StrictModel):
    apply_url: str = Field(min_length=8, max_length=2048)
    company_name: str = Field(default="未知企业", min_length=1, max_length=200)
    title: str = Field(default="校招岗位", min_length=1, max_length=200)
    resume_version_id: str | None = Field(default=None, max_length=120)
    form_type: Literal["standard", "dynamic", "multistep"] = "standard"
    application_key: str | None = Field(default=None, max_length=120)
    company_id: str | None = None
    external_id: str | None = Field(default=None, max_length=120)
    batch_name: str | None = Field(default=None, max_length=120)
    confirm_duplicate: bool = False
    # Explicit user confirmation that this task may access the pasted HTTPS site
    # using the user's own account (required for origins not yet authorized).
    site_authorized: bool = False


class AuthorizedSiteRevokeRequest(StrictModel):
    origin: str = Field(min_length=8, max_length=300)


class ExpectedRevisionRequest(StrictModel):
    expected_revision: int = Field(ge=0)


class VerifyTaskRequest(StrictModel):
    expected_revision: int = Field(ge=0)
    manual_outcome: Literal["succeeded", "failed"] | None = None


class HumanAnswerRequest(StrictModel):
    request_id: str = Field(min_length=1, max_length=120)
    answer: str = Field(min_length=1, max_length=4000)
    remember_scope: Literal["task_only", "job_scope", "profile"] = "task_only"
    sensitivity: SensitivityLevel = SensitivityLevel.PUBLIC
    expires_at: str | None = None
    expected_revision: int = Field(ge=0)


class ReviewApproveRequest(StrictModel):
    review_id: str = Field(min_length=1, max_length=120)
    digest: str = Field(min_length=8, max_length=128)
    expected_revision: int = Field(ge=0)


class BrowserProfileClearRequest(StrictModel):
    profile: str | None = Field(
        default=None, pattern=r"^[a-z0-9][a-z0-9-]{0,31}$", max_length=32
    )


class LLMSettingsUpdateRequest(StrictModel):
    mode: Literal["off", "local", "cloud", "hybrid"] = "hybrid"
    local_base_url: str = Field(min_length=8, max_length=512)
    local_model: str = Field(min_length=1, max_length=128)
    cloud_base_url: str = Field(min_length=8, max_length=512)
    cloud_model: str = Field(min_length=1, max_length=128)
    cloud_api_key: str | None = Field(default=None, max_length=512)
    clear_cloud_api_key: bool = False


class LLMConnectionTestRequest(StrictModel):
    target: Literal["local", "cloud"]
    base_url: str = Field(min_length=8, max_length=512)
    model: str = Field(min_length=1, max_length=128)
    api_key: str | None = Field(default=None, max_length=512)


class CareerAnalysisRequest(StrictModel):
    job_id: str | None = Field(default=None, max_length=120)
    task_id: str | None = Field(default=None, max_length=120)
    jd_text: str | None = Field(default=None, max_length=6000)


class DiscoverySearchRequest(StrictModel):
    keyword: str = Field(default="", max_length=60)
    city: str = Field(default="", max_length=40)
    source_ids: list[str] | None = Field(default=None, max_length=20)
    limit: int = Field(default=20, ge=1, le=200)


class DiscoveryImportDocRequest(StrictModel):
    url: str = Field(min_length=8, max_length=2048)
    keyword: str = Field(default="", max_length=60)
    city: str = Field(default="", max_length=40)
    limit: int = Field(default=100, ge=1, le=300)


class DiscoveryImportFileRequest(StrictModel):
    file_path: str = Field(min_length=1, max_length=1024)
    keyword: str = Field(default="", max_length=60)
    city: str = Field(default="", max_length=40)
    limit: int = Field(default=100, ge=1, le=300)


class ChatMessageSendRequest(StrictModel):
    content: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, max_length=120)
    task_id: str | None = Field(default=None, max_length=120)


class VerificationCodeRequest(StrictModel):
    code: str = Field(min_length=4, max_length=8)
    request_id: str | None = Field(default=None, max_length=120)
    expected_revision: int = Field(ge=0)


class ApplicationListItemCreateRequest(StrictModel):
    apply_url: str = Field(max_length=2048)
    company_name: str | None = Field(default=None, max_length=200)
    title: str | None = Field(default=None, max_length=200)
    resume_version_id: str | None = Field(default=None, max_length=120)
    batch_name: str | None = Field(default=None, max_length=120)
    external_id: str | None = Field(default=None, max_length=120)
    confirm_duplicate: bool = False


class ApplicationListCreateRequest(StrictModel):
    name: str | None = Field(default=None, max_length=120)
    site_authorized: bool = False
    auto_start: bool = False
    items: list[ApplicationListItemCreateRequest] = Field(min_length=1, max_length=100)


class ApplicationListAppendRequest(StrictModel):
    expected_revision: int = Field(ge=0)
    site_authorized: bool = False
    auto_start: bool = False
    items: list[ApplicationListItemCreateRequest] = Field(min_length=1, max_length=100)


class ApplicationListReorderRequest(StrictModel):
    expected_revision: int = Field(ge=0)
    item_ids: list[str] = Field(min_length=1, max_length=100)


class BackupRestoreRequest(StrictModel):
    staged_name: str = Field(pattern=r"^restore-[a-f0-9]{12}\.zip$", max_length=64)


class VerificationCodeSendRequest(StrictModel):
    request_id: str | None = Field(default=None, max_length=120)
    expected_revision: int | None = Field(default=None, ge=0)
