"""Thread-isolated Single-Task Worker resolving ADR-004 (S03-03 / ADR-007).

Playwright's Sync API is thread-bound and blocks async event loops. This worker
isolates ALL Playwright browser operations onto a single dedicated background
thread while FastAPI / callers coordinate strictly via SQLite transactions
(BEGIN IMMEDIATE lease claiming, optimistic revision locks, and sanitized
task_events).
"""

from __future__ import annotations

import queue
import threading
import uuid
from dataclasses import dataclass
from typing import Callable

from backend.app.browser.observer import PageObserver
from backend.app.browser.profiles import clear_browser_profile, validate_profile_name
from backend.app.browser.session import BrowserSession
from backend.app.browser.submitter import IsolatedSubmitter
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.domain.models import NavigateArgs
from backend.app.domain.exceptions import (
    ApplyAgentError,
    InvalidStateTransitionError,
    PolicyDeniedError,
    ReviewStaleError,
    RevisionConflictError,
)
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.checkpoints import LangGraphCheckpointManager
from backend.app.persistence.repositories import ReviewSnapshotRecord, TaskRecord, TaskStore
from backend.app.policy.fixtures import FixtureValueResolver
from backend.app.policy.gateway import PolicyGateway
from backend.app.policy.redaction import RedactionGuard
from backend.app.tasks.executor import DeterministicTaskExecutor, ExecutionOutcome
from backend.app.tasks.recovery import RecoveryManager, RecoveryReport
from backend.app.tasks.review import ReviewManager
from backend.app.tasks.submission import SubmissionController


@dataclass(frozen=True)
class _StartTaskCmd:
    task_id: str


@dataclass(frozen=True)
class _SubmitApprovedCmd:
    task_id: str
    review_id: str


@dataclass(frozen=True)
class _VerifyOnlyCmd:
    task_id: str


@dataclass(frozen=True)
class _CloseSessionCmd:
    task_id: str


@dataclass(frozen=True)
class _OpenTakeoverCmd:
    task_id: str


@dataclass(frozen=True)
class _ClearProfileCmd:
    profile: str


@dataclass(frozen=True)
class _StopWorkerCmd:
    pass


_WorkerCmd = (
    _StartTaskCmd
    | _SubmitApprovedCmd
    | _VerifyOnlyCmd
    | _CloseSessionCmd
    | _OpenTakeoverCmd
    | _ClearProfileCmd
    | _StopWorkerCmd
)


@dataclass
class _LiveBrowserContext:
    """Thread-local Playwright resources owned strictly by the worker thread."""

    session: BrowserSession
    observer: PageObserver
    tools: BrowserTools
    review_manager: ReviewManager
    submitter: IsolatedSubmitter
    submission_controller: SubmissionController
    used_attachment_refs: list[str]
    navigated: bool = False
    takeover_active: bool = False


RunnerFn = Callable[
    [TaskRecord, _LiveBrowserContext, bool],
    ExecutionOutcome,
]


