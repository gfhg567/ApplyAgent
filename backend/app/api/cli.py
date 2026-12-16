"""Minimal CLI runner with explicit human confirmation for Sprint 01 demo."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Callable

from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.submitter import IsolatedSubmitter
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.gateway import PolicyGateway
from backend.app.tasks.executor import DeterministicTaskExecutor
from backend.app.tasks.review import ReviewManager
from backend.app.tasks.submission import SubmissionController
from eval.fixtures.synthetic_data import build_synthetic_resolver
from eval.mock_ats.server import MockATSServer


def run_cli_demo(
    *,
    form_type: str = "standard",
    db_path: Path | None = None,
    headless: bool = True,
    confirm_fn: Callable[[str], bool] | None = None,
) -> dict[str, object]:
    """Run a local synthetic end-to-end demo requiring explicit user confirmation."""
    url_ref_map = {
        "standard": "url:standard",
        "dynamic": "url:dynamic",
        "multistep": "url:multistep",
    }
    app_key_map = {
        "standard": "std-default",
        "dynamic": "dyn-default",
        "multistep": "draft-default",
    }
    if form_type not in url_ref_map:
        raise ValueError(f"Unsupported form_type: {form_type}")

    cfg = AppConfig(headless=headless, bypass_proxy_for_loopback=True)
    db = SQLiteDatabase(db_path or cfg.db_path)
    run_migrations(db)

    with MockATSServer(host="127.0.0.1", port=0) as server:
        resolver, redaction = build_synthetic_resolver(base_url=server.base_url)
        policy = PolicyGateway(
            allowed_origins={server.base_url},
            resolver=resolver,
            config=cfg,
            allow_explicit_loopback=True,
        )
        store = TaskStore(db, redaction=redaction)
        task = store.create_task(
            job_ref=f"demo:{form_type}",
            profile_fixture_ref="fixture:synthetic_default",
            apply_url_ref=url_ref_map[form_type],
            allowed_origin=server.base_url,
            form_type=form_type,
            application_key=app_key_map[form_type],
        )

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
                store=store,
                session=session,
                resolver=resolver,
                redaction=redaction,
            )
            executor = DeterministicTaskExecutor(
                store=store,
                tools=tools,
                resolver=resolver,
                review_manager=review_mgr,
                config=cfg,
            )
            submitter = IsolatedSubmitter(
                session=session, observer=observer, policy=policy
            )
            sub_ctrl = SubmissionController(
                store=store,
                observer=observer,
                review_manager=review_mgr,
                submitter=submitter,
            )

            outcome = executor.run_until_review_or_wait(task.id)
            if outcome.task.state != TaskState.REVIEW or outcome.review_snapshot is None:
                return {
                    "task_id": outcome.task.id,
                    "state": outcome.task.state.value,
                    "submit_count": server.store.submission_count(),
                }

            snap = outcome.review_snapshot
            prompt = (
                f"Review ready (review_id={snap.id}, digest={snap.digest[:12]}..., "
                f"origin={snap.target_origin}). Confirm final submit? [y/N]: "
            )
            if confirm_fn is not None:
                approved = confirm_fn(prompt)
            else:
                approved = input(prompt).strip().lower() == "y"

            if not approved:
                cancelled = store.transition_state(
                    outcome.task.id,
                    expected_revision=outcome.task.revision,
                    target_state=TaskState.CANCELLED,
                )
                return {
                    "task_id": cancelled.id,
                    "state": cancelled.state.value,
                    "submit_count": server.store.submission_count(),
                }

            review_mgr.approve_snapshot(
                task_id=outcome.task.id,
                review_id=snap.id,
                expected_digest=snap.digest,
                expected_task_revision=outcome.task.revision,
            )
            final_task = sub_ctrl.submit_approved_task(
                task_id=outcome.task.id,
                review_id=snap.id,
                attachment_refs=list(outcome.used_attachment_refs),
            )
            app_rec = store.get_application_record(final_task.id)
            return {
                "task_id": final_task.id,
                "state": final_task.state.value,
                "receipt_id": app_rec.receipt_id if app_rec else None,
                "submit_count": server.store.submission_count(),
            }


def main() -> None:
    parser = argparse.ArgumentParser(description="ApplyAgent Sprint 01 CLI demo")
    parser.add_argument(
        "--form",
        choices=["standard", "dynamic", "multistep"],
        default="standard",
    )
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()
    result = run_cli_demo(form_type=args.form, headless=not args.headed)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
