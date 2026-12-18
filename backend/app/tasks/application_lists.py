"""Application lists (投递清单): batch link import, ordered queueing, and list controls.

Scheduling reuses ``TaskPoolWorker`` (concurrency slots, per-origin serialization, tab reuse
for waiting_human/review). Starting a list submits every queued item's task to the worker in
``position`` order; the worker's pending queue then admits them as slots free up (including
when a running task enters waiting_human/review and releases its slot).

Counts form a partition of all items (``total_count``):
- ``succeeded_count``: task state ``succeeded``
- ``active_count``: task states ``queued`` / ``running`` / ``submitting`` / ``verifying``
- ``waiting_count``: task states ``waiting_human`` / ``review`` / ``paused``
- ``failed_count``: task states ``failed`` / ``cancelled`` plus invalid items (no task)
"""

from __future__ import annotations

import threading
import uuid
from typing import Any, Callable

from backend.app.domain.exceptions import (
    ApplyAgentError,
    InvalidStateTransitionError,
    RevisionConflictError,
)
from backend.app.domain.state_machine import TaskState
from backend.app.memory.profile_service import ProfileService
from backend.app.persistence.repositories import (
    ApplicationListItemRecord,
    ApplicationListRecord,
    ApplicationListStore,
    TaskRecord,
    TaskStore,
)
from backend.app.registry.service import (
    CompanyRegistryService,
    derive_application_key,
    normalize_apply_url,
)
from backend.app.tasks.worker import TaskPoolWorker

_TERMINAL_TASK_STATES = frozenset(
    {TaskState.SUCCEEDED, TaskState.FAILED, TaskState.CANCELLED}
)


def _invalid_url_code(exc: ApplyAgentError) -> str:
    raw = (exc.safe_message or "").lower()
    if exc.code == "POLICY_DENIED" and (
        "<empty>" in raw or "hostname" in raw or "missing" in raw
    ):
        return "INVALID_URL"
    if exc.code in ("INVALID_URL", "POLICY_DENIED"):
        return exc.code
    return "INVALID_URL"


def _friendly_url_error_message(exc: ApplyAgentError) -> str:
    raw = (exc.safe_message or "").lower()
    if "loopback" in raw or "private" in raw:
        return "不支持本地或内网链接，请填写公开的岗位链接。"
    if "scheme" in raw:
        return "链接格式不正确，仅支持 http:// 或 https:// 开头的网址。"
    if "credentials" in raw:
        return "链接中不能包含账号或密码信息，请使用普通岗位链接。"
    if "hostname" in raw or "port" in raw or "empty or invalid" in raw:
        return "链接格式不正确，请检查网址是否完整。"
    if "fragment" in raw or "whitespace" in raw:
        return "链接中包含无法识别的内容，请重新复制岗位链接。"
    if exc.code == "INVALID_URL":
        return "链接格式不正确，请检查网址是否完整。"
    if exc.code == "POLICY_DENIED":
        return "这个链接暂时无法访问，请检查链接是否有效。"
    return "链接无法识别，请检查后重新粘贴岗位链接。"


