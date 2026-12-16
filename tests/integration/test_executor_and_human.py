"""Integration tests for S01-07: DeterministicTaskExecutor and waiting_human (H01, B02)."""

from __future__ import annotations

from pathlib import Path

from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.gateway import PolicyGateway
from backend.app.tasks.executor import DeterministicTaskExecutor
from backend.app.tasks.review import ReviewManager
from eval.fixtures.synthetic_data import build_synthetic_resolver
from eval.mock_ats.server import MockATSServer
from eval.oracles.sprint01_oracle import Sprint01Oracle


def _make_gate_c_stack(mock_ats_server: MockATSServer, tmp_path: Path):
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
    return cfg, db, store, resolver, redaction, policy, oracle, session, observer, tools, review_mgr, executor


def test_h01_missing_required_field_enters_waiting_human_and_resumes_after_answer(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """H01: Missing required field must enter waiting_human without guessing, then continue after confirmation."""
    (
        cfg,
        db,
        store,
        resolver,
        redaction,
        policy,
        oracle,
        session,
        observer,
        tools,
        review_mgr,
        executor,
    ) = _make_gate_c_stack(mock_ats_server, tmp_path)

    try:
        # Register multistep URL requiring 'available_date' (absent from synthetic profile)
        ms_url = f"{mock_ats_server.base_url}/forms/multistep?step=1&draft_id=h01-draft&require_available_date=1"
        resolver.register_url("url:multistep_h01", ms_url)

        task = store.create_task(
            job_ref="job:ms-h01",
            profile_fixture_ref="fixture:default",
            apply_url_ref="url:multistep_h01",
            allowed_origin=mock_ats_server.base_url,
            form_type="multistep",
            application_key="h01-draft",
        )

        outcome1 = executor.run_until_review_or_wait(task.id)
        assert outcome1.task.state == TaskState.WAITING_HUMAN
        assert outcome1.pending_request_id is not None
        assert outcome1.review_snapshot is None

        # Verify persisted human request & zero submissions
        pending = store.list_human_requests(task.id, status="pending")
        assert len(pending) == 1
        assert pending[0].field_key == "available_date"
        assert pending[0].required is True
        assert oracle.verify_zero_side_effects(case_id="H01-BEFORE-ANSWER").passed is True

        # User confirms missing info -> task moves waiting_human -> queued
        queued_task = executor.provide_human_answer(
            task_id=task.id,
            request_id=pending[0].id,
            field_key="available_date",
            answer_value="2027-03-01",
            expected_task_revision=outcome1.task.revision,
            remember_scope="task_only",
        )
        assert queued_task.state == TaskState.QUEUED

        # Resume on current page (step 2) without resetting back to step 1
        outcome2 = executor.run_until_review_or_wait(task.id, navigate_on_start=False)
        assert outcome2.task.state == TaskState.REVIEW
        assert outcome2.review_snapshot is not None

        # Verify server-side draft received the confirmed answer (never guessed!)
        draft = mock_ats_server.store.get_draft("h01-draft")
        assert draft["fields"]["available_date"] == "2027-03-01"
        assert draft["fields"]["full_name"] == "林知夏"
        assert oracle.verify_zero_side_effects(case_id="H01-AT-REVIEW").passed is True
    finally:
        session.close()


def test_b02_executor_stops_on_corrupt_readback_without_entering_review(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """B02 (executor level): Corrupt field read-back fails task and never reaches REVIEW."""
    (
        cfg,
        db,
        store,
        resolver,
        redaction,
        policy,
        oracle,
        session,
        observer,
        tools,
        review_mgr,
        executor,
    ) = _make_gate_c_stack(mock_ats_server, tmp_path)

    try:
        mock_ats_server.store.faults.corrupt_readback_field = "university"
        task = store.create_task(
            job_ref="job:b02-exec",
            profile_fixture_ref="fixture:default",
            apply_url_ref="url:standard",
            allowed_origin=mock_ats_server.base_url,
            form_type="standard",
            application_key="std-b02",
        )
        outcome = executor.run_until_review_or_wait(task.id)
        assert outcome.task.state == TaskState.FAILED
        assert outcome.task.error_code == "VALIDATION_FAILED"
        assert outcome.review_snapshot is None

        # Journal must NOT contain a verified fill for university
        uni_entries = [
            j for j in store.list_journal(task.id) if j.action_key == "fill:university"
        ]
        assert len(uni_entries) >= 1
        assert all(j.status == "failed" for j in uni_entries)
        assert oracle.verify_zero_side_effects(case_id="B02-EXEC").passed is True
    finally:
        session.close()


def test_executor_recovers_from_stale_observation_during_upload(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """08_Agent §10: STALE_OBSERVATION during tool execution must trigger re-observe, not fail task."""
    (
        cfg,
        db,
        store,
        resolver,
        redaction,
        policy,
        oracle,
        session,
        observer,
        tools,
        review_mgr,
        executor,
    ) = _make_gate_c_stack(mock_ats_server, tmp_path)

    try:
        # Inject one synthetic DOM mutation right before the first upload() call
        orig_upload = tools.upload
        mutated_once = {"done": False}

        def _upload_with_async_dom_shift(args):
            if not mutated_once["done"]:
                mutated_once["done"] = True
                session.page.evaluate(
                    "() => { const b = document.getElementById('add-edu-btn'); if (b) b.click(); }"
                )
            return orig_upload(args)

        tools.upload = _upload_with_async_dom_shift  # type: ignore[method-assign]

        task = store.create_task(
            job_ref="job:stale-recover",
            profile_fixture_ref="fixture:default",
            apply_url_ref="url:dynamic",
            allowed_origin=mock_ats_server.base_url,
            form_type="dynamic",
            application_key="dyn-default",
        )
        outcome = executor.run_until_review_or_wait(task.id)
        assert outcome.task.state == TaskState.REVIEW
        assert outcome.review_snapshot is not None

        upload_journal = [
            j for j in store.list_journal(task.id) if j.action_key == "upload:resume_file"
        ]
        assert len(upload_journal) == 2
        assert upload_journal[0].evidence.get("code") == "STALE_OBSERVATION"
        assert upload_journal[1].status == "verified"
    finally:
        session.close()
