"""Unit tests for the 07_DB §6 task state machine."""

from __future__ import annotations

import pytest

from backend.app.domain.exceptions import InvalidStateTransitionError
from backend.app.domain.state_machine import (
    ALLOWED_TRANSITIONS,
    TaskState,
    assert_valid_transition,
    can_transition,
)


def test_legal_transitions_match_07_db_spec() -> None:
    expected_legal = [
        (TaskState.QUEUED, TaskState.RUNNING),
        (TaskState.QUEUED, TaskState.CANCELLED),
        (TaskState.RUNNING, TaskState.WAITING_HUMAN),
        (TaskState.RUNNING, TaskState.PAUSED),
        (TaskState.RUNNING, TaskState.REVIEW),
        (TaskState.RUNNING, TaskState.FAILED),
        (TaskState.RUNNING, TaskState.CANCELLED),
        (TaskState.WAITING_HUMAN, TaskState.QUEUED),
        (TaskState.WAITING_HUMAN, TaskState.CANCELLED),
        (TaskState.PAUSED, TaskState.QUEUED),
        (TaskState.PAUSED, TaskState.CANCELLED),
        (TaskState.REVIEW, TaskState.QUEUED),
        (TaskState.REVIEW, TaskState.SUBMITTING),
        (TaskState.REVIEW, TaskState.CANCELLED),
        (TaskState.SUBMITTING, TaskState.VERIFYING),
        (TaskState.SUBMITTING, TaskState.SUCCEEDED),
        (TaskState.SUBMITTING, TaskState.FAILED),
        (TaskState.VERIFYING, TaskState.SUCCEEDED),
        (TaskState.VERIFYING, TaskState.FAILED),
        (TaskState.FAILED, TaskState.QUEUED),
        (TaskState.FAILED, TaskState.CANCELLED),
    ]
    for src, dst in expected_legal:
        assert can_transition(src, dst) is True
        assert_valid_transition(src, dst)


def test_illegal_transitions_are_rejected() -> None:
    illegal = [
        # Must go through queued, never directly to running
        (TaskState.WAITING_HUMAN, TaskState.RUNNING),
        (TaskState.PAUSED, TaskState.RUNNING),
        (TaskState.REVIEW, TaskState.RUNNING),
        (TaskState.FAILED, TaskState.RUNNING),
        # Cannot bypass review to submit
        (TaskState.QUEUED, TaskState.SUBMITTING),
        (TaskState.RUNNING, TaskState.SUBMITTING),
        # Submitting & verifying cannot be cancelled or directly re-queued
        (TaskState.SUBMITTING, TaskState.CANCELLED),
        (TaskState.SUBMITTING, TaskState.QUEUED),
        (TaskState.VERIFYING, TaskState.CANCELLED),
        (TaskState.VERIFYING, TaskState.SUBMITTING),
        # Terminal states have no exits
        (TaskState.SUCCEEDED, TaskState.QUEUED),
        (TaskState.SUCCEEDED, TaskState.CANCELLED),
        (TaskState.CANCELLED, TaskState.QUEUED),
    ]
    for src, dst in illegal:
        assert can_transition(src, dst) is False
        with pytest.raises(InvalidStateTransitionError):
            assert_valid_transition(src, dst)
    assert len(ALLOWED_TRANSITIONS) == 10
