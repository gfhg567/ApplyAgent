"""Transactional SQLite repositories with optimistic locking and redaction (S01-06)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.app.domain.exceptions import (
    ApplyAgentError,
    ExecutionSlotBusyError,
    InvalidStateTransitionError,
    PolicyDeniedError,
    ReviewStaleError,
    RevisionConflictError,
)
from backend.app.domain.state_machine import (
    ACTIVE_SLOT_STATES,
    TaskState,
    assert_valid_transition,
)
from backend.app.persistence.db import SQLiteDatabase
from backend.app.policy.redaction import RedactionGuard
from backend.app.tasks.scheduling import origin_serialization_key


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_now() -> str:
    return _utc_now().isoformat()


@dataclass(frozen=True)
class TaskRecord:
    id: str
    job_ref: str
    profile_fixture_ref: str
    apply_url_ref: str
    allowed_origin: str
    form_type: str
    application_key: str
    state: TaskState
    revision: int
    thread_id: str
    lease_owner: str | None
    lease_until: str | None
    control_request: str | None
    error_code: str | None
    created_at: str
    updated_at: str
    checkpoint_ref: str | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> TaskRecord:
        keys = row.keys()
        return cls(
            id=row["id"],
            job_ref=row["job_ref"],
            profile_fixture_ref=row["profile_fixture_ref"],
            apply_url_ref=row["apply_url_ref"],
            allowed_origin=row["allowed_origin"],
            form_type=row["form_type"],
            application_key=row["application_key"],
            state=TaskState(row["state"]),
            revision=int(row["revision"]),
            thread_id=row["thread_id"],
            lease_owner=row["lease_owner"],
            lease_until=row["lease_until"],
            control_request=row["control_request"],
            error_code=row["error_code"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            checkpoint_ref=row["checkpoint_ref"] if "checkpoint_ref" in keys else None,
        )


@dataclass(frozen=True)
class ActionJournalRecord:
    id: str
    task_id: str
    action_key: str
    observation_id: str | None
    page_fingerprint: str | None
    field_ref: str | None
    operation: str
    status: str
    attempt_no: int
    evidence: dict[str, Any]
    created_at: str
    updated_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> ActionJournalRecord:
        return cls(
            id=row["id"],
            task_id=row["task_id"],
            action_key=row["action_key"],
            observation_id=row["observation_id"],
            page_fingerprint=row["page_fingerprint"],
            field_ref=row["field_ref"],
            operation=row["operation"],
            status=row["status"],
            attempt_no=int(row["attempt_no"]),
            evidence=json.loads(row["evidence_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


@dataclass(frozen=True)
class HumanRequestRecord:
    id: str
    task_id: str
    request_key: str
    kind: str
    field_key: str
    field_label: str
    required: bool
    question_schema: dict[str, Any]
    status: str
    answer_ref: str | None
    remember_scope: str | None
    created_at: str
    resolved_at: str | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> HumanRequestRecord:
        return cls(
            id=row["id"],
            task_id=row["task_id"],
            request_key=row["request_key"],
            kind=row["kind"],
            field_key=row["field_key"],
            field_label=row["field_label"],
            required=bool(row["required"]),
            question_schema=json.loads(row["question_schema_json"]),
            status=row["status"],
            answer_ref=row["answer_ref"],
            remember_scope=row["remember_scope"],
            created_at=row["created_at"],
            resolved_at=row["resolved_at"],
        )


@dataclass(frozen=True)
class ReviewSnapshotRecord:
    id: str
    task_id: str
    revision: int
    target_origin: str
    digest: str
    manifest: dict[str, Any]
    status: str
    expires_at: str
    created_at: str
    approved_at: str | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> ReviewSnapshotRecord:
        return cls(
            id=row["id"],
            task_id=row["task_id"],
            revision=int(row["revision"]),
            target_origin=row["target_origin"],
            digest=row["digest"],
            manifest=json.loads(row["manifest_json"]),
            status=row["status"],
            expires_at=row["expires_at"],
            created_at=row["created_at"],
            approved_at=row["approved_at"],
        )


@dataclass(frozen=True)
class SubmissionAttemptRecord:
    id: str
    task_id: str
    review_id: str
    status: str
    intent_at: str
    result_at: str | None
    evidence: dict[str, Any]

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> SubmissionAttemptRecord:
        return cls(
            id=row["id"],
            task_id=row["task_id"],
            review_id=row["review_id"],
            status=row["status"],
            intent_at=row["intent_at"],
            result_at=row["result_at"],
            evidence=json.loads(row["evidence_json"]),
        )


@dataclass(frozen=True)
class ApplicationRecordRow:
    id: str
    task_id: str
    job_ref: str
    application_key: str
    result: str
    receipt_id: str | None
    submitted_at: str
    evidence: dict[str, Any]

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> ApplicationRecordRow:
        return cls(
            id=row["id"],
            task_id=row["task_id"],
            job_ref=row["job_ref"],
            application_key=row["application_key"],
            result=row["result"],
            receipt_id=row["receipt_id"],
            submitted_at=row["submitted_at"],
            evidence=json.loads(row["evidence_json"]),
        )


@dataclass(frozen=True)
class TaskEventRecord:
    event_id: int
    task_id: str
    revision: int
    type: str
    payload: dict[str, Any]
    created_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> TaskEventRecord:
        payload = json.loads(row["payload_json"])
        if "revision" in row.keys():
            revision = int(row["revision"])
        else:
            # Backward-compatible fallback for pre-0004 rows
            revision = int(payload.get("revision") or 0)
        return cls(
            event_id=int(row["event_id"]),
            task_id=row["task_id"],
            revision=revision,
            type=row["type"],
            payload=payload,
            created_at=row["created_at"],
        )


class TaskStore:
    """Unified transactional persistence facade for tasks, journal, reviews, submissions & events."""

    def __init__(
        self,
        db: SQLiteDatabase,
        *,
        redaction: RedactionGuard | None = None,
    ) -> None:
        self._db = db
        self._redaction = redaction or RedactionGuard()

    def _safe_json(self, payload: dict[str, Any]) -> str:
        clean = self._redaction.sanitize_payload(payload)
        return json.dumps(clean, ensure_ascii=False, sort_keys=True)

    def _events_table_ready(self, con: sqlite3.Connection) -> bool:
        row = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_events';"
        ).fetchone()
        return row is not None

    def _emit_event_in_tx(
        self,
        con: sqlite3.Connection,
        *,
        task_id: str,
        event_type: str,
        payload: dict[str, Any],
        created_at: str,
    ) -> int | None:
        if not self._events_table_ready(con):
            return None
        serialized = self._safe_json(payload)
        if self._redaction.find_leaks(serialized):
            raise PolicyDeniedError(
                "Refusing to persist task_event containing sensitive canary data"
            )
        # Capture event-time task revision in the same transaction (07_DB §8 SSE frame field).
        rev_row = con.execute(
            "SELECT revision FROM tasks WHERE id = ?;", (task_id,)
        ).fetchone()
        task_revision = int(rev_row["revision"]) if rev_row is not None else 0
        cur = con.execute(
            """
            INSERT INTO task_events (task_id, type, payload_json, created_at, revision)
            VALUES (?, ?, ?, ?, ?);
            """,
            (task_id, event_type, serialized, created_at, task_revision),
        )
        return int(cur.lastrowid) if cur.lastrowid is not None else None

    # --- Tasks & State Machine ---

    def create_task(
        self,
        *,
        job_ref: str,
        profile_fixture_ref: str,
        apply_url_ref: str,
        allowed_origin: str,
        form_type: str,
        application_key: str,
        task_id: str | None = None,
    ) -> TaskRecord:
        tid = task_id or f"task-{uuid.uuid4().hex[:12]}"
        thread_id = f"thr-{uuid.uuid4().hex[:12]}"
        now = _iso_now()
        with self._db.transaction(immediate=True) as con:
            con.execute(
                """
                INSERT INTO tasks (
                    id, job_ref, profile_fixture_ref, apply_url_ref, allowed_origin,
                    form_type, application_key, state, revision, thread_id,
                    lease_owner, lease_until, control_request, error_code,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, NULL, NULL, NULL, NULL, ?, ?);
                """,
                (
                    tid,
                    job_ref,
                    profile_fixture_ref,
                    apply_url_ref,
                    allowed_origin,
                    form_type,
                    application_key,
                    TaskState.QUEUED.value,
                    thread_id,
                    now,
                    now,
                ),
            )
            self._emit_event_in_tx(
                con,
                task_id=tid,
                event_type="task.created",
                payload={
                    "job_ref": job_ref,
                    "form_type": form_type,
                    "state": TaskState.QUEUED.value,
                    "revision": 0,
                },
                created_at=now,
            )
            row = con.execute("SELECT * FROM tasks WHERE id = ?;", (tid,)).fetchone()
            return TaskRecord.from_row(row)

    def get_task(self, task_id: str) -> TaskRecord:
        with self._db.read_connection() as con:
            row = con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
            if row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message=f"Task '{task_id}' not found",
                )
            return TaskRecord.from_row(row)

    def claim_task(
        self,
        task_id: str,
        *,
        lease_owner: str,
        expected_revision: int,
        lease_ttl_s: int = 120,
        max_active_tasks: int | None = None,
        serialize_public_origins: bool = False,
    ) -> TaskRecord:
        """Atomically claim a queued task, enforcing slot & per-origin concurrency limits.

        Default (``max_active_tasks=None``) preserves the legacy single execution slot.
        Pools pass their configured capacity and enable real-site per-origin serialization.
        """
        now = _utc_now()
        lease_until = (now + timedelta(seconds=lease_ttl_s)).isoformat()
        now_iso = now.isoformat()
        active_states = tuple(s.value for s in ACTIVE_SLOT_STATES)

        with self._db.transaction(immediate=True) as con:
            row = con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
            if row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message=f"Task '{task_id}' not found",
                )
            current = TaskRecord.from_row(row)
            if current.revision != expected_revision:
                raise RevisionConflictError(
                    f"Expected revision {expected_revision}, got {current.revision}"
                )
            assert_valid_transition(current.state, TaskState.RUNNING)

            active_rows = con.execute(
                """
                SELECT id, allowed_origin FROM tasks
                WHERE state IN (?, ?) AND id != ?
                  AND (lease_until IS NULL OR lease_until > ?);
                """,
                (active_states[0], active_states[1], task_id, now_iso),
            ).fetchall()
            if max_active_tasks is None:
                if active_rows:
                    raise InvalidStateTransitionError(
                        "Another task currently holds the single execution slot"
                    )
            else:
                if len(active_rows) >= max_active_tasks:
                    raise ExecutionSlotBusyError(
                        f"Task pool concurrency limit reached ({max_active_tasks})"
                    )
                if serialize_public_origins:
                    my_key = origin_serialization_key(current.allowed_origin)
                    if my_key is not None:
                        for active in active_rows:
                            if origin_serialization_key(active["allowed_origin"]) == my_key:
                                raise ExecutionSlotBusyError(
                                    "Another task is already active for this site"
                                )

            cur = con.execute(
                """
                UPDATE tasks
                SET state = ?, revision = revision + 1, lease_owner = ?, lease_until = ?,
                    control_request = NULL, updated_at = ?
                WHERE id = ? AND revision = ?;
                """,
                (
                    TaskState.RUNNING.value,
                    lease_owner,
                    lease_until,
                    now_iso,
                    task_id,
                    expected_revision,
                ),
            )
            if cur.rowcount != 1:
                raise RevisionConflictError("Concurrent revision update during claim")
            self._emit_event_in_tx(
                con,
                task_id=task_id,
                event_type="task.state_changed",
                payload={
                    "from_state": current.state.value,
                    "to_state": TaskState.RUNNING.value,
                    "revision": expected_revision + 1,
                    "lease_owner": lease_owner,
                },
                created_at=now_iso,
            )
            updated = con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
            return TaskRecord.from_row(updated)

    def transition_state(
        self,
        task_id: str,
        *,
        expected_revision: int,
        target_state: TaskState,
        error_code: str | None = None,
        clear_lease: bool = False,
    ) -> TaskRecord:
        """Transition task state with strict state-machine & optimistic revision check."""
        now_iso = _iso_now()
        with self._db.transaction(immediate=True) as con:
            row = con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
            if row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message=f"Task '{task_id}' not found",
                )
            current = TaskRecord.from_row(row)
            if current.revision != expected_revision:
                raise RevisionConflictError(
                    f"Expected revision {expected_revision}, got {current.revision}"
                )
            assert_valid_transition(current.state, target_state)

            lease_owner = None if clear_lease else current.lease_owner
            lease_until = None if clear_lease else current.lease_until
            cur = con.execute(
                """
                UPDATE tasks
                SET state = ?, revision = revision + 1, lease_owner = ?, lease_until = ?,
                    error_code = ?, updated_at = ?
                WHERE id = ? AND revision = ?;
                """,
                (
                    target_state.value,
                    lease_owner,
                    lease_until,
                    error_code,
                    now_iso,
                    task_id,
                    expected_revision,
                ),
            )
            if cur.rowcount != 1:
                raise RevisionConflictError("Concurrent revision update during transition")
            self._emit_event_in_tx(
                con,
                task_id=task_id,
                event_type="task.state_changed",
                payload={
                    "from_state": current.state.value,
                    "to_state": target_state.value,
                    "revision": expected_revision + 1,
                    "error_code": error_code,
                },
                created_at=now_iso,
            )
            updated = con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
            return TaskRecord.from_row(updated)

    def set_control_request(
        self,
        task_id: str,
        *,
        expected_revision: int,
        control_request: str,
    ) -> TaskRecord:
        if control_request not in ("pause", "cancel"):
            raise PolicyDeniedError(f"Unsupported control_request: {control_request}")
        now_iso = _iso_now()
        with self._db.transaction(immediate=True) as con:
            row = con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
            if row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message=f"Task '{task_id}' not found",
                )
            current = TaskRecord.from_row(row)
            if current.state in (TaskState.SUBMITTING, TaskState.VERIFYING):
                raise InvalidStateTransitionError(
                    f"Cannot request '{control_request}' while task is in '{current.state.value}'"
                )
            if current.revision != expected_revision:
                raise RevisionConflictError(
                    f"Expected revision {expected_revision}, got {current.revision}"
                )
            cur = con.execute(
                """
                UPDATE tasks
                SET control_request = ?, revision = revision + 1, updated_at = ?
                WHERE id = ? AND revision = ?;
                """,
                (control_request, now_iso, task_id, expected_revision),
            )
            if cur.rowcount != 1:
                raise RevisionConflictError("Concurrent revision update")
            updated = con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
            return TaskRecord.from_row(updated)

    # --- Action Journal (Intent-first, sanitized evidence) ---

    def record_action_intent(
        self,
        *,
        task_id: str,
        action_key: str,
        operation: str,
        observation_id: str | None = None,
        page_fingerprint: str | None = None,
        field_ref: str | None = None,
        evidence: dict[str, Any] | None = None,
    ) -> ActionJournalRecord:
        now = _iso_now()
        jid = f"act-{uuid.uuid4().hex[:12]}"
        with self._db.transaction(immediate=True) as con:
            max_row = con.execute(
                """
                SELECT COALESCE(MAX(attempt_no), 0) AS max_no
                FROM action_journal
                WHERE task_id = ? AND action_key = ?;
                """,
                (task_id, action_key),
            ).fetchone()
            attempt_no = int(max_row["max_no"]) + 1
            con.execute(
                """
                INSERT INTO action_journal (
                    id, task_id, action_key, observation_id, page_fingerprint,
                    field_ref, operation, status, attempt_no, evidence_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'intent', ?, ?, ?, ?);
                """,
                (
                    jid,
                    task_id,
                    action_key,
                    observation_id,
                    page_fingerprint,
                    field_ref,
                    operation,
                    attempt_no,
                    self._safe_json(evidence or {}),
                    now,
                    now,
                ),
            )
            self._emit_event_in_tx(
                con,
                task_id=task_id,
                event_type="action.started",
                payload={
                    "journal_id": jid,
                    "action_key": action_key,
                    "operation": operation,
                    "attempt_no": attempt_no,
                    "observation_id": observation_id,
                },
                created_at=now,
            )
            row = con.execute("SELECT * FROM action_journal WHERE id = ?;", (jid,)).fetchone()
            return ActionJournalRecord.from_row(row)

    def record_action_outcome(
        self,
        journal_id: str,
        *,
        status: str,
        evidence: dict[str, Any],
        observation_id: str | None = None,
    ) -> ActionJournalRecord:
        if status not in ("verified", "failed", "denied", "unknown"):
            raise ValueError(f"Invalid journal outcome status: {status}")
        now = _iso_now()
        with self._db.transaction(immediate=True) as con:
            con.execute(
                """
                UPDATE action_journal
                SET status = ?, evidence_json = ?,
                    observation_id = COALESCE(?, observation_id),
                    updated_at = ?
                WHERE id = ?;
                """,
                (status, self._safe_json(evidence), observation_id, now, journal_id),
            )
            row = con.execute("SELECT * FROM action_journal WHERE id = ?;", (journal_id,)).fetchone()
            if row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message=f"Journal entry '{journal_id}' not found",
                )
            rec = ActionJournalRecord.from_row(row)
            self._emit_event_in_tx(
                con,
                task_id=rec.task_id,
                event_type="action.verified" if status == "verified" else "action.failed",
                payload={
                    "journal_id": rec.id,
                    "action_key": rec.action_key,
                    "operation": rec.operation,
                    "status": status,
                    "observation_id": rec.observation_id,
                },
                created_at=now,
            )
            return rec

    def list_journal(self, task_id: str) -> list[ActionJournalRecord]:
        with self._db.read_connection() as con:
            rows = con.execute(
                "SELECT * FROM action_journal WHERE task_id = ? ORDER BY created_at ASC, rowid ASC;",
                (task_id,),
            ).fetchall()
            return [ActionJournalRecord.from_row(r) for r in rows]

    # --- Human Requests (waiting_human persistence) ---

    def create_or_get_human_request(
        self,
        *,
        task_id: str,
        request_key: str,
        kind: str,
        field_key: str,
        field_label: str,
        required: bool = True,
        question_schema: dict[str, Any] | None = None,
    ) -> HumanRequestRecord:
        now = _iso_now()
        with self._db.transaction(immediate=True) as con:
            existing = con.execute(
                "SELECT * FROM human_requests WHERE task_id = ? AND request_key = ?;",
                (task_id, request_key),
            ).fetchone()
            if existing is not None:
                return HumanRequestRecord.from_row(existing)

            rid = f"req-{uuid.uuid4().hex[:12]}"
            con.execute(
                """
                INSERT INTO human_requests (
                    id, task_id, request_key, kind, field_key, field_label,
                    required, question_schema_json, status, answer_ref,
                    remember_scope, created_at, resolved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, NULL, ?, NULL);
                """,
                (
                    rid,
                    task_id,
                    request_key,
                    kind,
                    field_key,
                    self._redaction.sanitize_text(field_label),
                    1 if required else 0,
                    self._safe_json(question_schema or {}),
                    now,
                ),
            )
            self._emit_event_in_tx(
                con,
                task_id=task_id,
                event_type="human.requested",
                payload={
                    "request_id": rid,
                    "kind": kind,
                    "field_key": field_key,
                    "field_label": self._redaction.sanitize_text(field_label),
                    "required": required,
                },
                created_at=now,
            )
            row = con.execute("SELECT * FROM human_requests WHERE id = ?;", (rid,)).fetchone()
            return HumanRequestRecord.from_row(row)

    def resolve_human_request(
        self,
        *,
        task_id: str,
        request_id: str,
        answer_ref: str,
        remember_scope: str = "task_only",
        expected_task_revision: int,
    ) -> tuple[HumanRequestRecord, TaskRecord]:
        """Atomically resolve a pending human request and re-queue waiting_human task."""
        if remember_scope not in ("task_only", "job_scope", "profile"):
            raise PolicyDeniedError(f"Invalid remember_scope: {remember_scope}")
        now = _iso_now()
        with self._db.transaction(immediate=True) as con:
            req_row = con.execute(
                "SELECT * FROM human_requests WHERE id = ? AND task_id = ?;",
                (request_id, task_id),
            ).fetchone()
            if req_row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message=f"Human request '{request_id}' not found",
                )
            req = HumanRequestRecord.from_row(req_row)

            task_row = con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
            task = TaskRecord.from_row(task_row)

            if req.status == "resolved":
                if req.answer_ref == answer_ref:
                    # Idempotent duplicate answer (07_DB §11)
                    return req, task
                raise InvalidStateTransitionError(
                    f"Human request '{request_id}' already resolved with a different answer"
                )
            if req.status != "pending":
                raise InvalidStateTransitionError(
                    f"Human request '{request_id}' is not pending (status={req.status})"
                )

            if task.revision != expected_task_revision:
                raise RevisionConflictError(
                    f"Expected revision {expected_task_revision}, got {task.revision}"
                )

            con.execute(
                """
                UPDATE human_requests
                SET status = 'resolved', answer_ref = ?, remember_scope = ?, resolved_at = ?
                WHERE id = ?;
                """,
                (answer_ref, remember_scope, now, request_id),
            )

            # Re-queue task if all required pending requests are now resolved
            remaining = con.execute(
                """
                SELECT COUNT(*) AS cnt FROM human_requests
                WHERE task_id = ? AND status = 'pending';
                """,
                (task_id,),
            ).fetchone()["cnt"]
            if remaining == 0 and task.state == TaskState.WAITING_HUMAN:
                assert_valid_transition(task.state, TaskState.QUEUED)
                con.execute(
                    """
                    UPDATE tasks
                    SET state = ?, revision = revision + 1, lease_owner = NULL,
                        lease_until = NULL, updated_at = ?
                    WHERE id = ? AND revision = ?;
                    """,
                    (TaskState.QUEUED.value, now, task_id, expected_task_revision),
                )
                self._emit_event_in_tx(
                    con,
                    task_id=task_id,
                    event_type="task.state_changed",
                    payload={
                        "from_state": TaskState.WAITING_HUMAN.value,
                        "to_state": TaskState.QUEUED.value,
                        "revision": expected_task_revision + 1,
                    },
                    created_at=now,
                )

            self._emit_event_in_tx(
                con,
                task_id=task_id,
                event_type="human.resolved",
                payload={
                    "request_id": request_id,
                    "field_key": req.field_key,
                    "remember_scope": remember_scope,
                },
                created_at=now,
            )

            updated_req = HumanRequestRecord.from_row(
                con.execute("SELECT * FROM human_requests WHERE id = ?;", (request_id,)).fetchone()
            )
            updated_task = TaskRecord.from_row(
                con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
            )
            return updated_req, updated_task

    def list_human_requests(
        self, task_id: str, *, status: str | None = None
    ) -> list[HumanRequestRecord]:
        with self._db.read_connection() as con:
            if status is None:
                rows = con.execute(
                    "SELECT * FROM human_requests WHERE task_id = ? ORDER BY created_at ASC;",
                    (task_id,),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT * FROM human_requests WHERE task_id = ? AND status = ? ORDER BY created_at ASC;",
                    (task_id, status),
                ).fetchall()
            return [HumanRequestRecord.from_row(r) for r in rows]

    # --- Review Snapshots & Atomic Submission Intent ---

    def create_review_snapshot(
        self,
        *,
        task_id: str,
        target_origin: str,
        digest: str,
        manifest: dict[str, Any],
        ttl_seconds: int = 900,
    ) -> ReviewSnapshotRecord:
        now = _utc_now()
        expires_at = (now + timedelta(seconds=ttl_seconds)).isoformat()
        now_iso = now.isoformat()
        rid = f"rev-{uuid.uuid4().hex[:12]}"

        with self._db.transaction(immediate=True) as con:
            # Invalidate any previously active snapshots for this task
            inv_cur = con.execute(
                """
                UPDATE review_snapshots
                SET status = 'invalid'
                WHERE task_id = ? AND status IN ('pending', 'approved');
                """,
                (task_id,),
            )
            if inv_cur.rowcount > 0:
                self._emit_event_in_tx(
                    con,
                    task_id=task_id,
                    event_type="review.invalidated",
                    payload={"reason": "superseded_by_new_review"},
                    created_at=now_iso,
                )
            max_rev = con.execute(
                "SELECT COALESCE(MAX(revision), 0) AS m FROM review_snapshots WHERE task_id = ?;",
                (task_id,),
            ).fetchone()["m"]
            next_rev = int(max_rev) + 1
            con.execute(
                """
                INSERT INTO review_snapshots (
                    id, task_id, revision, target_origin, digest, manifest_json,
                    status, expires_at, created_at, approved_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, NULL);
                """,
                (
                    rid,
                    task_id,
                    next_rev,
                    target_origin,
                    digest,
                    self._safe_json(manifest),
                    expires_at,
                    now_iso,
                ),
            )
            self._emit_event_in_tx(
                con,
                task_id=task_id,
                event_type="review.ready",
                payload={
                    "review_id": rid,
                    "review_revision": next_rev,
                    "target_origin": target_origin,
                    "digest": digest,
                    "expires_at": expires_at,
                },
                created_at=now_iso,
            )
            row = con.execute("SELECT * FROM review_snapshots WHERE id = ?;", (rid,)).fetchone()
            return ReviewSnapshotRecord.from_row(row)

    def get_review_snapshot(self, review_id: str) -> ReviewSnapshotRecord:
        with self._db.read_connection() as con:
            row = con.execute("SELECT * FROM review_snapshots WHERE id = ?;", (review_id,)).fetchone()
            if row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message=f"Review snapshot '{review_id}' not found",
                )
            return ReviewSnapshotRecord.from_row(row)

    def get_latest_review(self, task_id: str) -> ReviewSnapshotRecord | None:
        with self._db.read_connection() as con:
            row = con.execute(
                "SELECT * FROM review_snapshots WHERE task_id = ? ORDER BY revision DESC LIMIT 1;",
                (task_id,),
            ).fetchone()
            return ReviewSnapshotRecord.from_row(row) if row else None

    def approve_review_snapshot(
        self,
        *,
        task_id: str,
        review_id: str,
        expected_digest: str,
        expected_task_revision: int,
    ) -> ReviewSnapshotRecord:
        """Explicit user approval bound to review_id + digest + task revision."""
        now_iso = _iso_now()
        stale_error: str | None = None
        updated_snap: ReviewSnapshotRecord | None = None
        with self._db.transaction(immediate=True) as con:
            task_row = con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
            if task_row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message=f"Task '{task_id}' not found",
                )
            task = TaskRecord.from_row(task_row)
            if task.state != TaskState.REVIEW:
                raise InvalidStateTransitionError(
                    f"Task must be in 'review' state to approve (actual={task.state.value})"
                )
            if task.revision != expected_task_revision:
                raise RevisionConflictError(
                    f"Expected revision {expected_task_revision}, got {task.revision}"
                )

            rev_row = con.execute(
                "SELECT * FROM review_snapshots WHERE id = ? AND task_id = ?;",
                (review_id, task_id),
            ).fetchone()
            if rev_row is None:
                raise ReviewStaleError("Review snapshot not found for task")
            snap = ReviewSnapshotRecord.from_row(rev_row)
            if snap.status != "pending":
                raise ReviewStaleError(
                    f"Review snapshot '{review_id}' cannot be approved (status={snap.status})"
                )
            if snap.digest != expected_digest:
                raise ReviewStaleError("Review digest mismatch; re-review required")
            if snap.expires_at <= now_iso:
                con.execute(
                    "UPDATE review_snapshots SET status = 'invalid' WHERE id = ?;",
                    (review_id,),
                )
                self._emit_event_in_tx(
                    con,
                    task_id=task_id,
                    event_type="review.invalidated",
                    payload={"review_id": review_id, "reason": "expired"},
                    created_at=now_iso,
                )
                stale_error = "Review snapshot expired; re-review required"
            else:
                con.execute(
                    "UPDATE review_snapshots SET status = 'approved', approved_at = ? WHERE id = ?;",
                    (now_iso, review_id),
                )
                updated = con.execute(
                    "SELECT * FROM review_snapshots WHERE id = ?;", (review_id,)
                ).fetchone()
                updated_snap = ReviewSnapshotRecord.from_row(updated)

        if stale_error is not None:
            raise ReviewStaleError(stale_error)
        assert updated_snap is not None
        return updated_snap

    def invalidate_review_and_requeue(
        self,
        *,
        task_id: str,
        review_id: str,
        expected_task_revision: int,
    ) -> TaskRecord:
        """Mark stale review snapshot invalid and move task review -> queued."""
        now_iso = _iso_now()
        with self._db.transaction(immediate=True) as con:
            con.execute(
                "UPDATE review_snapshots SET status = 'invalid' WHERE id = ? AND task_id = ?;",
                (review_id, task_id),
            )
            task_row = con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
            task = TaskRecord.from_row(task_row)
            if task.revision != expected_task_revision:
                raise RevisionConflictError(
                    f"Expected revision {expected_task_revision}, got {task.revision}"
                )
            assert_valid_transition(task.state, TaskState.QUEUED)
            con.execute(
                """
                UPDATE tasks
                SET state = ?, revision = revision + 1, lease_owner = NULL,
                    lease_until = NULL, updated_at = ?
                WHERE id = ? AND revision = ?;
                """,
                (TaskState.QUEUED.value, now_iso, task_id, expected_task_revision),
            )
            self._emit_event_in_tx(
                con,
                task_id=task_id,
                event_type="review.invalidated",
                payload={"review_id": review_id, "reason": "requeued_for_review"},
                created_at=now_iso,
            )
            self._emit_event_in_tx(
                con,
                task_id=task_id,
                event_type="task.state_changed",
                payload={
                    "from_state": task.state.value,
                    "to_state": TaskState.QUEUED.value,
                    "revision": expected_task_revision + 1,
                },
                created_at=now_iso,
            )
            updated = con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
            return TaskRecord.from_row(updated)

    def consume_review_and_record_submission_intent(
        self,
        *,
        task_id: str,
        expected_task_revision: int,
        review_id: str,
        verified_live_digest: str,
        lease_owner: str,
    ) -> tuple[SubmissionAttemptRecord, TaskRecord]:
        """Atomically consume single-use approval, persist submission intent, and enter submitting."""
        now_iso = _iso_now()
        attempt_id = f"sub-{uuid.uuid4().hex[:12]}"
        stale_error: str | None = None
        result_pair: tuple[SubmissionAttemptRecord, TaskRecord] | None = None
        with self._db.transaction(immediate=True) as con:
            task_row = con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
            if task_row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message=f"Task '{task_id}' not found",
                )
            task = TaskRecord.from_row(task_row)
            if task.state != TaskState.REVIEW:
                raise InvalidStateTransitionError(
                    f"Task must be in 'review' state before submitting (actual={task.state.value})"
                )
            if task.revision != expected_task_revision:
                raise RevisionConflictError(
                    f"Expected revision {expected_task_revision}, got {task.revision}"
                )

            rev_row = con.execute(
                "SELECT * FROM review_snapshots WHERE id = ? AND task_id = ?;",
                (review_id, task_id),
            ).fetchone()
            if rev_row is None:
                raise ReviewStaleError("Review snapshot not found")
            snap = ReviewSnapshotRecord.from_row(rev_row)
            if snap.status != "approved":
                raise PolicyDeniedError(
                    f"Submission requires an approved review snapshot (status={snap.status})"
                )
            if snap.expires_at <= now_iso:
                con.execute(
                    "UPDATE review_snapshots SET status = 'invalid' WHERE id = ?;",
                    (review_id,),
                )
                self._emit_event_in_tx(
                    con,
                    task_id=task_id,
                    event_type="review.invalidated",
                    payload={"review_id": review_id, "reason": "expired"},
                    created_at=now_iso,
                )
                stale_error = "Approved review snapshot has expired"
            elif snap.digest != verified_live_digest:
                con.execute(
                    "UPDATE review_snapshots SET status = 'invalid' WHERE id = ?;",
                    (review_id,),
                )
                self._emit_event_in_tx(
                    con,
                    task_id=task_id,
                    event_type="review.invalidated",
                    payload={"review_id": review_id, "reason": "digest_changed"},
                    created_at=now_iso,
                )
                stale_error = (
                    "Live page content changed after approval; authorization invalidated"
                )
            else:
                # Consume single-use approval
                con.execute(
                    "UPDATE review_snapshots SET status = 'consumed' WHERE id = ?;",
                    (review_id,),
                )
                # Persist submission intent BEFORE touching external website
                con.execute(
                    """
                    INSERT INTO submission_attempts (
                        id, task_id, review_id, status, intent_at, result_at, evidence_json
                    ) VALUES (?, ?, ?, 'intent', ?, NULL, ?);
                    """,
                    (
                        attempt_id,
                        task_id,
                        review_id,
                        now_iso,
                        self._safe_json({"digest": verified_live_digest}),
                    ),
                )
                # Transition review -> submitting
                assert_valid_transition(task.state, TaskState.SUBMITTING)
                con.execute(
                    """
                    UPDATE tasks
                    SET state = ?, revision = revision + 1, lease_owner = ?, updated_at = ?
                    WHERE id = ? AND revision = ?;
                    """,
                    (
                        TaskState.SUBMITTING.value,
                        lease_owner,
                        now_iso,
                        task_id,
                        expected_task_revision,
                    ),
                )
                self._emit_event_in_tx(
                    con,
                    task_id=task_id,
                    event_type="submission.intent",
                    payload={
                        "attempt_id": attempt_id,
                        "review_id": review_id,
                        "digest": verified_live_digest,
                    },
                    created_at=now_iso,
                )
                self._emit_event_in_tx(
                    con,
                    task_id=task_id,
                    event_type="task.state_changed",
                    payload={
                        "from_state": task.state.value,
                        "to_state": TaskState.SUBMITTING.value,
                        "revision": expected_task_revision + 1,
                    },
                    created_at=now_iso,
                )

                attempt = SubmissionAttemptRecord.from_row(
                    con.execute(
                        "SELECT * FROM submission_attempts WHERE id = ?;", (attempt_id,)
                    ).fetchone()
                )
                updated_task = TaskRecord.from_row(
                    con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
                )
                result_pair = (attempt, updated_task)

        if stale_error is not None:
            raise ReviewStaleError(stale_error)
        assert result_pair is not None
        return result_pair

    def finalize_submission_attempt(
        self,
        *,
        attempt_id: str,
        task_id: str,
        expected_task_revision: int,
        attempt_status: str,
        target_task_state: TaskState,
        evidence: dict[str, Any],
        receipt_id: str | None = None,
    ) -> tuple[SubmissionAttemptRecord, TaskRecord]:
        """Update submission attempt outcome, transition task state, and write application_record on verified success."""
        if attempt_status not in ("verified_success", "verified_failure", "unknown"):
            raise ValueError(f"Invalid submission outcome status: {attempt_status}")
        now_iso = _iso_now()
        with self._db.transaction(immediate=True) as con:
            task_row = con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
            task = TaskRecord.from_row(task_row)
            if task.revision != expected_task_revision:
                raise RevisionConflictError(
                    f"Expected revision {expected_task_revision}, got {task.revision}"
                )
            assert_valid_transition(task.state, target_task_state)

            con.execute(
                """
                UPDATE submission_attempts
                SET status = ?, result_at = ?, evidence_json = ?
                WHERE id = ? AND task_id = ?;
                """,
                (attempt_status, now_iso, self._safe_json(evidence), attempt_id, task_id),
            )
            con.execute(
                """
                UPDATE tasks
                SET state = ?, revision = revision + 1, lease_owner = NULL,
                    lease_until = NULL, updated_at = ?
                WHERE id = ? AND revision = ?;
                """,
                (target_task_state.value, now_iso, task_id, expected_task_revision),
            )

            if attempt_status == "verified_success" and target_task_state == TaskState.SUCCEEDED:
                rec_id = f"app-{uuid.uuid4().hex[:12]}"
                con.execute(
                    """
                    INSERT OR REPLACE INTO application_records (
                        id, task_id, job_ref, application_key, result,
                        receipt_id, submitted_at, evidence_json
                    ) VALUES (?, ?, ?, ?, 'verified_success', ?, ?, ?);
                    """,
                    (
                        rec_id,
                        task_id,
                        task.job_ref,
                        task.application_key,
                        receipt_id,
                        now_iso,
                        self._safe_json(evidence),
                    ),
                )

            sub_event_type = (
                "submission.verified"
                if attempt_status == "verified_success"
                else ("submission.unknown" if attempt_status == "unknown" else "action.failed")
            )
            self._emit_event_in_tx(
                con,
                task_id=task_id,
                event_type=sub_event_type,
                payload={
                    "attempt_id": attempt_id,
                    "status": attempt_status,
                    "receipt_id": receipt_id,
                },
                created_at=now_iso,
            )
            self._emit_event_in_tx(
                con,
                task_id=task_id,
                event_type="task.state_changed",
                payload={
                    "from_state": task.state.value,
                    "to_state": target_task_state.value,
                    "revision": expected_task_revision + 1,
                },
                created_at=now_iso,
            )

            attempt = SubmissionAttemptRecord.from_row(
                con.execute("SELECT * FROM submission_attempts WHERE id = ?;", (attempt_id,)).fetchone()
            )
            updated_task = TaskRecord.from_row(
                con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
            )
            return attempt, updated_task

    def list_submission_attempts(self, task_id: str) -> list[SubmissionAttemptRecord]:
        with self._db.read_connection() as con:
            rows = con.execute(
                "SELECT * FROM submission_attempts WHERE task_id = ? ORDER BY intent_at ASC;",
                (task_id,),
            ).fetchall()
            return [SubmissionAttemptRecord.from_row(r) for r in rows]

    def get_application_record(self, task_id: str) -> ApplicationRecordRow | None:
        with self._db.read_connection() as con:
            row = con.execute(
                "SELECT * FROM application_records WHERE task_id = ?;",
                (task_id,),
            ).fetchone()
            return ApplicationRecordRow.from_row(row) if row else None

    def list_application_records(
        self,
        *,
        limit: int = 30,
        cursor: str | None = None,
    ) -> list[ApplicationRecordRow]:
        lim = max(1, min(100, limit))
        with self._db.read_connection() as con:
            if cursor:
                rows = con.execute(
                    """
                    SELECT * FROM application_records
                    WHERE submitted_at < ?
                    ORDER BY submitted_at DESC, id DESC
                    LIMIT ?;
                    """,
                    (cursor, lim),
                ).fetchall()
            else:
                rows = con.execute(
                    """
                    SELECT * FROM application_records
                    ORDER BY submitted_at DESC, id DESC
                    LIMIT ?;
                    """,
                    (lim,),
                ).fetchall()
            return [ApplicationRecordRow.from_row(r) for r in rows]

    def list_tasks(
        self,
        *,
        state: str | None = None,
        limit: int = 30,
        cursor: str | None = None,
    ) -> list[TaskRecord]:
        lim = max(1, min(100, limit))
        clauses: list[str] = []
        params: list[Any] = []
        if state:
            clauses.append("state = ?")
            params.append(state)
        if cursor:
            clauses.append("created_at < ?")
            params.append(cursor)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(lim)
        with self._db.read_connection() as con:
            rows = con.execute(
                f"SELECT * FROM tasks {where} ORDER BY created_at DESC, id DESC LIMIT ?;",
                params,
            ).fetchall()
            return [TaskRecord.from_row(r) for r in rows]

    def renew_lease(
        self,
        task_id: str,
        *,
        lease_owner: str,
        lease_ttl_s: int = 120,
    ) -> bool:
        """Heartbeat renewal for the active worker holding the task lease."""
        now = _utc_now()
        lease_until = (now + timedelta(seconds=lease_ttl_s)).isoformat()
        with self._db.transaction(immediate=True) as con:
            cur = con.execute(
                """
                UPDATE tasks
                SET lease_until = ?, updated_at = ?
                WHERE id = ? AND lease_owner = ? AND state IN ('running', 'submitting');
                """,
                (lease_until, now.isoformat(), task_id, lease_owner),
            )
            return cur.rowcount == 1

    def update_checkpoint_ref(self, task_id: str, checkpoint_ref: str | None) -> None:
        now_iso = _iso_now()
        with self._db.transaction(immediate=True) as con:
            con.execute(
                "UPDATE tasks SET checkpoint_ref = ?, updated_at = ? WHERE id = ?;",
                (checkpoint_ref, now_iso, task_id),
            )

    # --- Transactional Task Events (07_DB §8 SSE Backing Store) ---

    def append_event(
        self,
        *,
        task_id: str,
        event_type: str,
        payload: dict[str, Any],
    ) -> TaskEventRecord:
        now_iso = _iso_now()
        with self._db.transaction(immediate=True) as con:
            eid = self._emit_event_in_tx(
                con,
                task_id=task_id,
                event_type=event_type,
                payload=payload,
                created_at=now_iso,
            )
            if eid is None:
                raise ApplyAgentError(
                    code="MIGRATION_REQUIRED",
                    safe_message="task_events table is not initialized",
                )
            row = con.execute(
                "SELECT * FROM task_events WHERE event_id = ?;", (eid,)
            ).fetchone()
            return TaskEventRecord.from_row(row)

    def list_events(
        self,
        task_id: str,
        *,
        after_event_id: int = 0,
        limit: int = 100,
    ) -> list[TaskEventRecord]:
        lim = max(1, min(500, limit))
        with self._db.read_connection() as con:
            if not self._events_table_ready(con):
                return []
            rows = con.execute(
                """
                SELECT * FROM task_events
                WHERE task_id = ? AND event_id > ?
                ORDER BY event_id ASC
                LIMIT ?;
                """,
                (task_id, after_event_id, lim),
            ).fetchall()
            return [TaskEventRecord.from_row(r) for r in rows]

    def get_latest_event_id(self, task_id: str) -> int:
        with self._db.read_connection() as con:
            if not self._events_table_ready(con):
                return 0
            row = con.execute(
                "SELECT COALESCE(MAX(event_id), 0) AS max_id FROM task_events WHERE task_id = ?;",
                (task_id,),
            ).fetchone()
            return int(row["max_id"]) if row else 0

    def requeue_cancelled_task(
        self,
        task_id: str,
        *,
        expected_revision: int,
    ) -> TaskRecord:
        """Re-queue a user-cancelled/skipped task (list item retry).

        The classic task control state machine keeps ``cancelled`` terminal; this narrowly
        scoped path exists only for explicit retry of a skipped list item and still enforces
        optimistic locking and emits the standard state-change event.
        """
        now_iso = _iso_now()
        with self._db.transaction(immediate=True) as con:
            row = con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
            if row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message=f"Task '{task_id}' not found",
                )
            current = TaskRecord.from_row(row)
            if current.revision != expected_revision:
                raise RevisionConflictError(
                    f"Expected revision {expected_revision}, got {current.revision}"
                )
            if current.state != TaskState.CANCELLED:
                raise InvalidStateTransitionError(
                    f"Cannot re-queue cancelled task in state '{current.state.value}'"
                )
            cur = con.execute(
                """
                UPDATE tasks
                SET state = ?, revision = revision + 1, lease_owner = NULL,
                    lease_until = NULL, control_request = NULL, error_code = NULL,
                    updated_at = ?
                WHERE id = ? AND revision = ?;
                """,
                (TaskState.QUEUED.value, now_iso, task_id, expected_revision),
            )
            if cur.rowcount != 1:
                raise RevisionConflictError("Concurrent revision update during requeue")
            self._emit_event_in_tx(
                con,
                task_id=task_id,
                event_type="task.state_changed",
                payload={
                    "from_state": current.state.value,
                    "to_state": TaskState.QUEUED.value,
                    "revision": expected_revision + 1,
                    "error_code": None,
                },
                created_at=now_iso,
            )
            updated = con.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
            return TaskRecord.from_row(updated)


@dataclass(frozen=True)
class ApplicationListRecord:
    id: str
    name: str
    status: str
    revision: int
    created_at: str
    updated_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> ApplicationListRecord:
        return cls(
            id=row["id"],
            name=row["name"],
            status=row["status"],
            revision=int(row["revision"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


@dataclass(frozen=True)
class ApplicationListItemRecord:
    id: str
    list_id: str
    position: int
    apply_url: str
    job_ref: str | None
    task_id: str | None
    resume_version_id: str | None
    company_name: str
    title: str
    batch_name: str | None
    external_id: str | None
    state: str
    error_code: str | None
    error_message: str | None
    created_at: str
    updated_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> ApplicationListItemRecord:
        return cls(
            id=row["id"],
            list_id=row["list_id"],
            position=int(row["position"]),
            apply_url=row["apply_url"],
            job_ref=row["job_ref"],
            task_id=row["task_id"],
            resume_version_id=row["resume_version_id"],
            company_name=row["company_name"],
            title=row["title"],
            batch_name=row["batch_name"],
            external_id=row["external_id"],
            state=row["state"],
            error_code=row["error_code"],
            error_message=row["error_message"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


class ApplicationListStore:
    """Transactional persistence for application lists and their ordered items."""

    _LIST_STATUSES = ("draft", "running", "paused", "completed")

    def __init__(self, db: SQLiteDatabase) -> None:
        self._db = db

    def create_list(
        self,
        *,
        name: str,
        items: list[dict[str, Any]],
    ) -> tuple[ApplicationListRecord, list[ApplicationListItemRecord]]:
        now = _iso_now()
        list_id = f"alist-{uuid.uuid4().hex[:12]}"
        with self._db.transaction(immediate=True) as con:
            con.execute(
                """
                INSERT INTO application_lists (id, name, status, revision, created_at, updated_at)
                VALUES (?, ?, 'draft', 0, ?, ?);
                """,
                (list_id, name, now, now),
            )
            created_items: list[ApplicationListItemRecord] = []
            for index, payload in enumerate(items, start=1):
                item_id = f"aitem-{uuid.uuid4().hex[:12]}"
                con.execute(
                    """
                    INSERT INTO application_list_items (
                        id, list_id, position, apply_url, job_ref, task_id,
                        resume_version_id, company_name, title, batch_name, external_id,
                        state, error_code, error_message, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        item_id,
                        list_id,
                        index,
                        payload["apply_url"],
                        payload.get("job_ref"),
                        payload.get("task_id"),
                        payload.get("resume_version_id"),
                        payload["company_name"],
                        payload["title"],
                        payload.get("batch_name"),
                        payload.get("external_id"),
                        payload.get("state", "invalid"),
                        payload.get("error_code"),
                        payload.get("error_message"),
                        now,
                        now,
                    ),
                )
                row = con.execute(
                    "SELECT * FROM application_list_items WHERE id = ?;", (item_id,)
                ).fetchone()
                created_items.append(ApplicationListItemRecord.from_row(row))
            list_row = con.execute(
                "SELECT * FROM application_lists WHERE id = ?;", (list_id,)
            ).fetchone()
            return ApplicationListRecord.from_row(list_row), created_items

    def append_items(
        self,
        list_id: str,
        *,
        expected_revision: int,
        items: list[dict[str, Any]],
    ) -> ApplicationListRecord:
        """Append new items after existing positions and bump the list revision."""
        now = _iso_now()
        with self._db.transaction(immediate=True) as con:
            row = con.execute(
                "SELECT * FROM application_lists WHERE id = ?;", (list_id,)
            ).fetchone()
            if row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message="投递清单不存在或已被删除",
                )
            current = ApplicationListRecord.from_row(row)
            if current.revision != expected_revision:
                raise RevisionConflictError(
                    f"Expected revision {expected_revision}, got {current.revision}"
                )
            position_row = con.execute(
                "SELECT COALESCE(MAX(position), 0) AS max_pos"
                " FROM application_list_items WHERE list_id = ?;",
                (list_id,),
            ).fetchone()
            next_position = int(position_row["max_pos"])
            for payload in items:
                next_position += 1
                item_id = f"aitem-{uuid.uuid4().hex[:12]}"
                con.execute(
                    """
                    INSERT INTO application_list_items (
                        id, list_id, position, apply_url, job_ref, task_id,
                        resume_version_id, company_name, title, batch_name, external_id,
                        state, error_code, error_message, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        item_id,
                        list_id,
                        next_position,
                        payload["apply_url"],
                        payload.get("job_ref"),
                        payload.get("task_id"),
                        payload.get("resume_version_id"),
                        payload["company_name"],
                        payload["title"],
                        payload.get("batch_name"),
                        payload.get("external_id"),
                        payload.get("state", "invalid"),
                        payload.get("error_code"),
                        payload.get("error_message"),
                        now,
                        now,
                    ),
                )
            cur = con.execute(
                """
                UPDATE application_lists
                SET revision = revision + 1, updated_at = ?
                WHERE id = ? AND revision = ?;
                """,
                (now, list_id, expected_revision),
            )
            if cur.rowcount != 1:
                raise RevisionConflictError("Concurrent revision update on application list")
            updated = con.execute(
                "SELECT * FROM application_lists WHERE id = ?;", (list_id,)
            ).fetchone()
            return ApplicationListRecord.from_row(updated)

    def get_list(self, list_id: str) -> ApplicationListRecord:
        with self._db.read_connection() as con:
            row = con.execute(
                "SELECT * FROM application_lists WHERE id = ?;", (list_id,)
            ).fetchone()
            if row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message="投递清单不存在或已被删除",
                )
            return ApplicationListRecord.from_row(row)

    def list_lists(self, *, limit: int = 30) -> list[ApplicationListRecord]:
        lim = max(1, min(100, limit))
        with self._db.read_connection() as con:
            rows = con.execute(
                """
                SELECT * FROM application_lists
                ORDER BY created_at DESC, id DESC
                LIMIT ?;
                """,
                (lim,),
            ).fetchall()
            return [ApplicationListRecord.from_row(r) for r in rows]

    def list_items(self, list_id: str) -> list[ApplicationListItemRecord]:
        with self._db.read_connection() as con:
            rows = con.execute(
                """
                SELECT * FROM application_list_items
                WHERE list_id = ?
                ORDER BY position ASC, created_at ASC, id ASC;
                """,
                (list_id,),
            ).fetchall()
            return [ApplicationListItemRecord.from_row(r) for r in rows]

    def get_item(self, list_id: str, item_id: str) -> ApplicationListItemRecord:
        with self._db.read_connection() as con:
            row = con.execute(
                "SELECT * FROM application_list_items WHERE id = ? AND list_id = ?;",
                (item_id, list_id),
            ).fetchone()
            if row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message="投递条目不存在或不属于该清单",
                )
            return ApplicationListItemRecord.from_row(row)

    def update_list(
        self,
        list_id: str,
        *,
        expected_revision: int,
        status: str | None = None,
    ) -> ApplicationListRecord:
        """Bump revision (and optionally status) with optimistic locking."""
        if status is not None and status not in self._LIST_STATUSES:
            raise PolicyDeniedError(f"Invalid application list status: {status}")
        now = _iso_now()
        with self._db.transaction(immediate=True) as con:
            row = con.execute(
                "SELECT * FROM application_lists WHERE id = ?;", (list_id,)
            ).fetchone()
            if row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message="投递清单不存在或已被删除",
                )
            current = ApplicationListRecord.from_row(row)
            if current.revision != expected_revision:
                raise RevisionConflictError(
                    f"Expected revision {expected_revision}, got {current.revision}"
                )
            new_status = status if status is not None else current.status
            cur = con.execute(
                """
                UPDATE application_lists
                SET status = ?, revision = revision + 1, updated_at = ?
                WHERE id = ? AND revision = ?;
                """,
                (new_status, now, list_id, expected_revision),
            )
            if cur.rowcount != 1:
                raise RevisionConflictError("Concurrent revision update on application list")
            updated = con.execute(
                "SELECT * FROM application_lists WHERE id = ?;", (list_id,)
            ).fetchone()
            return ApplicationListRecord.from_row(updated)

    def reorder_items(
        self,
        list_id: str,
        *,
        expected_revision: int,
        item_ids: list[str],
    ) -> ApplicationListRecord:
        now = _iso_now()
        with self._db.transaction(immediate=True) as con:
            row = con.execute(
                "SELECT * FROM application_lists WHERE id = ?;", (list_id,)
            ).fetchone()
            if row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message="投递清单不存在或已被删除",
                )
            current = ApplicationListRecord.from_row(row)
            if current.revision != expected_revision:
                raise RevisionConflictError(
                    f"Expected revision {expected_revision}, got {current.revision}"
                )
            existing_rows = con.execute(
                "SELECT id FROM application_list_items WHERE list_id = ?;", (list_id,)
            ).fetchall()
            existing_ids = {r["id"] for r in existing_rows}
            if (
                len(item_ids) != len(existing_ids)
                or len(set(item_ids)) != len(item_ids)
                or set(item_ids) != existing_ids
            ):
                raise ApplyAgentError(
                    code="INVALID_INPUT",
                    safe_message="排序列表必须恰好包含清单中的全部条目，且不能重复",
                )
            for position, item_id in enumerate(item_ids, start=1):
                con.execute(
                    """
                    UPDATE application_list_items
                    SET position = ?, updated_at = ?
                    WHERE id = ? AND list_id = ?;
                    """,
                    (position, now, item_id, list_id),
                )
            cur = con.execute(
                """
                UPDATE application_lists
                SET revision = revision + 1, updated_at = ?
                WHERE id = ? AND revision = ?;
                """,
                (now, list_id, expected_revision),
            )
            if cur.rowcount != 1:
                raise RevisionConflictError("Concurrent revision update on application list")
            updated = con.execute(
                "SELECT * FROM application_lists WHERE id = ?;", (list_id,)
            ).fetchone()
            return ApplicationListRecord.from_row(updated)
