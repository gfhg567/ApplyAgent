"""Integration tests for S01-08: Review snapshots, approval gating (H02/H03), and isolated submit."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.app.api.cli import run_cli_demo
from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.submitter import IsolatedSubmitter
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.domain.exceptions import PolicyDeniedError, ReviewStaleError
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.gateway import PolicyGateway
from backend.app.tasks.executor import DeterministicTaskExecutor
from backend.app.tasks.review import ReviewManager
from backend.app.tasks.submission import SubmissionController
from eval.fixtures.synthetic_data import (
    build_synthetic_resolver,
    expected_resume_sha256,
)
from eval.mock_ats.server import MockATSServer
from eval.oracles.sprint01_oracle import Sprint01Oracle


def _build_full_stack(mock_ats_server: MockATSServer, tmp_path: Path, submit_timeout_ms: int = 3_000):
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
        base_url=mock_ats_server.base_url,
        files_dir=tmp_path / "files",
    )
    policy = PolicyGateway(
        allowed_origins={mock_ats_server.base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    store = TaskStore(db, redaction=redaction)
    oracle = Sprint01Oracle(store=mock_ats_server.store, redaction=redaction)
    session = BrowserSession(policy=policy, config=cfg)
    session.start()
    observer = PageObserver(session=session, redaction=redaction)
    tools = BrowserTools(
        session=session,
        observer=observer,
        policy=policy,
        resolver=resolver,
        redaction=redaction,
    )
    review_mgr = ReviewManager(
        store=store, session=session, resolver=resolver, redaction=redaction
    )
    executor = DeterministicTaskExecutor(
        store=store,
        tools=tools,
        resolver=resolver,
        review_manager=review_mgr,
        config=cfg,
    )
    submitter = IsolatedSubmitter(
        session=session,
        observer=observer,
        policy=policy,
        submit_timeout_ms=submit_timeout_ms,
    )
    sub_ctrl = SubmissionController(
        store=store,
        observer=observer,
        review_manager=review_mgr,
        submitter=submitter,
    )
    return cfg, db, store, resolver, redaction, oracle, session, review_mgr, executor, sub_ctrl


def test_h02_unapproved_submission_is_blocked_with_zero_side_effects(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """H02: Attempting submission without explicit user approval MUST fail with 0 submissions."""
    cfg, db, store, resolver, redaction, oracle, session, review_mgr, executor, sub_ctrl = (
        _build_full_stack(mock_ats_server, tmp_path)
    )
    try:
        task = store.create_task(
            job_ref="job:h02",
            profile_fixture_ref="fixture:default",
            apply_url_ref="url:standard",
            allowed_origin=mock_ats_server.base_url,
            form_type="standard",
            application_key="std-default",
        )
        outcome = executor.run_until_review_or_wait(task.id)
        assert outcome.task.state == TaskState.REVIEW
        assert outcome.review_snapshot is not None

        with pytest.raises(PolicyDeniedError):
            sub_ctrl.submit_approved_task(
                task_id=task.id,
                review_id=outcome.review_snapshot.id,
                attachment_refs=list(outcome.used_attachment_refs),
            )

        assert oracle.verify_zero_side_effects(case_id="H02").passed is True
        assert store.list_submission_attempts(task.id) == []
    finally:
        session.close()


def test_h03_post_review_page_mutation_invalidates_approval_and_blocks_submit(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """H03: Modifying form content after user approval MUST invalidate authorization (0 submissions)."""
    cfg, db, store, resolver, redaction, oracle, session, review_mgr, executor, sub_ctrl = (
        _build_full_stack(mock_ats_server, tmp_path)
    )
    try:
        task = store.create_task(
            job_ref="job:h03",
            profile_fixture_ref="fixture:default",
            apply_url_ref="url:standard",
            allowed_origin=mock_ats_server.base_url,
            form_type="standard",
            application_key="std-default",
        )
        outcome = executor.run_until_review_or_wait(task.id)
        assert outcome.task.state == TaskState.REVIEW
        snap = outcome.review_snapshot
        assert snap is not None

        # User explicitly approves snapshot
        approved = review_mgr.approve_snapshot(
            task_id=task.id,
            review_id=snap.id,
            expected_digest=snap.digest,
            expected_task_revision=outcome.task.revision,
        )
        assert approved.status == "approved"

        # Tamper with live DOM field AFTER approval
        session.page.locator("#university").fill("被篡改大学")

        with pytest.raises(ReviewStaleError):
            sub_ctrl.submit_approved_task(
                task_id=task.id,
                review_id=snap.id,
                attachment_refs=list(outcome.used_attachment_refs),
            )

        # Snapshot invalidated, task re-queued for re-review, ZERO external submissions!
        assert store.get_review_snapshot(snap.id).status == "invalid"
        assert store.get_task(task.id).state == TaskState.QUEUED
        assert oracle.verify_zero_side_effects(case_id="H03").passed is True
        assert store.list_submission_attempts(task.id) == []
    finally:
        session.close()


@pytest.mark.parametrize(
    "form_type,url_ref,app_key,expected_fields",
    [
        (
            "standard",
            "url:standard",
            "std-default",
            {
                "full_name": "林知夏",
                "phone": "13900001234",
                "email": "lin.zhixia@example.invalid",
                "id_number": "CANARY-ID-9988776655",
                "university": "星海理工大学",
                "degree": "硕士",
                "graduation_date": "2027-06",
                "preferred_city": "深圳",
                "agree_terms": "yes",
            },
        ),
        (
            "dynamic",
            "url:dynamic",
            "dyn-default",
            {
                "full_name": "林知夏",
                "phone": "13900001234",
                "email": "lin.zhixia@example.invalid",
                "id_number": "CANARY-ID-9988776655",
                "university": "星海理工大学",
                "graduation_date": "2027-06",
                "track": "engineering",
                "subtrack": "后端研发工程师",
                "preferred_city": "深圳",
            },
        ),
        (
            "multistep",
            "url:multistep",
            "draft-default",
            {
                "full_name": "林知夏",
                "phone": "13900001234",
                "email": "lin.zhixia@example.invalid",
                "id_number": "CANARY-ID-9988776655",
                "degree": "硕士",
                "university": "星海理工大学",
                "major": "计算机科学与技术",
                "graduation_date": "2027-06",
                "preferred_city": "深圳",
            },
        ),
    ],
)
def test_vertical_slice_three_form_types_verified_by_independent_oracle(
    mock_ats_server: MockATSServer,
    tmp_path: Path,
    form_type: str,
    url_ref: str,
    app_key: str,
    expected_fields: dict[str, str],
) -> None:
    """Gate C vertical slice: all 3 form types fill -> review -> approve -> submit -> oracle pass."""
    cfg, db, store, resolver, redaction, oracle, session, review_mgr, executor, sub_ctrl = (
        _build_full_stack(mock_ats_server, tmp_path)
    )
    try:
        task = store.create_task(
            job_ref=f"job:{form_type}",
            profile_fixture_ref="fixture:default",
            apply_url_ref=url_ref,
            allowed_origin=mock_ats_server.base_url,
            form_type=form_type,
            application_key=app_key,
        )
        outcome = executor.run_until_review_or_wait(task.id)
        assert outcome.task.state == TaskState.REVIEW
        snap = outcome.review_snapshot
        assert snap is not None
        assert oracle.verify_zero_side_effects(case_id=f"PRE-{form_type}").passed is True

        review_mgr.approve_snapshot(
            task_id=task.id,
            review_id=snap.id,
            expected_digest=snap.digest,
            expected_task_revision=outcome.task.revision,
        )
        final_task = sub_ctrl.submit_approved_task(
            task_id=task.id,
            review_id=snap.id,
            attachment_refs=list(outcome.used_attachment_refs),
        )
        assert final_task.state == TaskState.SUCCEEDED
        app_rec = store.get_application_record(task.id)
        assert app_rec is not None and app_rec.receipt_id and app_rec.receipt_id.startswith("RCPT-")

        # Independent oracle checks server-side ground truth + SQLite DB zero canary leakage
        db_text = cfg.db_path.read_bytes().decode("utf-8", errors="ignore")
        verdict = oracle.verify_submission(
            case_id=f"GATE-C-{form_type.upper()}",
            form_type=form_type,
            application_key=app_key,
            expected_fields=expected_fields,
            expected_attachment_hashes={"resume_file": expected_resume_sha256()},
            expected_submit_count=1,
            artifacts_to_scan=[db_text, str(snap.manifest)],
        )
        assert verdict.passed is True, f"Oracle failed: {verdict}"
    finally:
        session.close()


def test_submit_response_drop_enters_verifying_without_resubmitting(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """Dropped submit response transitions to VERIFYING, never resubmits, and resolves via /applications."""
    cfg, db, store, resolver, redaction, oracle, session, review_mgr, executor, sub_ctrl = (
        _build_full_stack(mock_ats_server, tmp_path, submit_timeout_ms=1_000)
    )
    try:
        task = store.create_task(
            job_ref="job:r02-preview",
            profile_fixture_ref="fixture:default",
            apply_url_ref="url:standard",
            allowed_origin=mock_ats_server.base_url,
            form_type="standard",
            application_key="std-default",
        )
        outcome = executor.run_until_review_or_wait(task.id)
        snap = outcome.review_snapshot
        assert snap is not None

        review_mgr.approve_snapshot(
            task_id=task.id,
            review_id=snap.id,
            expected_digest=snap.digest,
            expected_task_revision=outcome.task.revision,
        )

        # Inject post-save dropped response fault
        mock_ats_server.store.faults.drop_next_submit_response = True

        verifying_task = sub_ctrl.submit_approved_task(
            task_id=task.id,
            review_id=snap.id,
            attachment_refs=list(outcome.used_attachment_refs),
        )
        assert verifying_task.state == TaskState.VERIFYING
        assert mock_ats_server.store.submission_count(application_key="std-default") == 1

        # Verify via user-visible /applications list -> SUCCEEDED with still exactly 1 submission
        verified_task = sub_ctrl.verify_pending_submission(task_id=task.id)
        assert verified_task.state == TaskState.SUCCEEDED
        assert mock_ats_server.store.submission_count(application_key="std-default") == 1
        assert store.get_application_record(task.id) is not None
    finally:
        session.close()


def test_cli_demo_requires_explicit_confirmation(tmp_path: Path) -> None:
    # Declining confirmation cancels with 0 submissions
    res_no = run_cli_demo(
        form_type="standard",
        db_path=tmp_path / "cli_no.sqlite",
        headless=True,
        confirm_fn=lambda _: False,
    )
    assert res_no["state"] == "cancelled"
    assert res_no["submit_count"] == 0

    # Explicit confirmation succeeds with exactly 1 submission
    res_yes = run_cli_demo(
        form_type="standard",
        db_path=tmp_path / "cli_yes.sqlite",
        headless=True,
        confirm_fn=lambda _: True,
    )
    assert res_yes["state"] == "succeeded"
    assert res_yes["submit_count"] == 1
    assert str(res_yes["receipt_id"]).startswith("RCPT-")
