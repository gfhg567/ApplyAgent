"""Integration tests for S03-02: Transactional task_events and IdempotencyStore."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend.app.domain.exceptions import IdempotencyConflictError
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.idempotency import IdempotencyStore, compute_request_digest
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.redaction import RedactionGuard


def test_transactional_task_events_monotonic_and_zero_canary(tmp_path: Path) -> None:
    """All task lifecycle mutations emit monotonic sanitized task_events in the same SQLite tx."""
    db = SQLiteDatabase(tmp_path / "business.sqlite")
    run_migrations(db)

    red = RedactionGuard()
    red.register_sensitive("id_number", "CANARY-ID-9988776655")
    red.register_sensitive("phone", "13900001234")
    store = TaskStore(db, redaction=red)

    t = store.create_task(
        job_ref="job:ev1",
        profile_fixture_ref="p:1",
        apply_url_ref="url:s",
        allowed_origin="https://careers.example.com",
        form_type="standard",
        application_key="ev-k1",
    )
    t = store.claim_task(t.id, lease_owner="worker-1", expected_revision=t.revision)

    # Action intent + outcome with canary inside evidence must be redacted cleanly
    j = store.record_action_intent(
        task_id=t.id,
        action_key="fill:id_number",
        operation="fill",
        observation_id="obs_1",
        evidence={"note": "value=CANARY-ID-9988776655"},
    )
    store.record_action_outcome(
        j.id,
        status="verified",
        evidence={"phone_note": "13900001234"},
    )

    # Human request + waiting_human + resolve
    req = store.create_or_get_human_request(
        task_id=t.id,
        request_key="missing:available_date",
        kind="missing_field",
        field_key="available_date",
        field_label="可到岗时间 CANARY-ID-9988776655",
    )
    t = store.transition_state(
        t.id, expected_revision=t.revision, target_state=TaskState.WAITING_HUMAN, clear_lease=True
    )
    _, t = store.resolve_human_request(
        task_id=t.id,
        request_id=req.id,
        answer_ref="mem:ans1",
        remember_scope="profile",
        expected_task_revision=t.revision,
    )
    assert t.state == TaskState.QUEUED

    # Re-claim -> review -> approve -> submit intent -> verified_success
    t = store.claim_task(t.id, lease_owner="worker-1", expected_revision=t.revision)
    t = store.transition_state(t.id, expected_revision=t.revision, target_state=TaskState.REVIEW)
    snap = store.create_review_snapshot(
        task_id=t.id,
        target_origin="https://careers.example.com",
        digest="dig-1",
        manifest={"fields": [{"k": "id_number", "v": "CANARY-ID-9988776655"}]},
    )
    store.approve_review_snapshot(
        task_id=t.id,
        review_id=snap.id,
        expected_digest=snap.digest,
        expected_task_revision=t.revision,
    )
    attempt, t = store.consume_review_and_record_submission_intent(
        task_id=t.id,
        expected_task_revision=t.revision,
        review_id=snap.id,
        verified_live_digest=snap.digest,
        lease_owner="worker-1",
    )
    _, t = store.finalize_submission_attempt(
        attempt_id=attempt.id,
        task_id=t.id,
        expected_task_revision=t.revision,
        attempt_status="verified_success",
        target_task_state=TaskState.SUCCEEDED,
        evidence={"receipt": "RCPT-001"},
        receipt_id="RCPT-001",
    )

    events = store.list_events(t.id, after_event_id=0, limit=100)
    types = [e.type for e in events]
    assert types == [
        "task.created",
        "task.state_changed",  # queued -> running
        "action.started",
        "action.verified",
        "human.requested",
        "task.state_changed",  # running -> waiting_human
        "task.state_changed",  # waiting_human -> queued
        "human.resolved",
        "task.state_changed",  # queued -> running
        "task.state_changed",  # running -> review
        "review.ready",
        "submission.intent",
        "task.state_changed",  # review -> submitting
        "submission.verified",
        "task.state_changed",  # submitting -> succeeded
    ]
    # Strictly monotonic event_id & cursor resumption
    ids = [e.event_id for e in events]
    assert ids == sorted(ids) and len(set(ids)) == len(ids)
    assert store.get_latest_event_id(t.id) == ids[-1]

    # Event-time task revision is captured per event and matches the final task revision
    revisions = [e.revision for e in events]
    assert events[0].revision == 0
    assert revisions == sorted(revisions)
    assert events[-1].revision == t.revision

    mid_id = ids[5]
    tail = store.list_events(t.id, after_event_id=mid_id)
    assert [e.event_id for e in tail] == ids[6:]

    # Zero canary leaks across ALL persisted task_events JSON
    dumped = json.dumps([e.payload for e in events], ensure_ascii=False)
    assert "CANARY-ID-9988776655" not in dumped
    assert "13900001234" not in dumped


def test_idempotency_store_replay_conflict_and_expiry(tmp_path: Path) -> None:
    """Same (route, key, digest) replays cached response; mismatched digest raises 409."""
    db = SQLiteDatabase(tmp_path / "business.sqlite")
    run_migrations(db)

    red = RedactionGuard()
    red.register_sensitive("id_number", "CANARY-ID-9988776655")
    idemp = IdempotencyStore(db, redaction=red)

    d1 = compute_request_digest({"apply_url": "https://a.example/job/1", "resume_id": "r1"})
    d2 = compute_request_digest({"apply_url": "https://a.example/job/2", "resume_id": "r1"})
    assert d1 != d2

    assert idemp.lookup(route="POST /api/v1/tasks", request_key="k-001", request_digest=d1) is None

    saved = idemp.save(
        route="POST /api/v1/tasks",
        request_key="k-001",
        request_digest=d1,
        status_code=201,
        response_body={"task_id": "task-abc", "note": "CANARY-ID-9988776655"},
    )
    assert saved.status_code == 201
    assert "CANARY-ID-9988776655" not in json.dumps(saved.response_body)

    # Exact replay succeeds
    hit = idemp.lookup(route="POST /api/v1/tasks", request_key="k-001", request_digest=d1)
    assert hit is not None
    assert hit.response_body["task_id"] == "task-abc"

    # Same key with different payload digest -> 409 IDEMPOTENCY_CONFLICT
    with pytest.raises(IdempotencyConflictError) as exc_info:
        idemp.lookup(route="POST /api/v1/tasks", request_key="k-001", request_digest=d2)
    assert exc_info.value.code == "IDEMPOTENCY_CONFLICT"

    with pytest.raises(IdempotencyConflictError):
        idemp.save(
            route="POST /api/v1/tasks",
            request_key="k-001",
            request_digest=d2,
            status_code=201,
            response_body={"task_id": "task-xyz"},
        )

    # Expired entry is ignored on lookup and replaced on save
    future_iso = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    assert (
        idemp.lookup(
            route="POST /api/v1/tasks",
            request_key="k-001",
            request_digest=d2,
            now_iso=future_iso,
        )
        is None
    )
    assert idemp.purge_expired(now_iso=future_iso) == 1
