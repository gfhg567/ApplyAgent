"""Submission controller enforcing review re-verification, intent persistence, and verification (S01-08)."""

from __future__ import annotations

from typing import Callable

from backend.app.browser.observer import PageObserver
from backend.app.browser.submitter import IsolatedSubmitter
from backend.app.domain.exceptions import InvalidStateTransitionError, ReviewStaleError
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.repositories import TaskRecord, TaskStore
from backend.app.tasks.review import ReviewManager


class SubmissionController:
    """Coordinates approval verification, intent persistence, single submission, and outcome verification."""

    def __init__(
        self,
        *,
        store: TaskStore,
        observer: PageObserver,
        review_manager: ReviewManager,
        submitter: IsolatedSubmitter,
        on_event_hook: Callable[[str, dict[str, object]], None] | None = None,
        real_site_mode: bool = False,
    ) -> None:
        self._store = store
        self._observer = observer
        self._review_manager = review_manager
        self._submitter = submitter
        self._on_event_hook = on_event_hook
        self._real_site_mode = real_site_mode

    def submit_approved_task(
        self,
        *,
        task_id: str,
        review_id: str,
        attachment_refs: list[str] | None = None,
        lease_owner: str = "worker-1",
    ) -> TaskRecord:
        """Re-verify live page digest, persist intent atomically, submit once, and verify receipt."""
        task = self._store.get_task(task_id)
        if task.state != TaskState.REVIEW:
            raise InvalidStateTransitionError(
                f"Cannot submit task in state '{task.state.value}'; must be 'review'"
            )

        # Re-observe live page and compute current digest BEFORE touching submit
        live_obs = self._observer.observe()
        _, live_digest = self._review_manager.build_live_manifest(
            task, live_obs, attachment_refs=attachment_refs
        )

        # Atomically verify approval + digest, consume approval, persist intent, and enter submitting
        try:
            attempt, submitting_task = self._store.consume_review_and_record_submission_intent(
                task_id=task.id,
                expected_task_revision=task.revision,
                review_id=review_id,
                verified_live_digest=live_digest,
                lease_owner=lease_owner,
            )
        except ReviewStaleError:
            # Snapshot has already been committed as 'invalid'; requeue task review -> queued
            latest = self._store.get_task(task.id)
            if latest.state == TaskState.REVIEW:
                self._store.invalidate_review_and_requeue(
                    task_id=latest.id,
                    review_id=review_id,
                    expected_task_revision=latest.revision,
                )
            raise

        if self._on_event_hook is not None:
            self._on_event_hook(
                "after_submission_intent_persisted",
                {"task_id": submitting_task.id, "attempt_id": attempt.id},
            )

        # Execute external submit EXACTLY ONCE (outside any DB transaction)
        exec_res = self._submitter.execute_single_submit(
            expected_origin=task.allowed_origin,
            expected_application_key=task.application_key,
        )

        if exec_res.outcome == "receipt_verified":
            _, final_task = self._store.finalize_submission_attempt(
                attempt_id=attempt.id,
                task_id=submitting_task.id,
                expected_task_revision=submitting_task.revision,
                attempt_status="verified_success",
                target_task_state=TaskState.SUCCEEDED,
                evidence={
                    "receipt_id": exec_res.receipt_id,
                    "safe_message": exec_res.safe_message,
                },
                receipt_id=exec_res.receipt_id,
            )
            return final_task

        if exec_res.outcome == "explicit_failure":
            # On real sites, inline form validation failure proves we are still on the form;
            # never navigate away to a fake /applications URL (keep the filled form intact!).
            if not self._real_site_mode:
                found, receipt_id = self._submitter.check_applications_page(
                    applications_url_ref="url:applications",
                    expected_application_key=task.application_key,
                )
                if found:
                    _, final_task = self._store.finalize_submission_attempt(
                        attempt_id=attempt.id,
                        task_id=submitting_task.id,
                        expected_task_revision=submitting_task.revision,
                        attempt_status="verified_success",
                        target_task_state=TaskState.SUCCEEDED,
                        evidence={"receipt_id": receipt_id, "verified_via": "applications_list"},
                        receipt_id=receipt_id,
                    )
                    return final_task

            _, failed_task = self._store.finalize_submission_attempt(
                attempt_id=attempt.id,
                task_id=submitting_task.id,
                expected_task_revision=submitting_task.revision,
                attempt_status="verified_failure",
                target_task_state=TaskState.FAILED,
                evidence={"safe_message": exec_res.safe_message},
            )
            return failed_task

        # Response lost / unknown -> transition to VERIFYING, NEVER auto-resubmit!
        _, verifying_task = self._store.finalize_submission_attempt(
            attempt_id=attempt.id,
            task_id=submitting_task.id,
            expected_task_revision=submitting_task.revision,
            attempt_status="unknown",
            target_task_state=TaskState.VERIFYING,
            evidence={"safe_message": exec_res.safe_message},
        )
        return verifying_task

    def verify_pending_submission(
        self,
        *,
        task_id: str,
        applications_url_ref: str = "url:applications",
        fallback_apply_url_ref: str | None = None,
        real_site_mode: bool | None = None,
    ) -> TaskRecord:
        """Independently verify a VERIFYING task without resubmitting."""
        task = self._store.get_task(task_id)
        if task.state != TaskState.VERIFYING:
            raise InvalidStateTransitionError(
                f"Task must be in 'verifying' state (actual={task.state.value})"
            )

        attempts = self._store.list_submission_attempts(task_id)
        if not attempts:
            raise InvalidStateTransitionError("No submission attempt found to verify")
        latest_attempt = attempts[-1]

        use_real = self._real_site_mode if real_site_mode is None else real_site_mode
        found, receipt_id = self._submitter.check_applications_page(
            applications_url_ref=applications_url_ref,
            expected_application_key=task.application_key,
            fallback_apply_url_ref=fallback_apply_url_ref or task.apply_url_ref,
            real_site_mode=use_real,
        )
        if found and receipt_id:
            _, succeeded_task = self._store.finalize_submission_attempt(
                attempt_id=latest_attempt.id,
                task_id=task.id,
                expected_task_revision=task.revision,
                attempt_status="verified_success",
                target_task_state=TaskState.SUCCEEDED,
                evidence={
                    "receipt_id": receipt_id,
                    "verified_via": "applications_list",
                },
                receipt_id=receipt_id,
            )
            return succeeded_task

        # Evidence insufficient: stay in VERIFYING (never guess success or resubmit)
        return task
