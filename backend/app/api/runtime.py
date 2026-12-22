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
from backend.app.discovery.doc_parser import (
    import_parsed_jobs,
    parse_job_doc_url,
    parse_local_jobs_file,
)
from backend.app.discovery.service import DiscoveryService
from backend.app.domain.exceptions import (
    ApplyAgentError,
    InvalidStateTransitionError,
    PolicyDeniedError,
    RevisionConflictError,
)
from backend.app.domain.models import SensitivityLevel
from backend.app.memory.memory_service import MemoryService
from backend.app.memory.profile_entries import (
    ProfileFillContext,
    build_profile_fill_context,
    merge_resume_education_bindings,
    merge_structured_resume_bindings,
)
from backend.app.memory.profile_service import ProfileService
from backend.app.memory.resolver import VaultProfileMemoryResolver, build_live_field_map, is_ephemeral_element_key
from backend.app.memory.resume_parser import is_resume_deferral_answer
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


_NARRATIVE_FACT_CANDIDATE_RE = re.compile(
    r"(我|本人|其实|顺便|补充|更正|改一下).{0,25}"
    r"(大学|学院|本科|硕士|研究生|博士|毕业|专业|绩点|gpa|排名|研究方向|"
    r"协会|学生会|社团|部长|主席|社长|干事|班长|支书|志愿者|校园经历|"
    r"实习|工作过|没实习|没有实习|没做过实习|项目|论文|专利|一作|二作|"
    r"获奖|国奖|省奖|奖学金|竞赛|没获奖|没有获奖|六级|四级|cet|雅思|托福|"
    r"身高|体重|籍贯|老家|政治面貌|党员|团员|调剂|期望薪资|月薪|年薪|到岗|意向城市|想去|爱好|特长|擅长)",
    re.IGNORECASE,
)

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
        for sens_key in ("phone", "id_number", "emergency_contact_phone", "wechat"):
            try:
                found = self.profile.get_confirmed_value(sens_key, entity_key="self")
                if found and found[0] and len(found[0]) >= 4:
                    self.redaction.register_sensitive(f"profile:self:{sens_key}", found[0])
            except Exception:
                pass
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
            job_context_provider=self._build_job_context_for_task,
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
            "last_worker_error": self.worker.last_worker_error,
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
            {"role": msg.role, "content": msg.content} for msg in history[-14:]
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
            worker=self.worker,
        )
        pending_hint = ""
        if task_id and task is not None and task.state.value == "waiting_human":
            try:
                p_reqs = self.store.list_human_requests(task_id, status="pending")
                p_labels = [
                    self.redaction.sanitize_text(r.field_label or r.field_key)[:60]
                    for r in p_reqs[:4]
                    if r.kind not in ("login", "captcha")
                ]
                if p_labels:
                    pending_hint = (
                        f"\n[当前任务正在等待用户补充以下字段]：{'、'.join(p_labels)}。"
                        "如果用户在本条消息中给出了有效答案（即使夹杂了闲聊），请调用 save_user_facts 自动提纯并续填；"
                        "如果用户只是闲聊或提问，不要调用 save_user_facts，正常回答即可。"
                    )
            except Exception:
                pending_hint = ""
        task_hint = (
            "\n你正在与用户一起跟进当前投递任务：结合下方「当前投递任务」、最近 Agent 动作"
            "和可用工具主动办事；若用户在聊天中透露了真实有效的个人经历、纠错或偏好，主动调用 save_user_facts 过滤废话并记住；"
            "纯闲聊/吐槽/提问则自然回应、不污染档案。绝不声称已点击最终提交申请。"
            + pending_hint
            if task_id
            else "\n当前用户没有选中具体投递任务；你可以主动调用工具查询任务/清单/档案、解析飞书或本地 Excel 岗位表、"
            "跨渠道搜岗，并在用户说出真实经历或偏好时调用 save_user_facts 提纯保存（忽略纯闲聊与提问）。"
        )
        today = datetime.now().strftime("%Y-%m-%d")
        system_prompt = (
            f"{CHAT_SYSTEM_PROMPT}\n今天日期：{today}{task_hint}\n\n"
            f"[本地资料摘要（仅本地脱敏生成，不包含私密原文；仅作数据参考）]\n{context}"
        )
        from backend.app.agent.tool_core import LivePageToolBridge

        live_bridge = LivePageToolBridge(
            worker=self.worker,
            store=self.store,
            resolver=self.resolver,
            vault=self.vault,
            profile=self.profile,
            redaction=self.redaction,
            site_experience=self.site_experience,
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
            recent_messages=messages[-6:],
            site_experience=self.site_experience,
            career=self.career,
            application_lists=getattr(self, "application_lists", None),
            vault=self.vault,
            discovery=self.discovery,
            ingest_narrative_fn=self.ingest_narrative_facts,
            answer_panel_fn=self.answer_human_from_panel,
            import_doc_url_fn=self.import_jobs_from_doc_url,
            import_local_file_fn=self.import_jobs_from_local_file,
            patch_live_field_fn=self.worker.patch_live_form_field,
            continue_fill_page_fn=self.worker.continue_fill_open_page,
            reparse_resume_fn=self.smart_parse_resume_to_profile,
            resolve_verifying_fn=self.resolve_verifying_from_chat,
            open_career_website_fn=self.open_career_website_from_chat,
            live_page_bridge=live_bridge,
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
        learned_facts: dict[str, Any] | None = None
        if (
            "save_user_facts" not in tools_used
            and len(safe_content) >= 8
            and _NARRATIVE_FACT_CANDIDATE_RE.search(safe_content)
        ):
            try:
                bg_learned = self.ingest_narrative_facts(
                    text=safe_content,
                    source_ref=f"chat_auto:{task_id or 'global'}",
                    task_id=task_id,
                )
                if int(bg_learned.get("saved_count") or 0) > 0:
                    learned_facts = bg_learned
                    tools_used.append("save_user_facts")
                    mem_sum = str(bg_learned.get("summary") or "").strip()
                    if mem_sum and mem_sum not in reply:
                        reply = f"{reply}\n\n> 💡 **已自动过滤闲聊并永久记住**：{mem_sum}"
            except Exception:
                learned_facts = None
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
        out_payload: dict[str, object] = {
            "conversation": updated,
            "user_message": user_msg.as_dict(),
            "assistant_message": assistant_msg.as_dict(),
            "provider_name": getattr(provider, "provider_name", "ai"),
            "tools_used": tools_used,
            "command_result": agent_command_result,
        }
        if learned_facts is not None:
            out_payload["learned_facts"] = self.redaction.sanitize_payload(learned_facts)
        return out_payload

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
            "active_task_count": self.worker.active_task_count,
            "max_concurrent_tasks": self.worker.max_concurrent_tasks,
            "pending_task_count": self.worker.pending_task_count,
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
        if action in ("pause", "resume", "retry"):
            task = self.store.get_task(task_id)
            if action == "pause":
                updated = self.worker.request_pause(task_id, expected_revision=task.revision)
            elif action == "resume":
                updated = self.worker.request_resume(task_id, expected_revision=task.revision)
            else:
                updated = self.worker.request_retry(task_id, expected_revision=task.revision)
            return {
                "ok": True,
                "data": {
                    "task_id": updated.id,
                    "state": updated.state.value,
                    "revision": updated.revision,
                },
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

    def ingest_narrative_facts(
        self,
        *,
        text: str,
        question: str = "",
        pending_fields: list[str] | None = None,
        source_ref: str = "user_narrative",
        task_id: str | None = None,
    ) -> dict[str, Any]:
        """Signal-vs-Noise Fact Distiller -> permanent structured profile & memory persistence.

        Strictly filters out chitchat, venting, questions, and hypotheticals; supports
        matching & correcting existing education/campus/award/work/project/paper/language rows.
        """
        empty_res: dict[str, Any] = {
            "saved_count": 0,
            "ignored_noise": True,
            "clean_answer": "",
            "summary": "",
            "self_facts": {},
            "entities": [],
            "direct_answers": [],
        }
        safe_text = self.redaction.sanitize_text((text or "").strip())[:2000]
        if len(safe_text) < 2 or is_resume_deferral_answer(safe_text):
            return empty_res
        provider = self.get_planner_provider()
        extractor = getattr(provider, "extract_facts_from_narrative", None) if provider is not None else None
        if not callable(extractor):
            return empty_res

        existing_rows = self.profile.list_fields()
        by_entity: dict[str, dict[str, str]] = {}
        for row in existing_rows:
            if row.get("status") == "confirmed" and row.get("masked_value") and row.get("sensitivity") == "public":
                ek = str(row["entity_key"])
                by_entity.setdefault(ek, {})[str(row["field_key"])] = str(row["masked_value"])
        # Build compact public-only existing summary so the distiller can target edu_1 vs edu_2 etc.
        summary_lines: list[str] = []
        for ek in sorted(by_entity):
            if ek == "self":
                continue
            kv = ", ".join(f"{k}={v[:32]}" for k, v in list(by_entity[ek].items())[:5])
            if kv:
                summary_lines.append(f"{ek}: {kv}")
        existing_summary = "; ".join(summary_lines[:10])[:700]

        try:
            try:
                extracted = extractor(
                    text=safe_text,
                    question=self.redaction.sanitize_text(question)[:400] if question else "",
                    existing_summary=existing_summary,
                    pending_fields=pending_fields,
                )
            except TypeError:
                extracted = extractor(
                    text=safe_text,
                    question=self.redaction.sanitize_text(question)[:400] if question else "",
                    existing_summary=existing_summary,
                )
        except Exception:
            return empty_res
        if not isinstance(extracted, dict):
            return empty_res
        if extracted.get("has_valid_facts") is False:
            return empty_res

        saved_count = 0
        saved_self: dict[str, str] = {}
        saved_entities: list[dict[str, Any]] = []

        raw_self = extracted.get("self_facts") if isinstance(extracted.get("self_facts"), dict) else {}
        for fk, val in raw_self.items():
            clean_val = self.redaction.sanitize_text(str(val or "")).strip()[:600]
            if not clean_val or self.redaction.find_leaks(clean_val):
                continue
            self.profile.upsert_confirmed_field(
                field_key=str(fk),
                entity_key="self",
                value=clean_val,
                sensitivity=SensitivityLevel.PUBLIC,
                source_type="human_answer",
                source_ref=source_ref,
            )
            self.memory.write_memory(
                mem_key=str(fk),
                kind="preference",
                value=clean_val,
                scope_type="profile",
                scope_id="global",
                source_ref=source_ref,
                sensitivity=SensitivityLevel.PUBLIC,
                confirm=True,
                allow_overwrite=True,
            )
            saved_self[str(fk)] = clean_val
            saved_count += 1

        kind_specs: dict[str, tuple[str, tuple[str, ...]]] = {
            "education": ("edu", ("degree", "university", "major")),
            "campus": ("campus", ("organization", "role")),
            "work": ("work", ("company", "role")),
            "project": ("proj", ("project_name",)),
            "paper": ("paper", ("title",)),
            "award": ("award", ("award_name", "competition")),
            "language": ("lang", ("language", "certificate")),
        }

        def _allocate_entity_key(
            prefix: str, id_fields: tuple[str, ...], fields: dict[str, str], match_hint: str = ""
        ) -> str:
            used_nums: list[int] = []
            hint_low = (match_hint or "").strip().lower()
            matching_eids: list[str] = []
            for ek, existing_map in by_entity.items():
                if not ek.startswith(f"{prefix}_"):
                    continue
                suffix = ek.split("_", 1)[1]
                if suffix.isdigit():
                    used_nums.append(int(suffix))
                matching_eids.append(ek)
                # First try explicit match_hint against existing entity values (e.g. "本科" -> edu_2)
                if hint_low:
                    blob = " ".join(existing_map.values()).lower()
                    if hint_low in blob:
                        return ek
                for id_f in id_fields:
                    incoming = (fields.get(id_f) or "").strip().lower()
                    current = (existing_map.get(id_f) or "").strip().lower()
                    if incoming and current and (incoming == current or incoming in current or current in incoming):
                        return ek
            # If user only gave a patch field (e.g. award_date) and exactly 1 entity of this kind exists, update it!
            if len(matching_eids) == 1 and not any(fields.get(id_f) for id_f in id_fields):
                return matching_eids[0]
            next_idx = max(used_nums, default=0) + 1
            return f"{prefix}_{next_idx}"

        raw_entities = extracted.get("entities") if isinstance(extracted.get("entities"), list) else []
        for ent in raw_entities[:6]:
            if not isinstance(ent, dict):
                continue
            kind = str(ent.get("kind") or "").strip().lower()
            spec = kind_specs.get(kind)
            raw_fields = ent.get("fields")
            if spec is None or not isinstance(raw_fields, dict):
                continue
            prefix, id_fields = spec
            match_hint = str(ent.get("match_hint") or "").strip()
            clean_fields = {
                str(k): self.redaction.sanitize_text(str(v or "")).strip()[:1000]
                for k, v in raw_fields.items()
                if str(v or "").strip() and not self.redaction.find_leaks(str(v or ""))
            }
            if not clean_fields:
                continue
            entity_key = _allocate_entity_key(prefix, id_fields, clean_fields, match_hint=match_hint)
            for fk, fv in clean_fields.items():
                self.profile.upsert_confirmed_field(
                    field_key=fk,
                    entity_key=entity_key,
                    value=fv,
                    sensitivity=SensitivityLevel.PUBLIC,
                    source_type="human_answer",
                    source_ref=source_ref,
                )
                by_entity.setdefault(entity_key, {})[fk] = fv
                saved_count += 1
            saved_entities.append({"kind": kind, "entity_key": entity_key, "fields": clean_fields})
            gate_by_kind = {
                "campus": "has_campus_experience",
                "work": "has_internship",
                "project": "has_project_experience",
                "paper": "has_publications",
                "award": "has_awards",
            }
            gate_key = gate_by_kind.get(kind)
            if gate_key and gate_key not in saved_self:
                self.profile.upsert_confirmed_field(
                    field_key=gate_key,
                    entity_key="self",
                    value="是",
                    sensitivity=SensitivityLevel.PUBLIC,
                    source_type="human_answer",
                    source_ref=source_ref,
                )
                saved_self[gate_key] = "是"

        direct_answers = [
            {
                "field": self.redaction.sanitize_text(str(d.get("field") or ""))[:80],
                "value": self.redaction.sanitize_text(str(d.get("value") or ""))[:600],
            }
            for d in (extracted.get("direct_answers") or [])
            if isinstance(d, dict) and str(d.get("field") or "").strip() and str(d.get("value") or "").strip()
        ]
        summary = self.redaction.sanitize_text(str(extracted.get("summary") or "")).strip()[:200]
        clean_answer = self.redaction.sanitize_text(str(extracted.get("clean_answer") or "")).strip()[:1200]
        if (saved_count > 0 or direct_answers) and not clean_answer:
            parts: list[str] = []
            for d in direct_answers:
                parts.append(f"{d['field']}：{d['value']}")
            for k, v in saved_self.items():
                parts.append(f"{k}={v}")
            for se in saved_entities:
                kv = "，".join(f"{k}:{v}" for k, v in se["fields"].items())
                parts.append(f"[{se['kind']}] {kv}")
            clean_answer = "；".join(parts)[:1200]
        if saved_count > 0 and not summary:
            summary = f"已提纯并保存 {saved_count} 项有效信息"
        if saved_count > 0 and task_id:
            try:
                self.store.append_event(
                    task_id=task_id,
                    event_type="action.started",
                    payload={
                        "action_key": f"ai_memory:{source_ref[:40]}",
                        "operation": "ai_memory",
                        "summary": summary,
                    },
                )
            except Exception:
                pass
        return {
            "saved_count": saved_count,
            "ignored_noise": saved_count == 0 and not direct_answers,
            "clean_answer": clean_answer,
            "summary": summary,
            "self_facts": saved_self,
            "entities": saved_entities,
            "direct_answers": direct_answers,
        }

    def smart_parse_resume_to_profile(
        self,
        *,
        resume_version_id: str | None = None,
        overwrite_existing: bool = True,
    ) -> dict[str, Any]:
        """Deep LLM resume structuring -> clean, organized ProfileService entities (ZERO PII sent to LLM!)."""
        provider = self.get_planner_provider()
        if provider is None or not callable(getattr(provider, "extract_resume_structured", None)):
            return {
                "ok": False,
                "error": "尚未配置可用的 AI 模型，无法执行深度简历解析",
                "updated_count": 0,
            }
        try:
            structured = self.resolver.structured_resume_json(provider, force_refresh=overwrite_existing)
        except TypeError:
            structured = self.resolver.structured_resume_json(provider)
        if not isinstance(structured, dict) or not structured:
            return {
                "ok": False,
                "error": "未能从已上传的简历 PDF 中提取出结构化内容，请先确认已上传文字版 PDF 简历",
                "updated_count": 0,
            }

        source_ref = f"ai_resume_parse:{resume_version_id or 'latest'}"
        updated_count = 0
        sections_written: dict[str, int] = {}

        def _put(entity_key: str, field_key: str, raw_val: object) -> None:
            nonlocal updated_count
            val = self.redaction.sanitize_text(str(raw_val or "")).strip()
            if not val or self.redaction.find_leaks(val):
                return
            if not overwrite_existing and self.profile.get_confirmed_value(field_key, entity_key=entity_key) is not None:
                return
            self.profile.upsert_confirmed_field(
                field_key=field_key,
                entity_key=entity_key,
                value=val[:1500],
                sensitivity=SensitivityLevel.PUBLIC,
                source_type="resume_parse",
                source_ref=source_ref,
            )
            updated_count += 1

        edu_list = structured.get("education") if isinstance(structured.get("education"), list) else []
        for idx, item in enumerate(edu_list[:4], start=1):
            if not isinstance(item, dict):
                continue
            ek = f"edu_{idx}"
            _put(ek, "university", item.get("school"))
            _put(ek, "major", item.get("major"))
            _put(ek, "second_major", item.get("second_major"))
            _put(ek, "degree", item.get("degree"))
            _put(ek, "academic_degree", item.get("academic_degree"))
            raw_sf = str(item.get("study_form") or "").strip()
            valid_sf = {"全日制", "非全日制", "在职", "自考", "成人教育", "网络教育"}
            norm_sf = raw_sf if raw_sf in valid_sf else "全日制"
            _put(ek, "study_form", norm_sf)
            _put(ek, "start_date", item.get("start_date"))
            end_raw = str(item.get("end_date") or "").strip()
            if end_raw and end_raw != "至今":
                _put(ek, "graduation_date", end_raw)
            _put(ek, "gpa", item.get("gpa"))
            _put(ek, "rank", item.get("rank"))
            _put(ek, "research_direction", item.get("research_direction"))
            sections_written["education"] = sections_written.get("education", 0) + 1

        work_list = structured.get("internships") if isinstance(structured.get("internships"), list) else []
        for idx, item in enumerate(work_list[:5], start=1):
            if not isinstance(item, dict):
                continue
            ek = f"work_{idx}"
            _put(ek, "company", item.get("company"))
            _put(ek, "role", item.get("role"))
            _put(ek, "start_date", item.get("start_date"))
            _put(ek, "end_date", item.get("end_date"))
            _put(ek, "work_experience", item.get("summary"))
            sections_written["work"] = sections_written.get("work", 0) + 1
        if work_list:
            _put("self", "has_internship", "是")
        elif self.profile.get_confirmed_value("has_internship", entity_key="self") is None:
            _put("self", "has_internship", "否")

        proj_list = structured.get("projects") if isinstance(structured.get("projects"), list) else []
        for idx, item in enumerate(proj_list[:5], start=1):
            if not isinstance(item, dict):
                continue
            ek = f"proj_{idx}"
            _put(ek, "project_name", item.get("name"))
            _put(ek, "role", item.get("role"))
            _put(ek, "start_date", item.get("start_date"))
            _put(ek, "end_date", item.get("end_date"))
            _put(ek, "project_experience", item.get("summary"))
            sections_written["projects"] = sections_written.get("projects", 0) + 1
        if proj_list:
            _put("self", "has_project_experience", "是")
            if overwrite_existing:
                # Prune stale excess regex-parsed proj_k blobs (e.g. old proj_3 without project_name)
                existing_proj = {
                    str(r["entity_key"])
                    for r in self.profile.list_fields()
                    if str(r.get("entity_key") or "").startswith("proj_")
                }
                for ek in sorted(existing_proj):
                    suffix = ek.split("_", 1)[1]
                    if suffix.isdigit() and int(suffix) > len(proj_list):
                        if self.profile.get_confirmed_value("project_name", entity_key=ek) is None:
                            self.profile.delete_entity(ek)

        campus_list = structured.get("campus_activities") if isinstance(structured.get("campus_activities"), list) else []
        for idx, item in enumerate(campus_list[:5], start=1):
            if not isinstance(item, dict):
                continue
            ek = f"campus_{idx}"
            _put(ek, "organization", item.get("organization"))
            _put(ek, "org_level", item.get("level"))
            _put(ek, "role", item.get("role"))
            _put(ek, "start_date", item.get("start_date"))
            _put(ek, "end_date", item.get("end_date"))
            _put(ek, "duty", item.get("summary"))
            sections_written["campus"] = sections_written.get("campus", 0) + 1

        pub_list = structured.get("publications") if isinstance(structured.get("publications"), list) else []
        for idx, item in enumerate(pub_list[:5], start=1):
            if not isinstance(item, dict):
                continue
            ek = f"paper_{idx}"
            _put(ek, "pub_type", item.get("type") or "论文")
            _put(ek, "title", item.get("title"))
            _put(ek, "author_order", item.get("author_order"))
            _put(ek, "venue_type", item.get("venue_type") or item.get("venue"))
            _put(ek, "pub_date", item.get("date"))
            _put(ek, "summary", item.get("summary"))
            sections_written["papers"] = sections_written.get("papers", 0) + 1
        if pub_list:
            _put("self", "has_publications", "是")

        award_list = structured.get("awards") if isinstance(structured.get("awards"), list) else []
        for idx, item in enumerate(award_list[:6], start=1):
            if not isinstance(item, dict):
                continue
            ek = f"award_{idx}"
            _put(ek, "competition", item.get("competition"))
            _put(ek, "award_name", item.get("name"))
            _put(ek, "award_type", item.get("type"))
            _put(ek, "award_level", item.get("level"))
            _put(ek, "award_rank", item.get("rank"))
            _put(ek, "award_date", item.get("date"))
            _put(ek, "award", item.get("name") or item.get("competition"))
            sections_written["awards"] = sections_written.get("awards", 0) + 1
        if award_list:
            _put("self", "has_awards", "是")

        lang_list = structured.get("languages") if isinstance(structured.get("languages"), list) else []
        for idx, item in enumerate(lang_list[:4], start=1):
            if not isinstance(item, dict):
                continue
            ek = f"lang_{idx}"
            _put(ek, "language", item.get("language"))
            _put(ek, "certificate", item.get("certificate"))
            _put(ek, "score", item.get("score"))
            _put(ek, "proficiency", item.get("proficiency"))
            sections_written["languages"] = sections_written.get("languages", 0) + 1

        raw_skills = structured.get("skills")
        if isinstance(raw_skills, list) and raw_skills:
            _put("self", "skills", " / ".join(str(s).strip() for s in raw_skills if str(s).strip()))
        elif isinstance(raw_skills, str) and raw_skills.strip():
            _put("self", "skills", raw_skills)
        if structured.get("summary"):
            _put("self", "summary", structured.get("summary"))

        return {
            "ok": True,
            "updated_count": updated_count,
            "sections": sections_written,
            "message": f"AI 已深度解析简历并整理写入 {updated_count} 项结构化档案字段",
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
        skip_narrative_extract: bool = False,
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
        effective_scope = (
            "task_only" if is_ephemeral_element_key(target.field_key) else remember_scope
        )
        scope_id = (
            "global"
            if effective_scope == "profile"
            else (task.job_ref if effective_scope == "job_scope" else task_id)
        )
        source_ref = f"human_answer:{task_id}:{request_id}"
        answer_ref = f"live:{target.field_key}"
        if is_resume_deferral_answer(safe_answer):
            # User deferred to the uploaded resume ("简历上有，你自己看"): never store this
            # meta phrase as a field value; requeue so the planner resolves it from resume.
            answer_ref = f"resume_lookup:{target.field_key}"
        else:
            stored_answer = safe_answer
            if (
                not skip_narrative_extract
                and remember_scope != "task_only"
                and sensitivity == SensitivityLevel.PUBLIC
            ):
                try:
                    q_context = str((target.question_schema or {}).get("question") or target.field_label or "")
                    distilled = self.ingest_narrative_facts(
                        text=safe_answer,
                        question=q_context,
                        pending_fields=[target.field_label or target.field_key],
                        source_ref=source_ref,
                        task_id=task_id,
                    )
                    clean_ans = str(distilled.get("clean_answer") or "").strip()
                    if clean_ans and not self.redaction.find_leaks(clean_ans):
                        stored_answer = clean_ans
                except Exception:
                    pass
            self.memory.write_memory(
                mem_key=target.field_key,
                kind="private" if sensitivity.value != "public" else "preference",
                value=stored_answer,
                scope_type=effective_scope,
                scope_id=scope_id,
                source_ref=source_ref,
                sensitivity=sensitivity,
                confirm=True,
                allow_overwrite=True,
            )
            if effective_scope == "profile":
                self.sync_human_answer_to_profile(
                    field_key=target.field_key,
                    answer=stored_answer,
                    source_ref=source_ref,
                )
        resolved, updated = self.store.resolve_human_request(
            task_id=task_id,
            request_id=request_id,
            answer_ref=answer_ref,
            remember_scope=remember_scope,
            expected_task_revision=task.revision,
        )
        claimed = None
        if updated.state.value == "queued":
            try:
                claimed = self.worker.request_start(
                    task_id, expected_revision=updated.revision
                )
            except ApplyAgentError as exc:
                if exc.code != "WORKER_UNAVAILABLE":
                    raise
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

    def _latest_resume_vault_ref(self) -> str:
        """Return the vault_ref of the newest active resume PDF attachment, or ''."""
        try:
            atts = self.vault.list_attachments(purpose_prefix="resume")
            for att in atts:
                if att.purpose == "resume" and getattr(att, "vault_ref", ""):
                    return str(att.vault_ref)
        except Exception:
            pass
        try:
            versions = self.profile.list_resume_versions()
            if versions and versions[0].get("vault_ref"):
                return str(versions[0]["vault_ref"])
        except Exception:
            pass
        return ""

    def _build_field_map_for_task(self, task: TaskRecord) -> dict[str, tuple[str, str]] | None:
        ref = task.profile_fixture_ref or ""
        if ref and not ref.startswith("fixture:") and ref != "live:default":
            try:
                rv = self.profile.get_resume_version(ref)
                resume_ref = str(rv["vault_ref"] or "") or self._latest_resume_vault_ref()
            except Exception:
                resume_ref = self._latest_resume_vault_ref()
            field_map = build_live_field_map(resume_ref)
        elif ref == "live:default":
            field_map = build_live_field_map(self._latest_resume_vault_ref())
        else:
            return None
        try:
            photo = self.profile.get_confirmed_value("photo", entity_key="self")
        except Exception:
            photo = None
        photo_ref = (
            str(photo[0])
            if photo is not None and str(photo[0]).startswith("vault:attachment:")
            else ""
        )
        if not photo_ref:
            try:
                photos = self.vault.list_attachments(purpose_prefix="profile_photo")
                if photos and getattr(photos[0], "vault_ref", ""):
                    photo_ref = str(photos[0].vault_ref)
            except Exception:
                photo_ref = ""
        if photo_ref:
            for photo_alias in ("证件照", "证件照附件", "个人照片", "上传照片", "头像"):
                field_map[photo_alias] = ("photo", photo_ref)
        return field_map

    def _build_job_context_for_task(self, task: TaskRecord) -> dict[str, str]:
        """Return sanitized company/title/location metadata for JD-grounded AI filling & drafting."""
        try:
            job = self.registry.get_job(task.job_ref)
        except Exception:
            return {"job_title": self.redaction.sanitize_text(task.job_ref)[:120]}
        ctx: dict[str, str] = {
            "company_name": self.redaction.sanitize_text(job.company_name or "")[:120],
            "job_title": self.redaction.sanitize_text(job.title or "")[:120],
        }
        if job.location:
            ctx["location"] = self.redaction.sanitize_text(job.location)[:80]
        if job.batch_name:
            ctx["batch_name"] = self.redaction.sanitize_text(job.batch_name)[:60]
        return ctx

    def _build_profile_fill_context(self, task: TaskRecord) -> ProfileFillContext | None:
        """Bind confirmed multi-entry profile fields, resume evidence, and attachments for autofill."""
        _ = task
        try:
            context = build_profile_fill_context(self.profile, self.vault)
            resume_entries = getattr(self.resolver, "resume_education_entries", None)
            if callable(resume_entries):
                context = merge_resume_education_bindings(context, resume_entries())
            get_structured = getattr(self.resolver, "structured_resume_json", None)
            if callable(get_structured):
                structured = get_structured(None)
                if isinstance(structured, dict) and structured:
                    context = merge_structured_resume_bindings(context, structured)
            return context
        except Exception:
            return None

    def import_jobs_from_doc_url(
        self,
        *,
        url: str,
        keyword: str = "",
        city: str = "",
        limit: int = 100,
        allow_browser_fallback: bool = True,
        transport: Any | None = None,
    ) -> dict[str, Any]:
        """Parse a Feishu Doc / Bitable / web job sheet URL and incrementally import jobs."""
        status, message, parsed_items = parse_job_doc_url(
            url,
            config=self.config,
            allow_loopback=self.allow_explicit_loopback,
            allow_browser_fallback=allow_browser_fallback,
            transport=transport,
        )
        if status != "ok":
            return {
                "status": status,
                "message": self.redaction.sanitize_text(message)[:300],
                "source": self.redaction.sanitize_text(url)[:300],
                "total_found": 0,
                "matched_count": 0,
                "newly_imported": 0,
                "skipped_existing": 0,
                "referral_codes_saved": 0,
                "items": [],
            }
        host = (urlsplit(url).hostname or "web-doc").lower()
        summary = import_parsed_jobs(
            parsed_items,
            registry=self.registry,
            memory=self.memory,
            redaction=self.redaction,
            source_tag=f"discovery:doc:{host}",
            keyword=keyword,
            city=city,
            limit=limit,
            allow_loopback=self.allow_explicit_loopback,
        )
        return {
            "status": "ok",
            "message": self.redaction.sanitize_text(message)[:300],
            "source": self.redaction.sanitize_text(url)[:300],
            **summary,
        }

    def import_jobs_from_local_file(
        self,
        *,
        file_path: str,
        keyword: str = "",
        city: str = "",
        limit: int = 100,
    ) -> dict[str, Any]:
        """Parse a local Excel (.xlsx) / CSV / TSV / Markdown / TXT job sheet and import jobs."""
        parsed_items = parse_local_jobs_file(
            file_path, allow_loopback=self.allow_explicit_loopback
        )
        summary = import_parsed_jobs(
            parsed_items,
            registry=self.registry,
            memory=self.memory,
            redaction=self.redaction,
            source_tag="discovery:local-file",
            keyword=keyword,
            city=city,
            limit=limit,
            allow_loopback=self.allow_explicit_loopback,
        )
        return {
            "status": "ok" if parsed_items else "empty",
            "message": (
                f"已从本地文件解析到 {len(parsed_items)} 条岗位链接"
                if parsed_items
                else "文件中未解析到有效的外部投递链接"
            ),
            "source": self.redaction.sanitize_text(str(file_path))[:300],
            **summary,
        }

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

    def resolve_verifying_from_chat(self, task_id: str, *, outcome: str) -> dict[str, Any]:
        """Resolve a VERIFYING task from chat after explicit user confirmation ('succeeded' | 'failed' | 'retry')."""
        task = self.store.get_task(task_id)
        try:
            job = self.registry.get_job(task.job_ref)
            self.register_task_urls(task.id, job.apply_url)
        except ApplyAgentError:
            pass
        if outcome == "succeeded":
            updated = self.resolve_verifying_manually(
                task_id=task.id, expected_revision=task.revision, outcome="succeeded"
            )
            return {
                "ok": True,
                "task_id": updated.id,
                "state": updated.state.value,
                "message": "已按你的确认标记为投递成功并记入投递记录。",
            }
        if outcome in ("failed", "retry"):
            failed = self.resolve_verifying_manually(
                task_id=task.id, expected_revision=task.revision, outcome="failed"
            )
            if outcome == "retry":
                try:
                    retried = self.worker.request_retry(task.id, expected_revision=failed.revision)
                except ApplyAgentError as exc:
                    if exc.code != "WORKER_UNAVAILABLE":
                        raise
                    retried = failed
                return {
                    "ok": True,
                    "task_id": retried.id,
                    "state": retried.state.value,
                    "message": "已解除待核验状态并重新开始自动填表！",
                }
            return {
                "ok": True,
                "task_id": failed.id,
                "state": failed.state.value,
                "message": "已按你的确认解除待核验（转为失败），随时可以点击重试。",
            }
        return {"ok": False, "error": f"不支持的核验结果：{outcome}"}

    def resolve_verifying_manually(
        self,
        *,
        task_id: str,
        expected_revision: int,
        outcome: str,
    ) -> Any:
        """Let the user explicitly confirm or reject a VERIFYING task after inspecting the live website."""
        from backend.app.domain.state_machine import TaskState

        task = self.store.get_task(task_id)
        if task.state != TaskState.VERIFYING:
            raise InvalidStateTransitionError(
                f"Task must be in 'verifying' state (actual={task.state.value})"
            )
        attempts = self.store.list_submission_attempts(task_id)
        if outcome == "succeeded":
            receipt_id = f"manual-{task.id[-8:]}"
            if attempts:
                _, updated = self.store.finalize_submission_attempt(
                    attempt_id=attempts[-1].id,
                    task_id=task.id,
                    expected_task_revision=expected_revision,
                    attempt_status="verified_success",
                    target_task_state=TaskState.SUCCEEDED,
                    evidence={
                        "receipt_id": receipt_id,
                        "verified_via": "user_manual_confirm",
                        "safe_message": "用户已在招聘网站核实并确认投递成功",
                    },
                    receipt_id=receipt_id,
                )
            else:
                updated = self.store.transition_state(
                    task.id,
                    expected_revision=expected_revision,
                    target_state=TaskState.SUCCEEDED,
                    clear_lease=True,
                )
            self.worker._close_session(task.id)
            return updated
        if outcome == "failed":
            if attempts:
                _, updated = self.store.finalize_submission_attempt(
                    attempt_id=attempts[-1].id,
                    task_id=task.id,
                    expected_task_revision=expected_revision,
                    attempt_status="verified_failure",
                    target_task_state=TaskState.FAILED,
                    evidence={
                        "verified_via": "user_manual_reject",
                        "safe_message": "用户确认网站未收到该申请，已转为失败以便重试",
                    },
                )
            else:
                updated = self.store.transition_state(
                    task.id,
                    expected_revision=expected_revision,
                    target_state=TaskState.FAILED,
                    error_code="USER_CONFIRMED_NOT_SUBMITTED",
                    clear_lease=True,
                )
            return updated
        raise ApplyAgentError(code="INVALID_INPUT", safe_message=f"Invalid manual_outcome: {outcome}")

    def open_career_website_from_chat(
        self,
        *,
        url: str = "",
        company_name: str = "",
        title: str = "",
        cancel_task_id: str | None = None,
    ) -> dict[str, Any]:
        """Open a user-requested company career website directly in the visible browser as a live task."""
        import uuid

        from backend.app.discovery.career_sites import (
            lookup_company_by_url,
            lookup_company_career_site,
        )
        from backend.app.registry.service import derive_application_key, normalize_apply_url

        raw_url = (url or "").strip()
        raw_company = (company_name or "").strip()
        matched_entry = (
            lookup_company_by_url(raw_url) if raw_url else None
        ) or (lookup_company_career_site(raw_company) if raw_company else None)
        if not raw_url and matched_entry is not None:
            raw_url = matched_entry.url
            if not raw_company:
                raw_company = matched_entry.company
        if not raw_url:
            return {
                "ok": False,
                "error": (
                    f"暂未在内置官方校招目录中找到「{raw_company or '该企业'}」的直达链接；"
                    "请提供一个 https:// 招聘官网链接，或我也可以按关键词帮你搜一下。"
                ),
            }
        if not raw_url.startswith(("http://", "https://")):
            raw_url = f"https://{raw_url}"
        if matched_entry is None:
            matched_entry = lookup_company_by_url(raw_url)

        origin, normalized_url = normalize_apply_url(
            raw_url, allow_loopback=self.allow_explicit_loopback
        )
        # User explicitly instructed opening this website in chat: authorize origin cleanly.
        self.enforce_real_site_policy(origin, site_authorized=True)

        # Prefer URL-matched official employer name over an unrelated fallback company name.
        if matched_entry is not None and (not raw_company or lookup_company_career_site(raw_company) != matched_entry):
            resolved_company = matched_entry.company
        else:
            resolved_company = raw_company or (matched_entry.company if matched_entry else "") or (
                urlsplit(normalized_url).hostname or "企业官网"
            )
        resolved_title = (title or "").strip()[:180] or f"{resolved_company} 官网投递"

        imp = self.registry.import_job(
            company_name=resolved_company[:180],
            title=resolved_title,
            apply_url=normalized_url,
            allow_loopback=self.allow_explicit_loopback,
        )
        task_id = f"task-{uuid.uuid4().hex[:12]}"
        url_ref = self.register_task_urls(task_id, imp.job.apply_url)
        # Append short suffix so opening the same career portal homepage again never collides.
        app_key = f"{derive_application_key(imp.job.apply_url, imp.job.id)}:{task_id[-6:]}"
        task = self.store.create_task(
            task_id=task_id,
            job_ref=imp.job.id,
            profile_fixture_ref="live:default",
            apply_url_ref=url_ref,
            allowed_origin=origin,
            form_type="standard",
            application_key=app_key,
        )

        cancelled_prev = False
        if cancel_task_id and cancel_task_id != task.id:
            try:
                prev = self.store.get_task(cancel_task_id)
                if prev.state.value in ("queued", "running", "waiting_human", "paused", "review", "failed"):
                    self.worker.request_cancel(prev.id, expected_revision=prev.revision)
                    cancelled_prev = True
            except Exception:
                cancelled_prev = False

        started_state = task.state.value
        try:
            claimed = self.worker.request_start(task.id, expected_revision=task.revision)
            started_state = claimed.state.value
        except ApplyAgentError as exc:
            if exc.code != "WORKER_UNAVAILABLE":
                raise

        return {
            "ok": True,
            "task_id": task.id,
            "job_id": imp.job.id,
            "url": normalized_url,
            "alt_url": matched_entry.alt_url if matched_entry else "",
            "company_name": resolved_company,
            "title": resolved_title,
            "state": started_state,
            "cancelled_previous_task": cancelled_prev,
            "message": f"已在浏览器中为你打开「{resolved_company}」官方招聘网站（{normalized_url}），并新建投递任务 {task.id}。",
        }

    def _restore_task_urls(self) -> None:
        """Re-register approved URL refs for non-terminal tasks after a process restart.

        The resolver URL registry is process-local; without this, resuming a waiting_human
        or verifying task (or re-running after browser close) in a new process would fail policy URL checks.
        """
        for state in ("queued", "running", "waiting_human", "paused", "review", "verifying", "failed"):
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
