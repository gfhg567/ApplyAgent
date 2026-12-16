"""Physically isolated single-shot submitter (AGENTS.md §3 / 08_Agent §11).

This module is the ONLY place in the codebase permitted to invoke
BrowserSession.arm_submission() and click a submit control.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from playwright.sync_api import Error as PlaywrightError

from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.domain.exceptions import ElementNotFoundError, PolicyDeniedError
from backend.app.domain.models import ObservedElement
from backend.app.policy.gateway import PolicyGateway


@dataclass(frozen=True)
class SubmitExecutionResult:
    outcome: Literal["receipt_verified", "explicit_failure", "unknown"]
    receipt_id: str | None = None
    application_key: str | None = None
    safe_message: str = ""


class IsolatedSubmitter:
    """Executes one authorized submission click and reads external receipt evidence."""

    def __init__(
        self,
        *,
        session: BrowserSession,
        observer: PageObserver,
        policy: PolicyGateway,
        submit_timeout_ms: int = 3_000,
    ) -> None:
        self._session = session
        self._observer = observer
        self._policy = policy
        self._submit_timeout_ms = submit_timeout_ms

    def _find_submit_element(self, elements: list[ObservedElement]) -> ObservedElement:
        candidates = [
            el
            for el in elements
            if el.visible and not el.disabled and el.is_submit_like
        ]
        if not candidates:
            raise ElementNotFoundError("No visible submit button found on current page")
        # Prefer explicit submit button/input over links
        for el in candidates:
            if el.tag in ("button", "input"):
                return el
        return candidates[0]

    def execute_single_submit(
        self,
        *,
        expected_origin: str,
        expected_application_key: str,
    ) -> SubmitExecutionResult:
        """Click the verified submit control EXACTLY ONCE under armed guard."""
        page = self._session.page
        current_origin = self._policy.authorize_url(page.url)
        if current_origin != expected_origin:
            raise PolicyDeniedError(
                f"Submit origin mismatch: expected {expected_origin}, got {current_origin}"
            )

        obs = self._observer.observe()
        submit_el = self._find_submit_element(obs.elements)
        _, locator = self._observer.require_live_element(
            obs.observation_id, submit_el.element_id
        )

        # Single-shot armed submission — NEVER retried automatically
        timed_out_waiting = False
        with self._session.arm_submission():
            try:
                locator.click(timeout=self._submit_timeout_ms, no_wait_after=True)
            except PlaywrightError:
                return SubmitExecutionResult(
                    outcome="unknown",
                    safe_message="Submission click timed out or response was lost",
                )

            # Wait bounded time for receipt page navigation
            try:
                page.wait_for_url("**/receipt/**", timeout=self._submit_timeout_ms)
                page.wait_for_load_state("domcontentloaded", timeout=2_000)
            except PlaywrightError:
                timed_out_waiting = True

        # Inspect landing page evidence
        landing_url = page.url
        if "/receipt/" in landing_url:
            try:
                receipt_id = page.evaluate(
                    "() => { const n = document.getElementById('receipt-id'); return n ? (n.getAttribute('data-receipt-id') || '') : ''; }"
                )
                app_key = page.evaluate(
                    "() => { const n = document.getElementById('application-key'); return n ? (n.getAttribute('data-application-key') || '') : ''; }"
                )
            except PlaywrightError:
                return SubmitExecutionResult(
                    outcome="unknown",
                    safe_message="Receipt page read interrupted; verification required",
                )
            if receipt_id and (not app_key or app_key == expected_application_key):
                return SubmitExecutionResult(
                    outcome="receipt_verified",
                    receipt_id=str(receipt_id),
                    application_key=str(app_key or expected_application_key),
                    safe_message=f"Verified submission receipt {receipt_id}",
                )

        if timed_out_waiting:
            return SubmitExecutionResult(
                outcome="unknown",
                safe_message="Submission response timed out or was dropped; verification required",
            )

        # Check explicit pre-save error status rendered on page (e.g. HTTP 500 or form failure text)
        try:
            status_text: str = page.evaluate(
                "() => { const n = document.getElementById('form-status'); return n ? (n.innerText || '').trim() : ''; }"
            )
            body_text: str = page.evaluate(
                "() => (document.body ? (document.body.innerText || '') : '').slice(0, 300)"
            )
        except PlaywrightError:
            return SubmitExecutionResult(
                outcome="unknown",
                safe_message="Submission status unreadable; verification required",
            )
        if "Simulated pre-save server error" in body_text or "提交失败" in status_text:
            return SubmitExecutionResult(
                outcome="explicit_failure",
                safe_message="Server reported explicit submission failure",
            )

        return SubmitExecutionResult(
            outcome="unknown",
            safe_message="Submission response unknown or missing receipt; verification required",
        )

    def check_applications_page(
        self,
        *,
        applications_url_ref: str,
        expected_application_key: str,
    ) -> tuple[bool, str | None]:
        """Verify submission status via user-visible /applications list without resubmitting."""
        url, _ = self._policy.authorize_url_ref(applications_url_ref)
        page = self._session.page
        try:
            page.goto(url, wait_until="domcontentloaded")
        except PlaywrightError:
            try:
                page.wait_for_timeout(150)
                page.goto(url, wait_until="domcontentloaded")
            except PlaywrightError:
                return False, None

        self._policy.authorize_url(page.url)
        items: list[dict[str, str]] = page.evaluate(
            r"""
            () => Array.from(document.querySelectorAll('.application-item')).map(el => ({
                receipt_id: el.getAttribute('data-receipt-id') || '',
                application_key: el.getAttribute('data-application-key') || '',
            }))
            """
        )
        for item in items:
            if item.get("application_key") == expected_application_key and item.get("receipt_id"):
                return True, item["receipt_id"]
        return False, None
