"""Application runtime container wiring persistence, vault, memory, registry, checkpoints & worker."""

from __future__ import annotations

import re
import threading
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from backend.app import maintenance
from backend.app.agent.graph import make_langgraph_worker_runner
from backend.app.api.security import generate_session_token
from backend.app.browser.profiles import validate_profile_name
from backend.app.chat.agent import ChatToolKit, run_tool_chat_agent
from backend.app.chat.commands import detect_task_command, execute_task_command
from backend.app.chat.context import build_chat_context_summary
from backend.app.career.service import CareerService
from backend.app.chat.service import CHAT_SYSTEM_PROMPT, ChatService
from backend.app.config import AppConfig
from backend.app.discovery.service import DiscoveryService
from backend.app.domain.exceptions import (
    ApplyAgentError,
    InvalidStateTransitionError,
    PolicyDeniedError,
    RevisionConflictError,
)
from backend.app.domain.models import SensitivityLevel
from backend.app.memory.memory_service import MemoryService
from backend.app.memory.profile_entries import ProfileFillContext, build_profile_fill_context
from backend.app.memory.profile_service import ProfileService
from backend.app.memory.resolver import VaultProfileMemoryResolver, build_live_field_map
from backend.app.persistence.checkpoints import LangGraphCheckpointManager
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.idempotency import IdempotencyStore
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import (
    ApplicationListStore,
    TaskRecord,
    TaskStore,
)
from backend.app.policy.gateway import is_private_or_loopback_host
from backend.app.policy.redaction import RedactionGuard
from backend.app.policy.site_authorization import SiteAuthorizationService
from backend.app.providers.base import BasePlannerProvider
from backend.app.providers.settings import LLMSettingsService, LLMTarget
from backend.app.registry.service import CompanyRegistryService
from backend.app.tasks.agent_activity import STATE_LABELS_ZH, build_task_activity
from backend.app.tasks.application_lists import ApplicationListService
from backend.app.tasks.site_experience import SiteExperienceService
from backend.app.tasks.worker import RunnerFn, TaskPoolWorker
from backend.app.vault.keyring_store import KeyringStore, VaultKeyManager
from backend.app.vault.service import PrivateVaultService


_SENSITIVE_ANSWER_HINTS = (
    "password",
    "密码",
    "验证码",
    "captcha",
    "身份证",
    "id_number",
    "手机",
    "电话",
    "phone",
    "银行",
    "证件",
    "passport",
    "ssn",
)


def sms_controls_meta(question_schema: dict[str, Any] | None) -> dict[str, object] | None:
    raw = (question_schema or {}).get("sms_controls")
    if not isinstance(raw, dict):
        return None
    raw_label = raw.get("send_label")
    return {
        "can_send": bool(raw.get("can_send")),
        "send_label": str(raw_label) if raw_label else None,
        "has_phone_input": bool(raw.get("has_phone_input")),
    }


def request_interaction(req: Any) -> str:
    """Return the request interaction mode ('manual' | 'sms_code' | 'text')."""
    schema = getattr(req, "question_schema", None)
    explicit = ""
    if isinstance(schema, dict):
        explicit = str(schema.get("interaction") or "").strip()
    if explicit:
        return explicit
    return "manual" if getattr(req, "kind", "") in ("login", "captcha") else "text"


