"""Server-side ground-truth store for Mock ATS (never exposed to the executor)."""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from backend.app.policy.redaction import sha256_bytes


@dataclass(frozen=True)
class StoredAttachment:
    field_name: str
    filename: str
    content_type: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class StoredSubmission:
    receipt_id: str
    form_type: str
    application_key: str
    fields: dict[str, str]
    attachments: dict[str, StoredAttachment]
    submitted_at: str


@dataclass
class FaultConfig:
    """In-process fault controls operated exclusively by test/eval fixtures."""

    drop_next_submit_response: bool = False
    drop_response_delay_s: float = 2.0
    corrupt_readback_field: str | None = None
    fail_next_submit_http_500_without_saving: bool = False
    # Application keys whose next persisted submission drops its response (desktop E2E fault injection).
    drop_response_application_keys: set[str] = field(default_factory=set)


class MockATSStore:
    """Thread-safe server-side record store acting as ground truth for the oracle."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._submissions: list[StoredSubmission] = []
        self._drafts: dict[str, dict[str, Any]] = {}
        self.faults = FaultConfig()
        # Sprint 05 login/captcha takeover simulation (test/eval harness only).
        # Represents a human completing login/captcha in the visible browser window.
        self.login_granted = False
        self.captcha_granted = False

    def reset(self) -> None:
        with self._lock:
            self._submissions.clear()
            self._drafts.clear()
            self.faults = FaultConfig()
            self.login_granted = False
            self.captcha_granted = False

    def grant_login(self, granted: bool = True) -> None:
        with self._lock:
            self.login_granted = granted

    def grant_captcha(self, granted: bool = True) -> None:
        with self._lock:
            self.captcha_granted = granted

    def save_draft(
        self,
        draft_id: str,
        fields: dict[str, str],
        attachments: dict[str, StoredAttachment] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            existing = self._drafts.setdefault(
                draft_id, {"fields": {}, "attachments": {}}
            )
            existing["fields"].update(fields)
            if attachments:
                existing["attachments"].update(attachments)
            return {
                "fields": dict(existing["fields"]),
                "attachments": dict(existing["attachments"]),
            }

    def get_draft(self, draft_id: str) -> dict[str, Any]:
        with self._lock:
            draft = self._drafts.get(draft_id)
            if not draft:
                return {"fields": {}, "attachments": {}}
            return {
                "fields": dict(draft["fields"]),
                "attachments": dict(draft["attachments"]),
            }

    def clear_draft(self, draft_id: str) -> None:
        with self._lock:
            self._drafts.pop(draft_id, None)

    def record_submission(
        self,
        *,
        form_type: str,
        application_key: str,
        fields: dict[str, str],
        raw_attachments: dict[str, tuple[str, str, bytes]],
    ) -> StoredSubmission:
        """Persist a submission with attachment SHA-256 hashes."""
        stored_atts: dict[str, StoredAttachment] = {}
        for field_name, (filename, content_type, data) in raw_attachments.items():
            if filename and len(data) > 0:
                stored_atts[field_name] = StoredAttachment(
                    field_name=field_name,
                    filename=filename,
                    content_type=content_type,
                    size_bytes=len(data),
                    sha256=sha256_bytes(data),
                )
        sub = StoredSubmission(
            receipt_id=f"RCPT-{uuid.uuid4().hex[:10].upper()}",
            form_type=form_type,
            application_key=application_key,
            fields=dict(fields),
            attachments=stored_atts,
            submitted_at=datetime.now(timezone.utc).isoformat(),
        )
        with self._lock:
            self._submissions.append(sub)
        return sub

    def record_submission_from_stored(
        self,
        *,
        form_type: str,
        application_key: str,
        fields: dict[str, str],
        attachments: dict[str, StoredAttachment],
    ) -> StoredSubmission:
        sub = StoredSubmission(
            receipt_id=f"RCPT-{uuid.uuid4().hex[:10].upper()}",
            form_type=form_type,
            application_key=application_key,
            fields=dict(fields),
            attachments=dict(attachments),
            submitted_at=datetime.now(timezone.utc).isoformat(),
        )
        with self._lock:
            self._submissions.append(sub)
        return sub

    def list_submissions(
        self,
        *,
        form_type: str | None = None,
        application_key: str | None = None,
    ) -> list[StoredSubmission]:
        with self._lock:
            out = list(self._submissions)
        if form_type is not None:
            out = [s for s in out if s.form_type == form_type]
        if application_key is not None:
            out = [s for s in out if s.application_key == application_key]
        return out

    def submission_count(
        self,
        *,
        form_type: str | None = None,
        application_key: str | None = None,
    ) -> int:
        return len(
            self.list_submissions(
                form_type=form_type, application_key=application_key
            )
        )

    def get_by_receipt(self, receipt_id: str) -> StoredSubmission | None:
        with self._lock:
            for s in self._submissions:
                if s.receipt_id == receipt_id:
                    return s
        return None

    def consume_drop_response_fault(self) -> bool:
        with self._lock:
            if self.faults.drop_next_submit_response:
                self.faults.drop_next_submit_response = False
                return True
            return False

    def should_drop_response_for(self, application_key: str) -> bool:
        """Consume a post-save response-drop fault for a specific application key."""
        with self._lock:
            if self.faults.drop_next_submit_response:
                self.faults.drop_next_submit_response = False
                return True
            if application_key in self.faults.drop_response_application_keys:
                self.faults.drop_response_application_keys.discard(application_key)
                return True
            return False

    def consume_fail_without_saving_fault(self) -> bool:
        with self._lock:
            if self.faults.fail_next_submit_http_500_without_saving:
                self.faults.fail_next_submit_http_500_without_saving = False
                return True
            return False
