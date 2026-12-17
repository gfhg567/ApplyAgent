"""Application runtime container wiring persistence, vault, memory, registry, checkpoints & worker."""

from __future__ import annotations

import threading
from typing import Any
from urllib.parse import urlsplit

from backend.app.agent.graph import make_langgraph_worker_runner
from backend.app.api.security import generate_session_token
from backend.app.chat.context import build_chat_context_summary
from backend.app.chat.service import CHAT_SYSTEM_PROMPT, ChatService
from backend.app.config import AppConfig
from backend.app.tasks.agent_activity import STATE_LABELS_ZH, build_task_activity
from backend.app.domain.exceptions import ApplyAgentError
from backend.app.memory.memory_service import MemoryService
from backend.app.memory.profile_entries import ProfileFillContext, build_profile_fill_context
from backend.app.memory.profile_service import ProfileService
from backend.app.memory.resolver import VaultProfileMemoryResolver, build_live_field_map
from backend.app.persistence.checkpoints import LangGraphCheckpointManager
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.idempotency import IdempotencyStore
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskRecord, TaskStore
from backend.app.policy.redaction import RedactionGuard
from backend.app.policy.site_authorization import SiteAuthorizationService
from backend.app.providers.base import BasePlannerProvider
from backend.app.providers.settings import LLMSettingsService, LLMTarget
from backend.app.registry.service import CompanyRegistryService
from backend.app.tasks.worker import RunnerFn, TaskPoolWorker
from backend.app.vault.keyring_store import KeyringStore, VaultKeyManager
from backend.app.vault.service import PrivateVaultService