def is_manual_takeover_request(req: Any) -> bool:
    """True for login/captcha and any other request that requires visible-browser takeover."""
    if getattr(req, "kind", "") in ("login", "captcha"):
        return True
    return request_interaction(req) == "manual"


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

        self.site_experience = SiteExperienceService(
            db=self.db, redaction=self.redaction
        )
        self.career = CareerService(
            store=self.store,
            registry=self.registry,
            profile=self.profile,
            memory=self.memory,
            redaction=self.redaction,
        )
        # Read-only multi-source job discovery (找工作): local job library + optional
        # visible-browser login sources (never auto-login / auto-apply).
        self.discovery = DiscoveryService(
            registry=self.registry,
            redaction=self.redaction,
            config=self.config,
            allow_loopback=self.allow_explicit_loopback,
        )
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
            site_experience=self.site_experience,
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
            panel_action_handler=self.handle_task_panel_action,
        )
        self.list_store = ApplicationListStore(self.db)
        self.application_lists = ApplicationListService(
            list_store=self.list_store,
            task_store=self.store,
            registry=self.registry,
            profile=self.profile,
            worker=self.worker,
            enforce_site_policy=self.enforce_real_site_policy,
            register_task_urls=self.register_task_urls,
            allow_loopback=self.allow_explicit_loopback,
        )

    # --- Local maintenance: diagnostics, backups/restore and data cleanup ---

    def diagnostics_report(self) -> dict[str, Any]:
        llm_public = self.llm_settings.get_public()
        runtime_info: dict[str, Any] = {
            "worker_running": self.worker.is_running,
            "active_task_count": self.worker.active_task_count,
            "pending_task_count": self.worker.pending_task_count,
            "max_concurrent_tasks": self.worker.max_concurrent_tasks,
            "allow_explicit_loopback": self.allow_explicit_loopback,
            "llm": {
                key: llm_public.get(key)
                for key in (
                    "mode",
                    "local_model",
                    "cloud_model",
                    "local_ready",
                    "cloud_ready",
                    "ready",
                    "has_cloud_api_key",
                    "last_test",
                )
            },
        }
        return maintenance.build_diagnostics_report(self.config, runtime_info=runtime_info)

    def create_backup(self) -> dict[str, Any]:
        return maintenance.create_backup_archive(self.config)

    def list_backups(self) -> list[dict[str, Any]]:
        return maintenance.list_backups(self.config)

    def restore_backup_from_staged(self, staged_name: str) -> dict[str, Any]:
        if not maintenance.STAGED_RESTORE_RE.fullmatch(staged_name or ""):
            raise ApplyAgentError(
                code="INVALID_INPUT", safe_message="恢复文件名称无效", retryable=False
            )
        incoming = (self.config.app_data_dir.resolve() / maintenance.INCOMING_DIRNAME).resolve()
        staged = (incoming / staged_name).resolve()
        if staged.parent != incoming:
            raise PolicyDeniedError("恢复文件路径无效")
        return maintenance.perform_restore(
            self.config, staged, before_apply=self._quiesce_for_restore
        )

    def _quiesce_for_restore(self) -> None:
        """Stop background writers/browser and close checkpoint DB before replacing files."""
        try:
            self.worker.stop()
        except Exception:
            pass
        try:
            self.discovery.close()
        except Exception:
            pass
        try:
            self.checkpoints.close()
        except Exception:
            pass

    def clear_browser_profiles(self) -> dict[str, Any]:
        """Queue deletion of every local isolated browser profile (login sessions/cookies)."""
        profiles: set[str] = set()
        base = self.config.browser_profiles_dir
        if base.is_dir():
            for child in base.iterdir():
                if not child.is_dir():
                    continue
                try:
                    profiles.add(validate_profile_name(child.name))
                except ValueError:
                    continue
        if self.config.persistent_browser_profile:
            profiles.add(self.config.persistent_browser_profile)
        profiles.add(self.config.discovery_profile_name)
        queued: list[str] = []
        failed: list[str] = []
        for profile in sorted(profiles):
            try:
                self.worker.request_clear_browser_profile(profile)
                queued.append(profile)
            except Exception:
                failed.append(profile)
        return {"queued": queued, "failed": failed, "count": len(queued)}

    def enforce_real_site_policy(
        self, origin: str, *, site_authorized: bool = False
    ) -> None:
        """Gate remote sites: require real-site mode, HTTPS, and per-origin authorization."""
        host = (urlsplit(origin).hostname or "").lower()
        if is_private_or_loopback_host(host):
            return
        if not self.config.real_site_pilot:
            raise PolicyDeniedError(
                "真实站点模式未开启；当前仅允许本地模拟站点。",
                code="POLICY_DENIED",
            )
        if urlsplit(origin).scheme.lower() != "https":
            raise PolicyDeniedError(
                "真实站点模式仅支持 https:// 开头的网站链接。",
                code="POLICY_DENIED",
            )
        if origin in self.config.real_site_allowed_origins:
            return
        if self.site_auth.is_authorized(origin):
            self.site_auth.touch(origin)
            return
        if site_authorized:
            self.site_auth.authorize(origin, source="task_create")
            return
        raise PolicyDeniedError(
            f"该网站尚未授权访问：{origin}。请在创建任务时确认你已获得该网站授权。",
            code="POLICY_DENIED",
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

    @staticmethod
    def _conversation_title_for_task(task: TaskRecord | None, job: Any | None) -> str:
        title = "新对话"
        if task is not None:
            parts = []
            if job is not None:
                parts = [job.company_name, job.title]
            title = " ".join(part for part in parts if part).strip() or "投递任务对话"
        return title

    def chat_with_ai(
        self,
        *,
        content: str,
        conversation_id: str | None = None,
        task_id: str | None = None,
    ) -> dict[str, object]:
        provider = self.get_planner_provider()
        chat_method = getattr(provider, "chat_completion", None) if provider is not None else None
        raw_content = (content or "").strip()
        conversation: dict[str, Any] | None = None
        history: list[Any] = []
        if conversation_id:
            conversation = self.chat.get_conversation(conversation_id)
            conversation_task = conversation.get("task_id")
            if not task_id and isinstance(conversation_task, str) and conversation_task:
                task_id = conversation_task
            history = self.chat.list_messages(conversation_id, limit=40)
        elif task_id:
            existing = self.chat.find_task_conversation(task_id)
            if existing is not None:
                conversation = existing
                history = self.chat.list_messages(existing["id"], limit=40)

        command_key = detect_task_command(raw_content)
        if command_key is not None:
            result = execute_task_command(
                command_key,
                store=self.store,
                worker=self.worker,
                redaction=self.redaction,
                task_id=task_id,
            )
            command_task: TaskRecord | None = None
            command_job: Any | None = None
            if task_id:
                try:
                    command_task = self.store.get_task(task_id)
                except ApplyAgentError:
                    command_task = None
                if command_task is not None:
                    try:
                        command_job = self.registry.get_job(command_task.job_ref)
                    except Exception:
                        command_job = None
            if conversation is None:
                conversation = self.chat.create_conversation(
                    title=self._conversation_title_for_task(command_task, command_job),
                    task_id=task_id if command_task is not None else None,
                )
            user_msg, assistant_msg, updated = self.chat.append_exchange(
                conversation["id"],
                user_content=raw_content,
                assistant_content=str(result["message"]),
            )
            command_result: dict[str, Any] = {
                "command": result["command"],
                "ok": result["ok"],
                "message": result["message"],
                "task_id": result["task_id"],
                "state": result["state"],
                "revision": result["revision"],
            }
            if result.get("blocked"):
                command_result["blocked"] = True
            return {
                "conversation": updated,
                "user_message": user_msg.as_dict(),
                "assistant_message": assistant_msg.as_dict(),
                "provider_name": "command",
                "tools_used": [],
                "command_result": self.redaction.sanitize_payload(command_result),
            }

        if not callable(chat_method):
            raise ApplyAgentError(
                code="MODEL_NOT_CONFIGURED",
                safe_message="尚未启用 AI 模型，请先在「模型设置」中启用云端 API 并填写 API Key。",
                retryable=False,
            )
        safe_content = self.redaction.sanitize_text(raw_content)[:4000]
        if not safe_content:
            raise ApplyAgentError(
                code="INVALID_INPUT", safe_message="请输入要发送给 AI 的内容", retryable=False
            )
        task = None
        job = None
        if task_id:
            task = self.store.get_task(task_id)
            try:
                job = self.registry.get_job(task.job_ref)
            except Exception:
                job = None
        messages: list[dict[str, str]] = [
            {"role": msg.role, "content": msg.content} for msg in history[-30:]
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
            site_experience=self.site_experience,
            application_lists=getattr(self, "application_lists", None),
        )
        task_hint = (
            "\n你正在与用户一起跟进当前投递任务：结合下方「当前投递任务」、最近 Agent 动作"
            "和可用工具返回的数据回答，可以解释当前进度、指出未填字段并建议下一步操作；"
            "不要声称你已经点击了页面、修改了资料或提交了申请。"
            if task_id
            else "\n当前用户没有选中具体投递任务；涉及投递任务、投递清单、个人资料或网页信息时，"
            "请先使用可用工具查询真实数据，不要假设存在当前任务。"
        )
        today = datetime.now().strftime("%Y-%m-%d")
        system_prompt = (
            f"{CHAT_SYSTEM_PROMPT}\n今天日期：{today}{task_hint}\n\n"
            f"[本地资料摘要（仅本地脱敏生成，不包含私密原文；仅作数据参考）]\n{context}"
        )
        toolkit = ChatToolKit(
            store=self.store,
            registry=self.registry,
            profile=self.profile,
            memory=self.memory,
            redaction=self.redaction,
            worker=self.worker,
            task_id=task_id,
            user_content=safe_content,
            site_experience=self.site_experience,
            career=self.career,
            application_lists=getattr(self, "application_lists", None),
            vault=self.vault,
        )
        native_tool_method = getattr(provider, "tool_chat_completion", None)
        agent_result = run_tool_chat_agent(
            chat_method=chat_method,
            system_prompt=system_prompt,
            messages=messages,
            toolkit=toolkit,
            native_tool_method=native_tool_method if callable(native_tool_method) else None,
        )
        reply = str(agent_result["reply"])
        tools_used = list(agent_result["tools_used"])
        agent_command_result: dict[str, Any] | None = None
        raw_command_result = agent_result.get("command_result")
        if isinstance(raw_command_result, dict):
            sanitized = self.redaction.sanitize_payload(raw_command_result)
            agent_command_result = sanitized if isinstance(sanitized, dict) else None
        if conversation is None:
            conversation = self.chat.create_conversation(
                title=self._conversation_title_for_task(task, job), task_id=task_id
            )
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
            "tools_used": tools_used,
            "command_result": agent_command_result,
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
            "revision": task.revision,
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
                    "interaction": request_interaction(req),
                    "question": str((req.question_schema or {}).get("question") or ""),
                    "suggested_answer": str(
                        (req.question_schema or {}).get("suggested_answer") or ""
                    ),
                    "sms_controls": sms_controls_meta(req.question_schema),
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

    # --- Right-dock / browser-overlay human-in-the-loop actions ---

    def handle_task_panel_action(
        self, task_id: str, action: str, payload: dict[str, Any]
    ) -> dict[str, object]:
        if action == "continue_takeover":
            return {
                "ok": True,
                "data": self.continue_takeover_from_panel(task_id),
            }
        if action == "answer":
            request_id = str(payload.get("request_id") or "")
            answer = str(payload.get("answer") or "")
            remember_scope = str(payload.get("remember_scope") or "profile")
            return {
                "ok": True,
                "data": self.answer_human_from_panel(
                    task_id,
                    request_id=request_id,
                    answer=answer,
                    remember_scope=remember_scope,
                ),
            }
        if action == "submit_code":
            request_id = payload.get("request_id")
            code = str(payload.get("code") or "")
            return {
                "ok": True,
                "data": self.submit_verification_code_from_panel(
                    task_id,
                    code=code,
                    request_id=str(request_id) if request_id else None,
                ),
            }
        if action == "send_code":
            request_id = payload.get("request_id")
            raw_revision = payload.get("expected_revision")
            expected_revision: int | None = None
            if isinstance(raw_revision, int) and not isinstance(raw_revision, bool):
                expected_revision = raw_revision
            elif isinstance(raw_revision, str) and raw_revision.isdigit():
                expected_revision = int(raw_revision)
            return {
                "ok": True,
                "data": self.send_verification_code_from_panel(
                    task_id,
                    request_id=str(request_id) if request_id else None,
                    expected_revision=expected_revision,
                ),
            }
        raise ApplyAgentError(
            code="INVALID_INPUT",
            safe_message="不支持的对话操作",
            retryable=False,
        )

    def _pending_takeover_target(
        self,
        task_id: str,
        *,
        request_id: str | None = None,
        prefer_sms: bool = False,
    ) -> tuple[list[Any], Any | None]:
        """Return pending manual-takeover requests and the one targeted by a panel action."""
        pending = self.store.list_human_requests(task_id, status="pending")
        takeover_reqs = [req for req in pending if is_manual_takeover_request(req)]
        if request_id is not None:
            target = next((req for req in takeover_reqs if req.id == request_id), None)
        elif prefer_sms:
            target = next(
                (
                    req
                    for req in takeover_reqs
                    if str((req.question_schema or {}).get("interaction") or "") == "sms_code"
                ),
                None,
            )
        else:
            target = takeover_reqs[0] if takeover_reqs else None
        return takeover_reqs, target

    def continue_takeover_from_panel(self, task_id: str) -> dict[str, object]:
        """Confirm manual takeover completion from the right chat dock or page overlay."""
        task = self.store.get_task(task_id)
        if task.state.value != "waiting_human":
            raise InvalidStateTransitionError(
                f"Only 'waiting_human' tasks can continue takeover (actual={task.state.value})"
            )
        _, takeover_req = self._pending_takeover_target(task_id)
        if takeover_req is None:
            raise InvalidStateTransitionError("当前没有待确认的人工处理请求")
        resolved, queued = self.store.resolve_human_request(
            task_id=task_id,
            request_id=takeover_req.id,
            answer_ref=f"takeover:{takeover_req.field_key}",
            remember_scope="task_only",
            expected_task_revision=task.revision,
        )
        claimed = self.worker.request_start(task_id, expected_revision=queued.revision)
        return {
            "task_id": claimed.id,
            "state": claimed.state.value,
            "revision": claimed.revision,
            "request_id": resolved.id,
            "request_status": resolved.status,
        }

    def sync_human_answer_to_profile(
        self,
        *,
        field_key: str,
        answer: str,
        source_ref: str,
    ) -> None:
        """Refresh an existing structured profile field when the user chose 'remember in profile'.

        Profile-scoped memory alone is shadowed by older structured profile values (the live
        resolver prefers profile fields), so an explicit correction such as preferred_city
        would never reach the page or future tasks.
        """
        for entity_key in ("self", "edu_1"):
            existing = self.profile.get_confirmed_value(field_key, entity_key=entity_key)
            if existing is None:
                continue
            self.profile.upsert_confirmed_field(
                field_key=field_key,
                entity_key=entity_key,
                value=answer,
                sensitivity=existing[1],
                source_type="human_answer",
                source_ref=source_ref,
            )
            return

    def answer_human_from_panel(
        self,
        task_id: str,
        *,
        request_id: str,
        answer: str,
        remember_scope: str = "profile",
    ) -> dict[str, object]:
        """Answer a missing-field/open-question request directly from the chat dock/overlay."""
        safe_answer = self.redaction.sanitize_text((answer or "").strip())[:4000]
        if not safe_answer:
            raise ApplyAgentError(
                code="INVALID_INPUT", safe_message="请输入回答内容", retryable=False
            )
        if remember_scope not in ("task_only", "job_scope", "profile"):
            raise ApplyAgentError(
                code="INVALID_INPUT", safe_message="不支持的保存范围", retryable=False
            )
        task = self.store.get_task(task_id)
        all_reqs = self.store.list_human_requests(task_id)
        target = next((req for req in all_reqs if req.id == request_id), None)
        if target is None:
            raise ApplyAgentError(
                code="RESOURCE_NOT_FOUND",
                safe_message=f"Human request '{request_id}' not found",
            )
        if is_manual_takeover_request(target):
            raise InvalidStateTransitionError(
                "登录/验证码/页面接管请求请在右侧对话框使用验证码或「我已完成」处理"
            )
        if target.status == "resolved":
            return {
                "task_id": task.id,
                "request_id": target.id,
                "request_status": target.status,
                "state": task.state.value,
                "revision": task.revision,
            }
        if target.status != "pending":
            raise InvalidStateTransitionError(
                f"Human request '{request_id}' is not pending (status={target.status})"
            )
        meta = f"{target.field_key} {target.field_label}".lower()
        sensitive = any(keyword in meta for keyword in _SENSITIVE_ANSWER_HINTS)
        sensitivity = SensitivityLevel.PRIVATE if sensitive else SensitivityLevel.PUBLIC
        scope_id = (
            "global"
            if remember_scope == "profile"
            else (task.job_ref if remember_scope == "job_scope" else task_id)
        )
        source_ref = f"human_answer:{task_id}:{request_id}"
        self.memory.write_memory(
            mem_key=target.field_key,
            kind="private" if sensitivity.value != "public" else "preference",
            value=safe_answer,
            scope_type=remember_scope,
            scope_id=scope_id,
            source_ref=source_ref,
            sensitivity=sensitivity,
            confirm=True,
            allow_overwrite=True,
        )
        if remember_scope == "profile":
            self.sync_human_answer_to_profile(
                field_key=target.field_key,
                answer=safe_answer,
                source_ref=source_ref,
            )
        resolved, updated = self.store.resolve_human_request(
            task_id=task_id,
            request_id=request_id,
            answer_ref=f"live:{target.field_key}",
            remember_scope=remember_scope,
            expected_task_revision=task.revision,
        )
        claimed = None
        if updated.state.value == "queued":
            claimed = self.worker.request_start(
                task_id, expected_revision=updated.revision
            )
        final = claimed or updated
        return {
            "task_id": final.id,
            "request_id": resolved.id,
            "request_status": resolved.status,
            "state": final.state.value,
            "revision": final.revision,
        }

    def send_verification_code_from_panel(
        self,
        task_id: str,
        *,
        request_id: str | None = None,
        expected_revision: int | None = None,
    ) -> dict[str, object]:
        """Ask the visible page to click its "send verification code" button.

        This only triggers the page button for the user; it does not resolve the request,
        change task state, or persist any phone number/code/log/memory.
        """
        task = self.store.get_task(task_id)
        if expected_revision is not None and task.revision != expected_revision:
            raise RevisionConflictError(
                f"Expected revision {expected_revision}, got {task.revision}"
            )
        if task.state.value != "waiting_human":
            raise InvalidStateTransitionError(
                "当前任务不在等待你处理的状态，暂时不能发送验证码"
            )
        takeover_reqs, target = self._pending_takeover_target(
            task_id, request_id=request_id, prefer_sms=True
        )
        if target is None:
            if request_id is not None or not takeover_reqs:
                raise InvalidStateTransitionError("当前没有待发送验证码的请求")
            raise InvalidStateTransitionError(
                "当前页面需要图形或安全校验，请在可见网页中由本人完成"
            )
        interaction = str((target.question_schema or {}).get("interaction") or "")
        if interaction != "sms_code":
            raise InvalidStateTransitionError(
                "当前页面需要图形或安全校验，请在可见网页中由本人完成"
            )
        result = self.worker.send_verification_code(task_id)
        if not result.get("ok") or not result.get("sent"):
            raise ApplyAgentError(
                code="VERIFICATION_SEND_FAILED",
                safe_message=str(
                    result.get("message")
                    or "未找到发送验证码按钮，请在可见网页中点击发送验证码"
                ),
                retryable=False,
            )
        return {
            "task_id": task.id,
            "request_id": target.id,
            "sent": True,
            "message": str(result.get("message") or "验证码已发送，请查看手机短信或邮箱后输入"),
        }

    def submit_verification_code_from_panel(
        self,
        task_id: str,
        *,
        code: str,
        request_id: str | None = None,
        expected_revision: int | None = None,
    ) -> dict[str, object]:
        """Fill a user-provided one-time SMS/verification code into the page and continue.

        The code is never stored, logged, or written to memory/AI chat. It is only used for
        this single page fill; image/slider captchas still require manual browser handling.
        """
        cleaned = (code or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9]{4,8}", cleaned):
            raise ApplyAgentError(
                code="INVALID_INPUT",
                safe_message="请输入 4-8 位数字或字母验证码",
                retryable=False,
            )
        task = self.store.get_task(task_id)
        if expected_revision is not None and task.revision != expected_revision:
            raise RevisionConflictError(
                f"Expected revision {expected_revision}, got {task.revision}"
            )
        if task.state.value != "waiting_human":
            raise InvalidStateTransitionError(
                f"Only 'waiting_human' tasks can submit verification codes (actual={task.state.value})"
            )
        _, target = self._pending_takeover_target(task_id, request_id=request_id)
        if target is None:
            raise InvalidStateTransitionError("当前没有待提交的验证码请求")
        interaction = str((target.question_schema or {}).get("interaction") or "")
        if interaction != "sms_code":
            raise InvalidStateTransitionError(
                "当前页面需要图形/安全验证码，请在可见网页中由本人完成"
            )
        result = self.worker.apply_verification_code(task_id, cleaned)
        if not result.get("ok"):
            raise ApplyAgentError(
                code="VERIFICATION_FILL_FAILED",
                safe_message=str(result.get("message") or "验证码填写失败"),
                retryable=False,
            )
        if not result.get("submitted"):
            raise ApplyAgentError(
                code="VERIFICATION_NEEDS_CONFIRM",
                safe_message=str(
                    result.get("message")
                    or "验证码已填入页面，请在网页中点击验证/登录按钮后点击「我已完成」"
                ),
                retryable=False,
            )
        resolved, queued = self.store.resolve_human_request(
            task_id=task_id,
            request_id=target.id,
            answer_ref=f"takeover:{target.field_key}",
            remember_scope="task_only",
            expected_task_revision=task.revision,
        )
        claimed = self.worker.request_start(task_id, expected_revision=queued.revision)
        return {
            "task_id": claimed.id,
            "request_id": resolved.id,
            "request_status": resolved.status,
            "state": claimed.state.value,
            "revision": claimed.revision,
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
        self.discovery.close()
        self.checkpoints.close()

    def __enter__(self) -> AppRuntime:
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()
