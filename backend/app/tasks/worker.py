"""Task Pool Worker (Step 2): concurrent tasks on one shared visible browser.

Playwright's async API runs on a single dedicated event-loop thread that owns one
Chromium browser/context (``SharedBrowserHost``). Each task runs on its own worker
thread and drives its own tab through a thread-safe sync page facade. A lightweight
pool scheduler enforces:

- configurable max concurrent tasks (default 2);
- real-site per-origin serialization (local/mock origins may run in parallel);
- automatic queueing when slots are busy, with pending requests dispatched when a
  running task reaches waiting_human / review / paused / terminal states;
- waiting_human / review tasks release their execution slot while keeping their tab,
  live page and LangGraph checkpoint so human handling or approval can resume them.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Literal
from urllib.parse import urlsplit

from backend.app.browser.observer import PageObserver
from backend.app.browser.profiles import clear_browser_profile, validate_profile_name
from backend.app.browser.shared import SharedBrowserHost, SharedBrowserSession
from backend.app.browser.submitter import IsolatedSubmitter
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.domain.exceptions import (
    ApplyAgentError,
    ExecutionSlotBusyError,
    InvalidStateTransitionError,
    PolicyDeniedError,
    ReviewStaleError,
    RevisionConflictError,
)
from backend.app.domain.models import NavigateArgs
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.checkpoints import LangGraphCheckpointManager
from backend.app.persistence.repositories import (
    ReviewSnapshotRecord,
    TaskRecord,
    TaskStore,
)
from backend.app.policy.fixtures import FixtureValueResolver
from backend.app.policy.gateway import PolicyGateway, is_private_or_loopback_host
from backend.app.policy.redaction import RedactionGuard
from backend.app.tasks.executor import DeterministicTaskExecutor, ExecutionOutcome
from backend.app.tasks.recovery import RecoveryManager, RecoveryReport
from backend.app.tasks.review import ReviewManager
from backend.app.tasks.scheduling import origin_serialization_key
from backend.app.tasks.submission import SubmissionController

JobKind = Literal["start", "submit", "verify"]


@dataclass
class _LiveBrowserContext:
    """Per-task browser resources; page calls are marshalled by the shared host."""

    session: SharedBrowserSession
    observer: PageObserver
    tools: BrowserTools
    review_manager: ReviewManager
    submitter: IsolatedSubmitter
    submission_controller: SubmissionController
    used_attachment_refs: list[str]
    navigated: bool = False


RunnerFn = Callable[
    [TaskRecord, _LiveBrowserContext, bool],
    ExecutionOutcome,
]


@dataclass(frozen=True)
class _PendingJob:
    kind: JobKind
    task_id: str
    review_id: str | None = None


@dataclass
class _ActiveJob:
    task_id: str
    kind: JobKind
    origin: str
    review_id: str | None = None
    thread: threading.Thread | None = None


class TaskPoolWorker:
    """Concurrent task pool with SQLite lease/state guarantees and shared browser tabs."""

    def __init__(
        self,
        *,
        store: TaskStore,
        resolver: FixtureValueResolver,
        redaction: RedactionGuard,
        config: AppConfig | None = None,
        memory_service: object | None = None,
        checkpoint_manager: LangGraphCheckpointManager | None = None,
        field_map_provider: Callable[[TaskRecord], dict[str, tuple[str, str]] | None] | None = None,
        custom_runner: RunnerFn | None = None,
        allow_explicit_loopback: bool = False,
        applications_url_ref: str = "url:applications",
        worker_id: str | None = None,
        on_action_hook: Callable[[str, dict[str, object]], None] | None = None,
        origin_authorized: Callable[[str], bool] | None = None,
        panel_state_provider: Callable[[str], dict[str, object]] | None = None,
        task_chat_handler: Callable[..., dict[str, object]] | None = None,
        panel_action_handler: Callable[[str, str, dict[str, object]], dict[str, object]] | None = None,
    ) -> None:
        self._store = store
        self._resolver = resolver
        self._redaction = redaction
        self._config = config or AppConfig()
        self._memory_service = memory_service
        self._checkpoint_manager = checkpoint_manager
        self._field_map_provider = field_map_provider
        self._custom_runner = custom_runner
        self._allow_explicit_loopback = allow_explicit_loopback
        self._applications_url_ref = applications_url_ref
        self._worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        self._on_action_hook = on_action_hook
        self._origin_authorized = origin_authorized
        self._panel_state_provider = panel_state_provider
        self._task_chat_handler = task_chat_handler
        self._panel_action_handler = panel_action_handler
        self._max_concurrent_tasks = max(1, int(self._config.max_concurrent_tasks))

        self._lock = threading.RLock()
        self._started = False
        self._stopping = False
        self._pending: list[_PendingJob] = []
        self._active: dict[str, _ActiveJob] = {}
        self._bg_ops = 0
        self._idle_event = threading.Event()
        self._idle_event.set()
        self._last_job_thread_id: int | None = None

        self._sessions: dict[str, _LiveBrowserContext] = {}
        self._session_lock = threading.RLock()
        self._browser_host = SharedBrowserHost(config=self._config)

        self.last_startup_reports: list[RecoveryReport] = []
        self.last_worker_error: str | None = None
        self.last_clear_result: dict[str, object] | None = None
        self.last_open_result: dict[str, object] | None = None

    # --- Introspection (thread-safe) ---

    @property
    def worker_id(self) -> str:
        return self._worker_id

    @property
    def max_concurrent_tasks(self) -> int:
        return self._max_concurrent_tasks

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._started and not self._stopping

    @property
    def worker_thread_id(self) -> int | None:
        with self._lock:
            return self._last_job_thread_id

    @property
    def active_task_count(self) -> int:
        with self._lock:
            return len(self._active)

    @property
    def pending_task_count(self) -> int:
        with self._lock:
            return len(self._pending)

    def active_tasks_snapshot(self) -> list[dict[str, str]]:
        with self._lock:
            return [
                {"task_id": job.task_id, "kind": job.kind}
                for job in self._active.values()
            ]

    def is_waiting_for_slot(self, task_id: str) -> bool:
        with self._lock:
            return any(job.task_id == task_id for job in self._pending)

    def remove_pending_start(self, task_id: str) -> bool:
        """Safely drop a not-yet-dispatched start request (used when pausing a list)."""
        with self._lock:
            before = len(self._pending)
            self._pending = [
                job
                for job in self._pending
                if not (job.task_id == task_id and job.kind == "start")
            ]
            removed = len(self._pending) < before
            self._maybe_idle_locked()
            return removed

    # --- Lifecycle ---

    def start(self) -> list[RecoveryReport]:
        """Reconcile interrupted tasks on startup and enable pool scheduling."""
        with self._lock:
            if self._started:
                return list(self.last_startup_reports)

            recovery = RecoveryManager(self._store)
            reports: list[RecoveryReport] = []
            for state in (
                TaskState.RUNNING.value,
                TaskState.SUBMITTING.value,
                TaskState.VERIFYING.value,
            ):
                for task in self._store.list_tasks(state=state, limit=100):
                    rep = recovery.reconcile_on_startup(task.id)
                    reports.append(rep)
                    if self._checkpoint_manager is not None:
                        self._checkpoint_manager.reconcile_with_business_store(
                            task_id=task.id, store=self._store
                        )
            self.last_startup_reports = reports
            self._stopping = False
            self._started = True
            return reports

    def stop(self, *, timeout_s: float = 15.0) -> None:
        """Stop scheduling, wait briefly for active jobs, then close tabs and browser."""
        with self._lock:
            if not self._started and not self._stopping:
                return
            self._started = False
            self._stopping = True
            self._pending.clear()
            active_threads = [
                job.thread for job in self._active.values() if job.thread is not None
            ]
        deadline = time.monotonic() + min(timeout_s, 3.0)
        for thread in active_threads:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            thread.join(timeout=remaining)
        self._close_all_sessions()
        self._browser_host.close()
        deadline = time.monotonic() + timeout_s
        for thread in active_threads:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            thread.join(timeout=remaining)
        with self._lock:
            self._active.clear()
            self._idle_event.set()

    def wait_until_idle(self, *, timeout_s: float = 30.0) -> bool:
        """Block until no job, queued start request or background operation is pending."""
        return self._idle_event.wait(timeout=timeout_s)

    def _require_running_locked(self) -> None:
        if not (self._started and not self._stopping):
            raise ApplyAgentError(
                code="WORKER_UNAVAILABLE",
                safe_message="Task worker is not running",
                retryable=True,
            )

    # --- Thread-safe Control Plane APIs ---

    def request_start(self, task_id: str, *, expected_revision: int) -> TaskRecord:
        """Claim immediately when a slot is free, otherwise queue the start request."""
        with self._lock:
            self._require_running_locked()
            if any(job.task_id == task_id for job in self._pending):
                raise InvalidStateTransitionError(
                    "Task is already queued waiting for an execution slot"
                )
            task = self._store.get_task(task_id)
            if task.revision != expected_revision:
                raise RevisionConflictError(
                    f"Expected revision {expected_revision}, got {task.revision}"
                )
            if task.state != TaskState.QUEUED:
                raise InvalidStateTransitionError(
                    f"Cannot start task in state '{task.state.value}'; only 'queued' tasks can be started"
                )
            if self._can_admit_locked(task):
                try:
                    claimed = self._store.claim_task(
                        task.id,
                        lease_owner=self._worker_id,
                        expected_revision=expected_revision,
                        max_active_tasks=self._max_concurrent_tasks,
                        serialize_public_origins=True,
                    )
                except ExecutionSlotBusyError:
                    if not self._active:
                        raise
                    claimed = None
                if claimed is not None:
                    self._launch_job_locked(_PendingJob(kind="start", task_id=task.id))
                    return claimed
            self._pending.append(_PendingJob(kind="start", task_id=task.id))
            self._idle_event.clear()
            return task

    def request_pause(self, task_id: str, *, expected_revision: int) -> TaskRecord:
        """Request pause at the next safe action boundary (only valid for running tasks)."""
        task = self._store.get_task(task_id)
        if task.state != TaskState.RUNNING:
            raise InvalidStateTransitionError(
                f"Cannot pause task in state '{task.state.value}'; only 'running' tasks can be paused"
            )
        return self._store.set_control_request(
            task_id,
            expected_revision=expected_revision,
            control_request="pause",
        )

    def request_resume(self, task_id: str, *, expected_revision: int) -> TaskRecord:
        """Move a paused task back to queued (07_DB §6-7)."""
        task = self._store.get_task(task_id)
        if task.state != TaskState.PAUSED:
            raise InvalidStateTransitionError(
                f"Cannot resume task in state '{task.state.value}'; only 'paused' tasks can be resumed"
            )
        return self._store.transition_state(
            task_id,
            expected_revision=expected_revision,
            target_state=TaskState.QUEUED,
            clear_lease=True,
        )

    def request_cancel(self, task_id: str, *, expected_revision: int) -> TaskRecord:
        """Cancel an unsubmitted task; strictly forbidden during submitting/verifying (07_DB §6)."""
        task = self._store.get_task(task_id)
        if task.state in (TaskState.SUBMITTING, TaskState.VERIFYING):
            raise InvalidStateTransitionError(
                f"Cannot cancel task in state '{task.state.value}'"
            )
        if task.state == TaskState.RUNNING:
            return self._store.set_control_request(
                task_id,
                expected_revision=expected_revision,
                control_request="cancel",
            )
        with self._lock:
            cancelled = self._store.transition_state(
                task_id,
                expected_revision=expected_revision,
                target_state=TaskState.CANCELLED,
                clear_lease=True,
            )
            self._pending = [job for job in self._pending if job.task_id != task_id]
            self._maybe_idle_locked()
        self._close_session(task_id)
        return cancelled

    def request_retry(self, task_id: str, *, expected_revision: int) -> TaskRecord:
        """Re-queue a safely failed or user-cancelled task; forbidden on ambiguous submissions."""
        task = self._store.get_task(task_id)
        if task.state not in (TaskState.FAILED, TaskState.CANCELLED):
            raise InvalidStateTransitionError(
                f"Cannot retry task in state '{task.state.value}'; only 'failed' or 'cancelled' tasks can be retried"
            )
        attempts = self._store.list_submission_attempts(task_id)
        if any(a.status in ("intent", "unknown", "verified_success") for a in attempts):
            raise InvalidStateTransitionError(
                "Cannot retry task with an existing submission intent/unknown/success record"
            )
        with self._lock:
            if task.state == TaskState.CANCELLED:
                updated = self._store.requeue_cancelled_task(
                    task_id,
                    expected_revision=expected_revision,
                )
            else:
                updated = self._store.transition_state(
                    task_id,
                    expected_revision=expected_revision,
                    target_state=TaskState.QUEUED,
                    clear_lease=True,
                )
            self._pending = [job for job in self._pending if job.task_id != task_id]
            self._maybe_idle_locked()
        return updated

    def request_approve_and_submit(
        self,
        task_id: str,
        *,
        review_id: str,
        expected_digest: str,
        expected_revision: int,
    ) -> ReviewSnapshotRecord:
        """Validate & approve review snapshot synchronously, then queue isolated submission."""
        with self._lock:
            self._require_running_locked()
            approved = self._store.approve_review_snapshot(
                task_id=task_id,
                review_id=review_id,
                expected_digest=expected_digest,
                expected_task_revision=expected_revision,
            )
            if not any(
                job.task_id == task_id and job.kind == "submit" for job in self._pending
            ):
                self._pending.append(
                    _PendingJob(kind="submit", task_id=task_id, review_id=review_id)
                )
                self._idle_event.clear()
                self._dispatch_pending_locked()
            return approved

    def request_verify_only(self, task_id: str, *, expected_revision: int) -> TaskRecord:
        """Dispatch read-only verification for a verifying task without re-submitting."""
        with self._lock:
            self._require_running_locked()
            task = self._store.get_task(task_id)
            if task.state != TaskState.VERIFYING:
                raise InvalidStateTransitionError(
                    f"Only 'verifying' tasks can trigger verification (actual={task.state.value})"
                )
            if task.revision != expected_revision:
                raise RevisionConflictError(
                    f"Expected revision {expected_revision}, got {task.revision}"
                )
            if not any(
                job.task_id == task_id and job.kind == "verify" for job in self._pending
            ):
                self._pending.append(_PendingJob(kind="verify", task_id=task_id))
                self._idle_event.clear()
                self._dispatch_pending_locked()
            return task

    def request_open_takeover(self, task_id: str) -> TaskRecord:
        """Bring the visible browser tab to front (or reopen it) for a waiting/review/verifying task."""
        task = self._store.get_task(task_id)
        allowed_open = (
            (TaskState.WAITING_HUMAN, TaskState.REVIEW, TaskState.VERIFYING)
            if self._config.real_site_pilot
            else (TaskState.WAITING_HUMAN,)
        )
        if task.state not in allowed_open:
            raise InvalidStateTransitionError(
                f"Only 'waiting_human' tasks have a takeover window (actual={task.state.value})"
            )
        self._spawn_background(
            lambda: self._handle_open_takeover(task_id),
            name=f"applyagent-{self._worker_id}-open-{task_id[-6:]}",
        )
        return task

    def request_clear_browser_profile(self, profile: str) -> dict[str, object]:
        """Request deletion of an isolated browser profile after closing matching tabs."""
        try:
            safe_profile = validate_profile_name(profile)
        except ValueError as exc:
            raise ApplyAgentError(
                code="INVALID_INPUT", safe_message=str(exc), retryable=False
            ) from exc
        self._spawn_background(
            lambda: self._handle_clear_profile(safe_profile),
            name=f"applyagent-{self._worker_id}-clear-{safe_profile}",
        )
        return {"profile": safe_profile, "clear_queued": True}

    # --- Scheduling internals ---

    def _spawn_background(self, target: Callable[[], None], *, name: str) -> None:
        with self._lock:
            self._require_running_locked()
            self._bg_ops += 1
            self._idle_event.clear()

        def _run() -> None:
            try:
                target()
            except Exception as exc:  # pragma: no cover - defensive guard
                self.last_worker_error = self._redaction.sanitize_text(
                    f"{type(exc).__name__}: {exc}"
                )
            finally:
                with self._lock:
                    self._bg_ops = max(0, self._bg_ops - 1)
                    try:
                        self._dispatch_pending_locked()
                    except Exception as exc:  # pragma: no cover - defensive guard
                        self.last_worker_error = self._redaction.sanitize_text(
                            f"{type(exc).__name__}: {exc}"
                        )
                    self._maybe_idle_locked()

        threading.Thread(target=_run, name=name, daemon=True).start()

    def _maybe_idle_locked(self) -> None:
        if not self._active and not self._pending and self._bg_ops == 0:
            self._idle_event.set()
        else:
            self._idle_event.clear()

    def _can_admit_locked(self, task: TaskRecord) -> bool:
        if len(self._active) >= self._max_concurrent_tasks:
            return False
        if task.id in self._active:
            return False
        key = origin_serialization_key(task.allowed_origin)
        if key is not None:
            for job in self._active.values():
                if origin_serialization_key(job.origin) == key:
                    return False
        return True

    @staticmethod
    def _pending_job_still_valid(pending: _PendingJob, task: TaskRecord) -> bool:
        if pending.kind == "start":
            return task.state == TaskState.QUEUED
        if pending.kind == "submit":
            return task.state == TaskState.REVIEW
        return task.state == TaskState.VERIFYING

    def _launch_job_locked(self, pending: _PendingJob) -> None:
        task = self._store.get_task(pending.task_id)
        job = _ActiveJob(
            task_id=task.id,
            kind=pending.kind,
            origin=task.allowed_origin,
            review_id=pending.review_id,
        )
        thread = threading.Thread(
            target=self._run_job,
            args=(job,),
            name=f"applyagent-{self._worker_id}-{pending.kind}-{task.id[-6:]}",
            daemon=True,
        )
        job.thread = thread
        self._active[task.id] = job
        self._idle_event.clear()
        thread.start()

    def _dispatch_pending_locked(self) -> None:
        while self._pending and self._started and not self._stopping:
            progressed = False
            for index, pending in enumerate(list(self._pending)):
                try:
                    task = self._store.get_task(pending.task_id)
                except ApplyAgentError:
                    self._pending.pop(index)
                    progressed = True
                    break
                if not self._pending_job_still_valid(pending, task):
                    self._pending.pop(index)
                    progressed = True
                    break
                if not self._can_admit_locked(task):
                    continue
                if pending.kind == "start":
                    try:
                        self._store.claim_task(
                            task.id,
                            lease_owner=self._worker_id,
                            expected_revision=task.revision,
                            max_active_tasks=self._max_concurrent_tasks,
                            serialize_public_origins=True,
                        )
                    except ExecutionSlotBusyError:
                        continue
                    except ApplyAgentError:
                        self._pending.pop(index)
                        progressed = True
                        break
                self._pending.pop(index)
                self._launch_job_locked(pending)
                progressed = True
                break
            if not progressed:
                break
        self._maybe_idle_locked()

    def _run_job(self, job: _ActiveJob) -> None:
        self._last_job_thread_id = threading.get_ident()
        try:
            if job.kind == "start":
                self._handle_start_task(job.task_id)
            elif job.kind == "submit":
                self._handle_submit_approved(job.task_id, job.review_id or "")
            else:
                self._handle_verify_only(job.task_id)
        except Exception as exc:  # pragma: no cover - defensive guard
            self.last_worker_error = self._redaction.sanitize_text(
                f"{type(exc).__name__}: {exc}"
            )
        finally:
            with self._lock:
                self._active.pop(job.task_id, None)
                try:
                    self._dispatch_pending_locked()
                except Exception as exc:  # pragma: no cover - defensive guard
                    self.last_worker_error = self._redaction.sanitize_text(
                        f"{type(exc).__name__}: {exc}"
                    )
                self._maybe_idle_locked()

    # --- Per-task browser context management (shared browser, per-task tab) ---

    def _bind_resolver_context(self, task: TaskRecord) -> None:
        if hasattr(self._resolver, "bind_context"):
            self._resolver.bind_context(task_id=task.id, job_id=task.job_ref)  # type: ignore[attr-defined]

    @staticmethod
    def _has_pending_manual_takeover(pending: list[Any]) -> bool:
        """True when a waiting task needs visible-browser human interaction."""
        return any(
            req.kind in ("login", "captcha")
            or str((req.question_schema or {}).get("interaction") or "") == "manual"
            for req in pending
        )

    def _get_or_create_browser_ctx(self, task: TaskRecord) -> _LiveBrowserContext:
        with self._session_lock:
            existing = self._sessions.get(task.id)
            if existing is not None:
                if existing.session.is_open:
                    return existing
                self._sessions.pop(task.id, None)
                try:
                    existing.session.close()
                except Exception:
                    pass

            allowed_origins = {task.allowed_origin}
            allow_public_network = False
            origin_host = (urlsplit(task.allowed_origin).hostname or "").lower()
            if self._config.real_site_pilot and not is_private_or_loopback_host(origin_host):
                if task.allowed_origin in self._config.real_site_allowed_origins:
                    allowed_origins = set(self._config.real_site_worker_origins)
                    allow_public_network = True
                elif self._origin_authorized is not None and self._origin_authorized(
                    task.allowed_origin
                ):
                    allow_public_network = True
                else:
                    raise PolicyDeniedError(
                        f"该网站尚未获得授权访问或授权已撤销：{task.allowed_origin}",
                        code="POLICY_DENIED",
                    )
            policy = PolicyGateway(
                allowed_origins=allowed_origins,
                resolver=self._resolver,
                config=self._config,
                allow_explicit_loopback=self._allow_explicit_loopback,
                allow_public_network=allow_public_network,
            )
            panel_bridge = None
            if (
                (self._config.real_site_pilot or not self._config.headless)
                and self._panel_state_provider is not None
                and self._task_chat_handler is not None
            ):
                from backend.app.browser.agent_panel import TaskPanelBridge

                handler = self._panel_action_handler
                panel_bridge = TaskPanelBridge(
                    task_id=task.id,
                    poll_state=self._panel_state_provider,
                    send_chat=lambda content, conversation_id: self._task_chat_handler(
                        content=content,
                        conversation_id=conversation_id,
                        task_id=task.id,
                    ),
                    handle_action=(
                        (lambda action, payload: handler(task.id, action, payload))
                        if handler is not None
                        else None
                    ),
                )
            session = SharedBrowserSession(
                policy=policy,
                config=self._config,
                host=self._browser_host,
                panel_bridge=panel_bridge,
            )
            session.start()
            observer = PageObserver(session=session, redaction=self._redaction)
            tools = BrowserTools(
                session=session,
                observer=observer,
                policy=policy,
                resolver=self._resolver,
                redaction=self._redaction,
            )
            review_mgr = ReviewManager(
                store=self._store,
                session=session,
                resolver=self._resolver,
                redaction=self._redaction,
            )
            submitter = IsolatedSubmitter(session=session, observer=observer, policy=policy)
            sub_ctrl = SubmissionController(
                store=self._store,
                observer=observer,
                review_manager=review_mgr,
                submitter=submitter,
                real_site_mode=self._config.real_site_pilot,
            )
            ctx = _LiveBrowserContext(
                session=session,
                observer=observer,
                tools=tools,
                review_manager=review_mgr,
                submitter=submitter,
                submission_controller=sub_ctrl,
                used_attachment_refs=[],
                navigated=False,
            )
            self._sessions[task.id] = ctx
            return ctx

    def apply_verification_code(self, task_id: str, code: str) -> dict[str, object]:
        """Fill a user-provided verification code into the task's visible page (transient only)."""
        with self._session_lock:
            ctx = self._sessions.get(task_id)
        if ctx is None or not ctx.session.is_open:
            return {
                "ok": False,
                "submitted": False,
                "message": "浏览器页面未打开或已关闭，请在可见网页中手动完成验证",
            }
        try:
            ctx.session.set_human_input_armed(True)
            from backend.app.browser.agent_panel import apply_verification_code_in_page

            return apply_verification_code_in_page(ctx.session, code)
        except Exception as exc:
            self.last_worker_error = self._redaction.sanitize_text(
                f"{type(exc).__name__}: {exc}"
            )
            return {
                "ok": False,
                "submitted": False,
                "message": "验证码填入失败，请在可见网页中手动完成验证",
            }

    def send_verification_code(self, task_id: str) -> dict[str, object]:
        """Click the page's send-verification-code button for the task's visible tab."""
        with self._session_lock:
            ctx = self._sessions.get(task_id)
        if ctx is None or not ctx.session.is_open:
            return {
                "ok": False,
                "sent": False,
                "message": "浏览器页面未打开或已关闭，请在可见网页中手动点击发送验证码",
            }
        try:
            ctx.session.set_human_input_armed(True)
            from backend.app.browser.agent_panel import send_verification_code_in_page

            return send_verification_code_in_page(ctx.session)
        except Exception as exc:
            self.last_worker_error = self._redaction.sanitize_text(
                f"{type(exc).__name__}: {exc}"
            )
            return {
                "ok": False,
                "sent": False,
                "message": "发送验证码失败，请在可见网页中手动点击发送验证码",
            }

    def read_live_page_summary(self, task_id: str) -> dict[str, object]:
        """Return a read-only, sanitized summary of the task's visible browser tab."""
        with self._session_lock:
            ctx = self._sessions.get(task_id)
        if ctx is None or not ctx.session.is_open:
            return {"available": False, "message": "当前任务没有打开的浏览器页面"}
        try:
            from backend.app.browser.page_reader import read_page_summary_in_browser

            summary = read_page_summary_in_browser(ctx.session)
            if not summary.get("available"):
                return summary
            sanitized = self._redaction.sanitize_payload(summary)
            return sanitized if isinstance(sanitized, dict) else summary
        except Exception as exc:
            self.last_worker_error = self._redaction.sanitize_text(
                f"{type(exc).__name__}: {exc}"
            )
            return {"available": False, "message": "无法读取当前浏览器页面"}

    def capture_live_page_screenshot(self, task_id: str) -> dict[str, object]:
        """Capture a privacy-masked viewport screenshot in memory (never persisted)."""
        with self._session_lock:
            ctx = self._sessions.get(task_id)
        if ctx is None or not ctx.session.is_open:
            return {"ok": False, "message": "当前任务没有打开的浏览器页面"}
        try:
            from backend.app.browser.page_capture import capture_page_screenshot_in_browser

            return capture_page_screenshot_in_browser(
                ctx.session, redaction=self._redaction
            )
        except Exception as exc:
            self.last_worker_error = self._redaction.sanitize_text(
                f"{type(exc).__name__}: {exc}"
            )
            return {"ok": False, "message": "无法截取当前网页"}

    def scroll_live_page(self, task_id: str, *, direction: str = "down") -> dict[str, object]:
        """Scroll the task's visible tab one viewport step (never clicks or fills)."""
        with self._session_lock:
            ctx = self._sessions.get(task_id)
        if ctx is None or not ctx.session.is_open:
            return {"ok": False, "message": "当前任务没有打开的浏览器页面"}
        try:
            from backend.app.browser.page_reader import scroll_page_in_browser

            result = scroll_page_in_browser(ctx.session, direction=direction)
            sanitized = self._redaction.sanitize_payload(result)
            return sanitized if isinstance(sanitized, dict) else result
        except Exception as exc:
            self.last_worker_error = self._redaction.sanitize_text(
                f"{type(exc).__name__}: {exc}"
            )
            return {"ok": False, "message": "滚动当前页面失败"}

    def has_open_session(self, task_id: str) -> bool:
        with self._session_lock:
            ctx = self._sessions.get(task_id)
        return bool(ctx is not None and ctx.session.is_open)

    def run_with_live_session(
        self,
        task_id: str,
        fn: Callable[[_LiveBrowserContext], dict[str, Any]],
    ) -> dict[str, Any]:
        """Run an in-place operation against a task's already-open browser session."""
        with self._session_lock:
            ctx = self._sessions.get(task_id)
        if ctx is None or not ctx.session.is_open:
            return {"ok": False, "error": "当前任务没有已打开的浏览器页面"}
        try:
            return fn(ctx)
        except Exception as exc:
            self.last_worker_error = self._redaction.sanitize_text(
                f"{type(exc).__name__}: {exc}"
            )
            return {"ok": False, "error": f"实时网页操作失败：{type(exc).__name__}"}

    def read_live_blocks_summary(self, task_id: str, *, max_chars: int = 2400) -> str | None:
        """Return a fast sanitized block-grouped summary of the live open page, or None."""
        with self._session_lock:
            ctx = self._sessions.get(task_id)
        if ctx is None or not ctx.session.is_open:
            return None
        try:
            from backend.app.agent.form_blocks import format_live_blocks_summary

            obs = ctx.tools.current_observation()
            if obs is None:
                obs = ctx.tools.observe_settled(timeout_ms=900)
            return format_live_blocks_summary(
                obs, redaction=self._redaction, max_chars=max_chars
            )
        except Exception:
            return None

    def patch_live_form_field(
        self,
        task_id: str,
        *,
        field_label: str = "",
        value: str = "",
        section_hint: str = "",
        element_id: str = "",
        entry_index: int | None = None,
        option_label: str = "",
    ) -> dict[str, object]:
        """Directly fill/update one non-sensitive field via the unified LivePageToolBridge."""
        from backend.app.agent.tool_core import LivePageToolBridge

        bridge = LivePageToolBridge(
            worker=self,
            store=self._store,
            resolver=self._resolver,
            vault=None,
            profile=None,
            redaction=self._redaction,
        )
        return bridge.page_fill_field(
            task_id,
            value=value,
            element_id=element_id,
            field_label=field_label,
            section_hint=section_hint,
            entry_index=entry_index,
            option_label=option_label,
        )

    def continue_fill_open_page(self, task_id: str) -> dict[str, object]:
        """Re-enter filling on the ALREADY-OPEN page without reloading (e.g. add 2nd education or fill new facts)."""
        task = self._store.get_task(task_id)
        if not self.has_open_session(task_id):
            return {"ok": False, "error": "当前任务的浏览器页面未打开，无法原地继续填表"}
        if task.state == TaskState.REVIEW:
            latest_rev = self._store.get_latest_review(task_id)
            if latest_rev is not None:
                queued = self._store.invalidate_review_and_requeue(
                    task_id=task.id,
                    review_id=latest_rev.id,
                    expected_task_revision=task.revision,
                )
            else:
                queued = self._store.transition_state(
                    task.id,
                    expected_revision=task.revision,
                    target_state=TaskState.QUEUED,
                    clear_lease=True,
                )
            try:
                claimed = self.request_start(task.id, expected_revision=queued.revision)
            except ApplyAgentError as exc:
                if exc.code != "WORKER_UNAVAILABLE":
                    raise
                claimed = queued
            return {
                "ok": True,
                "task_id": claimed.id,
                "state": claimed.state.value,
                "message": "已在当前打开的网页上继续补填（不刷新页面、保留已填字段）",
            }
        if task.state == TaskState.FAILED:
            retried = self.request_retry(task.id, expected_revision=task.revision)
            return {
                "ok": True,
                "task_id": retried.id,
                "state": retried.state.value,
                "message": "已在当前打开的网页上继续重试补填（不刷新页面、保留已填字段）",
            }
        if task.state == TaskState.PAUSED:
            resumed = self.request_resume(task.id, expected_revision=task.revision)
            return {
                "ok": True,
                "task_id": resumed.id,
                "state": resumed.state.value,
                "message": "已继续执行当前页面自动填表",
            }
        return {"ok": False, "error": f"当前任务状态为 {task.state.value}，暂不支持原地补填"}

    def _close_session(self, task_id: str) -> None:
        with self._session_lock:
            ctx = self._sessions.pop(task_id, None)
        if ctx is not None:
            try:
                ctx.session.close()
            except Exception:
                pass

    def _close_all_sessions(self) -> None:
        with self._session_lock:
            ctxs = list(self._sessions.values())
            self._sessions.clear()
        for ctx in ctxs:
            try:
                ctx.session.close()
            except Exception:
                pass

    # --- Job handlers (each runs on a dedicated per-task thread) ---

    def _handle_start_task(self, task_id: str) -> None:
        task = self._store.get_task(task_id)
        if task.state != TaskState.RUNNING:
            return
        self._bind_resolver_context(task)
        try:
            ctx = self._get_or_create_browser_ctx(task)
            # Automation must always run with the browser-side submit guard armed.
            ctx.session.set_human_input_armed(False)
            navigate_on_start = not ctx.navigated
            self._store.renew_lease(task.id, lease_owner=self._worker_id)
            if self._custom_runner is not None:
                outcome = self._custom_runner(task, ctx, navigate_on_start)
            else:
                field_map = (
                    self._field_map_provider(task)
                    if self._field_map_provider is not None
                    else None
                )
                executor = DeterministicTaskExecutor(
                    store=self._store,
                    tools=ctx.tools,
                    resolver=self._resolver,
                    review_manager=ctx.review_manager,
                    config=self._config,
                    field_map=field_map,
                    on_event_hook=self._on_action_hook,
                    memory_service=self._memory_service,
                )
                outcome = executor.run_until_review_or_wait(
                    task.id,
                    lease_owner=self._worker_id,
                    navigate_on_start=navigate_on_start,
                )
            ctx.navigated = True
            for ref in outcome.used_attachment_refs:
                if ref not in ctx.used_attachment_refs:
                    ctx.used_attachment_refs.append(ref)

            if outcome.task.state == TaskState.WAITING_HUMAN:
                pending = self._store.list_human_requests(task.id, status="pending")
                if self._has_pending_manual_takeover(pending):
                    # Parked on human takeover: let the user interact with the visible tab
                    # (native submit allowed only in this state) and focus the browser window.
                    ctx.session.set_human_input_armed(True)
                    ctx.session.bring_to_front()
            elif outcome.task.state == TaskState.REVIEW and self._config.real_site_pilot:
                # Real-site co-pilot UX: bring filled form right to the user's eyes so they can
                # inspect or tweak any field directly in the visible browser.
                ctx.session.set_human_input_armed(True)
                ctx.session.bring_to_front()

            close_states = (
                (TaskState.CANCELLED, TaskState.SUCCEEDED)
                if self._config.real_site_pilot
                else (TaskState.FAILED, TaskState.CANCELLED, TaskState.SUCCEEDED)
            )
            if outcome.task.state in close_states:
                self._close_session(task.id)
        except Exception as exc:
            self.last_worker_error = self._redaction.sanitize_text(
                f"{type(exc).__name__}: {exc}"
            )
            try:
                import sys

                print(
                    f"[applyagent-worker] task {task.id} failed: {self.last_worker_error}",
                    file=sys.stderr,
                    flush=True,
                )
            except Exception:
                pass
            fresh = self._store.get_task(task.id)
            if fresh.state == TaskState.RUNNING:
                err_code = exc.code if isinstance(exc, ApplyAgentError) else "WORKER_EXECUTION_ERROR"
                self._store.transition_state(
                    fresh.id,
                    expected_revision=fresh.revision,
                    target_state=TaskState.FAILED,
                    error_code=err_code,
                    clear_lease=True,
                )
            if not self._config.real_site_pilot:
                self._close_session(task.id)

    def _handle_submit_approved(self, task_id: str, review_id: str) -> None:
        task = self._store.get_task(task_id)
        if task.state != TaskState.REVIEW:
            return
        self._bind_resolver_context(task)
        with self._session_lock:
            ctx = self._sessions.get(task_id)
        if ctx is None or not ctx.session.is_open:
            # Browser tab was lost across restart -> review snapshot is stale, never blind-submit
            if ctx is not None:
                self._close_session(task.id)
            self._store.invalidate_review_and_requeue(
                task_id=task.id,
                review_id=review_id,
                expected_task_revision=task.revision,
            )
            return
        try:
            final_task = ctx.submission_controller.submit_approved_task(
                task_id=task.id,
                review_id=review_id,
                attachment_refs=list(ctx.used_attachment_refs),
                lease_owner=self._worker_id,
            )
            close_on_submit = (
                (TaskState.SUCCEEDED, TaskState.CANCELLED)
                if self._config.real_site_pilot
                else (TaskState.SUCCEEDED, TaskState.FAILED, TaskState.CANCELLED)
            )
            if final_task.state in close_on_submit:
                self._close_session(task.id)
            elif self._config.real_site_pilot and final_task.state in (
                TaskState.VERIFYING,
                TaskState.FAILED,
            ):
                ctx.session.set_human_input_armed(True)
                ctx.session.bring_to_front()
        except (ReviewStaleError, PolicyDeniedError) as exc:
            self.last_worker_error = self._redaction.sanitize_text(str(exc))
            fresh = self._store.get_task(task.id)
            if fresh.state == TaskState.REVIEW:
                self._store.invalidate_review_and_requeue(
                    task_id=fresh.id,
                    review_id=review_id,
                    expected_task_revision=fresh.revision,
                )
        except Exception as exc:
            self.last_worker_error = self._redaction.sanitize_text(
                f"{type(exc).__name__}: {exc}"
            )

    def _handle_open_takeover(self, task_id: str) -> None:
        task = self._store.get_task(task_id)
        allowed_open = (
            (TaskState.WAITING_HUMAN, TaskState.REVIEW, TaskState.VERIFYING)
            if self._config.real_site_pilot
            else (TaskState.WAITING_HUMAN,)
        )
        if task.state not in allowed_open:
            return
        self._bind_resolver_context(task)
        try:
            with self._session_lock:
                ctx = self._sessions.get(task_id)
            if ctx is not None and not ctx.session.is_open:
                self._close_session(task_id)
                ctx = None
            if ctx is None:
                ctx = self._get_or_create_browser_ctx(task)
                nav = ctx.tools.navigate(NavigateArgs(approved_url_ref=task.apply_url_ref))
                if nav.status == "ok":
                    ctx.navigated = True
            pending = self._store.list_human_requests(task.id, status="pending")
            if self._has_pending_manual_takeover(pending) or (
                self._config.real_site_pilot
                and task.state in (TaskState.REVIEW, TaskState.VERIFYING)
            ):
                ctx.session.set_human_input_armed(True)
            ctx.session.bring_to_front()
            self.last_open_result = {"task_id": task_id, "opened": True}
        except Exception as exc:
            self.last_open_result = {"task_id": task_id, "opened": False}
            self.last_worker_error = self._redaction.sanitize_text(
                f"{type(exc).__name__}: {exc}"
            )

    def _handle_clear_profile(self, profile: str) -> None:
        with self._session_lock:
            matching = [
                tid for tid, ctx in self._sessions.items() if ctx.session.profile_name == profile
            ]
        for tid in matching:
            self._close_session(tid)
        # Chromium holds the profile directory open; stop the shared browser before deleting it.
        self._browser_host.close()
        try:
            cleared = clear_browser_profile(self._config, profile)
            self.last_clear_result = {"profile": profile, "cleared": cleared}
        except Exception as exc:
            self.last_clear_result = {"profile": profile, "cleared": False}
            self.last_worker_error = self._redaction.sanitize_text(
                f"{type(exc).__name__}: {exc}"
            )

    def _handle_verify_only(self, task_id: str) -> None:
        task = self._store.get_task(task_id)
        if task.state != TaskState.VERIFYING:
            return
        self._bind_resolver_context(task)
        try:
            ctx = self._get_or_create_browser_ctx(task)
            use_real = self._config.real_site_pilot and not is_private_or_loopback_host(
                (urlsplit(task.allowed_origin).hostname or "").lower()
            )
            final_task = ctx.submission_controller.verify_pending_submission(
                task_id=task.id,
                applications_url_ref=self._applications_url_ref,
                fallback_apply_url_ref=task.apply_url_ref,
                real_site_mode=use_real,
            )
            if final_task.state in (TaskState.SUCCEEDED, TaskState.FAILED, TaskState.CANCELLED):
                self._close_session(task.id)
            elif self._config.real_site_pilot:
                ctx.session.set_human_input_armed(True)
                ctx.session.bring_to_front()
                try:
                    self._store.append_event(
                        task_id=task.id,
                        event_type="action.started",
                        payload={
                            "action_key": f"verify_open:{task.id}",
                            "operation": "verify",
                            "summary": "已打开原岗位页面供你核对投递状态；确认后请在任务页点击「确认已投递」或「未投递，改为失败以重试」",
                        },
                    )
                except Exception:
                    pass
        except Exception as exc:
            self.last_worker_error = self._redaction.sanitize_text(
                f"{type(exc).__name__}: {exc}"
            )
            try:
                self._store.append_event(
                    task_id=task.id,
                    event_type="action.failed",
                    payload={
                        "action_key": f"verify_err:{task.id}",
                        "operation": "verify",
                        "summary": f"打开核验页面失败：{self.last_worker_error[:120]}",
                    },
                )
            except Exception:
                pass

    def __enter__(self) -> TaskPoolWorker:
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()
