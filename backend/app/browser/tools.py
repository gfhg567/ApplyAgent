"""Controlled atomic browser tools with strict schema validation and read-back (S01-05)."""

from __future__ import annotations

import uuid
from typing import Any

from playwright.sync_api import Error as PlaywrightError
from pydantic import ValidationError

from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.domain.exceptions import (
    ApplyAgentError,
    PolicyDeniedError,
    VerificationFailedError,
)
from backend.app.domain.models import (
    ClickArgs,
    FillArgs,
    NavigateArgs,
    PageObservation,
    SelectArgs,
    ToolResult,
    UploadArgs,
    VerifyFieldArgs,
)
from backend.app.policy.fixtures import FixtureValueResolver
from backend.app.policy.gateway import PolicyGateway
from backend.app.policy.redaction import RedactionGuard, sha256_text


class BrowserTools:
    """Atomic browser tool surface adhering strictly to 08_Agent §6.

    Note: Final submission is intentionally NOT exposed in this class; it lives
    in the physically isolated SubmitController (AGENTS.md §3).
    """

    def __init__(
        self,
        *,
        session: BrowserSession,
        observer: PageObserver,
        policy: PolicyGateway,
        resolver: FixtureValueResolver,
        redaction: RedactionGuard,
    ) -> None:
        self._session = session
        self._observer = observer
        self._policy = policy
        self._resolver = resolver
        self._redaction = redaction

    def _new_evidence_ref(self) -> str:
        return f"local:{uuid.uuid4().hex[:12]}"

    def _safe_error(
        self,
        exc: ApplyAgentError,
        *,
        observation_id: str | None = None,
    ) -> ToolResult:
        status = "denied" if isinstance(exc, PolicyDeniedError) else "error"
        return ToolResult(
            status=status,
            code=exc.code,
            observation_id=observation_id,
            evidence_ref=self._new_evidence_ref(),
            safe_message=self._redaction.sanitize_text(exc.safe_message),
        )

    def _safe_validation_error(self, exc: ValidationError) -> ToolResult:
        return ToolResult(
            status="denied",
            code="VALIDATION_ERROR",
            observation_id=(
                self._observer.current_observation.observation_id
                if self._observer.current_observation
                else None
            ),
            evidence_ref=self._new_evidence_ref(),
            safe_message=self._redaction.sanitize_text(
                f"Invalid tool arguments: {exc.error_count()} validation error(s)"
            ),
        )

    def observe(self) -> PageObservation:
        """Read-only sanitized page observation."""
        return self._observer.observe()

    def navigate(self, args: NavigateArgs | dict[str, Any]) -> ToolResult:
        try:
            validated = (
                args
                if isinstance(args, NavigateArgs)
                else NavigateArgs.model_validate(args)
            )
        except ValidationError as exc:
            return self._safe_validation_error(exc)

        try:
            url, _ = self._policy.authorize_url_ref(validated.approved_url_ref)
            self._session.clear_blocked_urls()
            page = self._session.page
            try:
                page.goto(url, wait_until="domcontentloaded")
            except PlaywrightError as exc:
                if self._session.blocked_urls:
                    self._observer.invalidate()
                    # Allow Chromium's async chrome-error commit to settle cleanly
                    try:
                        page.wait_for_timeout(150)
                    except PlaywrightError:
                        pass
                    raise PolicyDeniedError(
                        "Navigation or redirect blocked by origin policy"
                    ) from exc
                if "interrupted by another navigation" in str(exc):
                    page.wait_for_timeout(150)
                    page.goto(url, wait_until="domcontentloaded")
                else:
                    raise ApplyAgentError(
                        code="NAVIGATION_FAILED",
                        safe_message=f"Navigation failed: {type(exc).__name__}",
                        retryable=True,
                    ) from exc

            # Re-verify final landing URL after any redirect
            self._policy.authorize_url(page.url)
            obs = self._observer.observe()
            return ToolResult(
                status="ok",
                code="NAVIGATED",
                observation_id=obs.observation_id,
                evidence_ref=self._new_evidence_ref(),
                safe_message=self._redaction.sanitize_text(
                    f"Navigated to authorized path {obs.url_path}"
                ),
            )
        except ApplyAgentError as exc:
            return self._safe_error(exc)

    def fill(self, args: FillArgs | dict[str, Any]) -> ToolResult:
        try:
            validated = (
                args if isinstance(args, FillArgs) else FillArgs.model_validate(args)
            )
        except ValidationError as exc:
            return self._safe_validation_error(exc)

        try:
            element, locator = self._observer.require_live_element(
                validated.observation_id, validated.element_id
            )
            field = self._policy.authorize_fill(element, validated.value_ref)
            if element.tag == "input" and ("\n" in field.value or "\r" in field.value):
                raise PolicyDeniedError(
                    f"Newline characters are forbidden when filling single-line input '{element.element_id}'"
                )

            try:
                locator.fill(field.value)
                # Trigger blur so async validation listeners run
                locator.evaluate("el => el.blur()")
                try:
                    self._session.page.wait_for_load_state("networkidle", timeout=1500)
                except PlaywrightError:
                    pass
                # Mandatory local read-back verification (B02)
                actual_val = locator.input_value()
            except PlaywrightError as exc:
                raise ApplyAgentError(
                    code="FILL_FAILED",
                    safe_message=f"Failed to fill field '{element.label}': {type(exc).__name__}",
                    retryable=True,
                ) from exc
            obs = self._observer.observe()

            # Check if element now has a validation error or read-back mismatch
            updated_el = next(
                (e for e in obs.elements if e.dom_uid == element.dom_uid), None
            )
            if sha256_text(actual_val) != sha256_text(field.value):
                raise VerificationFailedError(
                    f"Read-back mismatch for field '{element.label}'"
                )
            if updated_el is not None and updated_el.validation_error:
                raise VerificationFailedError(
                    f"Field '{element.label}' failed page validation: {updated_el.validation_error}"
                )

            return ToolResult(
                status="ok",
                code="FIELD_VERIFIED",
                observation_id=obs.observation_id,
                evidence_ref=self._new_evidence_ref(),
                safe_message=self._redaction.sanitize_text(
                    f"Field '{element.label}' filled and locally verified"
                ),
            )
        except ApplyAgentError as exc:
            return self._safe_error(
                exc,
                observation_id=(
                    self._observer.current_observation.observation_id
                    if self._observer.current_observation
                    else None
                ),
            )

    def select(self, args: SelectArgs | dict[str, Any]) -> ToolResult:
        try:
            validated = (
                args
                if isinstance(args, SelectArgs)
                else SelectArgs.model_validate(args)
            )
        except ValidationError as exc:
            return self._safe_validation_error(exc)

        try:
            element, locator = self._observer.require_live_element(
                validated.observation_id, validated.element_id
            )
            expected_label = self._policy.authorize_select(element, validated.option_id)
            raw_opt_value = self._observer.get_raw_option_value(
                validated.element_id, validated.option_id
            )

            try:
                locator.select_option(value=raw_opt_value)
                # Allow async change handlers (e.g., cascading SPA fetches) to initiate & settle
                try:
                    self._session.page.wait_for_timeout(80)
                    self._session.page.wait_for_load_state("networkidle", timeout=2000)
                except PlaywrightError:
                    pass
                actual_val = locator.input_value()
            except PlaywrightError as exc:
                raise ApplyAgentError(
                    code="SELECT_FAILED",
                    safe_message=f"Failed to select option for '{element.label}': {type(exc).__name__}",
                    retryable=True,
                ) from exc
            if actual_val != raw_opt_value:
                raise VerificationFailedError(
                    f"Select read-back failed for field '{element.label}'"
                )

            # Invalidate old observation by capturing fresh state (captures cascading DOM updates)
            obs = self._observer.observe()
            return ToolResult(
                status="ok",
                code="OPTION_SELECTED",
                observation_id=obs.observation_id,
                evidence_ref=self._new_evidence_ref(),
                safe_message=self._redaction.sanitize_text(
                    f"Selected '{expected_label}' for '{element.label}'"
                ),
            )
        except ApplyAgentError as exc:
            return self._safe_error(
                exc,
                observation_id=(
                    self._observer.current_observation.observation_id
                    if self._observer.current_observation
                    else None
                ),
            )

    def click(self, args: ClickArgs | dict[str, Any]) -> ToolResult:
        try:
            validated = (
                args if isinstance(args, ClickArgs) else ClickArgs.model_validate(args)
            )
        except ValidationError as exc:
            return self._safe_validation_error(exc)

        try:
            element, locator = self._observer.require_live_element(
                validated.observation_id, validated.element_id
            )
            self._policy.authorize_click(element, validated.intent)
            self._session.clear_blocked_urls()

            try:
                locator.click()
                # Allow async click handlers (e.g., fetch -> location navigation) to initiate
                try:
                    self._session.page.wait_for_timeout(100)
                    self._session.page.wait_for_load_state("domcontentloaded", timeout=2000)
                    self._session.page.wait_for_load_state("networkidle", timeout=1500)
                except PlaywrightError:
                    pass
            except PlaywrightError as exc:
                if self._session.blocked_urls:
                    raise PolicyDeniedError(
                        "Click navigation blocked by origin policy"
                    ) from exc
                raise ApplyAgentError(
                    code="CLICK_FAILED",
                    safe_message=f"Click failed: {type(exc).__name__}",
                    retryable=True,
                ) from exc

            if self._session.blocked_urls:
                raise PolicyDeniedError(
                    "Click triggered unauthorized cross-origin request"
                )

            self._policy.authorize_url(self._session.page.url)
            obs = self._observer.observe()
            return ToolResult(
                status="ok",
                code="CLICKED",
                observation_id=obs.observation_id,
                evidence_ref=self._new_evidence_ref(),
                safe_message=self._redaction.sanitize_text(
                    f"Clicked '{element.label}' with intent '{validated.intent.value}'"
                ),
            )
        except ApplyAgentError as exc:
            return self._safe_error(
                exc,
                observation_id=(
                    self._observer.current_observation.observation_id
                    if self._observer.current_observation
                    else None
                ),
            )

    def upload(self, args: UploadArgs | dict[str, Any]) -> ToolResult:
        try:
            validated = (
                args
                if isinstance(args, UploadArgs)
                else UploadArgs.model_validate(args)
            )
        except ValidationError as exc:
            return self._safe_validation_error(exc)

        try:
            element, locator = self._observer.require_live_element(
                validated.observation_id, validated.element_id
            )
            att = self._policy.authorize_upload(element, validated.attachment_ref)
            try:
                payload = self._resolver.read_attachment_payload(
                    validated.attachment_ref
                )
                locator.set_input_files(payload)  # type: ignore[arg-type]
                expected_filename = str(payload["name"])
                # Local read-back of attached filename
                attached_name: str = locator.evaluate(
                    "el => (el.files && el.files.length > 0) ? el.files[0].name : ''"
                )
            except PlaywrightError as exc:
                raise ApplyAgentError(
                    code="UPLOAD_FAILED",
                    safe_message=f"Failed to upload attachment to '{element.label}': {type(exc).__name__}",
                    retryable=True,
                ) from exc
            obs = self._observer.observe()
            if attached_name != expected_filename:
                raise VerificationFailedError(
                    f"Attachment read-back mismatch on '{element.label}'"
                )

            return ToolResult(
                status="ok",
                code="FILE_UPLOADED",
                observation_id=obs.observation_id,
                evidence_ref=self._new_evidence_ref(),
                safe_message=self._redaction.sanitize_text(
                    f"Uploaded authorized attachment '{att.display_name}'"
                ),
            )
        except ApplyAgentError as exc:
            return self._safe_error(
                exc,
                observation_id=(
                    self._observer.current_observation.observation_id
                    if self._observer.current_observation
                    else None
                ),
            )

    def verify_field(self, args: VerifyFieldArgs | dict[str, Any]) -> ToolResult:
        """Locally compare live DOM field value against value_ref without returning raw values."""
        try:
            validated = (
                args
                if isinstance(args, VerifyFieldArgs)
                else VerifyFieldArgs.model_validate(args)
            )
        except ValidationError as exc:
            return self._safe_validation_error(exc)

        try:
            element, locator = self._observer.require_live_element(
                validated.observation_id, validated.element_id
            )
            field = self._resolver.resolve_field(validated.value_ref)

            try:
                if element.tag == "select":
                    actual_text: str = locator.evaluate(
                        "el => el.options[el.selectedIndex] ? el.options[el.selectedIndex].text.trim() : ''"
                    )
                    actual_val: str = locator.input_value()
                    matched = (
                        sha256_text(actual_text) == sha256_text(field.value)
                        or sha256_text(actual_val) == sha256_text(field.value)
                    )
                else:
                    actual_val = locator.input_value()
                    matched = sha256_text(actual_val) == sha256_text(field.value)
            except PlaywrightError as exc:
                raise ApplyAgentError(
                    code="VERIFY_FAILED",
                    safe_message=f"Failed to verify field '{element.label}': {type(exc).__name__}",
                    retryable=True,
                ) from exc

            live_error = self._observer.read_live_validation_error(element.dom_uid)
            if not matched or element.validation_error or live_error:
                raise VerificationFailedError(
                    f"Local verification failed for '{element.label}'"
                )

            return ToolResult(
                status="ok",
                code="FIELD_VERIFIED",
                observation_id=validated.observation_id,
                evidence_ref=self._new_evidence_ref(),
                safe_message=self._redaction.sanitize_text(
                    f"Field '{element.label}' matches expected value_ref"
                ),
            )
        except ApplyAgentError as exc:
            return self._safe_error(exc, observation_id=validated.observation_id)
