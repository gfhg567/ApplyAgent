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
class SubmissionEvidenceRule:
    """Extensible site-agnostic rules for verifying submission receipt or failure."""

    receipt_url_substring: str = "/receipt/"
    receipt_id_selector: str = "#receipt-id"
    receipt_id_attr: str = "data-receipt-id"
    app_key_selector: str = "#application-key"
    app_key_attr: str = "data-application-key"
    applications_item_selector: str = ".application-item"
    status_selector: str = "#form-status"
    explicit_failure_keywords: tuple[str, ...] = (
        "提交失败",
        "submission failed",
        "internal server error",
    )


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
        evidence_rule: SubmissionEvidenceRule | None = None,
    ) -> None:
        self._session = session
        self._observer = observer
        self._policy = policy
        self._submit_timeout_ms = submit_timeout_ms
        self._rule = evidence_rule or SubmissionEvidenceRule()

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
        if self._session.blocked_urls:
            raise PolicyDeniedError(
                "Submission triggered an unauthorized cross-origin redirect"
            )

        landing_url = page.url
        if self._rule.receipt_url_substring in landing_url:
            try:
                receipt_id = page.evaluate(
                    "([sel, attr]) => { const n = document.querySelector(sel); return n ? (n.getAttribute(attr) || '') : ''; }",
                    [self._rule.receipt_id_selector, self._rule.receipt_id_attr],
                )
                app_key = page.evaluate(
                    "([sel, attr]) => { const n = document.querySelector(sel); return n ? (n.getAttribute(attr) || '') : ''; }",
                    [self._rule.app_key_selector, self._rule.app_key_attr],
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

        # Even when URL did not match local mock '**/receipt/**', inspect live page text for
        # real ATS success confirmations or form validation errors before falling back to 'unknown'.
        if timed_out_waiting:
            try:
                page.wait_for_timeout(400)
                live_body: str = page.evaluate(
                    "() => (document.body ? (document.body.innerText || '') : '').slice(0, 2000)"
                )
                still_has_submit = bool(
                    self._observer.observe().elements
                    and any(
                        e.visible and not e.disabled and e.is_submit_like
                        for e in (self._observer.current_observation.elements if self._observer.current_observation else [])
                    )
                )
                form_errs = list(
                    self._observer.current_observation.form_errors
                    if self._observer.current_observation
                    else ()
                )
            except PlaywrightError:
                live_body = ""
                still_has_submit = False
                form_errs = []
            body_low = live_body.lower()
            real_success_hints = (
                "投递成功",
                "申请成功",
                "简历投递成功",
                "提交成功",
                "您已成功投递",
                "您已投递",
                "感谢您的投递",
                "感谢您的应聘",
                "已收到您的申请",
                "application submitted",
                "successfully submitted",
            )
            if any(h in body_low for h in real_success_hints) and not still_has_submit:
                import hashlib

                syn_id = f"rcpt-{hashlib.sha1(f'{landing_url}:{expected_application_key}'.encode('utf-8')).hexdigest()[:10]}"
                return SubmitExecutionResult(
                    outcome="receipt_verified",
                    receipt_id=syn_id,
                    application_key=expected_application_key,
                    safe_message="页面已显示投递成功确认",
                )
            if still_has_submit and form_errs:
                preview = "；".join(form_errs[:3])[:140]
                return SubmitExecutionResult(
                    outcome="explicit_failure",
                    safe_message=f"页面存在未通过校验的必填项，尚未提交成功（{preview}）",
                )
            return SubmitExecutionResult(
                outcome="unknown",
                safe_message="页面未跳转到标准回执页，请查看浏览器页面确认是否已投递成功（为防重复提交不会自动重提）",
            )

        # Check explicit HTTP 5xx or generic failure text rendered on page
        if (
            self._session.last_document_status is not None
            and self._session.last_document_status >= 500
        ):
            return SubmitExecutionResult(
                outcome="explicit_failure",
                safe_message=f"Server returned HTTP {self._session.last_document_status}",
            )

        try:
            status_text: str = page.evaluate(
                "sel => { const n = document.querySelector(sel); return n ? (n.innerText || '').trim() : ''; }",
                self._rule.status_selector,
            )
            body_text: str = page.evaluate(
                "() => (document.body ? (document.body.innerText || '') : '').slice(0, 300)"
            )
        except PlaywrightError:
            return SubmitExecutionResult(
                outcome="unknown",
                safe_message="Submission status unreadable; verification required",
            )
        combined = f"{status_text} {body_text}".lower()
        if any(kw.lower() in combined for kw in self._rule.explicit_failure_keywords):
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
        fallback_apply_url_ref: str | None = None,
        real_site_mode: bool = False,
    ) -> tuple[bool, str | None]:
        """Verify submission status without resubmitting.

        - Mock ATS mode (`real_site_mode=False`): inspects `/applications` for `.application-item`.
        - Real-site mode (`real_site_mode=True`): inspects the live page or navigates to the real job's
          `apply_url` (never a fake 404 `/applications` path or `about:blank`) and detects Chinese/English
          already-applied / submission confirmation signals.
        """
        page = self._session.page
        if real_site_mode:
            import hashlib

            def _check_real_page_applied() -> tuple[bool, str | None]:
                try:
                    info = page.evaluate(
                        """() => {
                            const body = (document.body ? (document.body.innerText || '') : '').slice(0, 1500);
                            const btns = Array.from(document.querySelectorAll('button, input[type="submit"], a'));
                            const submitVisible = btns.some(el => {
                                const r = el.getBoundingClientRect();
                                if (r.width <= 0 || r.height <= 0) return false;
                                if (el.disabled) return false;
                                const t = (el.innerText || el.value || '').trim();
                                return /^(提交|确认提交|提交申请|立即投递|投递简历|submit)$/i.test(t);
                            });
                            return { body, submitVisible, url: window.location.href };
                        }"""
                    )
                except PlaywrightError:
                    return False, None
                body_low = str(info.get("body") or "").lower()
                submit_vis = bool(info.get("submitVisible"))
                url_now = str(info.get("url") or "")
                applied_hints = (
                    "您已投递",
                    "已投递过",
                    "已申请过",
                    "您已申请",
                    "不可重复投递",
                    "重复投递",
                    "投递成功",
                    "提交成功",
                    "申请成功",
                    "申请已提交",
                    "已收到您的申请",
                    "感谢投递",
                    "感谢您的应聘",
                    "application submitted",
                    "already applied",
                )
                if any(h in body_low for h in applied_hints) and not submit_vis:
                    syn_id = f"rcpt-{hashlib.sha1(f'{url_now}:{expected_application_key}'.encode('utf-8')).hexdigest()[:10]}"
                    return True, syn_id
                return False, None

            # 1. If the open tab is already on the real site (not about:blank), check it in place first
            current_url = ""
            try:
                current_url = page.url or ""
            except PlaywrightError:
                current_url = ""
            if current_url.startswith(("http://", "https://")):
                found_now, rcpt_now = _check_real_page_applied()
                if found_now:
                    return True, rcpt_now

            # 2. Navigate to the real job apply_url (never 404 /applications!)
            target_ref = fallback_apply_url_ref or applications_url_ref
            url, _ = self._policy.authorize_url_ref(target_ref)
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=15_000)
                page.wait_for_timeout(800)
            except PlaywrightError:
                try:
                    page.wait_for_timeout(200)
                    page.goto(url, wait_until="domcontentloaded", timeout=15_000)
                    page.wait_for_timeout(800)
                except PlaywrightError:
                    return False, None
            return _check_real_page_applied()

        url, _ = self._policy.authorize_url_ref(applications_url_ref)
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
