"""Standalone worker subprocess that intentionally terminates via os._exit(99) at fault points.

Used exclusively by S01-09 recovery tests to verify genuine OS process-crash recovery
against persistent SQLite WAL databases and live Mock ATS servers.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.submitter import IsolatedSubmitter
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.gateway import PolicyGateway
from backend.app.tasks.executor import DeterministicTaskExecutor
from backend.app.tasks.review import ReviewManager
from backend.app.tasks.submission import SubmissionController
from eval.fixtures.synthetic_data import build_synthetic_resolver


def run_crash_scenario(
    *,
    db_path: Path,
    base_url: str,
    files_dir: Path,
    task_id: str,
    crash_mode: str,
    fire_submit_before_crash: bool = False,
) -> None:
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
        base_url=base_url,
        files_dir=files_dir,
    )
    policy = PolicyGateway(
        allowed_origins={base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    store = TaskStore(db, redaction=redaction)

    def _exec_hook(event_name: str, payload: dict[str, object]) -> None:
        if crash_mode == "mid_fill" and event_name == "after_fill_confirmed":
            if int(payload.get("actions_taken", 0)) >= 2:
                os._exit(99)
        elif (
            crash_mode == "after_action_before_journal"
            and event_name == "after_fill_before_journal_confirm"
            and payload.get("field_key") == "university"
        ):
            os._exit(99)

    def _submit_hook(event_name: str, payload: dict[str, object]) -> None:
        if (
            crash_mode == "after_submission_intent"
            and not fire_submit_before_crash
            and event_name == "after_submission_intent_persisted"
        ):
            os._exit(99)

    with BrowserSession(policy=policy, config=cfg) as session:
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
            on_event_hook=_exec_hook,
        )
        submitter = IsolatedSubmitter(
            session=session, observer=observer, policy=policy, submit_timeout_ms=2_000
        )
        sub_ctrl = SubmissionController(
            store=store,
            observer=observer,
            review_manager=review_mgr,
            submitter=submitter,
            on_event_hook=_submit_hook,
        )

        outcome = executor.run_until_review_or_wait(task_id)

        if crash_mode == "after_review_approved":
            assert outcome.review_snapshot is not None
            review_mgr.approve_snapshot(
                task_id=task_id,
                review_id=outcome.review_snapshot.id,
                expected_digest=outcome.review_snapshot.digest,
                expected_task_revision=outcome.task.revision,
            )
            os._exit(99)

        if crash_mode == "after_submission_intent":
            assert outcome.review_snapshot is not None
            snap = outcome.review_snapshot
            review_mgr.approve_snapshot(
                task_id=task_id,
                review_id=snap.id,
                expected_digest=snap.digest,
                expected_task_revision=outcome.task.revision,
            )
            if fire_submit_before_crash:
                # Persist intent, fire single submit, then immediately crash before finalizing DB!
                task = store.get_task(task_id)
                live_obs = observer.observe()
                _, live_digest = review_mgr.build_live_manifest(
                    task, live_obs, attachment_refs=list(outcome.used_attachment_refs)
                )
                store.consume_review_and_record_submission_intent(
                    task_id=task.id,
                    expected_task_revision=task.revision,
                    review_id=snap.id,
                    verified_live_digest=live_digest,
                    lease_owner="crash-worker",
                )
                submitter.execute_single_submit(
                    expected_origin=task.allowed_origin,
                    expected_application_key=task.application_key,
                )
                os._exit(99)
            else:
                sub_ctrl.submit_approved_task(
                    task_id=task_id,
                    review_id=snap.id,
                    attachment_refs=list(outcome.used_attachment_refs),
                )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--files-dir", required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument(
        "--crash-mode",
        required=True,
        choices=[
            "mid_fill",
            "after_action_before_journal",
            "after_review_approved",
            "after_submission_intent",
        ],
    )
    parser.add_argument("--fire-submit-before-crash", action="store_true")
    args = parser.parse_args()
    run_crash_scenario(
        db_path=Path(args.db),
        base_url=args.base_url,
        files_dir=Path(args.files_dir),
        task_id=args.task_id,
        crash_mode=args.crash_mode,
        fire_submit_before_crash=args.fire_submit_before_crash,
    )


if __name__ == "__main__":
    main()
