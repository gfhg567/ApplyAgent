"""Startup crash recovery and journal reconciliation (S01-09 / R01 / R02)."""

from __future__ import annotations

from dataclasses import dataclass

from backend.app.domain.state_machine import TaskState
from backend.app.persistence.repositories import TaskRecord, TaskStore


@dataclass(frozen=True)
class RecoveryReport:
    task: TaskRecord
    action: str
    unknown_journal_entries: int
    has_pending_submission_intent: bool


class RecoveryManager:
    """Reconciles SQLite task state, action_journal intents, and submission_attempts after restart.

    Guarantees:
    - Never blindly replays unconfirmed action_journal intents (marks them 'unknown').
    - Never auto-resubmits a task stuck in 'submitting' (transitions to 'verifying').
    - Strictly follows 07_DB §6 legal transitions (running -> paused -> queued).
    """

    def __init__(self, store: TaskStore) -> None:
        self._store = store

    def reconcile_on_startup(self, task_id: str) -> RecoveryReport:
        task = self._store.get_task(task_id)

        # 1. Reconcile any unconfirmed action_journal 'intent' rows left by an abrupt crash
        journal_rows = self._store.list_journal(task_id)
        unknown_count = 0
        for row in journal_rows:
            if row.status == "intent":
                self._store.record_action_outcome(
                    row.id,
                    status="unknown",
                    evidence={
                        "reconciled": "process_terminated_before_confirmation",
                        "action_key": row.action_key,
                        "operation": row.operation,
                    },
                )
                unknown_count += 1

        attempts = self._store.list_submission_attempts(task_id)
        pending_intent = next((a for a in attempts if a.status == "intent"), None)

        # 2. Task crashed while in SUBMITTING -> MUST enter VERIFYING, NEVER auto-resubmit
        if task.state == TaskState.SUBMITTING:
            if pending_intent is not None:
                _, verifying_task = self._store.finalize_submission_attempt(
                    attempt_id=pending_intent.id,
                    task_id=task.id,
                    expected_task_revision=task.revision,
                    attempt_status="unknown",
                    target_task_state=TaskState.VERIFYING,
                    evidence={"reconciled": "process_terminated_during_submitting"},
                )
            else:
                verifying_task = self._store.transition_state(
                    task.id,
                    expected_revision=task.revision,
                    target_state=TaskState.VERIFYING,
                    clear_lease=True,
                )
            return RecoveryReport(
                task=verifying_task,
                action="moved_submitting_to_verifying",
                unknown_journal_entries=unknown_count,
                has_pending_submission_intent=pending_intent is not None,
            )

        # 3. Task crashed mid-execution while in RUNNING -> running -> paused -> queued
        if task.state == TaskState.RUNNING:
            paused = self._store.transition_state(
                task.id,
                expected_revision=task.revision,
                target_state=TaskState.PAUSED,
                clear_lease=True,
            )
            queued = self._store.transition_state(
                paused.id,
                expected_revision=paused.revision,
                target_state=TaskState.QUEUED,
                clear_lease=True,
            )
            return RecoveryReport(
                task=queued,
                action="requeued_interrupted_running",
                unknown_journal_entries=unknown_count,
                has_pending_submission_intent=False,
            )

        # 4. Other states (REVIEW, WAITING_HUMAN, VERIFYING, PAUSED, QUEUED, terminals) preserved
        return RecoveryReport(
            task=task,
            action=f"preserved_{task.state.value}",
            unknown_journal_entries=unknown_count,
            has_pending_submission_intent=pending_intent is not None,
        )