class SingleTaskWorker:
    """Dedicated single-thread browser worker with SQLite lease enforcement (ADR-007)."""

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

        self._cmd_queue: queue.Queue[_WorkerCmd] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._started = False
        self._lock = threading.Lock()
        self._idle_event = threading.Event()
        self._idle_event.set()
        self._in_flight = 0

        # STRICTLY accessed ONLY from self._thread!
        self._sessions: dict[str, _LiveBrowserContext] = {}
        self._worker_thread_id: int | None = None
        self.last_startup_reports: list[RecoveryReport] = []
        self.last_worker_error: str | None = None
        self.last_clear_result: dict[str, object] | None = None
        self.last_open_result: dict[str, object] | None = None

    @property
    def worker_id(self) -> str:
        return self._worker_id

    @property
    def is_running(self) -> bool:
        return self._started and self._thread is not None and self._thread.is_alive()

    @property
    def worker_thread_id(self) -> int | None:
        return self._worker_thread_id

    def start(self) -> list[RecoveryReport]:
        """Reconcile interrupted tasks on startup and launch the dedicated worker thread."""
        with self._lock:
            if self._started:
                return list(self.last_startup_reports)

            # Startup recovery across non-terminal tasks (07_DB §9 / §11)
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

            self._started = True
            self._thread = threading.Thread(
                target=self._run_loop,
                name=f"applyagent-{self._worker_id}",
                daemon=True,
            )
            self._thread.start()
            return reports

    def stop(self, *, timeout_s: float = 15.0) -> None:
        """Gracefully shut down the worker thread and close all Playwright browsers on that thread."""
        with self._lock:
            if not self._started:
                return
            self._started = False
            thread = self._thread
        self._enqueue(_StopWorkerCmd())
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout_s)

    def _enqueue(self, cmd: _WorkerCmd) -> None:
        with self._lock:
            if not isinstance(cmd, _StopWorkerCmd):
                self._in_flight += 1
                self._idle_event.clear()
        self._cmd_queue.put(cmd)

    def wait_until_idle(self, *, timeout_s: float = 30.0) -> bool:
        """Block caller until all queued worker commands have completed."""
        return self._idle_event.wait(timeout=timeout_s)

    # --- Thread-safe Control Plane APIs (safe to call from FastAPI async routes) ---

    def request_start(self, task_id: str, *, expected_revision: int) -> TaskRecord:
        """Atomically claim global single-task execution slot and dispatch execution to worker thread."""
        if not self.is_running:
            raise ApplyAgentError(
                code="WORKER_UNAVAILABLE",
                safe_message="Task worker thread is not running",
                retryable=True,
            )
        claimed = self._store.claim_task(
            task_id,
            lease_owner=self._worker_id,
            expected_revision=expected_revision,
        )
        self._enqueue(_StartTaskCmd(task_id=task_id))
        return claimed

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
        cancelled = self._store.transition_state(
            task_id,
            expected_revision=expected_revision,
            target_state=TaskState.CANCELLED,
            clear_lease=True,
        )
        if self.is_running:
            self._enqueue(_CloseSessionCmd(task_id=task_id))
        return cancelled

    def request_retry(self, task_id: str, *, expected_revision: int) -> TaskRecord:
        """Re-queue a safely failed task; forbidden if any ambiguous submission attempt exists."""
        task = self._store.get_task(task_id)
        if task.state != TaskState.FAILED:
            raise InvalidStateTransitionError(
                f"Cannot retry task in state '{task.state.value}'; only 'failed' tasks can be retried"
            )
        attempts = self._store.list_submission_attempts(task_id)
        if any(a.status in ("intent", "unknown", "verified_success") for a in attempts):
            raise InvalidStateTransitionError(
                "Cannot retry task with an existing submission intent/unknown/success record"
            )
        return self._store.transition_state(
            task_id,
            expected_revision=expected_revision,
            target_state=TaskState.QUEUED,
            clear_lease=True,
        )

    def request_approve_and_submit(
        self,
        task_id: str,
        *,
        review_id: str,
        expected_digest: str,
        expected_revision: int,
    ) -> ReviewSnapshotRecord:
        """Validate & approve review snapshot synchronously, then dispatch isolated submission to worker."""
        if not self.is_running:
            raise ApplyAgentError(
                code="WORKER_UNAVAILABLE",
                safe_message="Task worker thread is not running",
                retryable=True,
            )
        approved = self._store.approve_review_snapshot(
            task_id=task_id,
            review_id=review_id,
            expected_digest=expected_digest,
            expected_task_revision=expected_revision,
        )
        self._enqueue(_SubmitApprovedCmd(task_id=task_id, review_id=review_id))
        return approved

    def request_verify_only(self, task_id: str, *, expected_revision: int) -> TaskRecord:
        """Dispatch read-only verification for a verifying task without ever re-submitting."""
        if not self.is_running:
            raise ApplyAgentError(
                code="WORKER_UNAVAILABLE",
                safe_message="Task worker thread is not running",
                retryable=True,
            )
        task = self._store.get_task(task_id)
        if task.state != TaskState.VERIFYING:
            raise InvalidStateTransitionError(
                f"Only 'verifying' tasks can trigger verification (actual={task.state.value})"
            )
        if task.revision != expected_revision:
            raise RevisionConflictError(
                f"Expected revision {expected_revision}, got {task.revision}"
            )
        self._enqueue(_VerifyOnlyCmd(task_id=task_id))
        return task

    def request_open_takeover(self, task_id: str) -> TaskRecord:
        """Bring the visible takeover browser window to front (or reopen it) for a waiting task."""
        if not self.is_running:
            raise ApplyAgentError(
                code="WORKER_UNAVAILABLE",
                safe_message="Task worker thread is not running",
                retryable=True,
            )
        task = self._store.get_task(task_id)
        if task.state != TaskState.WAITING_HUMAN:
            raise InvalidStateTransitionError(
                f"Only 'waiting_human' tasks have a takeover window (actual={task.state.value})"
            )
        self._enqueue(_OpenTakeoverCmd(task_id=task_id))
        return task

    def request_clear_browser_profile(self, profile: str) -> dict[str, object]:
        """Request deletion of an isolated browser profile after closing matching sessions."""
        if not self.is_running:
            raise ApplyAgentError(
                code="WORKER_UNAVAILABLE",
                safe_message="Task worker thread is not running",
                retryable=True,
            )
        try:
            safe_profile = validate_profile_name(profile)
        except ValueError as exc:
            raise ApplyAgentError(
                code="INVALID_INPUT", safe_message=str(exc), retryable=False
            ) from exc
        self._enqueue(_ClearProfileCmd(profile=safe_profile))
        return {"profile": safe_profile, "clear_queued": True}

    # --- Worker Thread Implementation (ALL Playwright Sync calls happen strictly here) ---

    def _has_active_takeover(self) -> bool:
        return any(ctx.takeover_active for ctx in self._sessions.values())

    def _pump_takeover_sessions(self) -> None:
        for ctx in list(self._sessions.values()):
            if not ctx.takeover_active:
                continue
            try:
                ctx.session.pump_events()
            except Exception:
                pass

    def _run_loop(self) -> None:
        self._worker_thread_id = threading.get_ident()
        try:
            while True:
                try:
                    cmd = self._cmd_queue.get(
                        timeout=0.08 if self._has_active_takeover() else None
                    )
                except queue.Empty:
                    # Keep manual login/captcha pages responsive while waiting for the human.
                    self._pump_takeover_sessions()
                    continue
                if isinstance(cmd, _StopWorkerCmd):
                    self._close_all_sessions()
                    return
                try:
                    self._dispatch_cmd(cmd)
                except Exception as exc:  # pragma: no cover - defensive guard
                    self.last_worker_error = self._redaction.sanitize_text(
                        f"{type(exc).__name__}: {exc}"
                    )
                finally:
                    with self._lock:
                        self._in_flight = max(0, self._in_flight - 1)
                        if self._in_flight == 0 and self._cmd_queue.empty():
                            self._idle_event.set()
        finally:
            self._close_all_sessions()

    def _get_or_create_browser_ctx(self, task: TaskRecord) -> _LiveBrowserContext:
        existing = self._sessions.get(task.id)
        if existing is not None:
            return existing

        allowed_origins = {task.allowed_origin}
        if (
            self._config.real_site_pilot
            and task.allowed_origin in self._config.real_site_allowed_origins
        ):
            allowed_origins = set(self._config.real_site_worker_origins)
        policy = PolicyGateway(
            allowed_origins=allowed_origins,
            resolver=self._resolver,
            config=self._config,
            allow_explicit_loopback=self._allow_explicit_loopback,
        )
        session = BrowserSession(policy=policy, config=self._config)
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

    def _close_session(self, task_id: str) -> None:
        ctx = self._sessions.pop(task_id, None)
        if ctx is not None:
            try:
                ctx.session.close()
            except Exception:
                pass

    def _close_all_sessions(self) -> None:
        for tid in list(self._sessions.keys()):
            self._close_session(tid)

    def _dispatch_cmd(self, cmd: _WorkerCmd) -> None:
        if isinstance(cmd, _CloseSessionCmd):
            self._close_session(cmd.task_id)
            return

        if isinstance(cmd, _OpenTakeoverCmd):
            self._handle_open_takeover(cmd.task_id)
            return

        if isinstance(cmd, _ClearProfileCmd):
            self._handle_clear_profile(cmd.profile)
            return

        if isinstance(cmd, _StartTaskCmd):
            self._handle_start_task(cmd.task_id)
            return

        if isinstance(cmd, _SubmitApprovedCmd):
            self._handle_submit_approved(cmd.task_id, cmd.review_id)
            return

        if isinstance(cmd, _VerifyOnlyCmd):
            self._handle_verify_only(cmd.task_id)

    def _handle_start_task(self, task_id: str) -> None:
        task = self._store.get_task(task_id)
        if task.state != TaskState.RUNNING:
            return
        try:
            ctx = self._get_or_create_browser_ctx(task)
            # Automation must always run with the browser-side submit guard armed.
            ctx.takeover_active = False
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
                if any(req.kind in ("login", "captcha") for req in pending):
                    # Parked on human login/captcha: let the user interact with the visible page
                    # (native submit allowed only in this state) and focus the window (S05-02).
                    ctx.takeover_active = True
                    ctx.session.set_human_input_armed(True)
                    ctx.session.bring_to_front()

            if outcome.task.state in (TaskState.FAILED, TaskState.CANCELLED, TaskState.SUCCEEDED):
                self._close_session(task.id)
        except Exception as exc:
            self.last_worker_error = self._redaction.sanitize_text(
                f"{type(exc).__name__}: {exc}"
            )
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
            self._close_session(task.id)

    def _handle_submit_approved(self, task_id: str, review_id: str) -> None:
        task = self._store.get_task(task_id)
        if task.state != TaskState.REVIEW:
            return
        ctx = self._sessions.get(task_id)
        if ctx is None:
            # Browser session was lost across restart -> review snapshot is stale, cannot blindly submit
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
            if final_task.state in (TaskState.SUCCEEDED, TaskState.FAILED, TaskState.CANCELLED):
                self._close_session(task.id)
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
        if task.state != TaskState.WAITING_HUMAN:
            return
        try:
            ctx = self._sessions.get(task_id)
            if ctx is not None and not ctx.session.is_open:
                self._close_session(task_id)
                ctx = None
            if ctx is None:
                ctx = self._get_or_create_browser_ctx(task)
                nav = ctx.tools.navigate(NavigateArgs(approved_url_ref=task.apply_url_ref))
                if nav.status == "ok":
                    ctx.navigated = True
                ctx.session.set_human_input_armed(True)
            ctx.takeover_active = True
            ctx.session.bring_to_front()
            self.last_open_result = {"task_id": task_id, "opened": True}
        except Exception as exc:
            self.last_open_result = {"task_id": task_id, "opened": False}
            self.last_worker_error = self._redaction.sanitize_text(
                f"{type(exc).__name__}: {exc}"
            )

    def _handle_clear_profile(self, profile: str) -> None:
        for tid, ctx in list(self._sessions.items()):
            if ctx.session.profile_name == profile:
                self._close_session(tid)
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
        try:
            ctx = self._get_or_create_browser_ctx(task)
            final_task = ctx.submission_controller.verify_pending_submission(
                task_id=task.id,
                applications_url_ref=self._applications_url_ref,
            )
            if final_task.state in (TaskState.SUCCEEDED, TaskState.FAILED, TaskState.CANCELLED):
                self._close_session(task.id)
        except Exception as exc:
            self.last_worker_error = self._redaction.sanitize_text(
                f"{type(exc).__name__}: {exc}"
            )

    def __enter__(self) -> SingleTaskWorker:
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()
