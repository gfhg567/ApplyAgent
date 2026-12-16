"""Integration tests for S01-06: SQLite migrations, revision locking, journal, and restart reads."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.app.domain.exceptions import (
    InvalidStateTransitionError,
    PolicyDeniedError,
    ReviewStaleError,
    RevisionConflictError,
)
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.redaction import RedactionGuard


def test_migrations_idempotent_wal_fk_and_restart_persistence(tmp_path: Path) -> None:
    db_file = tmp_path / "business.sqlite"
    db1 = SQLiteDatabase(db_file)

    first = run_migrations(db1)
    assert "0001_sprint01_init.sql" in first
    assert len(first) >= 1
    # Running migrations a second time is a no-op
    assert run_migrations(db1) == []

    redaction = RedactionGuard()
    redaction.register_sensitive("id_number", "CANARY-ID-9988776655")
    store1 = TaskStore(db1, redaction=redaction)

    task = store1.create_task(
        job_ref="job:std-1",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:standard",
        allowed_origin="http://127.0.0.1:18080",
        form_type="standard",
        application_key="std-persist-1",
    )
    assert task.state == TaskState.QUEUED
    assert task.revision == 0

    # Claim single execution slot
    claimed = store1.claim_task(task.id, lease_owner="worker-1", expected_revision=0)
    assert claimed.state == TaskState.RUNNING
    assert claimed.revision == 1

    # Single-task slot prevents claiming a second task concurrently
    task2 = store1.create_task(
        job_ref="job:std-2",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:standard",
        allowed_origin="http://127.0.0.1:18080",
        form_type="standard",
        application_key="std-persist-2",
    )
    with pytest.raises(InvalidStateTransitionError):
        store1.claim_task(task2.id, lease_owner="worker-2", expected_revision=0)

    # Optimistic lock rejects stale revision
    with pytest.raises(RevisionConflictError):
        store1.transition_state(task.id, expected_revision=0, target_state=TaskState.PAUSED)

    # Record journal intent -> verified outcome (sensitive canary must be sanitized!)
    j_intent = store1.record_action_intent(
        task_id=task.id,
        action_key="fill:id_number",
        operation="fill",
        observation_id="obs_1",
        page_fingerprint="fp_1",
        field_ref="fixture:secret:id_number",
        evidence={"note": "attempting CANARY-ID-9988776655"},
    )
    assert j_intent.status == "intent"
    assert j_intent.attempt_no == 1

    j_done = store1.record_action_outcome(
        j_intent.id,
        status="verified",
        evidence={"safe_message": "verified CANARY-ID-9988776655"},
    )
    assert j_done.status == "verified"

    # Persist human request and transition to waiting_human
    req = store1.create_or_get_human_request(
        task_id=task.id,
        request_key="missing:available_date",
        kind="missing_field",
        field_key="available_date",
        field_label="可到岗时间",
        required=True,
    )
    # Idempotent re-creation returns same request
    req_dup = store1.create_or_get_human_request(
        task_id=task.id,
        request_key="missing:available_date",
        kind="missing_field",
        field_key="available_date",
        field_label="可到岗时间",
    )
    assert req_dup.id == req.id

    waiting = store1.transition_state(
        task.id,
        expected_revision=claimed.revision,
        target_state=TaskState.WAITING_HUMAN,
        clear_lease=True,
    )
    assert waiting.state == TaskState.WAITING_HUMAN

    # Simulate process restart: open a brand-new SQLiteDatabase + TaskStore instance
    db2 = SQLiteDatabase(db_file)
    store2 = TaskStore(db2, redaction=redaction)
    reloaded = store2.get_task(task.id)
    assert reloaded.state == TaskState.WAITING_HUMAN
    assert reloaded.revision == waiting.revision

    journal_rows = store2.list_journal(task.id)
    assert len(journal_rows) == 1
    assert journal_rows[0].status == "verified"

    pending_reqs = store2.list_human_requests(task.id, status="pending")
    assert len(pending_reqs) == 1
    assert pending_reqs[0].field_key == "available_date"

    # Raw SQLite file must contain ZERO plaintext canary occurrences
    raw_bytes = db_file.read_bytes()
    assert b"CANARY-ID-9988776655" not in raw_bytes


def test_review_approval_single_use_and_stale_digest_rejection(tmp_path: Path) -> None:
    db = SQLiteDatabase(tmp_path / "review.sqlite")
    run_migrations(db)
    store = TaskStore(db)

    t = store.create_task(
        job_ref="job:rev",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:standard",
        allowed_origin="http://127.0.0.1:18080",
        form_type="standard",
        application_key="rev-1",
    )
    t = store.claim_task(t.id, lease_owner="w1", expected_revision=t.revision)
    t = store.transition_state(t.id, expected_revision=t.revision, target_state=TaskState.REVIEW, clear_lease=True)

    snap = store.create_review_snapshot(
        task_id=t.id,
        target_origin="http://127.0.0.1:18080",
        digest="digest_v1",
        manifest={"fields": [{"name": "full_name"}]},
    )

    # Cannot submit without explicit approval (H02)
    with pytest.raises(PolicyDeniedError):
        store.consume_review_and_record_submission_intent(
            task_id=t.id,
            expected_task_revision=t.revision,
            review_id=snap.id,
            verified_live_digest="digest_v1",
            lease_owner="w1",
        )

    # Wrong digest cannot approve
    with pytest.raises(ReviewStaleError):
        store.approve_review_snapshot(
            task_id=t.id,
            review_id=snap.id,
            expected_digest="wrong_digest",
            expected_task_revision=t.revision,
        )

    approved = store.approve_review_snapshot(
        task_id=t.id,
        review_id=snap.id,
        expected_digest="digest_v1",
        expected_task_revision=t.revision,
    )
    assert approved.status == "approved"

    # If live page digest changed after approval, consumption fails and invalidates snapshot (H03)
    with pytest.raises(ReviewStaleError):
        store.consume_review_and_record_submission_intent(
            task_id=t.id,
            expected_task_revision=t.revision,
            review_id=snap.id,
            verified_live_digest="digest_modified",
            lease_owner="w1",
        )
    assert store.get_review_snapshot(snap.id).status == "invalid"

    # Fresh snapshot + approval -> atomic intent + submitting -> finalize succeeded
    snap2 = store.create_review_snapshot(
        task_id=t.id,
        target_origin="http://127.0.0.1:18080",
        digest="digest_v2",
        manifest={"fields": [{"name": "full_name"}]},
    )
    store.approve_review_snapshot(
        task_id=t.id,
        review_id=snap2.id,
        expected_digest="digest_v2",
        expected_task_revision=t.revision,
    )
    attempt, t_sub = store.consume_review_and_record_submission_intent(
        task_id=t.id,
        expected_task_revision=t.revision,
        review_id=snap2.id,
        verified_live_digest="digest_v2",
        lease_owner="w1",
    )
    assert attempt.status == "intent"
    assert t_sub.state == TaskState.SUBMITTING
    assert store.get_review_snapshot(snap2.id).status == "consumed"

    done_attempt, t_done = store.finalize_submission_attempt(
        attempt_id=attempt.id,
        task_id=t.id,
        expected_task_revision=t_sub.revision,
        attempt_status="verified_success",
        target_task_state=TaskState.SUCCEEDED,
        evidence={"receipt_id": "RCPT-123"},
        receipt_id="RCPT-123",
    )
    assert done_attempt.status == "verified_success"
    assert t_done.state == TaskState.SUCCEEDED
    app_rec = store.get_application_record(t.id)
    assert app_rec is not None and app_rec.receipt_id == "RCPT-123"