class ApplicationListService:
    """Product-layer orchestration for application lists."""

    def __init__(
        self,
        *,
        list_store: ApplicationListStore,
        task_store: TaskStore,
        registry: CompanyRegistryService,
        profile: ProfileService,
        worker: TaskPoolWorker,
        enforce_site_policy: Callable[..., None],
        register_task_urls: Callable[[str, str], str],
        allow_loopback: bool = False,
    ) -> None:
        self._list_store = list_store
        self._task_store = task_store
        self._registry = registry
        self._profile = profile
        self._worker = worker
        self._enforce_site_policy = enforce_site_policy
        self._register_task_urls = register_task_urls
        self._allow_loopback = allow_loopback
        self._lock = threading.RLock()

    # --- Public operations ---

    def create_list(
        self,
        *,
        name: str | None,
        items: list[dict[str, Any]],
        site_authorized: bool = False,
        auto_start: bool = False,
    ) -> dict[str, Any]:
        safe_name = (name or "").strip()[:120] or "投递清单"
        if not items:
            raise ApplyAgentError(
                code="INVALID_INPUT", safe_message="投递清单至少需要一条岗位链接"
            )
        if len(items) > 100:
            raise ApplyAgentError(
                code="INVALID_INPUT", safe_message="单次最多添加 100 条岗位链接"
            )
        with self._lock:
            # Pre-flight remote-site policy for every well-formed URL before any writes.
            # Any unauthorized/non-HTTPS remote origin rejects the whole request (same policy
            # as POST /api/v1/tasks); malformed URLs are kept as invalid items instead.
            for raw in items:
                url = str(raw.get("apply_url") or "").strip()
                if not url:
                    continue
                try:
                    origin, _ = normalize_apply_url(
                        url, allow_loopback=self._allow_loopback
                    )
                except ApplyAgentError:
                    continue
                self._enforce_site_policy(origin, site_authorized=site_authorized)

            payloads = [self._process_item(raw) for raw in items]
            record, _ = self._list_store.create_list(name=safe_name, items=payloads)
            if auto_start:
                return self.start_list(record.id, expected_revision=record.revision)
            return self._build_detail(record)

    def append_items(
        self,
        list_id: str,
        *,
        items: list[dict[str, Any]],
        expected_revision: int,
        site_authorized: bool = False,
        auto_start: bool = False,
    ) -> dict[str, Any]:
        """Append job items to an existing list (e.g. from discovery results)."""
        if not items:
            raise ApplyAgentError(
                code="INVALID_INPUT", safe_message="请至少选择一个岗位加入清单"
            )
        if len(items) > 100:
            raise ApplyAgentError(
                code="INVALID_INPUT", safe_message="单次最多添加 100 条岗位链接"
            )
        with self._lock:
            record = self._list_store.get_list(list_id)
            self._assert_revision(record, expected_revision)
            if record.status == "completed":
                raise InvalidStateTransitionError("投递清单已完成，不能继续添加条目")
            existing_count = len(self._list_store.list_items(list_id))
            if existing_count + len(items) > 100:
                raise ApplyAgentError(
                    code="INVALID_INPUT",
                    safe_message="单个投递清单最多 100 条岗位，请新建清单后再添加",
                )
            for raw in items:
                url = str(raw.get("apply_url") or "").strip()
                if not url:
                    continue
                try:
                    origin, _ = normalize_apply_url(
                        url, allow_loopback=self._allow_loopback
                    )
                except ApplyAgentError:
                    continue
                self._enforce_site_policy(origin, site_authorized=site_authorized)
            payloads = [self._process_item(raw) for raw in items]
            updated = self._list_store.append_items(
                list_id, expected_revision=expected_revision, items=payloads
            )
            if updated.status == "running":
                self._launch_queued_items_locked(list_id)
                updated = self._reconcile_status_locked(updated)
            elif auto_start and updated.status in ("draft", "paused"):
                return self.start_list(list_id, expected_revision=updated.revision)
            return self._build_detail(updated)

    def list_summaries(self, *, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            records = self._list_store.list_lists(limit=limit)
            summaries: list[dict[str, Any]] = []
            for record in records:
                record = self._reconcile_status_locked(record)
                summaries.append(self._build_payload(record, include_items=False))
            return summaries

    def get_detail(self, list_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._list_store.get_list(list_id)
            record = self._reconcile_status_locked(record)
            return self._build_detail(record)

    def start_list(self, list_id: str, *, expected_revision: int) -> dict[str, Any]:
        with self._lock:
            record = self._list_store.get_list(list_id)
            self._assert_revision(record, expected_revision)
            if record.status == "completed":
                raise InvalidStateTransitionError("投递清单已完成，不能再次开始")
            if record.status == "running":
                record = self._reconcile_status_locked(record)
                if record.status == "running":
                    return self._build_detail(record)
                raise InvalidStateTransitionError("投递清单已完成，不能再次开始")
            record = self._list_store.update_list(
                list_id, expected_revision=expected_revision, status="running"
            )
            self._launch_queued_items_locked(list_id)
            record = self._reconcile_status_locked(record)
            return self._build_detail(record)

    def pause_list(self, list_id: str, *, expected_revision: int) -> dict[str, Any]:
        with self._lock:
            record = self._list_store.get_list(list_id)
            self._assert_revision(record, expected_revision)
            if record.status == "completed":
                raise InvalidStateTransitionError("投递清单已完成，不能暂停")
            items = self._list_store.list_items(list_id)
            # Drop not-yet-dispatched pending start requests first so queued items never
            # auto-dispatch while the list is paused.
            for item in items:
                task = self._lookup_task(item.task_id)
                if task is not None and task.state == TaskState.QUEUED:
                    self._worker.remove_pending_start(task.id)
            for item in items:
                task = self._lookup_task(item.task_id)
                if task is not None and task.state == TaskState.RUNNING:
                    self._pause_task_if_running_locked(task.id)
            updated = self._list_store.update_list(
                list_id, expected_revision=expected_revision, status="paused"
            )
            return self._build_detail(updated)

    def skip_item(
        self, list_id: str, item_id: str, *, expected_revision: int
    ) -> dict[str, Any]:
        with self._lock:
            record = self._list_store.get_list(list_id)
            self._assert_revision(record, expected_revision)
            item = self._list_store.get_item(list_id, item_id)
            if item.task_id is None:
                # Invalid item has no task to cancel: idempotent detail, no revision bump.
                record = self._reconcile_status_locked(record)
                return self._build_detail(record)
            task = self._task_store.get_task(item.task_id)
            if task.state == TaskState.CANCELLED:
                record = self._reconcile_status_locked(record)
                return self._build_detail(record)
            self._cancel_task_locked(task.id)
            updated = self._list_store.update_list(
                list_id, expected_revision=expected_revision
            )
            updated = self._reconcile_status_locked(updated)
            return self._build_detail(updated)

    def retry_item(
        self, list_id: str, item_id: str, *, expected_revision: int
    ) -> dict[str, Any]:
        with self._lock:
            record = self._list_store.get_list(list_id)
            self._assert_revision(record, expected_revision)
            item = self._list_store.get_item(list_id, item_id)
            if item.task_id is None:
                raise InvalidStateTransitionError("无效条目无法重试，请重新添加岗位链接")
            task = self._task_store.get_task(item.task_id)
            if task.state not in (TaskState.FAILED, TaskState.CANCELLED):
                raise InvalidStateTransitionError(
                    f"只有失败或已取消的条目可以重试（当前状态：{task.state.value}）"
                )
            try:
                job = self._registry.get_job(task.job_ref)
                self._register_task_urls(task.id, job.apply_url)
            except ApplyAgentError:
                pass
            self._worker.request_retry(task.id, expected_revision=task.revision)
            new_status = "running" if record.status == "completed" else record.status
            updated = self._list_store.update_list(
                list_id, expected_revision=expected_revision, status=new_status
            )
            if updated.status == "running":
                self._launch_queued_items_locked(list_id)
                updated = self._reconcile_status_locked(updated)
            return self._build_detail(updated)

    def reorder_items(
        self,
        list_id: str,
        *,
        expected_revision: int,
        item_ids: list[str],
    ) -> dict[str, Any]:
        with self._lock:
            updated = self._list_store.reorder_items(
                list_id, expected_revision=expected_revision, item_ids=item_ids
            )
            if updated.status == "running":
                # Rebuild pending starts in the new order so already-queued items follow it.
                for item in self._list_store.list_items(list_id):
                    task = self._lookup_task(item.task_id)
                    if task is not None and task.state == TaskState.QUEUED:
                        self._worker.remove_pending_start(task.id)
                self._launch_queued_items_locked(list_id)
            updated = self._reconcile_status_locked(updated)
            return self._build_detail(updated)

    # --- Item processing ---

    def _process_item(self, raw: dict[str, Any]) -> dict[str, Any]:
        raw_url = str(raw.get("apply_url") or "").strip()
        company_name = str(raw.get("company_name") or "").strip() or "未知企业"
        title = str(raw.get("title") or "").strip() or "校招岗位"
        resume_version_id = raw.get("resume_version_id") or None
        batch_name = raw.get("batch_name") or None
        external_id = raw.get("external_id") or None
        confirm_duplicate = bool(raw.get("confirm_duplicate"))
        payload: dict[str, Any] = {
            "apply_url": raw_url,
            "job_ref": None,
            "task_id": None,
            "resume_version_id": resume_version_id,
            "company_name": company_name,
            "title": title,
            "batch_name": batch_name,
            "external_id": external_id,
            "state": "invalid",
            "error_code": None,
            "error_message": None,
        }
        if not raw_url:
            payload.update(
                error_code="INVALID_URL", error_message="链接不能为空，请粘贴岗位链接。"
            )
            return payload
        try:
            origin, _ = normalize_apply_url(
                raw_url, allow_loopback=self._allow_loopback
            )
        except ApplyAgentError as exc:
            payload.update(
                error_code=_invalid_url_code(exc),
                error_message=_friendly_url_error_message(exc),
            )
            return payload
        if resume_version_id:
            try:
                self._profile.get_resume_version(resume_version_id)
            except ApplyAgentError:
                payload.update(
                    error_code="INVALID_RESUME",
                    error_message="所选简历版本不存在，请重新选择简历。",
                )
                return payload
        try:
            imp = self._registry.import_job(
                company_name=company_name,
                title=title,
                apply_url=raw_url,
                external_id=external_id,
                batch_name=batch_name,
                allow_loopback=self._allow_loopback,
            )
        except ApplyAgentError as exc:
            payload.update(
                error_code=_invalid_url_code(exc),
                error_message=_friendly_url_error_message(exc),
            )
            return payload
        payload["job_ref"] = imp.job.id
        if imp.duplicate_warning is not None and not confirm_duplicate:
            payload.update(
                error_code="DUPLICATE_APPLICATION",
                error_message=(
                    "这个岗位已经在你的投递记录中或正在投递，"
                    "如果确认仍要重复投递，请勾选“仍然投递”后再添加。"
                ),
            )
            return payload
        task_id = f"task-{uuid.uuid4().hex[:12]}"
        url_ref = self._register_task_urls(task_id, imp.job.apply_url)
        app_key = derive_application_key(imp.job.apply_url, imp.job.id)
        task = self._task_store.create_task(
            task_id=task_id,
            job_ref=imp.job.id,
            profile_fixture_ref=resume_version_id or "live:default",
            apply_url_ref=url_ref,
            allowed_origin=origin,
            form_type="standard",
            application_key=app_key,
        )
        payload.update(task_id=task.id, state=task.state.value)
        return payload

    # --- Scheduling helpers ---

    def _launch_queued_items_locked(self, list_id: str) -> None:
        for item in self._list_store.list_items(list_id):
            task = self._lookup_task(item.task_id)
            if task is None:
                continue
            if task.state == TaskState.PAUSED:
                try:
                    task = self._worker.request_resume(
                        task.id, expected_revision=task.revision
                    )
                except (RevisionConflictError, InvalidStateTransitionError):
                    continue
            if task.state != TaskState.QUEUED:
                continue
            if self._worker.is_waiting_for_slot(task.id):
                continue
            try:
                self._worker.request_start(task.id, expected_revision=task.revision)
            except ApplyAgentError as exc:
                if exc.code == "WORKER_UNAVAILABLE":
                    raise
                # Task state changed concurrently (e.g. entered review); skip safely.
                continue

    def _pause_task_if_running_locked(self, task_id: str) -> None:
        for attempt in range(2):
            task = self._task_store.get_task(task_id)
            if task.state != TaskState.RUNNING:
                return
            try:
                self._worker.request_pause(task_id, expected_revision=task.revision)
                return
            except (RevisionConflictError, InvalidStateTransitionError):
                if attempt == 1:
                    return

    def _cancel_task_locked(self, task_id: str) -> None:
        for attempt in range(2):
            task = self._task_store.get_task(task_id)
            if task.state == TaskState.CANCELLED:
                return
            try:
                self._worker.request_cancel(task_id, expected_revision=task.revision)
                return
            except RevisionConflictError:
                if attempt == 1:
                    raise

    # --- Status reconciliation & serialization ---

    def _reconcile_status_locked(
        self, record: ApplicationListRecord
    ) -> ApplicationListRecord:
        if record.status != "running":
            return record
        items = self._list_store.list_items(record.id)
        if not items:
            return record
        for item in items:
            task = self._lookup_task(item.task_id)
            if task is not None and task.state not in _TERMINAL_TASK_STATES:
                return record
        return self._list_store.update_list(
            record.id, expected_revision=record.revision, status="completed"
        )

    @staticmethod
    def _assert_revision(record: ApplicationListRecord, expected_revision: int) -> None:
        if record.revision != expected_revision:
            raise RevisionConflictError(
                f"Expected revision {expected_revision}, got {record.revision}"
            )

    def _lookup_task(self, task_id: str | None) -> TaskRecord | None:
        if not task_id:
            return None
        try:
            return self._task_store.get_task(task_id)
        except ApplyAgentError:
            return None

    def _blocked_reason(self, task: TaskRecord | None) -> str | None:
        if task is None:
            return None
        if task.state == TaskState.WAITING_HUMAN:
            pending = self._task_store.list_human_requests(
                task.id, status="pending"
            )
            if any(req.kind == "login" for req in pending):
                return "需要你完成登录"
            for req in pending:
                if req.kind == "captcha":
                    interaction = str((req.question_schema or {}).get("interaction") or "")
                    if interaction == "sms_code":
                        return "需要短信验证码"
            if any(req.kind == "captcha" for req in pending):
                return "需要完成安全验证"
            return "需要你补充信息"
        if task.state == TaskState.REVIEW:
            return "等待你审核确认"
        return None

    def _serialize_item(
        self, item: ApplicationListItemRecord, task: TaskRecord | None
    ) -> dict[str, Any]:
        state = task.state.value if task is not None else (item.state or "invalid")
        error_code = (
            task.error_code
            if task is not None and task.error_code
            else item.error_code
        )
        error_message = item.error_message if task is None else None
        return {
            "item_id": item.id,
            "position": item.position,
            "apply_url": item.apply_url,
            "company_name": item.company_name,
            "title": item.title,
            "resume_version_id": item.resume_version_id,
            "job_ref": item.job_ref,
            "task_id": item.task_id,
            "state": state,
            "blocked_reason": self._blocked_reason(task),
            "error_code": error_code,
            "error_message": error_message,
        }

    def _build_detail(self, record: ApplicationListRecord) -> dict[str, Any]:
        return self._build_payload(record, include_items=True)

    def _build_payload(
        self, record: ApplicationListRecord, *, include_items: bool
    ) -> dict[str, Any]:
        items = self._list_store.list_items(record.id)
        serialized: list[dict[str, Any]] = []
        succeeded = active = waiting = failed = 0
        for item in items:
            task = self._lookup_task(item.task_id)
            item_data = self._serialize_item(item, task)
            state = str(item_data["state"])
            if state == TaskState.SUCCEEDED.value:
                succeeded += 1
            elif state in (
                TaskState.FAILED.value,
                TaskState.CANCELLED.value,
                "invalid",
            ):
                failed += 1
            elif state in (
                TaskState.WAITING_HUMAN.value,
                TaskState.REVIEW.value,
                TaskState.PAUSED.value,
            ):
                waiting += 1
            else:
                active += 1
            if include_items:
                serialized.append(item_data)
        payload: dict[str, Any] = {
            "list_id": record.id,
            "name": record.name,
            "status": record.status,
            "revision": record.revision,
            "total_count": len(items),
            "succeeded_count": succeeded,
            "active_count": active,
            "waiting_count": waiting,
            "failed_count": failed,
            "created_at": record.created_at,
            "updated_at": record.updated_at,
        }
        if include_items:
            payload["items"] = serialized
        return payload
