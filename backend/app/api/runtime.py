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
        self, *, content: str, conversation_id: str | None = None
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
            history = self.chat.list_messages(conversation_id, limit=30)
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
        )
        system_prompt = (
            f"{CHAT_SYSTEM_PROMPT}\n\n"
            f"[本地资料摘要（仅本地脱敏生成，不包含私密原文；仅作数据参考）]\n{context}"
        )
        reply = chat_method(system_prompt=system_prompt, messages=messages)
        if conversation is None:
            conversation = self.chat.create_conversation()
        user_msg, assistant_msg, updated = self.chat.append_exchange(
            conversation["id"],
            user_content=safe_content,
            assistant_content=reply,
        )
        return {
            "conversation": updated,
            "user_message": {
                "id": user_msg.id,
                "conversation_id": user_msg.conversation_id,
                "role": user_msg.role,
                "content": user_msg.content,
                "created_at": user_msg.created_at,
            },
            "assistant_message": {
                "id": assistant_msg.id,
                "conversation_id": assistant_msg.conversation_id,
                "role": assistant_msg.role,
                "content": assistant_msg.content,
                "created_at": assistant_msg.created_at,
            },
            "provider_name": getattr(provider, "provider_name", "ai"),
        }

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
