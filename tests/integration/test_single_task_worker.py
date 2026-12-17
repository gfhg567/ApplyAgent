"""Integration tests for S03-03: Thread-isolated task worker & pool slot limits (ADR-007)."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from backend.app.config import AppConfig
from backend.app.domain.exceptions import (
    InvalidStateTransitionError,
    RevisionConflictError,
)
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.checkpoints import LangGraphCheckpointManager
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.tasks.worker import TaskPoolWorker
from eval.fixtures.synthetic_data import build_synthetic_resolver, expected_resume_sha256
from eval.mock_ats.server import MockATSServer
from eval.oracles.sprint01_oracle import Sprint01Oracle


def test_worker_concurrent_start_only_one_claims_and_runs_isolated_thread(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """With a 1-slot pool, concurrent starts claim once and extra starts wait in queue."""
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
        max_concurrent_tasks=1,
    )
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url=mock_ats_server.base_url, files_dir=tmp_path / "files"
    )
    store = TaskStore(db, redaction=redaction)
    oracle = Sprint01Oracle(store=mock_ats_server.store, redaction=redaction)

    t1 = store.create_task(
        job_ref="job:w1",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:standard",
        allowed_origin=mock_ats_server.base_url,
        form_type="standard",
        application_key="std-default",
    )
    t2 = store.create_task(
        job_ref="job:w2",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:standard",
        allowed_origin=mock_ats_server.base_url,
        form_type="standard",
        application_key="std-w2",
    )

    caller_tid = threading.get_ident()
    action_thread_ids: set[int] = set()

    def _hook(_ev: str, _pl: dict[str, object]) -> None:
        action_thread_ids.add(threading.get_ident())

    with LangGraphCheckpointManager(cfg.checkpoints_db_path) as cp_mgr:
        with TaskPoolWorker(
            store=store,
            resolver=resolver,
            redaction=redaction,
            config=cfg,
            checkpoint_manager=cp_mgr,
            allow_explicit_loopback=True,
            on_action_hook=_hook,
        ) as worker:
            # 1. Race 6 threads calling request_start on the exact same task_id simultaneously!
            barrier = threading.Barrier(6)

            def _try_start() -> str:
                barrier.wait()
                try:
                    worker.request_start(t1.id, expected_revision=0)
                    return "claimed"
                except (RevisionConflictError, InvalidStateTransitionError):
                    return "conflict"

            with ThreadPoolExecutor(max_workers=6) as pool:
                outcomes = list(pool.map(lambda _: _try_start(), range(6)))

            assert outcomes.count("claimed") == 1
            assert outcomes.count("conflict") == 5

            # While t1 holds the single execution slot, t2 is queued instead of running.
            queued_t2 = worker.request_start(t2.id, expected_revision=0)
            assert queued_t2.state == TaskState.QUEUED
            assert worker.is_waiting_for_slot(t2.id) is True
            with pytest.raises(InvalidStateTransitionError):
                worker.request_start(t2.id, expected_revision=0)

            assert worker.wait_until_idle(timeout_s=30.0) is True
            assert worker.worker_thread_id is not None
            assert worker.worker_thread_id != caller_tid
            assert caller_tid not in action_thread_ids
            assert action_thread_ids

            # Task 1 reached REVIEW; queued task 2 automatically ran once the slot was released.
            t1_rev = store.get_task(t1.id)
            assert t1_rev.state == TaskState.REVIEW
            snap = store.get_latest_review(t1.id)
            assert snap is not None
            assert store.get_task(t2.id).state == TaskState.REVIEW
            assert worker.pending_task_count == 0

            # Approve & submit via worker thread
            worker.request_approve_and_submit(
                t1.id,
                review_id=snap.id,
                expected_digest=snap.digest,
                expected_revision=t1_rev.revision,
            )
            assert worker.wait_until_idle(timeout_s=20.0) is True

            t1_done = store.get_task(t1.id)
            assert t1_done.state == TaskState.SUCCEEDED

            events = store.list_events(t1.id)
            ev_types = [e.type for e in events]
            assert "task.created" in ev_types
            assert "review.ready" in ev_types
            assert "submission.intent" in ev_types
            assert "submission.verified" in ev_types

    verdict = oracle.verify_submission(
        case_id="WRK-01",
        form_type="standard",
        application_key="std-default",
        expected_fields={"full_name": "林知夏", "university": "星海理工大学"},
        expected_attachment_hashes={"resume_file": expected_resume_sha256()},
        expected_submit_count=1,
    )
    assert verdict.passed is True


def test_worker_pause_resume_cancel_and_forbid_cancel_while_submitting(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """Worker honors pause/resume/cancel at safe boundaries and rejects cancel in submitting/verifying."""
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
    )
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url=mock_ats_server.base_url, files_dir=tmp_path / "files"
    )
    store = TaskStore(db, redaction=redaction)

    t = store.create_task(
        job_ref="job:pause",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:multistep",
        allowed_origin=mock_ats_server.base_url,
        form_type="multistep",
        application_key="draft-default",
    )

    paused_once = threading.Event()

    def _pause_on_first_action(ev: str, _pl: dict[str, object]) -> None:
        if ev == "after_fill_confirmed" and not paused_once.is_set():
            paused_once.set()
            fresh = store.get_task(t.id)
            if fresh.state == TaskState.RUNNING:
                store.set_control_request(
                    t.id, expected_revision=fresh.revision, control_request="pause"
                )

    with TaskPoolWorker(
        store=store,
        resolver=resolver,
        redaction=redaction,
        config=cfg,
        allow_explicit_loopback=True,
        on_action_hook=_pause_on_first_action,
    ) as worker:
        worker.request_start(t.id, expected_revision=0)
        assert worker.wait_until_idle(timeout_s=20.0) is True

        t_paused = store.get_task(t.id)
        assert t_paused.state == TaskState.PAUSED
        assert mock_ats_server.store.submission_count() == 0

        # Resume paused -> queued, then cancel cleanly
        t_queued = worker.request_resume(t.id, expected_revision=t_paused.revision)
        assert t_queued.state == TaskState.QUEUED
        t_cancelled = worker.request_cancel(t.id, expected_revision=t_queued.revision)
        assert t_cancelled.state == TaskState.CANCELLED

        # Verify cancelling a submitting/verifying task is strictly rejected (07_DB §6)
        t_sub = store.create_task(
            job_ref="job:sub",
            profile_fixture_ref="fixture:default",
            apply_url_ref="url:standard",
            allowed_origin=mock_ats_server.base_url,
            form_type="standard",
            application_key="std-sub",
        )
        t_sub = store.transition_state(t_sub.id, expected_revision=t_sub.revision, target_state=TaskState.RUNNING)
        t_sub = store.transition_state(t_sub.id, expected_revision=t_sub.revision, target_state=TaskState.REVIEW)
        snap = store.create_review_snapshot(
            task_id=t_sub.id,
            target_origin=mock_ats_server.base_url,
            digest="d-sub",
            manifest={"fields": []},
        )
        store.approve_review_snapshot(
            task_id=t_sub.id,
            review_id=snap.id,
            expected_digest=snap.digest,
            expected_task_revision=t_sub.revision,
        )
        attempt, t_sub = store.consume_review_and_record_submission_intent(
            task_id=t_sub.id,
            expected_task_revision=t_sub.revision,
            review_id=snap.id,
            verified_live_digest=snap.digest,
            lease_owner=worker.worker_id,
        )
        assert t_sub.state == TaskState.SUBMITTING
        with pytest.raises(InvalidStateTransitionError):
            worker.request_cancel(t_sub.id, expected_revision=t_sub.revision)
        with pytest.raises(InvalidStateTransitionError):
            worker.request_pause(t_sub.id, expected_revision=t_sub.revision)

        _, t_ver = store.finalize_submission_attempt(
            attempt_id=attempt.id,
            task_id=t_sub.id,
            expected_task_revision=t_sub.revision,
            attempt_status="unknown",
            target_task_state=TaskState.VERIFYING,
            evidence={"reason": "timeout"},
        )
        with pytest.raises(InvalidStateTransitionError):
            worker.request_cancel(t_ver.id, expected_revision=t_ver.revision)
