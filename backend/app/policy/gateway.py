"""Policy Gateway: enforces URL/origin, attachment, and non-submit click guardrails."""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

from backend.app.config import AppConfig
from backend.app.domain.exceptions import PolicyDeniedError
from backend.app.domain.models import ObservedElement, SafeClickIntent
from backend.app.policy.fixtures import (
    FixtureAttachment,
    FixtureField,
    FixtureValueResolver,
)

# Patterns that indicate a final submission action (must NEVER be triggered via ordinary click)
SUBMIT_TEXT_PATTERN = re.compile(
    r"(提交|投递|确认申请|完成申请|立即申请|确认提交|取消报名|取消申请|撤回申请|撤回投递|"
    r"submit|apply\s+now|confirm\s+application|final\s+submit|cancel\s+application|withdraw\s+application)",
    re.IGNORECASE,
)

_FILLABLE_ROLES = {"textbox", "searchbox", "spinbutton", "combobox", "textarea"}
_NON_FILLABLE_INPUT_TYPES = {
    "file",
    "submit",
    "button",
    "reset",
    "image",
    "hidden",
    "checkbox",
    "radio",
}


def canonical_origin(url: str) -> str:
    """Parse and return normalized origin 'scheme://host:port' or raise PolicyDeniedError."""
    if not url or not isinstance(url, str):
        raise PolicyDeniedError("Empty or invalid URL", code="INVALID_URL")

    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise PolicyDeniedError(
            f"Disallowed URL scheme: {scheme or '<empty>'}",
            code="POLICY_DENIED",
        )

    if parsed.username or parsed.password:
        raise PolicyDeniedError(
            "URLs with embedded credentials are forbidden",
            code="POLICY_DENIED",
        )

    hostname = (parsed.hostname or "").lower()
    if not hostname:
        raise PolicyDeniedError("URL missing hostname", code="INVALID_URL")

    try:
        port = parsed.port
    except ValueError as exc:
        raise PolicyDeniedError("URL has invalid port", code="INVALID_URL") from exc

    if port is None:
        port = 443 if scheme == "https" else 80

    return f"{scheme}://{hostname}:{port}"


def is_private_or_loopback_host(hostname: str) -> bool:
    """Return True if hostname is localhost or a private/loopback/link-local IP."""
    host = hostname.lower().strip("[]")
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return (
            ip.is_loopback
            or ip.is_private
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        )
    except ValueError:
        return False


