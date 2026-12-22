"""Review snapshot canonical manifest builder and digest verification (S01-08)."""

from __future__ import annotations

import json
from typing import Any

from backend.app.browser.page_signals import is_search_like_element
from backend.app.browser.session import BrowserSession
from backend.app.domain.models import PageKind, PageObservation
from backend.app.persistence.repositories import (
    ReviewSnapshotRecord,
    TaskRecord,
    TaskStore,
)
from backend.app.policy.fixtures import FixtureValueResolver
from backend.app.policy.redaction import RedactionGuard, sha256_text

# Fixed read-only helper to extract rendered review-page summary key/values for hashing
_EXTRACT_REVIEW_SUMMARY_JS = r"""
() => {
  const items = [];
  const dds = Array.from(document.querySelectorAll('[data-review-field]'));
  for (const dd of dds) {
    items.push({
      field: dd.getAttribute('data-review-field') || '',
      value: (dd.innerText || dd.textContent || '').trim(),
    });
  }
  const attNode = document.getElementById('review-attachment');
  const attText = attNode ? (attNode.innerText || attNode.textContent || '').trim() : '';
  return { items, attText };
}
"""


class ReviewManager:
    """Constructs sanitized review manifests bound to live page values and attachment hashes."""

    def __init__(
        self,
        *,
        store: TaskStore,
        session: BrowserSession,
        resolver: FixtureValueResolver,
        redaction: RedactionGuard,
    ) -> None:
        self._store = store
        self._session = session
        self._resolver = resolver
        self._redaction = redaction

    def build_live_manifest(
        self,
        task: TaskRecord,
        obs: PageObservation,
        *,
        attachment_refs: list[str] | None = None,
    ) -> tuple[dict[str, Any], str]:
        """Build a canonical sanitized manifest + SHA-256 digest from live page state."""
        fields_manifest: list[dict[str, Any]] = []
        for el in obs.elements:
            if el.role in ("button", "link") or el.is_submit_like:
                continue
            # Site-level search boxes are not application fields and must not pollute the review manifest.
            if is_search_like_element(el):
                continue
            fields_manifest.append(
                {
                    "name": el.name_attr or el.element_id,
                    "label": self._redaction.sanitize_text(el.label),
                    "role": el.role,
                    "required": el.required,
                    "filled": el.filled,
                    "value_hash": el.value_hash,
                    "masked_preview": el.masked_preview,
                    "uploaded_filename": el.uploaded_filename,
                }
            )
        fields_manifest.sort(key=lambda x: (str(x["name"]), str(x["label"])))

        # On multi-step review pages, also hash the rendered server-side summary items
        review_summary_items: list[dict[str, Any]] = []
        review_att_text = ""
        if obs.page_kind == PageKind.REVIEW_PAGE:
            raw_sum: dict[str, Any] = self._session.page.evaluate(
                _EXTRACT_REVIEW_SUMMARY_JS
            )
            for item in raw_sum.get("items", []):
                val = str(item.get("value", ""))
                review_summary_items.append(
                    {
                        "field": str(item.get("field", "")),
                        "value_hash": sha256_text(val),
                        "masked_preview": self._redaction.sanitize_text(val),
                    }
                )
            review_summary_items.sort(key=lambda x: x["field"])
            review_att_text = self._redaction.sanitize_text(
                str(raw_sum.get("attText", ""))
            )

        attachments_manifest: list[dict[str, Any]] = []
        for ref in sorted(set(attachment_refs or [])):
            try:
                att = self._resolver.resolve_attachment(ref)
                attachments_manifest.append(
                    {
                        "ref": att.ref,
                        "display_name": self._redaction.sanitize_text(att.display_name),
                        "sha256": att.sha256,
                        "size_bytes": att.size_bytes,
                    }
                )
            except Exception:
                continue

        manifest: dict[str, Any] = {
            "task_id": task.id,
            "job_ref": task.job_ref,
            "application_key": task.application_key,
            "form_type": task.form_type,
            "target_origin": obs.origin,
            "url_path": obs.url_path,
            "step_index": obs.step_index,
            "page_fingerprint": obs.page_fingerprint,
            "fields": fields_manifest,
            "review_summary": review_summary_items,
            "review_attachment": review_att_text,
            "attachments": attachments_manifest,
        }
        canonical = json.dumps(
            self._redaction.sanitize_payload(manifest),
            ensure_ascii=False,
            sort_keys=True,
        )
        digest = sha256_text(canonical)
        return manifest, digest

    def create_snapshot(
        self,
        task: TaskRecord,
        obs: PageObservation,
        *,
        attachment_refs: list[str] | None = None,
        ttl_seconds: int = 900,
    ) -> ReviewSnapshotRecord:
        manifest, digest = self.build_live_manifest(
            task, obs, attachment_refs=attachment_refs
        )
        return self._store.create_review_snapshot(
            task_id=task.id,
            target_origin=obs.origin,
            digest=digest,
            manifest=manifest,
            ttl_seconds=ttl_seconds,
        )

    def approve_snapshot(
        self,
        *,
        task_id: str,
        review_id: str,
        expected_digest: str,
        expected_task_revision: int,
    ) -> ReviewSnapshotRecord:
        return self._store.approve_review_snapshot(
            task_id=task_id,
            review_id=review_id,
            expected_digest=expected_digest,
            expected_task_revision=expected_task_revision,
        )
