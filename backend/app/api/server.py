"""Local FastAPI REST API + Persistent SSE server (S03-04 & S03-05 / 07_DB §7-8).

Binds strictly to loopback (127.0.0.1) with per-startup session token authentication,
Host/Origin validation, Idempotency-Key support, optimistic revision concurrency checks,
unified error envelopes, and sanitized monotonic SSE streaming with Last-Event-ID replay.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import threading
import uuid
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from typing import Any, Literal
import uvicorn
from fastapi import FastAPI, File, Form, Header, Query, Request, UploadFile
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse

from backend.app.api.runtime import (
    AppRuntime,
    is_manual_takeover_request,
    request_interaction,
    sms_controls_meta,
)
from backend.app.api.schemas import (
    ApplicationListAppendRequest,
    ApplicationListCreateRequest,
    ApplicationListReorderRequest,
    AuthorizedSiteRevokeRequest,
    BackupRestoreRequest,
    BrowserProfileClearRequest,
    CareerAnalysisRequest,
    ChatMessageSendRequest,
    CompanyCreateRequest,
    DiscoveryImportDocRequest,
    DiscoveryImportFileRequest,
    DiscoverySearchRequest,
    ExpectedRevisionRequest,
    HumanAnswerRequest,
    JobImportRequest,
    LLMConnectionTestRequest,
    LLMSettingsUpdateRequest,
    MemoryCreateRequest,
    MemoryPatchRequest,
    ProfileFieldPatchRequest,
    ProfileFieldUpsertRequest,
    ProfileRevisionConfirmRequest,
    ReviewApproveRequest,
    TaskCreateRequest,
    VerificationCodeRequest,
    VerificationCodeSendRequest,
    VerifyTaskRequest,
)
from backend.app.api.security import LocalSecurityMiddleware
from backend.app.config import AppConfig
from backend.app.domain.exceptions import (
    ApplyAgentError,
    AuthRequiredError,
    IdempotencyConflictError,
    InvalidStateTransitionError,
    MemoryConflictError,
    PolicyDeniedError,
    ReviewStaleError,
    RevisionConflictError,
    VaultUnavailableError,
)
from backend.app.domain.models import SensitivityLevel
from backend.app.domain.state_machine import TaskState
from backend.app.memory.memory_service import MemoryEntryRecord
from backend.app.memory.resolver import is_ephemeral_element_key
from backend.app.memory.resume_parser import is_resume_deferral_answer
from backend.app.persistence.idempotency import compute_request_digest
from backend.app.policy.site_authorization import canonical_https_origin
from backend.app.persistence.repositories import TaskEventRecord, TaskRecord
from backend.app.registry.service import (
    CompanyRecord,
    JobRecord,
    derive_application_key,
    normalize_apply_url,
)
from backend.app.tasks.agent_activity import build_task_activity
from backend.app.vault.service import StoredVaultAttachment

_TERMINAL_STATES = {TaskState.SUCCEEDED, TaskState.FAILED, TaskState.CANCELLED}
_PROFILE_ATTACHMENT_PURPOSE_PREFIX = "profile_attachment:"
_PROFILE_ATTACHMENT_CATEGORIES = ("transcript", "certificate", "portfolio", "other")


def _serialize_profile_attachment(att: StoredVaultAttachment) -> dict[str, Any]:
    category = att.purpose.removeprefix(_PROFILE_ATTACHMENT_PURPOSE_PREFIX)
    return {
        "attachment_id": att.id,
        "display_name": att.display_name,
        "mime": att.mime,
        "size_bytes": att.size_bytes,
        "category": category if category in _PROFILE_ATTACHMENT_CATEGORIES else "other",
        "created_at": att.created_at,
    }


def _trace_id() -> str:
    return f"tr-{uuid.uuid4().hex[:12]}"


def _error_response(
    status_code: int,
    *,
    code: str,
    message: str,
    retryable: bool = False,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    err: dict[str, Any] = {
        "code": code,
        "message": message,
        "retryable": retryable,
        "trace_id": _trace_id(),
    }
    if details:
        err["details"] = details
    return JSONResponse(status_code=status_code, content={"error": err})


def _status_for_exception(exc: ApplyAgentError) -> int:
    if isinstance(exc, AuthRequiredError):
        return 401
    if isinstance(exc, VaultUnavailableError) or exc.code in (
        "VAULT_UNAVAILABLE",
        "WORKER_UNAVAILABLE",
    ):
        return 503
    if isinstance(
        exc,
        (
            InvalidStateTransitionError,
            RevisionConflictError,
            ReviewStaleError,
            IdempotencyConflictError,
            MemoryConflictError,
        ),
    ) or exc.code in (
        "STATE_CONFLICT",
        "VERSION_CONFLICT",
        "DUPLICATE_APPLICATION",
        "REVIEW_STALE",
        "IDEMPOTENCY_CONFLICT",
        "MEMORY_CONFLICT",
    ):
        return 409
    if exc.code == "RESOURCE_NOT_FOUND":
        return 404
    if exc.code == "FILE_TOO_LARGE":
        return 413
    if exc.code == "UNSUPPORTED_FILE":
        return 415
    if exc.code in ("INVALID_URL", "INVALID_INPUT"):
        return 400
    if isinstance(exc, PolicyDeniedError):
        return 403
    return 400


def _serialize_company(c: CompanyRecord) -> dict[str, Any]:
    return {
        "id": c.id,
        "name": c.name,
        "group_name": c.group_name,
        "category": c.category,
        "industry": c.industry,
        "career_url": c.career_url,
        "ats_hint": c.ats_hint,
        "source": c.source,
        "validity_status": c.validity_status,
        "verified_at": c.verified_at,
        "created_at": c.created_at,
        "updated_at": c.updated_at,
    }


def _serialize_job(j: JobRecord) -> dict[str, Any]:
    return {
        "id": j.id,
        "company_id": j.company_id,
        "company_name": j.company_name,
        "external_id": j.external_id,
        "title": j.title,
        "batch_name": j.batch_name,
        "apply_url": j.apply_url,
        "canonical_key": j.canonical_key,
        "location": j.location,
        "source": j.source,
        "observed_at": j.observed_at,
    }


def _serialize_memory(m: MemoryEntryRecord, runtime: AppRuntime) -> dict[str, Any]:
    masked = (
        "[SENSITIVE_MASKED]"
        if m.sensitivity.value in ("private", "secret") or m.value_vault_ref
        else runtime.redaction.sanitize_text(m.value_plain or "")
    )
    return {
        "id": m.id,
        "mem_key": m.mem_key,
        "kind": m.kind,
        "masked_value": masked,
        "scope_type": m.scope_type,
        "scope_id": m.scope_id,
        "source_ref": m.source_ref,
        "sensitivity": m.sensitivity.value,
        "status": m.status,
        "version": m.version,
        "expires_at": m.expires_at,
        "updated_at": m.updated_at,
    }


def _serialize_task(t: TaskRecord, runtime: AppRuntime) -> dict[str, Any]:
    return {
        "task_id": t.id,
        "job_ref": t.job_ref,
        "resume_version_id": t.profile_fixture_ref,
        "allowed_origin": t.allowed_origin,
        "form_type": t.form_type,
        "application_key": t.application_key,
        "state": t.state.value,
        "revision": t.revision,
        "thread_id": t.thread_id,
        "control_request": t.control_request,
        "error_code": t.error_code,
        "checkpoint_ref": t.checkpoint_ref,
        "last_event_id": runtime.store.get_latest_event_id(t.id),
        "created_at": t.created_at,
        "updated_at": t.updated_at,
        "waiting_for_slot": runtime.worker.is_waiting_for_slot(t.id),
    }


def _format_sse_frame(ev: TaskEventRecord, runtime: AppRuntime) -> str:
    body = {
        "task_id": ev.task_id,
        "revision": ev.revision,
        "timestamp": ev.created_at,
        "payload": runtime.redaction.sanitize_payload(ev.payload),
    }
    data_str = json.dumps(body, ensure_ascii=False, sort_keys=True)
    if runtime.redaction.find_leaks(data_str):
        raise PolicyDeniedError("Blocked SSE event frame due to sensitive canary detection")
    return f"id: {ev.event_id}\nevent: {ev.type}\ndata: {data_str}\n\n"


def _validate_upload_bytes(
    data: bytes,
    *,
    content_type: str,
    filename: str,
    config: AppConfig,
    require_pdf: bool = False,
) -> str:
    if len(data) == 0:
        raise ApplyAgentError(code="INVALID_INPUT", safe_message="Uploaded file is empty")
    if len(data) > config.max_upload_bytes:
        raise PolicyDeniedError(
            f"Uploaded file exceeds max limit of {config.max_upload_bytes} bytes",
            code="FILE_TOO_LARGE",
        )
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    if require_pdf:
        if not data.startswith(b"%PDF-"):
            raise PolicyDeniedError(
                "Uploaded resume must be a valid PDF file (%PDF- magic required)",
                code="UNSUPPORTED_FILE",
            )
        return "application/pdf"

    if mime not in config.allowed_upload_mimes:
        raise PolicyDeniedError(
            f"Unsupported attachment MIME type: {mime or 'unknown'}",
            code="UNSUPPORTED_FILE",
        )
    if mime == "application/pdf" and not data.startswith(b"%PDF-"):
        raise PolicyDeniedError("PDF magic bytes mismatch", code="UNSUPPORTED_FILE")
    if mime == "image/png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise PolicyDeniedError("PNG magic bytes mismatch", code="UNSUPPORTED_FILE")
    if mime == "image/jpeg" and not data.startswith(b"\xff\xd8\xff"):
        raise PolicyDeniedError("JPEG magic bytes mismatch", code="UNSUPPORTED_FILE")
    _ = filename
    return mime


def _enforce_real_site_pilot_policy(
    runtime: AppRuntime, origin: str, *, site_authorized: bool = False
) -> None:
    """Gate remote sites: require real-site mode, HTTPS, and explicit per-origin authorization.

    Legacy static pilot origins remain pre-authorized; any other public HTTPS origin is allowed
    once the user confirms authorization at task creation, and that confirmation is persisted
    (reviewable/revocable in settings) for subsequent tasks.
    """
    runtime.enforce_real_site_policy(origin, site_authorized=site_authorized)


def create_app(
    runtime: AppRuntime,
    *,
    allow_testserver_host: bool = False,
    extra_allowed_origins: set[str] | None = None,
) -> FastAPI:
    """Create the configured local-only FastAPI application (07_DB §7-8)."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        runtime.start()
        try:
            yield
        finally:
            runtime.stop()

    app = FastAPI(
        title="ApplyAgent Local API",
        version="0.5.0",
        lifespan=lifespan,
    )
    app.state.runtime = runtime
    # Serializes human-answer validation + memory write + request resolution within this process.
    _answer_lock = threading.Lock()
    # Single-flight lock for Idempotency-Key lookup -> side effect -> save (in-process atomicity).
    _idem_lock = threading.Lock()

    app.add_middleware(
        LocalSecurityMiddleware,
        session_token=runtime.session_token,
        allow_testserver_host=allow_testserver_host,
        extra_allowed_origins=extra_allowed_origins,
    )

    @app.exception_handler(ApplyAgentError)
    async def _handle_domain_error(_req: Request, exc: ApplyAgentError):
        safe_msg = runtime.redaction.sanitize_text(exc.safe_message)
        return _error_response(
            _status_for_exception(exc),
            code=exc.code,
            message=safe_msg,
            retryable=exc.retryable,
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(_req: Request, exc: RequestValidationError):
        return _error_response(
            422,
            code="VALIDATION_ERROR",
            message=f"Request validation failed ({len(exc.errors())} error(s))",
            retryable=False,
        )

    # --- Health ---

    @app.get("/api/v1/health")
    def health():
        return {
            "status": "ok",
            "worker_running": runtime.worker.is_running,
            "worker_id": runtime.worker.worker_id,
            "max_concurrent_tasks": runtime.worker.max_concurrent_tasks,
            "active_task_count": runtime.worker.active_task_count,
            "pending_task_count": runtime.worker.pending_task_count,
            "active_tasks": runtime.worker.active_tasks_snapshot(),
        }

    # --- Local / Cloud LLM Settings ---

    @app.get("/api/v1/settings/llm")
    def get_llm_settings():
        return runtime.llm_settings.get_public()

    @app.put("/api/v1/settings/llm")
    def update_llm_settings(req: LLMSettingsUpdateRequest):
        return runtime.update_llm_settings(req.model_dump())

    @app.post("/api/v1/settings/llm/test")
    def test_llm_settings(req: LLMConnectionTestRequest):
        return runtime.test_llm_connection(
            target=req.target,
            base_url=req.base_url,
            model=req.model,
            api_key=req.api_key,
        )

    # --- Local maintenance: diagnostics, backups/restore and data cleanup ---

    @app.get("/api/v1/maintenance/diagnostics")
    def get_maintenance_diagnostics():
        return runtime.diagnostics_report()

    @app.get("/api/v1/maintenance/backups")
    def list_maintenance_backups():
        return {"items": runtime.list_backups()}

    @app.post("/api/v1/maintenance/backups", status_code=201)
    def create_maintenance_backup():
        backup = runtime.create_backup()
        return {"backup": backup, "items": runtime.list_backups()}

    @app.post("/api/v1/maintenance/restore", status_code=202)
    def restore_maintenance_backup(req: BackupRestoreRequest):
        return runtime.restore_backup_from_staged(req.staged_name)

    @app.post("/api/v1/maintenance/clear-browser-profiles", status_code=202)
    def clear_all_browser_profiles():
        return runtime.clear_browser_profiles()

    # --- Authorized real sites (explicit per-origin consent, revocable) ---

    @app.get("/api/v1/sites/authorized")
    def list_authorized_sites():
        return {"items": runtime.site_auth.list_origins()}

    @app.post("/api/v1/sites/authorized/revoke")
    def revoke_authorized_site(req: AuthorizedSiteRevokeRequest):
        canonical = canonical_https_origin(req.origin)
        revoked = runtime.site_auth.revoke(canonical)
        return {"origin": canonical, "revoked": revoked}

    # --- Local site experience library (sanitized structural hints only) ---

    @app.get("/api/v1/site-experiences")
    def list_site_experiences(
        origin: str | None = None,
        limit: int = Query(default=20, ge=1, le=100),
    ):
        if origin:
            items = runtime.site_experience.list_for_origin(origin, limit=limit)
        else:
            items = runtime.site_experience.list_recent(limit=limit)
        return {"items": items}

    # --- Career analysis: resume/JD match, resume optimization, job recommendations ---

    @app.post("/api/v1/career/match")
    def career_match(req: CareerAnalysisRequest):
        return runtime.career.match_job(
            job_id=req.job_id, task_id=req.task_id, jd_text=req.jd_text
        )

    @app.post("/api/v1/career/resume-optimization")
    def career_resume_optimization(req: CareerAnalysisRequest):
        return runtime.career.optimize_resume(
            job_id=req.job_id, task_id=req.task_id, jd_text=req.jd_text
        )

    @app.get("/api/v1/career/job-recommendations")
    def career_job_recommendations(limit: int = Query(default=10, ge=1, le=20)):
        return runtime.career.recommend_jobs(limit=limit)

    # --- Job discovery (找工作: read-only search across mainstream recruitment sources) ---

    @app.get("/api/v1/discovery/sources")
    def list_discovery_sources():
        return {"items": runtime.discovery.list_sources()}

    @app.post("/api/v1/discovery/search")
    def search_discovery_jobs(req: DiscoverySearchRequest):
        return runtime.discovery.search(
            keyword=req.keyword,
            city=req.city,
            source_ids=req.source_ids,
            limit=req.limit,
        )

    @app.get("/api/v1/discovery/jobs")
    def list_discovered_jobs(limit: int = Query(default=50, ge=1, le=200)):
        return {"items": runtime.discovery.list_saved_jobs(limit=limit)}

    @app.post("/api/v1/discovery/import-doc")
    def import_discovery_doc(req: DiscoveryImportDocRequest):
        return runtime.import_jobs_from_doc_url(
            url=req.url,
            keyword=req.keyword,
            city=req.city,
            limit=req.limit,
        )

    @app.post("/api/v1/discovery/import-file")
    def import_discovery_file(req: DiscoveryImportFileRequest):
        return runtime.import_jobs_from_local_file(
            file_path=req.file_path,
            keyword=req.keyword,
            city=req.city,
            limit=req.limit,
        )

    # --- AI Assistant Chat (sanitized local context + configured cloud/local model) ---

    @app.get("/api/v1/chat/conversations")
    def list_chat_conversations(limit: int = Query(default=30, ge=1, le=100)):
        return {"items": runtime.chat.list_conversations(limit=limit)}

    @app.get("/api/v1/chat/conversations/{conversation_id}")
    def get_chat_conversation(
        conversation_id: str = PathParam(min_length=1, max_length=120),
    ):
        conversation = runtime.chat.get_conversation(conversation_id)
        messages = runtime.chat.list_messages(conversation_id, limit=200)
        return {
            "conversation": conversation,
            "messages": [
                {
                    **msg.as_dict(),
                    "content": runtime.redaction.sanitize_text(msg.content),
                }
                for msg in messages
            ],
        }

    @app.post("/api/v1/chat/messages")
    def send_chat_message(req: ChatMessageSendRequest):
        return runtime.chat_with_ai(
            content=req.content,
            conversation_id=req.conversation_id,
            task_id=req.task_id,
        )

    @app.get("/api/v1/tasks/{task_id}/chat")
    def get_task_chat(task_id: str = PathParam(min_length=1, max_length=120)):
        runtime.store.get_task(task_id)
        conversation = runtime.chat.find_task_conversation(task_id)
        steps = build_task_activity(
            task_id, store=runtime.store, redaction=runtime.redaction, limit=40
        )
        if conversation is None:
            return {"conversation": None, "messages": [], "steps": steps}
        messages = runtime.chat.list_messages(conversation["id"], limit=100)
        return {
            "conversation": conversation,
            "messages": [
                {
                    **msg.as_dict(),
                    "content": runtime.redaction.sanitize_text(msg.content),
                }
                for msg in messages
            ],
            "steps": steps,
        }

    @app.delete("/api/v1/chat/conversations/{conversation_id}")
    def delete_chat_conversation(
        conversation_id: str = PathParam(min_length=1, max_length=120),
    ):
        deleted = runtime.chat.delete_conversation(conversation_id)
        if not deleted:
            raise ApplyAgentError(
                code="RESOURCE_NOT_FOUND",
                safe_message=f"Chat conversation '{conversation_id}' not found",
            )
        return {"deleted": True, "conversation_id": conversation_id}

    # --- Companies & Jobs (FR-04 / FR-05) ---

    @app.get("/api/v1/companies")
    def list_companies(
        q: str | None = None,
        category: str | None = None,
        industry: str | None = None,
        validity_status: str | None = "active",
        limit: int = Query(default=30, ge=1, le=100),
        cursor: str | None = None,
    ):
        rows = runtime.registry.search_companies(
            q=q, category=category, industry=industry, validity_status=validity_status
        )
        if cursor:
            rows = [c for c in rows if c.name > cursor]
        page = rows[:limit]
        next_cursor = page[-1].name if len(rows) > limit else None
        return {
            "items": [_serialize_company(c) for c in page],
            "next_cursor": next_cursor,
        }

    @app.post("/api/v1/companies", status_code=201)
    def create_company(
        req: CompanyCreateRequest,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        route = "POST /api/v1/companies"
        digest = compute_request_digest(req.model_dump())
        with (_idem_lock if idempotency_key else nullcontext()):
            if idempotency_key:
                cached = runtime.idempotency.lookup(
                    route=route, request_key=idempotency_key, request_digest=digest
                )
                if cached is not None:
                    return JSONResponse(
                        status_code=cached.status_code, content=cached.response_body
                    )

            comp = runtime.registry.register_company(
                name=req.name,
                category=req.category,
                industry=req.industry,
                career_url=req.career_url,
                source=req.source,
                group_name=req.group_name,
                ats_hint=req.ats_hint,
                allow_loopback=runtime.allow_explicit_loopback,
            )
            body = _serialize_company(comp)
            if idempotency_key:
                runtime.idempotency.save(
                    route=route,
                    request_key=idempotency_key,
                    request_digest=digest,
                    status_code=201,
                    response_body=body,
                )
            return JSONResponse(status_code=201, content=body)

    @app.get("/api/v1/jobs")
    def list_jobs(
        company_id: str | None = None,
        limit: int = Query(default=30, ge=1, le=100),
        cursor: str | None = None,
    ):
        rows = runtime.registry.list_jobs(
            company_id=company_id, limit=limit + 1, cursor=cursor
        )
        page = rows[:limit]
        next_cursor = page[-1].observed_at if len(rows) > limit else None
        return {
            "items": [_serialize_job(j) for j in page],
            "next_cursor": next_cursor,
        }

    @app.post("/api/v1/jobs", status_code=201)
    def import_job(req: JobImportRequest):
        res = runtime.registry.import_job(
            company_name=req.company_name,
            title=req.title,
            apply_url=req.apply_url,
            company_id=req.company_id,
            external_id=req.external_id,
            batch_name=req.batch_name,
            location=req.location,
            source=req.source,
            allow_loopback=runtime.allow_explicit_loopback,
        )
        return {
            "job": _serialize_job(res.job),
            "is_existing_job": res.is_existing_job,
            "duplicate_warning": (
                {
                    "code": res.duplicate_warning.code,
                    "existing_job_id": res.duplicate_warning.existing_job_id,
                    "existing_task_id": res.duplicate_warning.existing_task_id,
                    "existing_result": res.duplicate_warning.existing_result,
                    "message": res.duplicate_warning.safe_message,
                }
                if res.duplicate_warning is not None
                else None
            ),
        }

    # --- Resumes, Profile & Attachments (FR-01 / FR-02) ---

    @app.post("/api/v1/resumes", status_code=201)
    async def upload_resume(file: UploadFile = File(...)):
        data = await file.read()
        _validate_upload_bytes(
            data,
            content_type=file.content_type or "application/pdf",
            filename=file.filename or "resume.pdf",
            config=runtime.config,
            require_pdf=True,
        )
        rep = runtime.profile.import_resume_pdf(
            pdf_bytes=data,
            display_name=Path(file.filename or "resume.pdf").name,
        )
        # Best-effort LLM deep structuring on upload (fills missing structured sections without
        # overwriting confirmed user edits; zero PII sent to LLM).
        try:
            runtime.smart_parse_resume_to_profile(
                resume_version_id=rep.resume_version_id,
                overwrite_existing=False,
            )
        except Exception:
            pass
        return {
            "resume_id": rep.resume_version_id,
            "attachment_id": rep.attachment.id,
            "vault_ref": rep.attachment.vault_ref,
            "parse_status": rep.parse_result.parse_status,
            "page_count": rep.parse_result.page_count,
            "pending_revision_ids": rep.created_pending_ids,
            "skipped_identical": rep.skipped_identical,
            "diffs": [
                {
                    "field_key": d.field_key,
                    "entity_key": d.entity_key,
                    "existing_masked": d.existing_masked,
                    "incoming_masked": d.incoming_masked,
                    "pending_revision_id": d.pending_revision_id,
                }
                for d in rep.diffs
            ],
        }

    @app.get("/api/v1/resumes")
    def list_resumes(limit: int = Query(default=30, ge=1, le=100)):
        return {"items": runtime.profile.list_resume_versions(limit=limit)}

    @app.post("/api/v1/resumes/ai-reparse")
    def ai_reparse_resume():
        return runtime.smart_parse_resume_to_profile(overwrite_existing=True)

    @app.get("/api/v1/resumes/{resume_id}")
    def get_resume(resume_id: str):
        return runtime.profile.get_resume_version(resume_id)

    @app.post("/api/v1/profile/revisions/confirm")
    def confirm_profile_revision(req: ProfileRevisionConfirmRequest):
        rev = runtime.profile.confirm_revision(req.revision_id)
        return {
            "revision_id": rev.id,
            "field_id": rev.field_id,
            "field_key": rev.field_key,
            "entity_key": rev.entity_key,
            "version": rev.version,
            "status": rev.status,
            "sensitivity": rev.sensitivity.value,
        }

    @app.get("/api/v1/profile/fields")
    def list_profile_fields(scope: str | None = None):
        items = runtime.profile.list_fields(entity_key=scope)
        return {"items": items}

    @app.post("/api/v1/profile/fields", status_code=201)
    def upsert_profile_field(req: ProfileFieldUpsertRequest):
        rev = runtime.profile.upsert_confirmed_field(
            field_key=req.field_key,
            entity_key=req.entity_key,
            value=req.value,
            sensitivity=req.sensitivity,
            source_type="user_confirmed",
            source_ref="api:user_edit",
            expires_at=req.expires_at,
        )
        return {
            "field_id": rev.field_id,
            "revision_id": rev.id,
            "field_key": rev.field_key,
            "entity_key": rev.entity_key,
            "version": rev.version,
            "status": rev.status,
            "sensitivity": rev.sensitivity.value,
        }

    @app.post("/api/v1/profile/photo", status_code=201)
    async def upload_profile_photo(file: UploadFile = File(...)):
        data = await file.read()
        mime = _validate_upload_bytes(
            data,
            content_type=file.content_type or "",
            filename=file.filename or "photo",
            config=runtime.config,
            require_pdf=False,
        )
        if mime not in ("image/png", "image/jpeg"):
            raise PolicyDeniedError(
                "Profile photo must be PNG or JPEG image",
                code="UNSUPPORTED_FILE",
            )
        att = runtime.vault.store_attachment(
            data=data,
            display_name=Path(file.filename or "photo").name,
            mime=mime,
            purpose="profile_photo",
        )
        rev = runtime.profile.upsert_confirmed_field(
            field_key="photo",
            entity_key="self",
            value=att.vault_ref,
            sensitivity=SensitivityLevel.SECRET,
            source_type="user_confirmed",
            source_ref="api:photo_upload",
        )
        return {
            "field_id": rev.field_id,
            "revision_id": rev.id,
            "field_key": rev.field_key,
            "entity_key": rev.entity_key,
            "version": rev.version,
            "status": rev.status,
            "sensitivity": rev.sensitivity.value,
            "display_name": att.display_name,
            "mime": att.mime,
            "size_bytes": att.size_bytes,
        }

    @app.patch("/api/v1/profile/fields/{field_id}")
    def patch_profile_field(field_id: str, req: ProfileFieldPatchRequest):
        rev = runtime.profile.update_field_by_id(
            field_id,
            value=req.value,
            expected_revision=req.expected_revision,
            sensitivity=req.sensitivity,
            expires_at=req.expires_at,
        )
        return {
            "field_id": rev.field_id,
            "revision_id": rev.id,
            "field_key": rev.field_key,
            "entity_key": rev.entity_key,
            "version": rev.version,
            "status": rev.status,
            "sensitivity": rev.sensitivity.value,
        }

    @app.delete("/api/v1/profile/entities/{entity_key}")
    def delete_profile_entity(
        entity_key: str = PathParam(pattern=r"^(?:family|edu|work|proj|award|campus|paper|lang)_[0-9]{1,3}$"),
    ):
        deleted = runtime.profile.delete_entity(entity_key)
        return {"entity_key": entity_key, "deleted": deleted}

    @app.get("/api/v1/profile/attachments")
    def list_profile_attachments():
        attachments = runtime.vault.list_attachments(
            purpose_prefix=_PROFILE_ATTACHMENT_PURPOSE_PREFIX
        )
        return {"items": [_serialize_profile_attachment(att) for att in attachments]}

    @app.post("/api/v1/profile/attachments", status_code=201)
    async def upload_profile_attachment(
        file: UploadFile = File(...),
        category: Literal["transcript", "certificate", "portfolio", "other"] = Form(
            default="other"
        ),
    ):
        data = await file.read()
        mime = _validate_upload_bytes(
            data,
            content_type=file.content_type or "",
            filename=file.filename or "attachment",
            config=runtime.config,
            require_pdf=False,
        )
        att = runtime.vault.store_attachment(
            data=data,
            display_name=Path(file.filename or "attachment").name,
            mime=mime,
            purpose=f"{_PROFILE_ATTACHMENT_PURPOSE_PREFIX}{category}",
        )
        return _serialize_profile_attachment(att)

    @app.delete("/api/v1/profile/attachments/{attachment_id}")
    def delete_profile_attachment(
        attachment_id: str = PathParam(pattern=r"^att-[0-9a-f]{12}$"),
    ):
        att = runtime.vault.get_attachment(attachment_id)
        if not att.purpose.startswith(_PROFILE_ATTACHMENT_PURPOSE_PREFIX):
            raise PolicyDeniedError(
                "Only profile attachments can be deleted through this endpoint"
            )
        deleted = runtime.vault.delete_attachment(att.vault_ref)
        return {"attachment_id": att.id, "deleted": deleted}

    @app.post("/api/v1/attachments", status_code=201)
    async def upload_attachment(
        file: UploadFile = File(...),
        purpose: str = Form(default="supporting"),
    ):
        data = await file.read()
        mime = _validate_upload_bytes(
            data,
            content_type=file.content_type or "",
            filename=file.filename or "attachment",
            config=runtime.config,
            require_pdf=False,
        )
        att = runtime.vault.store_attachment(
            data=data,
            display_name=Path(file.filename or "attachment").name,
            mime=mime,
            purpose=purpose,
        )
        return {
            "attachment_id": att.id,
            "vault_ref": att.vault_ref,
            "display_name": att.display_name,
            "mime": att.mime,
            "size_bytes": att.size_bytes,
            "sha256": att.sha256,
            "purpose": att.purpose,
        }

    # --- Continuous Memories (FR-03) ---

    @app.get("/api/v1/memories")
    def list_memories(
        kind: str | None = None,
        status: str | None = None,
        q: str | None = None,
        limit: int = Query(default=30, ge=1, le=100),
        cursor: str | None = None,
    ):
        if q and q.strip():
            hits = runtime.memory.search_semantic(q.strip(), limit=limit)
            return {
                "items": [_serialize_memory(m, runtime) for m in hits],
                "next_cursor": None,
            }
        rows = runtime.memory.list_memories(
            kind=kind, status=status, limit=limit + 1, cursor=cursor
        )
        page = rows[:limit]
        next_cursor = page[-1].updated_at if len(rows) > limit else None
        return {
            "items": [_serialize_memory(m, runtime) for m in page],
            "next_cursor": next_cursor,
        }

    @app.post("/api/v1/memories", status_code=201)
    def create_memory(req: MemoryCreateRequest):
        res = runtime.memory.write_memory(
            mem_key=req.mem_key,
            kind=req.kind,
            value=req.value,
            scope_type=req.scope_type,
            scope_id=req.scope_id,
            source_ref="api:user_confirmed",
            sensitivity=req.sensitivity,
            confirm=True,
            expires_at=req.expires_at,
        )
        return {
            "outcome": res.outcome,
            "memory": _serialize_memory(res.entry, runtime),
        }

    @app.get("/api/v1/memories/{memory_id}")
    def get_memory(memory_id: str):
        return _serialize_memory(runtime.memory.get_memory(memory_id), runtime)

    @app.patch("/api/v1/memories/{memory_id}")
    def patch_memory(memory_id: str, req: MemoryPatchRequest):
        updated = runtime.memory.update_memory(
            memory_id,
            expected_revision=req.expected_revision,
            value=req.value,
            accept_conflict=req.accept_conflict,
            expires_at=req.expires_at,
        )
        return _serialize_memory(updated, runtime)

    @app.delete("/api/v1/memories/{memory_id}")
    def delete_memory(memory_id: str):
        deleted = runtime.memory.delete_memory(memory_id)
        if not deleted:
            raise ApplyAgentError(
                code="RESOURCE_NOT_FOUND",
                safe_message=f"Memory entry '{memory_id}' not found",
            )
        return {"deleted": True, "memory_id": memory_id}

    # --- Tasks Lifecycle, Control, Answers, Review, Approve, Verify (07_DB §7) ---

    @app.post("/api/v1/tasks", status_code=201)
    def create_task(
        req: TaskCreateRequest,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        route = "POST /api/v1/tasks"
        digest = compute_request_digest(req.model_dump())
        with (_idem_lock if idempotency_key else nullcontext()):
            if idempotency_key:
                cached = runtime.idempotency.lookup(
                    route=route, request_key=idempotency_key, request_digest=digest
                )
                if cached is not None:
                    return JSONResponse(
                        status_code=cached.status_code, content=cached.response_body
                    )

            origin, _ = normalize_apply_url(
                req.apply_url, allow_loopback=runtime.allow_explicit_loopback
            )
            _enforce_real_site_pilot_policy(
                runtime, origin, site_authorized=req.site_authorized
            )
            if req.resume_version_id:
                # Validate the referenced resume version exists (404 RESOURCE_NOT_FOUND otherwise)
                runtime.profile.get_resume_version(req.resume_version_id)
            imp = runtime.registry.import_job(
                company_name=req.company_name,
                title=req.title,
                apply_url=req.apply_url,
                company_id=req.company_id,
                external_id=req.external_id,
                batch_name=req.batch_name,
                allow_loopback=runtime.allow_explicit_loopback,
            )
            if imp.duplicate_warning is not None and not req.confirm_duplicate:
                return _error_response(
                    409,
                    code="DUPLICATE_APPLICATION",
                    message=imp.duplicate_warning.safe_message,
                    details={
                        "existing_job_id": imp.duplicate_warning.existing_job_id,
                        "existing_task_id": imp.duplicate_warning.existing_task_id,
                        "existing_result": imp.duplicate_warning.existing_result,
                    },
                )

            task_id = f"task-{uuid.uuid4().hex[:12]}"
            url_ref = runtime.register_task_urls(task_id, imp.job.apply_url)
            app_key = req.application_key or derive_application_key(
                imp.job.apply_url, imp.job.id
            )
            task = runtime.store.create_task(
                task_id=task_id,
                job_ref=imp.job.id,
                profile_fixture_ref=req.resume_version_id or "live:default",
                apply_url_ref=url_ref,
                allowed_origin=origin,
                form_type=req.form_type,
                application_key=app_key,
            )
            body = {
                "task_id": task.id,
                "job_id": imp.job.id,
                "state": task.state.value,
                "revision": task.revision,
                "duplicate_warning": (
                    imp.duplicate_warning.code if imp.duplicate_warning else None
                ),
            }
            if idempotency_key:
                runtime.idempotency.save(
                    route=route,
                    request_key=idempotency_key,
                    request_digest=digest,
                    status_code=201,
                    response_body=body,
                )
            return JSONResponse(status_code=201, content=body)

    @app.get("/api/v1/tasks")
    def list_tasks(
        state: str | None = None,
        limit: int = Query(default=30, ge=1, le=100),
        cursor: str | None = None,
    ):
        rows = runtime.store.list_tasks(state=state, limit=limit + 1, cursor=cursor)
        page = rows[:limit]
        next_cursor = page[-1].created_at if len(rows) > limit else None
        return {
            "items": [_serialize_task(t, runtime) for t in page],
            "next_cursor": next_cursor,
        }

    @app.get("/api/v1/human-inbox")
    def human_inbox():
        """Centralized inbox: tasks needing human attention with their pending requests."""
        items: list[dict[str, Any]] = []
        total_pending = 0
        for state in (
            TaskState.WAITING_HUMAN,
            TaskState.REVIEW,
            TaskState.VERIFYING,
        ):
            for task in runtime.store.list_tasks(state=state.value, limit=100):
                pending_reqs = (
                    runtime.store.list_human_requests(task.id, status="pending")
                    if state == TaskState.WAITING_HUMAN
                    else []
                )
                total_pending += len(pending_reqs)
                latest_rev = runtime.store.get_latest_review(task.id)
                data = _serialize_task(task, runtime)
                data["pending_request_count"] = len(pending_reqs)
                data["latest_review_id"] = latest_rev.id if latest_rev else None
                data["latest_review_status"] = latest_rev.status if latest_rev else None
                data["pending_requests"] = [
                    {
                        "request_id": r.id,
                        "kind": r.kind,
                        "field_key": r.field_key,
                        "field_label": r.field_label,
                        "required": r.required,
                        "status": r.status,
                        "remember_scope": r.remember_scope,
                        "created_at": r.created_at,
                        "interaction": request_interaction(r),
                        "question": runtime.redaction.sanitize_text(
                            str((r.question_schema or {}).get("question") or "")
                        ),
                        "suggested_answer": runtime.redaction.sanitize_text(
                            str((r.question_schema or {}).get("suggested_answer") or "")
                        ),
                        "sms_controls": sms_controls_meta(r.question_schema),
                    }
                    for r in pending_reqs
                ]
                items.append(data)
        items.sort(key=lambda item: str(item["updated_at"]), reverse=True)
        return {"items": items, "total_pending_requests": total_pending}

    @app.get("/api/v1/tasks/{task_id}")
    def get_task(task_id: str):
        task = runtime.store.get_task(task_id)
        pending_reqs = runtime.store.list_human_requests(task_id, status="pending")
        latest_rev = runtime.store.get_latest_review(task_id)
        data = _serialize_task(task, runtime)
        data["pending_request_count"] = len(pending_reqs)
        data["latest_review_id"] = latest_rev.id if latest_rev else None
        data["latest_review_status"] = latest_rev.status if latest_rev else None
        return data

    @app.post("/api/v1/tasks/{task_id}/start", status_code=202)
    def start_task(task_id: str, req: ExpectedRevisionRequest):
        claimed = runtime.worker.request_start(
            task_id, expected_revision=req.expected_revision
        )
        return _serialize_task(claimed, runtime)

    @app.post("/api/v1/tasks/{task_id}/pause", status_code=202)
    def pause_task(task_id: str, req: ExpectedRevisionRequest):
        updated = runtime.worker.request_pause(
            task_id, expected_revision=req.expected_revision
        )
        return _serialize_task(updated, runtime)

    @app.post("/api/v1/tasks/{task_id}/resume", status_code=202)
    def resume_task(task_id: str, req: ExpectedRevisionRequest):
        updated = runtime.worker.request_resume(
            task_id, expected_revision=req.expected_revision
        )
        return _serialize_task(updated, runtime)

    @app.post("/api/v1/tasks/{task_id}/cancel", status_code=202)
    def cancel_task(task_id: str, req: ExpectedRevisionRequest):
        updated = runtime.worker.request_cancel(
            task_id, expected_revision=req.expected_revision
        )
        return _serialize_task(updated, runtime)

    @app.post("/api/v1/tasks/{task_id}/retry", status_code=202)
    def retry_task(task_id: str, req: ExpectedRevisionRequest):
        task = runtime.store.get_task(task_id)
        try:
            job = runtime.registry.get_job(task.job_ref)
            runtime.register_task_urls(task.id, job.apply_url)
        except ApplyAgentError:
            pass
        updated = runtime.worker.request_retry(
            task_id, expected_revision=req.expected_revision
        )
        return _serialize_task(updated, runtime)

    @app.get("/api/v1/tasks/{task_id}/requests")
    def list_task_requests(task_id: str, status: str | None = "pending"):
        runtime.store.get_task(task_id)  # 404 check
        reqs = runtime.store.list_human_requests(
            task_id, status=None if status == "all" else status
        )
        return {
            "items": [
                {
                    "request_id": r.id,
                    "kind": r.kind,
                    "field_key": r.field_key,
                    "field_label": r.field_label,
                    "required": r.required,
                    "status": r.status,
                    "remember_scope": r.remember_scope,
                    "created_at": r.created_at,
                    "resolved_at": r.resolved_at,
                    "interaction": request_interaction(r),
                    "question": runtime.redaction.sanitize_text(
                        str((r.question_schema or {}).get("question") or "")
                    ),
                    "suggested_answer": runtime.redaction.sanitize_text(
                        str((r.question_schema or {}).get("suggested_answer") or "")
                    ),
                    "sms_controls": sms_controls_meta(r.question_schema),
                }
                for r in reqs
            ]
        }

    @app.post("/api/v1/tasks/{task_id}/answers", status_code=202)
    def answer_human_request(
        task_id: str,
        req: HumanAnswerRequest,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        route = f"POST /api/v1/tasks/{task_id}/answers"
        digest = compute_request_digest(req.model_dump())
        with (_idem_lock if idempotency_key else nullcontext()):
            if idempotency_key:
                cached = runtime.idempotency.lookup(
                    route=route, request_key=idempotency_key, request_digest=digest
                )
                if cached is not None:
                    return JSONResponse(
                        status_code=cached.status_code, content=cached.response_body
                    )

            source_ref = f"human_answer:{task_id}:{req.request_id}"

            with _answer_lock:
                task = runtime.store.get_task(task_id)
                all_reqs = runtime.store.list_human_requests(task_id)
                target_req = next((r for r in all_reqs if r.id == req.request_id), None)
                if target_req is None:
                    raise ApplyAgentError(
                        code="RESOURCE_NOT_FOUND",
                        safe_message=f"Human request '{req.request_id}' not found",
                    )
                if is_manual_takeover_request(target_req):
                    # Never store passwords/verification codes as answers/memories: takeover
                    # requests may only be confirmed after the user handles them in the browser.
                    raise InvalidStateTransitionError(
                        "Login/captcha/page takeover requests must be confirmed in the visible browser via takeover/continue; answers are never stored"
                    )

                answer_ref = f"live:{target_req.field_key}"
                defer_to_resume = is_resume_deferral_answer(req.answer)

                if target_req.status == "resolved":
                    # Idempotent duplicate answer guard (07_DB §11): no second memory write; only the
                    # exact same answer is accepted as a replay, a different answer is a 409 conflict.
                    prior = runtime.memory.get_entry_by_source_ref(source_ref)
                    if prior is not None and prior[0] != req.answer:
                        raise InvalidStateTransitionError(
                            f"Human request '{req.request_id}' was already resolved with a different answer"
                        )
                    resolved_req, updated_task = runtime.store.resolve_human_request(
                        task_id=task_id,
                        request_id=req.request_id,
                        answer_ref=answer_ref,
                        remember_scope=target_req.remember_scope or req.remember_scope,
                        expected_task_revision=req.expected_revision,
                    )
                else:
                    if target_req.status != "pending":
                        raise InvalidStateTransitionError(
                            f"Human request '{req.request_id}' is not pending (status={target_req.status})"
                        )
                    # Validate optimistic revision BEFORE any memory side effect (07_DB §7/§9).
                    if task.revision != req.expected_revision:
                        raise RevisionConflictError(
                            f"Expected revision {req.expected_revision}, got {task.revision}"
                        )
                    effective_scope = (
                        "task_only"
                        if is_ephemeral_element_key(target_req.field_key)
                        else req.remember_scope
                    )
                    scope_id = (
                        "global"
                        if effective_scope == "profile"
                        else (task.job_ref if effective_scope == "job_scope" else task_id)
                    )
                    if defer_to_resume:
                        # Never persist "简历上有，你自己看" as a fact value; requeue so
                        # the planner resolves the field from parsed resume evidence.
                        answer_ref = f"resume_lookup:{target_req.field_key}"
                    else:
                        runtime.memory.write_memory(
                            mem_key=target_req.field_key,
                            kind="private" if req.sensitivity.value != "public" else "preference",
                            value=req.answer,
                            scope_type=effective_scope,
                            scope_id=scope_id,
                            source_ref=source_ref,
                            sensitivity=req.sensitivity,
                            confirm=True,
                            allow_overwrite=True,
                            expires_at=req.expires_at,
                        )
                        if effective_scope == "profile":
                            runtime.sync_human_answer_to_profile(
                                field_key=target_req.field_key,
                                answer=req.answer,
                                source_ref=source_ref,
                            )
                        if req.remember_scope != "task_only" and req.sensitivity == SensitivityLevel.PUBLIC:
                            try:
                                q_ctx = str((target_req.question_schema or {}).get("question") or target_req.field_label or "")
                                runtime.ingest_narrative_facts(
                                    text=req.answer,
                                    question=q_ctx,
                                    source_ref=source_ref,
                                    task_id=task_id,
                                )
                            except Exception:
                                pass
                    resolved_req, updated_task = runtime.store.resolve_human_request(
                        task_id=task_id,
                        request_id=req.request_id,
                        answer_ref=answer_ref,
                        remember_scope=req.remember_scope,
                        expected_task_revision=req.expected_revision,
                    )

            body = {
                "request_id": resolved_req.id,
                "request_status": resolved_req.status,
                "task_id": updated_task.id,
                "state": updated_task.state.value,
                "revision": updated_task.revision,
            }
            if idempotency_key:
                runtime.idempotency.save(
                    route=route,
                    request_key=idempotency_key,
                    request_digest=digest,
                    status_code=202,
                    response_body=body,
                )
            return JSONResponse(status_code=202, content=body)

    # --- Login / Captcha Human Takeover (S05-02 / BOSS-L01 / BOSS-L02) ---

    @app.post("/api/v1/tasks/{task_id}/verification-code", status_code=202)
    def submit_verification_code(task_id: str, req: VerificationCodeRequest):
        runtime.store.get_task(task_id)
        result = runtime.submit_verification_code_from_panel(
            task_id,
            code=req.code,
            request_id=req.request_id,
            expected_revision=req.expected_revision,
        )
        return result

    @app.post("/api/v1/tasks/{task_id}/verification-code/send", status_code=202)
    def send_verification_code_endpoint(
        task_id: str, req: VerificationCodeSendRequest | None = None
    ):
        runtime.store.get_task(task_id)
        body = req or VerificationCodeSendRequest()
        return runtime.send_verification_code_from_panel(
            task_id,
            request_id=body.request_id,
            expected_revision=body.expected_revision,
        )

    @app.post("/api/v1/tasks/{task_id}/takeover/continue", status_code=202)
    def continue_takeover(task_id: str, req: ExpectedRevisionRequest):
        task = runtime.store.get_task(task_id)
        if task.state != TaskState.WAITING_HUMAN:
            raise InvalidStateTransitionError(
                f"Only 'waiting_human' tasks can continue takeover (actual={task.state.value})"
            )
        if task.revision != req.expected_revision:
            raise RevisionConflictError(
                f"Expected revision {req.expected_revision}, got {task.revision}"
            )
        pending = runtime.store.list_human_requests(task_id, status="pending")
        takeover_req = next(
            (r for r in pending if is_manual_takeover_request(r)), None
        )
        if takeover_req is None:
            raise InvalidStateTransitionError(
                "No pending login/captcha takeover request for this task"
            )
        if not runtime.worker.is_running:
            raise ApplyAgentError(
                code="WORKER_UNAVAILABLE",
                safe_message="Task worker thread is not running",
                retryable=True,
            )
        # Resolve the takeover request WITHOUT writing any answer/memory value, then let the
        # graph re-observe the live page: still login/captcha -> a fresh pending request is opened;
        # otherwise execution continues automatically.
        resolved_req, queued = runtime.store.resolve_human_request(
            task_id=task_id,
            request_id=takeover_req.id,
            answer_ref=f"takeover:{takeover_req.field_key}",
            remember_scope="task_only",
            expected_task_revision=req.expected_revision,
        )
        claimed = runtime.worker.request_start(task_id, expected_revision=queued.revision)
        return {
            "task_id": claimed.id,
            "state": claimed.state.value,
            "revision": claimed.revision,
            "request_id": resolved_req.id,
            "request_status": resolved_req.status,
            "note": "已请求重新观察页面以确认登录/验证码状态",
        }

    @app.post("/api/v1/tasks/{task_id}/takeover/open", status_code=202)
    def open_takeover_window(task_id: str):
        task = runtime.worker.request_open_takeover(task_id)
        return {
            "task_id": task.id,
            "state": task.state.value,
            "open_requested": True,
        }

    @app.post("/api/v1/browser-profiles/clear", status_code=202)
    def clear_browser_profile_endpoint(req: BrowserProfileClearRequest | None = None):
        profile = (
            (req.profile if req is not None else None)
            or runtime.config.persistent_browser_profile
            or "boss"
        )
        result = runtime.worker.request_clear_browser_profile(profile)
        return result

    @app.get("/api/v1/tasks/{task_id}/review")
    def get_task_review(task_id: str):
        runtime.store.get_task(task_id)
        snap = runtime.store.get_latest_review(task_id)
        if snap is None:
            raise ApplyAgentError(
                code="RESOURCE_NOT_FOUND",
                safe_message=f"No review snapshot available for task '{task_id}'",
            )
        return {
            "review_id": snap.id,
            "task_id": snap.task_id,
            "review_revision": snap.revision,
            "target_origin": snap.target_origin,
            "digest": snap.digest,
            "status": snap.status,
            "expires_at": snap.expires_at,
            "manifest": runtime.redaction.sanitize_payload(snap.manifest),
        }

    @app.post("/api/v1/tasks/{task_id}/approve", status_code=202)
    def approve_task_review(
        task_id: str,
        req: ReviewApproveRequest,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        route = f"POST /api/v1/tasks/{task_id}/approve"
        digest = compute_request_digest(req.model_dump())
        with (_idem_lock if idempotency_key else nullcontext()):
            if idempotency_key:
                cached = runtime.idempotency.lookup(
                    route=route, request_key=idempotency_key, request_digest=digest
                )
                if cached is not None:
                    return JSONResponse(
                        status_code=cached.status_code, content=cached.response_body
                    )

            approved = runtime.worker.request_approve_and_submit(
                task_id,
                review_id=req.review_id,
                expected_digest=req.digest,
                expected_revision=req.expected_revision,
            )
            body = {
                "review_id": approved.id,
                "status": approved.status,
                "accepted": True,
                "note": "Authorization accepted; final submission is being executed and verified asynchronously",
            }
            if idempotency_key:
                runtime.idempotency.save(
                    route=route,
                    request_key=idempotency_key,
                    request_digest=digest,
                    status_code=202,
                    response_body=body,
                )
            return JSONResponse(status_code=202, content=body)

    @app.post("/api/v1/tasks/{task_id}/verify", status_code=202)
    def verify_task_submission(task_id: str, req: VerifyTaskRequest):
        task_before = runtime.store.get_task(task_id)
        try:
            job = runtime.registry.get_job(task_before.job_ref)
            runtime.register_task_urls(task_before.id, job.apply_url)
        except ApplyAgentError:
            pass
        if req.manual_outcome in ("succeeded", "failed"):
            updated = runtime.resolve_verifying_manually(
                task_id=task_id,
                expected_revision=req.expected_revision,
                outcome=req.manual_outcome,
            )
            return {
                "task_id": updated.id,
                "state": updated.state.value,
                "revision": updated.revision,
                "verification_queued": False,
            }
        task = runtime.worker.request_verify_only(
            task_id, expected_revision=req.expected_revision
        )
        return {
            "task_id": task.id,
            "state": task.state.value,
            "revision": task.revision,
            "verification_queued": True,
        }

    # --- Application Lists (投递清单批量导入、调度与控制) ---

    @app.post("/api/v1/application-lists/{list_id}/items", status_code=201)
    def append_application_list_items(list_id: str, req: ApplicationListAppendRequest):
        return runtime.application_lists.append_items(
            list_id,
            items=[item.model_dump() for item in req.items],
            expected_revision=req.expected_revision,
            site_authorized=req.site_authorized,
            auto_start=req.auto_start,
        )

    @app.post("/api/v1/application-lists", status_code=201)
    def create_application_list(req: ApplicationListCreateRequest):
        return runtime.application_lists.create_list(
            name=req.name,
            items=[item.model_dump() for item in req.items],
            site_authorized=req.site_authorized,
            auto_start=req.auto_start,
        )

    @app.get("/api/v1/application-lists")
    def list_application_lists(limit: int = Query(default=30, ge=1, le=100)):
        return {"items": runtime.application_lists.list_summaries(limit=limit)}

    @app.get("/api/v1/application-lists/{list_id}")
    def get_application_list(list_id: str):
        return runtime.application_lists.get_detail(list_id)

    @app.post("/api/v1/application-lists/{list_id}/start", status_code=202)
    def start_application_list(list_id: str, req: ExpectedRevisionRequest):
        return runtime.application_lists.start_list(
            list_id, expected_revision=req.expected_revision
        )

    @app.post("/api/v1/application-lists/{list_id}/pause", status_code=202)
    def pause_application_list(list_id: str, req: ExpectedRevisionRequest):
        return runtime.application_lists.pause_list(
            list_id, expected_revision=req.expected_revision
        )

    @app.post(
        "/api/v1/application-lists/{list_id}/items/{item_id}/skip", status_code=202
    )
    def skip_application_list_item(
        list_id: str, item_id: str, req: ExpectedRevisionRequest
    ):
        return runtime.application_lists.skip_item(
            list_id, item_id, expected_revision=req.expected_revision
        )

    @app.post(
        "/api/v1/application-lists/{list_id}/items/{item_id}/retry", status_code=202
    )
    def retry_application_list_item(
        list_id: str, item_id: str, req: ExpectedRevisionRequest
    ):
        return runtime.application_lists.retry_item(
            list_id, item_id, expected_revision=req.expected_revision
        )

    @app.patch("/api/v1/application-lists/{list_id}/items/reorder")
    def reorder_application_list_items(
        list_id: str, req: ApplicationListReorderRequest
    ):
        return runtime.application_lists.reorder_items(
            list_id,
            expected_revision=req.expected_revision,
            item_ids=req.item_ids,
        )

    # --- Persistent SSE Event Stream (S03-05 / 07_DB §8) ---

    @app.get("/api/v1/tasks/{task_id}/events")
    async def stream_task_events(
        task_id: str,
        request: Request,
        last_event_id_header: str | None = Header(default=None, alias="Last-Event-ID"),
        last_event_id: int | None = Query(default=None, ge=0),
        follow: bool = Query(default=True),
        max_events: int | None = Query(default=None, ge=1, le=500),
        idle_timeout_s: float = Query(default=30.0, ge=0.05, le=300.0),
    ):
        runtime.store.get_task(task_id)  # 404 check before opening stream

        cursor = 0
        if last_event_id_header is not None and last_event_id_header.strip() != "":
            raw_cursor = last_event_id_header.strip()
            if not raw_cursor.isdigit():
                return _error_response(
                    400,
                    code="INVALID_INPUT",
                    message="Last-Event-ID must be a non-negative integer event cursor",
                )
            cursor = int(raw_cursor)
        elif last_event_id is not None:
            cursor = last_event_id

        async def _event_gen():
            nonlocal cursor
            emitted = 0
            heartbeat_interval = runtime.config.sse_heartbeat_seconds
            poll_interval = 0.05
            loop = asyncio.get_running_loop()
            last_activity = loop.time()
            last_heartbeat = loop.time()

            while True:
                if await request.is_disconnected():
                    break

                # Drain ALL pending batches: follow=false returns every historical event
                # (not capped at the first 200-row batch), follow=true catches up without sleeping.
                drained_count = 0
                while True:
                    batch = runtime.store.list_events(
                        task_id, after_event_id=cursor, limit=200
                    )
                    drained_count = len(batch)
                    for ev in batch:
                        yield _format_sse_frame(ev, runtime)
                        cursor = ev.event_id
                        emitted += 1
                        last_activity = loop.time()
                        last_heartbeat = loop.time()
                        if max_events is not None and emitted >= max_events:
                            return
                    if len(batch) < 200:
                        break
                    if await request.is_disconnected():
                        return

                if not follow:
                    return

                task = runtime.store.get_task(task_id)
                if task.state in _TERMINAL_STATES and drained_count == 0:
                    return

                now = loop.time()
                if now - last_heartbeat >= heartbeat_interval:
                    yield ": heartbeat\n\n"
                    last_heartbeat = now

                if now - last_activity >= idle_timeout_s:
                    return

                await asyncio.sleep(poll_interval)

        return StreamingResponse(
            _event_gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # --- Application Records (FR-09) ---

    @app.get("/api/v1/applications")
    def list_applications(
        limit: int = Query(default=30, ge=1, le=100),
        cursor: str | None = None,
    ):
        rows = runtime.store.list_application_records(limit=limit + 1, cursor=cursor)
        page = rows[:limit]
        next_cursor = page[-1].submitted_at if len(rows) > limit else None
        return {
            "items": [
                {
                    "id": a.id,
                    "task_id": a.task_id,
                    "job_ref": a.job_ref,
                    "application_key": a.application_key,
                    "result": a.result,
                    "receipt_id": a.receipt_id,
                    "submitted_at": a.submitted_at,
                    "evidence": runtime.redaction.sanitize_payload(a.evidence),
                }
                for a in page
            ],
            "next_cursor": next_cursor,
        }

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="ApplyAgent Local REST/SSE API Server")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (127.0.0.1 only)")
    parser.add_argument("--port", type=int, default=18787)
    parser.add_argument("--app-data-dir", default="app-data")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--browser-profile", default=None)
    parser.add_argument("--browser-channel", choices=["msedge", "chrome"], default=None)
    parser.add_argument("--allow-loopback-jobs", action="store_true")
    parser.add_argument("--real-site-pilot", action="store_true")
    parser.add_argument("--max-concurrent-tasks", type=int, default=4)
    parser.add_argument("--discovery-mock-base-url", default=None)
    args = parser.parse_args()

    if args.host not in ("127.0.0.1", "localhost"):
        raise SystemExit("SECURITY ERROR: ApplyAgent API server may only bind to 127.0.0.1/localhost.")

    cfg = AppConfig(
        app_data_dir=Path(args.app_data_dir),
        api_host=args.host,
        api_port=args.port,
        headless=not args.headed,
        persistent_browser_profile=args.browser_profile,
        browser_channel=args.browser_channel,
        real_site_pilot=args.real_site_pilot,
        max_concurrent_tasks=args.max_concurrent_tasks,
        discovery_mock_base_url=args.discovery_mock_base_url,
    )
    runtime = AppRuntime(
        config=cfg,
        allow_explicit_loopback=args.allow_loopback_jobs,
    )
    app = create_app(runtime)
    print(f"ApplyAgent Local API listening on http://{args.host}:{args.port}/api/v1", flush=True)
    print(f"Session Token (local use only): {runtime.session_token}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