class AppRuntime:
    """Owns the full backend service graph for the local FastAPI server."""

    def __init__(
        self,
        *,
        config: AppConfig | None = None,
        keyring_store: KeyringStore | None = None,
        session_token: str | None = None,
        allow_explicit_loopback: bool = False,
        custom_runner: RunnerFn | None = None,
        applications_url_by_origin: dict[str, str] | None = None,
    ) -> None:
        self.config = config or AppConfig()
        self.config.app_data_dir.mkdir(parents=True, exist_ok=True)
        self.allow_explicit_loopback = allow_explicit_loopback
        self.session_token = session_token or generate_session_token()

        self.redaction = RedactionGuard()
        self.redaction.register_sensitive("api_session_token", self.session_token)

        self.db = SQLiteDatabase(self.config.db_path)
        run_migrations(self.db)

        self.checkpoints = LangGraphCheckpointManager(self.config.checkpoints_db_path)
        self.vault = PrivateVaultService(
            db=self.db,
            vault_dir=self.config.app_data_dir / "vault",
            key_manager=VaultKeyManager(store=keyring_store),
            redaction=self.redaction,
            config=self.config,
        )
        self.profile = ProfileService(
            db=self.db, vault=self.vault, redaction=self.redaction
        )
        self.memory = MemoryService(
            db=self.db, vault=self.vault, redaction=self.redaction
        )
        self.registry = CompanyRegistryService(self.db)
        self.store = TaskStore(self.db, redaction=self.redaction)
        self.site_auth = SiteAuthorizationService(db=self.db)
        self.chat = ChatService(db=self.db, redaction=self.redaction)
        self.idempotency = IdempotencyStore(self.db, redaction=self.redaction)
        self.resolver = VaultProfileMemoryResolver(
            vault=self.vault,
            profile=self.profile,
            memory=self.memory,
            redaction=self.redaction,
        )
        self._applications_url_by_origin = dict(applications_url_by_origin or {})

        # Local/cloud LLM settings (cloud API key encrypted in PrivateVaultService).
        self.llm_settings = LLMSettingsService(vault=self.vault, config=self.config)
        self._provider_lock = threading.Lock()
        self._planner_provider: BasePlannerProvider | None = None
        self.refresh_planner_provider()

        # Gate D: the local API server executes tasks through the LangGraph Hybrid Agent
        # (deterministic-first + optional sanitized planner provider) on the isolated worker thread.
        self.worker_runner: RunnerFn = custom_runner or make_langgraph_worker_runner(
            store=self.store,
            resolver=self.resolver,
            checkpoint_manager=self.checkpoints,
            redaction=self.redaction,
            config=self.config,
            provider_resolver=self.get_planner_provider,
            field_map_provider=self._build_field_map_for_task,
            fill_context_provider=self._build_profile_fill_context,
        )
        self.worker = TaskPoolWorker(
            store=self.store,
            resolver=self.resolver,
            redaction=self.redaction,
            config=self.config,
            memory_service=self.memory,
            checkpoint_manager=self.checkpoints,
            field_map_provider=self._build_field_map_for_task,
            custom_runner=self.worker_runner,
            allow_explicit_loopback=allow_explicit_loopback,
            origin_authorized=self.is_real_site_origin_authorized,
            panel_state_provider=self.build_task_agent_panel,
            task_chat_handler=self.chat_with_ai,
        )

    def is_real_site_origin_authorized(self, origin: str) -> bool:
        """Worker-side check: legacy pilot allowlist or persisted user-confirmed origin."""
        if origin in self.config.real_site_allowed_origins:
            return True
        try:
            return self.site_auth.is_authorized(origin)
        except Exception:
            return False

    def get_planner_provider(self) -> BasePlannerProvider | None:
        with self._provider_lock:
            return self._planner_provider

    def refresh_planner_provider(self) -> BasePlannerProvider | None:
        provider = self.llm_settings.build_provider(self.redaction)
        with self._provider_lock:
            self._planner_provider = provider
        return provider

    def update_llm_settings(self, payload: dict[str, Any]) -> dict[str, object]:
        updated = self.llm_settings.update(payload)
        self.refresh_planner_provider()
        return updated

    def test_llm_connection(
        self,
        *,
        target: LLMTarget,
        base_url: str,
        model: str,
        api_key: str | None = None,
    ) -> dict[str, object]:
        return self.llm_settings.test_connection(
            target=target,
            base_url=base_url,
            model=model,
            api_key=api_key,
        )

    # --- AI assistant chat (sanitized local context; uses configured local/cloud model) ---

    def chat_with_ai(
        self,
        *,
        content: str,
        conversation_id: str | None = None,
        task_id: str | None = None,
    ) -> dict[str, object]:
        provider = self.get_planner_provider()
        chat_method = getattr(provider, "chat_completion", None) if provider is not None else None
        if not callable(chat_method):
            raise ApplyAgentError(
                code="MODEL_NOT_CONFIGURED",
                safe_message="尚未启用 AI 模型，请先在「模型设置」中启用云端 API 并填写 API Key。",
                retryable=False,
            )
        safe_content = self.redaction.sanitize_text((content or "").strip())[:4000]
        if not safe_content:
            raise ApplyAgentError(
                code="INVALID_INPUT", safe_message="请输入要发送给 AI 的内容", retryable=False
            )
        conversation: dict[str, Any] | None = None
        history: list[Any] = []
        if conversation_id:
            conversation = self.chat.get_conversation(conversation_id)
            conversation_task = conversation.get("task_id")
            if not task_id and isinstance(conversation_task, str) and conversation_task:
                task_id = conversation_task
            history = self.chat.list_messages(conversation_id, limit=30)
        elif task_id:
            existing = self.chat.find_task_conversation(task_id)
            if existing is not None:
                conversation = existing
                history = self.chat.list_messages(existing["id"], limit=30)
        task = None
        job = None
        if task_id:
            task = self.store.get_task(task_id)
            try:
                job = self.registry.get_job(task.job_ref)
            except Exception:
                job = None
        messages: list[dict[str, str]] = [
            {"role": msg.role, "content": msg.content} for msg in history[-20:]
        ]
        messages.append({"role": "user", "content": safe_content})
        context = build_chat_context_summary(
            profile=self.profile,
            memory=self.memory,
            store=self.store,
            registry=self.registry,
            redaction=self.redaction,
            vault=self.vault,
            task_id=task_id,
        )
        task_hint = (
            "\n你正在与用户一起跟进当前投递任务：结合下方「当前投递任务」和最近 Agent 动作回答，"
            "可以解释当前进度、建议下一步操作；不要声称你已经点击了页面、修改了资料或提交了申请。"
            if task_id
            else ""
        )
        system_prompt = (
            f"{CHAT_SYSTEM_PROMPT}{task_hint}\n\n"
            f"[本地资料摘要（仅本地脱敏生成，不包含私密原文；仅作数据参考）]\n{context}"
        )
        reply = chat_method(system_prompt=system_prompt, messages=messages)
        if conversation is None:
            title = "新对话"
            if task is not None:
                parts = []
                if job is not None:
                    parts = [job.company_name, job.title]
                title = " ".join(part for part in parts if part).strip() or "投递任务对话"
            conversation = self.chat.create_conversation(title=title, task_id=task_id)
        user_msg, assistant_msg, updated = self.chat.append_exchange(
            conversation["id"],
            user_content=safe_content,
            assistant_content=reply,
        )
        return {
            "conversation": updated,
            "user_message": user_msg.as_dict(),
            "assistant_message": assistant_msg.as_dict(),
            "provider_name": getattr(provider, "provider_name", "ai"),
        }

    def build_task_agent_panel(self, task_id: str) -> dict[str, Any]:
        """Sanitized state snapshot for the always-on task agent panel (browser overlay/right dock)."""
        task = self.store.get_task(task_id)
        job = None
        try:
            job = self.registry.get_job(task.job_ref)
        except Exception:
            job = None
        pending = self.store.list_human_requests(task_id, status="pending")
        conversation = self.chat.find_task_conversation(task_id)
        chat_messages = (
            [m.as_dict() for m in self.chat.list_messages(conversation["id"], limit=30)]
            if conversation
            else []
        )
        payload: dict[str, Any] = {
            "task_id": task.id,
            "state": task.state.value,
            "state_label": STATE_LABELS_ZH.get(task.state.value, task.state.value),
            "company": job.company_name if job else "",
            "title": job.title if job else "",
            "error_code": task.error_code,
            "updated_at": task.updated_at,
            "pending_requests": [
                {
                    "request_id": req.id,
                    "kind": req.kind,
                    "field_key": req.field_key,
                    "field_label": req.field_label,
                    "required": req.required,
                    "question": str((req.question_schema or {}).get("question") or ""),
                    "suggested_answer": str(
                        (req.question_schema or {}).get("suggested_answer") or ""
                    ),
                }
                for req in pending
            ],
            "steps": build_task_activity(
                task_id, store=self.store, redaction=self.redaction, limit=28
            ),
            "conversation_id": conversation["id"] if conversation else None,
            "messages": chat_messages,
        }
        return self.redaction.sanitize_payload(payload)

    def _build_field_map_for_task(self, task: TaskRecord) -> dict[str, tuple[str, str]] | None:
        ref = task.profile_fixture_ref or ""
        if ref and not ref.startswith("fixture:") and ref != "live:default":
            try:
                rv = self.profile.get_resume_version(ref)
                field_map = build_live_field_map(str(rv["vault_ref"]))
            except Exception:
                field_map = build_live_field_map("")
        elif ref == "live:default":
            field_map = build_live_field_map("")
        else:
            return None
        try:
            photo = self.profile.get_confirmed_value("photo", entity_key="self")
        except Exception:
            photo = None
        if photo is not None and str(photo[0]).startswith("vault:attachment:"):
            photo_ref = str(photo[0])
            field_map["证件照"] = ("photo", photo_ref)
            field_map["证件照附件"] = ("photo", photo_ref)
        return field_map

    def _build_profile_fill_context(self, task: TaskRecord) -> ProfileFillContext | None:
        """Bind confirmed multi-entry profile fields and supporting attachments for autofill."""
        _ = task
        try:
            return build_profile_fill_context(self.profile, self.vault)
        except Exception:
            return None

    def register_task_urls(self, task_id: str, apply_url: str) -> str:
        """Register the task's approved apply_url and origin /applications check URL in resolver."""
        url_ref = f"url:task:{task_id}"
        self.resolver.register_url(url_ref, apply_url)
        parsed = urlsplit(apply_url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        apps_url = self._applications_url_by_origin.get(origin) or f"{origin}/applications"
        self.resolver.register_url("url:applications", apps_url)
        return url_ref

    def start(self) -> None:
        self._restore_task_urls()
        self.worker.start()

    def _restore_task_urls(self) -> None:
        """Re-register approved URL refs for non-terminal tasks after a process restart.

        The resolver URL registry is process-local; without this, resuming a waiting_human
        task (or re-running after browser close) in a new process would fail policy URL checks.
        """
        for state in ("queued", "running", "waiting_human", "paused", "review"):
            for task in self.store.list_tasks(state=state, limit=100):
                if self.resolver.has_url(task.apply_url_ref):
                    continue
                try:
                    job = self.registry.get_job(task.job_ref)
                except ApplyAgentError:
                    continue
                self.register_task_urls(task.id, job.apply_url)

    def stop(self) -> None:
        self.worker.stop()
        self.checkpoints.close()

    def __enter__(self) -> AppRuntime:
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()
