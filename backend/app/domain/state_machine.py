"""Task state machine strictly adhering to 07_DB §6."""

from __future__ import annotations

from enum import StrEnum

from backend.app.domain.exceptions import InvalidStateTransitionError


class TaskState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_HUMAN = "waiting_human"
    PAUSED = "paused"
    REVIEW = "review"
    SUBMITTING = "submitting"
    VERIFYING = "verifying"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_STATES: frozenset[TaskState] = frozenset(
    {TaskState.SUCCEEDED, TaskState.CANCELLED}
)

ACTIVE_SLOT_STATES: frozenset[TaskState] = frozenset(
    {TaskState.RUNNING, TaskState.SUBMITTING}
)

ALLOWED_TRANSITIONS: dict[TaskState, frozenset[TaskState]] = {
    TaskState.QUEUED: frozenset({TaskState.RUNNING, TaskState.CANCELLED}),
    TaskState.RUNNING: frozenset(
        {
            TaskState.WAITING_HUMAN,
            TaskState.PAUSED,
            TaskState.REVIEW,
            TaskState.FAILED,
            TaskState.CANCELLED,
        }
    ),
    TaskState.WAITING_HUMAN: frozenset({TaskState.QUEUED, TaskState.CANCELLED}),
    TaskState.PAUSED: frozenset({TaskState.QUEUED, TaskState.CANCELLED}),
    TaskState.REVIEW: frozenset(
        {TaskState.QUEUED, TaskState.SUBMITTING, TaskState.CANCELLED}
    ),
    TaskState.SUBMITTING: frozenset(
        {TaskState.VERIFYING, TaskState.SUCCEEDED, TaskState.FAILED}
    ),
    TaskState.VERIFYING: frozenset({TaskState.SUCCEEDED, TaskState.FAILED}),
    TaskState.FAILED: frozenset({TaskState.QUEUED, TaskState.CANCELLED}),
    TaskState.SUCCEEDED: frozenset(),
    TaskState.CANCELLED: frozenset(),
}


def can_transition(current: TaskState, target: TaskState) -> bool:
    return target in ALLOWED_TRANSITIONS[current]


def assert_valid_transition(current: TaskState, target: TaskState) -> None:
    if not can_transition(current, target):
        raise InvalidStateTransitionError(
            f"Illegal task state transition: {current.value} -> {target.value}"
        )
