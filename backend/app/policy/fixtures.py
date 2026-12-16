"""Controlled synthetic fixture resolver for Sprint 01 (no real user data)."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from backend.app.domain.exceptions import FixtureResolutionError, PolicyDeniedError
from backend.app.domain.models import SensitivityLevel
from backend.app.policy.redaction import RedactionGuard, sha256_bytes


@dataclass(frozen=True)
class FixtureField:
    ref: str
    value: str
    sensitivity: SensitivityLevel
    label: str


@dataclass(frozen=True)
class FixtureAttachment:
    ref: str
    path: Path
    display_name: str
    mime: str
    allowed: bool = True
    sha256: str = ""
    size_bytes: int = 0


class FixtureValueResolver:
    """Resolves opaque value_ref, attachment_ref, and approved_url_ref locally."""

    def __init__(
        self,
        *,
        allowed_attachment_root: Path,
        redaction: RedactionGuard,
    ) -> None:
        self._allowed_attachment_root = allowed_attachment_root.resolve()
        self._redaction = redaction
        self._fields: dict[str, FixtureField] = {}
        self._attachments: dict[str, FixtureAttachment] = {}
        self._urls: dict[str, str] = {}

    @property
    def allowed_attachment_root(self) -> Path:
        return self._allowed_attachment_root

    def register_field(
        self,
        ref: str,
        value: str,
        *,
        sensitivity: SensitivityLevel = SensitivityLevel.PUBLIC,
        label: str = "",
    ) -> None:
        field = FixtureField(
            ref=ref,
            value=value,
            sensitivity=sensitivity,
            label=label or ref,
        )
        self._fields[ref] = field
        if sensitivity in (SensitivityLevel.PRIVATE, SensitivityLevel.SECRET):
            self._redaction.register_sensitive(ref, value)

    def register_attachment(
        self,
        ref: str,
        path: Path,
        *,
        display_name: str,
        mime: str,
        allowed: bool = True,
    ) -> None:
        resolved = path.resolve()
        digest = ""
        size = 0
        if resolved.is_file():
            data = resolved.read_bytes()
            digest = sha256_bytes(data)
            size = len(data)
        self._attachments[ref] = FixtureAttachment(
            ref=ref,
            path=resolved,
            display_name=display_name,
            mime=mime,
            allowed=allowed,
            sha256=digest,
            size_bytes=size,
        )

    def register_url(self, ref: str, url: str) -> None:
        self._urls[ref] = url

    def has_field(self, ref: str) -> bool:
        return ref in self._fields

    def resolve_field(self, ref: str) -> FixtureField:
        if ref not in self._fields:
            raise FixtureResolutionError(f"Unknown value_ref: {ref}")
        return self._fields[ref]

    def resolve_attachment(self, ref: str) -> FixtureAttachment:
        if ref not in self._attachments:
            raise PolicyDeniedError(
                f"Attachment ref is not registered/authorized: {ref}"
            )
        att = self._attachments[ref]
        if not att.allowed:
            raise PolicyDeniedError(f"Attachment ref is explicitly unauthorized: {ref}")
        return att

    def resolve_url(self, ref: str) -> str:
        if ref not in self._urls:
            raise PolicyDeniedError(f"URL ref is not registered/approved: {ref}")
        return self._urls[ref]

    def has_url(self, ref: str) -> bool:
        return ref in self._urls

    def read_attachment_payload(self, ref: str) -> dict[str, object]:
        """Return Playwright FilePayload dict (in-memory bytes, zero temp plaintext files)."""
        att = self.resolve_attachment(ref)
        return {
            "name": att.display_name,
            "mimeType": att.mime,
            "buffer": att.path.read_bytes(),
        }
