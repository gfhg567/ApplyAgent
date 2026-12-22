"""Redaction and canary leak detection utilities (06_TDD §8 / S02)."""

from __future__ import annotations

import hashlib
import threading
from typing import Any

from backend.app.domain.models import SensitivityLevel


def sha256_text(raw: str) -> str:
    """Return deterministic SHA-256 hex digest for local value verification."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    """Return deterministic SHA-256 hex digest for attachment verification."""
    return hashlib.sha256(data).hexdigest()


class RedactionGuard:
    """Masks sensitive canary values across logs, tool results, journals, and reports."""

    def __init__(self) -> None:
        # Maps canary label -> raw value (kept strictly in local process memory)
        self._canaries: dict[str, str] = {}
        self._lock = threading.RLock()

    def register_sensitive(self, label: str, raw_value: str) -> None:
        """Register a private/secret value that must never appear in plaintext outputs."""
        if raw_value:
            with self._lock:
                self._canaries[label] = raw_value

    def mask_value(self, raw_value: str, sensitivity: SensitivityLevel) -> str:
        """Return a safe preview without leaking private/secret values."""
        if not raw_value:
            return ""
        if sensitivity == SensitivityLevel.SECRET:
            return "[REDACTED:SECRET]"
        if sensitivity == SensitivityLevel.PRIVATE:
            return "[REDACTED:PRIVATE]"
        if len(raw_value) > 64:
            return raw_value[:61] + "..."
        return raw_value

    def sanitize_text(self, text: str) -> str:
        """Replace any registered sensitive value substring with a redaction marker."""
        sanitized = text
        with self._lock:
            items = sorted(self._canaries.items(), key=lambda kv: len(kv[1]), reverse=True)
        # Replace longest values first to avoid partial overlap leftovers
        for _, secret in items:
            if secret and secret in sanitized:
                sanitized = sanitized.replace(secret, "[REDACTED]")
        return sanitized

    def sanitize_payload(self, obj: Any) -> Any:
        """Recursively sanitize nested dicts/lists/strings."""
        if isinstance(obj, str):
            return self.sanitize_text(obj)
        if isinstance(obj, dict):
            return {k: self.sanitize_payload(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.sanitize_payload(v) for v in obj]
        if isinstance(obj, tuple):
            return tuple(self.sanitize_payload(v) for v in obj)
        return obj

    def find_leaks(self, text: str) -> list[str]:
        """Return labels of any registered sensitive values found in plaintext."""
        leaked: list[str] = []
        with self._lock:
            items = list(self._canaries.items())
        for label, secret in items:
            if secret and secret in text:
                leaked.append(label)
        return leaked