class PolicyGateway:
    """Centralized authorization layer for all browser side effects (06_TDD §3 / 08_Agent §6)."""

    def __init__(
        self,
        *,
        allowed_origins: set[str],
        resolver: FixtureValueResolver,
        config: AppConfig | None = None,
        allow_explicit_loopback: bool = False,
        allow_public_network: bool = False,
    ) -> None:
        self._config = config or AppConfig()
        self._resolver = resolver
        self._allow_explicit_loopback = allow_explicit_loopback
        # Real-site pilot (user-authorized task origin): let the page load its own public
        # HTTPS CDN/API subresources like a normal browser, while never allowing private hosts
        # and keeping programmatic navigation restricted to exact allowed origins.
        self._allow_public_network = allow_public_network
        self._allowed_origins: set[str] = set()
        for origin in allowed_origins:
            norm = canonical_origin(origin)
            host = (urlsplit(norm).hostname or "").lower()
            if is_private_or_loopback_host(host) and not allow_explicit_loopback:
                raise PolicyDeniedError(
                    f"Loopback/private origin '{norm}' requires explicit test allowance"
                )
            self._allowed_origins.add(norm)

    @property
    def allowed_origins(self) -> frozenset[str]:
        return frozenset(self._allowed_origins)

    @property
    def allow_public_network(self) -> bool:
        return self._allow_public_network

    def authorize_url(self, url: str) -> str:
        """Verify URL scheme, host safety, and exact origin allowlist membership."""
        origin = canonical_origin(url)
        host = (urlsplit(origin).hostname or "").lower()
        if is_private_or_loopback_host(host) and not self._allow_explicit_loopback:
            raise PolicyDeniedError(
                f"Access to private/loopback target is denied: {origin}"
            )
        if origin not in self._allowed_origins:
            raise PolicyDeniedError(
                f"Navigation to unauthorized origin is denied: {origin}"
            )
        return origin

    def authorize_subresource_url(self, url: str) -> str:
        """Authorize browser subresource/redirect requests.

        Default policy stays exact-origin. In user-authorized real-site mode public HTTPS
        origins are allowed for the page's own assets/APIs (and landing redirects); private
        and loopback hosts are still denied unless explicitly allowed for local tests.
        """
        origin = canonical_origin(url)
        host = (urlsplit(origin).hostname or "").lower()
        if is_private_or_loopback_host(host):
            if not self._allow_explicit_loopback or origin not in self._allowed_origins:
                raise PolicyDeniedError(
                    f"Access to private/loopback target is denied: {origin}"
                )
            return origin
        if origin in self._allowed_origins:
            return origin
        if self._allow_public_network:
            return origin
        raise PolicyDeniedError(
            f"Navigation to unauthorized origin is denied: {origin}"
        )

    def authorize_url_ref(self, approved_url_ref: str) -> tuple[str, str]:
        """Resolve an approved_url_ref and authorize its exact URL/origin."""
        url = self._resolver.resolve_url(approved_url_ref)
        origin = self.authorize_url(url)
        return url, origin

    def authorize_fill(
        self, element: ObservedElement, value_ref: str
    ) -> FixtureField:
        """Ensure element is fillable and value_ref resolves to a known fixture."""
        if element.disabled or not element.visible:
            raise PolicyDeniedError(
                f"Element '{element.element_id}' is disabled or not visible"
            )
        if element.is_submit_like:
            raise PolicyDeniedError(
                f"Cannot fill a submit-like element '{element.element_id}'"
            )
        if element.tag == "input" and (element.input_type or "text").lower() in _NON_FILLABLE_INPUT_TYPES:
            raise PolicyDeniedError(
                f"Input type '{element.input_type}' is not fillable via fill()"
            )
        if element.tag not in ("input", "textarea") and element.role not in _FILLABLE_ROLES:
            raise PolicyDeniedError(
                f"Element '{element.element_id}' (tag={element.tag}, role={element.role}) is not fillable"
            )
        return self._resolver.resolve_field(value_ref)

    def authorize_select(
        self, element: ObservedElement, option_id: str
    ) -> str:
        """Ensure element is selectable and option_id belongs to current observation."""
        if element.disabled or not element.visible:
            raise PolicyDeniedError(
                f"Element '{element.element_id}' is disabled or not visible"
            )
        for opt in element.options:
            if opt.option_id == option_id:
                return opt.label
        raise PolicyDeniedError(
            f"Option '{option_id}' is not valid in current observation for '{element.element_id}'"
        )

    def authorize_click(
        self, element: ObservedElement, intent: SafeClickIntent
    ) -> None:
        """Allow ordinary click ONLY for verified non-submit controls (AGENTS.md §3)."""
        if element.disabled or not element.visible:
            raise PolicyDeniedError(
                f"Element '{element.element_id}' is disabled or not visible"
            )
        if element.is_submit_like:
            raise PolicyDeniedError(
                f"Ordinary click denied on submit-like control '{element.element_id}'"
            )
        if (element.input_type or "").lower() == "submit":
            raise PolicyDeniedError(
                f"Ordinary click denied on input[type=submit] '{element.element_id}'"
            )
        if SUBMIT_TEXT_PATTERN.search(element.label or ""):
            raise PolicyDeniedError(
                f"Ordinary click denied on control whose label indicates submission: '{element.element_id}'"
            )
        # Intent already validated by Pydantic SafeClickIntent enum
        _ = intent

    def authorize_upload(
        self, element: ObservedElement, attachment_ref: str
    ) -> FixtureAttachment:
        """Verify file input target and authorized fixture attachment constraints."""
        if element.disabled:
            raise PolicyDeniedError(
                f"File input '{element.element_id}' is disabled"
            )
        if not (element.tag == "input" and (element.input_type or "").lower() == "file"):
            raise PolicyDeniedError(
                f"Element '{element.element_id}' is not a file input"
            )

        att = self._resolver.resolve_attachment(attachment_ref)
        if att.mime not in self._config.allowed_upload_mimes:
            raise PolicyDeniedError(
                f"Unsupported attachment MIME '{att.mime}'",
                code="UNSUPPORTED_FILE",
            )

        # Vault-backed encrypted attachments are verified via PrivateVaultService (no static plaintext path)
        if attachment_ref.startswith("vault:attachment:"):
            if att.size_bytes <= 0 or att.size_bytes > self._config.max_upload_bytes:
                raise PolicyDeniedError(
                    f"Attachment size out of bounds for {attachment_ref}",
                    code="FILE_TOO_LARGE",
                )
            return att

        root = self._resolver.allowed_attachment_root
        resolved = att.path.resolve()

        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise PolicyDeniedError(
                f"Attachment path escapes authorized fixture root: {attachment_ref}"
            ) from exc

        if not resolved.is_file():
            raise PolicyDeniedError(
                f"Attachment file does not exist: {attachment_ref}"
            )

        data = resolved.read_bytes()
        if len(data) == 0 or len(data) > self._config.max_upload_bytes:
            raise PolicyDeniedError(
                f"Attachment size out of bounds for {attachment_ref}",
                code="FILE_TOO_LARGE",
            )

        # Basic magic-byte validation for PDF
        if att.mime == "application/pdf" and not data.startswith(b"%PDF-"):
            raise PolicyDeniedError(
                f"Attachment content does not match PDF header: {attachment_ref}",
                code="UNSUPPORTED_FILE",
            )

        return att
