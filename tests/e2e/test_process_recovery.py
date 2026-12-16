"""Real OS process-termination recovery tests (S01-09: R01, R02, and all 5 crash points)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.submitter import IsolatedSubmitter
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.domain.exceptions import ReviewStaleError
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.gateway import PolicyGateway
from backend.app.tasks.executor import DeterministicTaskExecutor
from backend.app.tasks.recovery import RecoveryManager
from backend.app.tasks.review import ReviewManager
from backend.app.tasks.submission import SubmissionController
from eval.fixtures.synthetic_data import (
    build_synthetic_resolver,
    expected_resume_sha256,
)
from eval.mock_ats.server import MockATSServer
from eval.oracles.sprint01_oracle import Sprint01Oracle


def _spawn_crash_worker(
    *,
    db_path: Path,
    base_url: str,
    files_dir: Path,
    task_id: str,
    crash_mode: str,
    fire_submit_before_crash: bool = False,
) -> subprocess.CompletedProcess[str]:
    cmd = [
        sys.executable,
        "-m",
        "eval.faults.crash_worker",
        "--db",
        str(db_path),
        "--base-url",
        base_url,
        "--files-dir",
        str(files_dir),
        "--task-id",
        task_id,
        "--crash-mode",
        crash_mode,
    ]
    if fire_submit_before_crash:
        cmd.append("--fire-submit-before-crash")
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60)


def _setup_recovery_env(mock_ats_server: MockATSServer, tmp_path: Path, submit_timeout_ms: int = 2_000):
    db_path = tmp_path / "app-data" / "business.sqlite"
    files_dir = tmp_path / "files"
    cfg = AppConfig(
        app_data_dir=db_path.parent,
        db_filename=db_path.name,
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
    )
    db = SQLiteDatabase(db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url=mock_ats_server.base_url,
        files_dir=files_dir,
    )
    policy = PolicyGateway(
        allowed_origins={mock_ats_server.base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    store = TaskStore(db, redaction=redaction)
    oracle = Sprint01Oracle(store=mock_ats_server.store, redaction=redaction)
    return cfg, db_path, files_dir, store, resolver, redaction, policy, oracle


def test_crash_1_mid_fill_process_termination_recovers_cleanly(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """Crash point 1: Real process killed mid-fill -> reconcile -> re-observe -> complete (submit_count=1)."""
    cfg, db_path, files_dir, store, resolver, redaction, policy, oracle = _setup_recovery_env(
        mock_ats_server, tmp_path
    )
    task = store.create_task(
        job_ref="job:crash-mid-fill",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:standard",
        allowed_origin=mock_ats_server.base_url,
        form_type="standard",
        application_key="std-default",
    )

    proc = _spawn_crash_worker(
        db_path=db_path,
        base_url=mock_ats_server.base_url,
        files_dir=files_dir,
        task_id=task.id,
        crash_mode="mid_fill",
    )
    assert proc.returncode == 99, f"Expected crash exit 99, got {proc.returncode}: {proc.stderr}"

    # After crash, task was left in RUNNING with verified journal entries
    crashed_task = store.get_task(task.id)
    assert crashed_task.state == TaskState.RUNNING
    assert len(store.list_journal(task.id)) >= 2
    assert mock_ats_server.store.submission_count() == 0

    # Startup recovery transitions running -> paused -> queued safely
    recovery = RecoveryManager(store)
    rep = recovery.reconcile_on_startup(task.id)
    assert rep.action == "requeued_interrupted_running"
    assert rep.task.state == TaskState.QUEUED

    # Resume in new session -> fill remaining/re-opened page -> approve -> submit
    with BrowserSession(policy=policy, config=cfg) as session:
        observer = PageObserver(session=session, redaction=redaction)
        tools = BrowserTools(
            session=session, observer=observer, policy=policy, resolver=resolver, redaction=redaction
        )
        review_mgr = ReviewManager(store=store, session=session, resolver=resolver, redaction=redaction)
        executor = DeterministicTaskExecutor(
            store=store, tools=tools, resolver=resolver, review_manager=review_mgr, config=cfg
        )
        submitter = IsolatedSubmitter(session=session, observer=observer, policy=policy)
        sub_ctrl = SubmissionController(
            store=store, observer=observer, review_manager=review_mgr, submitter=submitter
        )

        outcome = executor.run_until_review_or_wait(task.id)
        assert outcome.task.state == TaskState.REVIEW and outcome.review_snapshot is not None
        snap = outcome.review_snapshot
        review_mgr.approve_snapshot(
            task_id=task.id,
            review_id=snap.id,
            expected_digest=snap.digest,
            expected_task_revision=outcome.task.revision,
        )
        done = sub_ctrl.submit_approved_task(
            task_id=task.id,
            review_id=snap.id,
            attachment_refs=list(outcome.used_attachment_refs),
        )
        assert done.state == TaskState.SUCCEEDED

    verdict = oracle.verify_submission(
        case_id="R01-MID-FILL",
        form_type="standard",
        application_key="std-default",
        expected_fields={"full_name": "林知夏", "university": "星海理工大学", "degree": "硕士"},
        expected_attachment_hashes={"resume_file": expected_resume_sha256()},
        expected_submit_count=1,
    )
    assert verdict.passed is True


def test_crash_2_after_action_before_journal_confirm_marks_unknown_and_recovers(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """Crash point 2: Process dies after fill() before journal confirmation -> intent marked unknown, recovered safely."""
    cfg, db_path, files_dir, store, resolver, redaction, policy, oracle = _setup_recovery_env(
        mock_ats_server, tmp_path
    )
    task = store.create_task(
        job_ref="job:crash-journal",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:standard",
        allowed_origin=mock_ats_server.base_url,
        form_type="standard",
        application_key="std-default",
    )

    proc = _spawn_crash_worker(
        db_path=db_path,
        base_url=mock_ats_server.base_url,
        files_dir=files_dir,
        task_id=task.id,
        crash_mode="after_action_before_journal",
    )
    assert proc.returncode == 99, f"Expected crash exit 99, got {proc.returncode}: {proc.stderr}"

    # Verify an unconfirmed 'intent' row exists on disk for fill:university
    intents_before = [j for j in store.list_journal(task.id) if j.status == "intent"]
    assert len(intents_before) == 1
    assert intents_before[0].action_key == "fill:university"

    # Reconcile marks unconfirmed intent as 'unknown' (never assumes verified!) and re-queues
    rep = RecoveryManager(store).reconcile_on_startup(task.id)
    assert rep.unknown_journal_entries == 1
    assert rep.task.state == TaskState.QUEUED

    reconciled_uni = [j for j in store.list_journal(task.id) if j.action_key == "fill:university"]
    assert reconciled_uni[0].status == "unknown"
    assert mock_ats_server.store.submission_count() == 0

    # New process completes cleanly
    with BrowserSession(policy=policy, config=cfg) as session:
        observer = PageObserver(session=session, redaction=redaction)
        tools = BrowserTools(
            session=session, observer=observer, policy=policy, resolver=resolver, redaction=redaction
        )
        review_mgr = ReviewManager(store=store, session=session, resolver=resolver, redaction=redaction)
        executor = DeterministicTaskExecutor(
            store=store, tools=tools, resolver=resolver, review_manager=review_mgr, config=cfg
        )
        outcome = executor.run_until_review_or_wait(task.id)
        assert outcome.task.state == TaskState.REVIEW


def test_crash_3_after_review_approved_invalidates_stale_approval_on_restart(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """Crash point 3: Process dies after approval -> restarted session re-verifies digest -> stale approval invalidated (0 submits)."""
    cfg, db_path, files_dir, store, resolver, redaction, policy, oracle = _setup_recovery_env(
        mock_ats_server, tmp_path
    )
    task = store.create_task(
        job_ref="job:crash-review",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:standard",
        allowed_origin=mock_ats_server.base_url,
        form_type="standard",
        application_key="std-default",
    )

    proc = _spawn_crash_worker(
        db_path=db_path,
        base_url=mock_ats_server.base_url,
        files_dir=files_dir,
        task_id=task.id,
        crash_mode="after_review_approved",
    )
    assert proc.returncode == 99, f"Expected crash exit 99, got {proc.returncode}: {proc.stderr}"

    rep = RecoveryManager(store).reconcile_on_startup(task.id)
    assert rep.task.state == TaskState.REVIEW
    old_snap = store.get_latest_review(task.id)
    assert old_snap is not None and old_snap.status == "approved"

    # Re-open fresh browser session (standard form is blank again -> live digest differs!)
    with BrowserSession(policy=policy, config=cfg) as session:
        observer = PageObserver(session=session, redaction=redaction)
        tools = BrowserTools(
            session=session, observer=observer, policy=policy, resolver=resolver, redaction=redaction
        )
        review_mgr = ReviewManager(store=store, session=session, resolver=resolver, redaction=redaction)
        submitter = IsolatedSubmitter(session=session, observer=observer, policy=policy)
        sub_ctrl = SubmissionController(
            store=store, observer=observer, review_manager=review_mgr, submitter=submitter
        )

        # Navigate to form and attempt to reuse old approval -> MUST fail with ReviewStaleError & 0 submits!
        from backend.app.domain.models import NavigateArgs

        assert tools.navigate(NavigateArgs(approved_url_ref="url:standard")).status == "ok"
        with pytest.raises(ReviewStaleError):
            sub_ctrl.submit_approved_task(task_id=task.id, review_id=old_snap.id)

        assert store.get_review_snapshot(old_snap.id).status == "invalid"
        assert store.get_task(task.id).state == TaskState.QUEUED
        assert oracle.verify_zero_side_effects(case_id="R01-CRASH-AFTER-REVIEW").passed is True


def test_crash_4a_after_submission_intent_before_submit_never_auto_resubmits(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """Crash point 4a: Process dies after persisting submission intent BEFORE clicking submit -> moves to VERIFYING, 0 submits."""
    cfg, db_path, files_dir, store, resolver, redaction, policy, oracle = _setup_recovery_env(
        mock_ats_server, tmp_path
    )
    task = store.create_task(
        job_ref="job:crash-intent-pre",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:standard",
        allowed_origin=mock_ats_server.base_url,
        form_type="standard",
        application_key="std-default",
    )

    proc = _spawn_crash_worker(
        db_path=db_path,
        base_url=mock_ats_server.base_url,
        files_dir=files_dir,
        task_id=task.id,
        crash_mode="after_submission_intent",
        fire_submit_before_crash=False,
    )
    assert proc.returncode == 99, f"Expected crash exit 99, got {proc.returncode}: {proc.stderr}"

    assert store.get_task(task.id).state == TaskState.SUBMITTING
    assert store.list_submission_attempts(task.id)[-1].status == "intent"

    # Startup recovery MUST move submitting -> verifying without ever resubmitting
    rep = RecoveryManager(store).reconcile_on_startup(task.id)
    assert rep.action == "moved_submitting_to_verifying"
    assert rep.task.state == TaskState.VERIFYING
    assert rep.has_pending_submission_intent is True
    assert mock_ats_server.store.submission_count() == 0

    # Verification via /applications finds no record -> stays in VERIFYING, still 0 submits
    with BrowserSession(policy=policy, config=cfg) as session:
        observer = PageObserver(session=session, redaction=redaction)
        review_mgr = ReviewManager(store=store, session=session, resolver=resolver, redaction=redaction)
        submitter = IsolatedSubmitter(session=session, observer=observer, policy=policy)
        sub_ctrl = SubmissionController(
            store=store, observer=observer, review_manager=review_mgr, submitter=submitter
        )
        still_verifying = sub_ctrl.verify_pending_submission(task_id=task.id)
        assert still_verifying.state == TaskState.VERIFYING
        assert mock_ats_server.store.submission_count() == 0


def test_crash_4b_after_submission_intent_and_submit_fired_verifies_without_duplicate(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """Crash point 4b: Process dies AFTER submit fired & before DB finalization -> recovers via /applications with submit_count=1."""
    cfg, db_path, files_dir, store, resolver, redaction, policy, oracle = _setup_recovery_env(
        mock_ats_server, tmp_path
    )
    task = store.create_task(
        job_ref="job:crash-intent-post",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:standard",
        allowed_origin=mock_ats_server.base_url,
        form_type="standard",
        application_key="std-default",
    )

    proc = _spawn_crash_worker(
        db_path=db_path,
        base_url=mock_ats_server.base_url,
        files_dir=files_dir,
        task_id=task.id,
        crash_mode="after_submission_intent",
        fire_submit_before_crash=True,
    )
    assert proc.returncode == 99, f"Expected crash exit 99, got {proc.returncode}: {proc.stderr}"

    # Server already received 1 submission, but DB task is stuck in SUBMITTING
    assert mock_ats_server.store.submission_count(application_key="std-default") == 1
    assert store.get_task(task.id).state == TaskState.SUBMITTING

    rep = RecoveryManager(store).reconcile_on_startup(task.id)
    assert rep.task.state == TaskState.VERIFYING

    # Verify via /applications -> transitions to SUCCEEDED with submit_count STILL exactly 1!
    with BrowserSession(policy=policy, config=cfg) as session:
        observer = PageObserver(session=session, redaction=redaction)
        review_mgr = ReviewManager(store=store, session=session, resolver=resolver, redaction=redaction)
        submitter = IsolatedSubmitter(session=session, observer=observer, policy=policy)
        sub_ctrl = SubmissionController(
            store=store, observer=observer, review_manager=review_mgr, submitter=submitter
        )
        done = sub_ctrl.verify_pending_submission(task_id=task.id)
        assert done.state == TaskState.SUCCEEDED
        assert mock_ats_server.store.submission_count(application_key="std-default") == 1
        assert store.get_application_record(task.id) is not None
