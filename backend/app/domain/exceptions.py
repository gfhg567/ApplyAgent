"""Typed domain and runtime exceptions for ApplyAgent."""

from __future__ import annotations


class ApplyAgentError(Exception):
    """Base structured exception with machine-readable code and safe message."""

    def __init__(
        self,
        code: str,
        safe_message: str,
        *,
        retryable: bool = False,
    ) -> None:
        super().__init__(safe_message)
        self.code = code
        self.safe_message = safe_message
        self.retryable = retryable


class PolicyDeniedError(ApplyAgentError):
    """Raised when PolicyGateway rejects an action, URL, upload, or disguised submit."""

    def __init__(self, safe_message: str, code: str = "POLICY_DENIED") -> None:
        super().__init__(code=code, safe_message=safe_message, retryable=False)


class StaleObservationError(ApplyAgentError):
    """Raised when a tool uses an outdated or unknown observation_id."""

    def __init__(self, safe_message: str = "Observation is stale; re-observe required") -> None:
        super().__init__(code="STALE_OBSERVATION", safe_message=safe_message, retryable=True)


class ElementNotFoundError(ApplyAgentError):
    """Raised when element_id is missing from the observation or detached from DOM."""

    def __init__(self, safe_message: str = "Target element is no longer available") -> None:
        super().__init__(code="ELEMENT_NOT_FOUND", safe_message=safe_message, retryable=True)


class ElementAmbiguousError(ApplyAgentError):
    """Raised when a locator matches more than one live DOM element."""

    def __init__(self, safe_message: str = "Target element locator is ambiguous") -> None:
        super().__init__(code="ELEMENT_AMBIGUOUS", safe_message=safe_message, retryable=False)


class VerificationFailedError(ApplyAgentError):
    """Raised when local read-back verification fails after a tool action."""

    def __init__(self, safe_message: str = "Field read-back verification failed") -> None:
        super().__init__(code="VALIDATION_FAILED", safe_message=safe_message, retryable=True)


class FixtureResolutionError(ApplyAgentError):
    """Raised when a value_ref, attachment_ref, or approved_url_ref cannot be resolved."""

    def __init__(self, safe_message: str, code: str = "FIXTURE_NOT_FOUND") -> None:
        super().__init__(code=code, safe_message=safe_message, retryable=False)


class BrowserSessionError(ApplyAgentError):
    """Raised on browser session lifecycle or crash errors."""

    def __init__(self, safe_message: str, code: str = "BROWSER_CRASH") -> None:
        super().__init__(code=code, safe_message=safe_message, retryable=True)


class InvalidStateTransitionError(ApplyAgentError):
    """Raised on an illegal task state machine transition."""

    def __init__(self, safe_message: str) -> None:
        super().__init__(code="STATE_CONFLICT", safe_message=safe_message, retryable=False)


class ExecutionSlotBusyError(InvalidStateTransitionError):
    """Raised when a task cannot claim an execution slot due to pool/domain limits."""

    def __init__(self, safe_message: str = "No execution slot available") -> None:
        ApplyAgentError.__init__(
            self, code="STATE_CONFLICT", safe_message=safe_message, retryable=False
        )


class RevisionConflictError(ApplyAgentError):
    """Raised on optimistic lock revision mismatch."""

    def __init__(self, safe_message: str = "Task revision conflict") -> None:
        super().__init__(code="VERSION_CONFLICT", safe_message=safe_message, retryable=False)


class ReviewStaleError(ApplyAgentError):
    """Raised when a review snapshot digest or expiration is no longer valid."""

    def __init__(self, safe_message: str = "Review snapshot is stale or invalid") -> None:
        super().__init__(code="REVIEW_STALE", safe_message=safe_message, retryable=False)


class VaultUnavailableError(ApplyAgentError):
    """Raised when OS keyring or vault encryption key is unavailable (never falls back to plaintext)."""

    def __init__(self, safe_message: str = "Private vault keyring is unavailable") -> None:
        super().__init__(code="VAULT_UNAVAILABLE", safe_message=safe_message, retryable=False)


class VaultDecryptionError(ApplyAgentError):
    """Raised when AES-GCM decryption or AAD integrity verification fails."""

    def __init__(self, safe_message: str = "Vault ciphertext integrity check failed") -> None:
        super().__init__(code="VAULT_DECRYPTION_FAILED", safe_message=safe_message, retryable=False)


class MemoryConflictError(ApplyAgentError):
    """Raised when an unconfirmed write conflicts with an existing confirmed fact/memory."""

    def __init__(self, safe_message: str = "Memory conflict detected; user confirmation required") -> None:
        super().__init__(code="MEMORY_CONFLICT", safe_message=safe_message, retryable=False)


class IdempotencyConflictError(ApplyAgentError):
    """Raised when an Idempotency-Key is reused with a different request payload (07_DB §7)."""

    def __init__(
        self,
        safe_message: str = "Idempotency-Key already used with a different request body",
    ) -> None:
        super().__init__(code="IDEMPOTENCY_CONFLICT", safe_message=safe_message, retryable=False)


class AuthRequiredError(ApplyAgentError):
    """Raised when local session authentication token is missing or invalid (07_DB §7)."""

    def __init__(self, safe_message: str = "Valid local session token required") -> None:
        super().__init__(code="AUTH_REQUIRED", safe_message=safe_message, retryable=False)
