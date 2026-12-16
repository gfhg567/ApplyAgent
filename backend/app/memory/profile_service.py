"""Versioned structured profile & PDF resume import service (S02-03 / FR-01)."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from backend.app.domain.exceptions import ApplyAgentError
from backend.app.domain.models import SensitivityLevel
from backend.app.memory.resume_parser import ResumeParseResult, parse_pdf_resume
from backend.app.persistence.db import SQLiteDatabase
from backend.app.policy.redaction import RedactionGuard, sha256_text
from backend.app.vault.service import PrivateVaultService, StoredVaultAttachment


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class ProfileRevisionRecord:
    id: str
    field_id: str
    field_key: str
    entity_key: str
    version: int
    value_plain: str | None
    value_vault_ref: str | None
    sensitivity: SensitivityLevel
    source_type: str
    source_ref: str
    status: str
    updated_at: str
    expires_at: str | None


@dataclass(frozen=True)
class ProfileImportDiff:
    field_key: str
    entity_key: str
    existing_masked: str
    incoming_masked: str
    pending_revision_id: str


@dataclass(frozen=True)
class ResumeImportReport:
    resume_version_id: str
    attachment: StoredVaultAttachment
    parse_result: ResumeParseResult
    created_pending_ids: list[str] = field(default_factory=list)
    skipped_identical: list[str] = field(default_factory=list)
    diffs: list[ProfileImportDiff] = field(default_factory=list)


class ProfileService:
    """Manages immutable resume versions and versioned, user-confirmed profile fields."""

    def __init__(
        self,
        *,
        db: SQLiteDatabase,
        vault: PrivateVaultService,
        redaction: RedactionGuard,
    ) -> None:
        self._db = db
        self._vault = vault
        self._redaction = redaction

    def _decrypt_or_plain(
        self, value_plain: str | None, value_vault_ref: str | None
    ) -> str:
        if value_vault_ref:
            plain, _ = self._vault.decrypt_secret(value_vault_ref)
            return plain
        return value_plain or ""

    def _ensure_field_row(self, con, field_key: str, entity_key: str, now: str) -> str:
        row = con.execute(
            "SELECT id FROM profile_fields WHERE field_key = ? AND entity_key = ?;",
            (field_key, entity_key),
        ).fetchone()
        if row is not None:
            return str(row["id"])
        fid = f"pf-{uuid.uuid4().hex[:12]}"
        con.execute(
            """
            INSERT INTO profile_fields (id, field_key, entity_key, current_revision_id, created_at, updated_at)
            VALUES (?, ?, ?, NULL, ?, ?);
            """,
            (fid, field_key, entity_key, now, now),
        )
        return fid

    def _load_revision(self, con, rev_id: str) -> ProfileRevisionRecord:
        row = con.execute(
            """
            SELECT r.*, f.field_key, f.entity_key
            FROM profile_revisions r
            JOIN profile_fields f ON f.id = r.field_id
            WHERE r.id = ?;
            """,
            (rev_id,),
        ).fetchone()
        if row is None:
            raise ApplyAgentError(
                code="RESOURCE_NOT_FOUND",
                safe_message=f"Profile revision '{rev_id}' not found",
            )
        return ProfileRevisionRecord(
            id=row["id"],
            field_id=row["field_id"],
            field_key=row["field_key"],
            entity_key=row["entity_key"],
            version=int(row["version"]),
            value_plain=row["value_plain"],
            value_vault_ref=row["value_vault_ref"],
            sensitivity=SensitivityLevel(row["sensitivity"]),
            source_type=row["source_type"],
            source_ref=row["source_ref"],
            status=row["status"],
            updated_at=row["updated_at"],
            expires_at=row["expires_at"],
        )

    def import_resume_pdf(
        self,
        *,
        pdf_bytes: bytes,
        display_name: str,
    ) -> ResumeImportReport:
        """Encrypt & store PDF resume, parse candidates with page evidence, and stage diffs without overwriting confirmed values."""
        attachment = self._vault.store_attachment(
            data=pdf_bytes,
            display_name=display_name,
            mime="application/pdf",
            purpose="resume",
        )
        parse_res = parse_pdf_resume(pdf_bytes)
        now = _iso_now()
        resume_ver_id = f"resv-{uuid.uuid4().hex[:12]}"

        # Register any sensitive candidate values immediately in RedactionGuard before serializing evidence
        for cand in parse_res.candidates:
            if cand.sensitivity in (SensitivityLevel.PRIVATE, SensitivityLevel.SECRET):
                self._redaction.register_sensitive(
                    f"resume:{cand.field_key}", cand.value
                )

        # Build sanitized extracted_json (NEVER store private/secret plaintext in resume_versions!)
        sanitized_candidates: list[dict[str, Any]] = []
        created_pending_ids: list[str] = []
        skipped_identical: list[str] = []
        diffs: list[ProfileImportDiff] = []

        for cand in parse_res.candidates:
            sanitized_candidates.append(
                {
                    "field_key": cand.field_key,
                    "entity_key": cand.entity_key,
                    "sensitivity": cand.sensitivity.value,
                    "page_number": cand.page_number,
                    "evidence_snippet": self._redaction.sanitize_text(cand.evidence_snippet),
                    "masked_preview": self._redaction.sanitize_text(
                        self._redaction.mask_value(cand.value, cand.sensitivity)
                    ),
                }
            )

        extracted_payload = {
            "page_count": parse_res.page_count,
            "total_chars": parse_res.total_chars,
            "warnings": parse_res.warnings,
            "candidates": sanitized_candidates,
        }

        with self._db.transaction(immediate=True) as con:
            con.execute(
                """
                INSERT INTO resume_versions (id, attachment_id, parse_status, extracted_json, created_at)
                VALUES (?, ?, ?, ?, ?);
                """,
                (
                    resume_ver_id,
                    attachment.id,
                    parse_res.parse_status,
                    json.dumps(
                        self._redaction.sanitize_payload(extracted_payload),
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                    now,
                ),
            )

        # Stage parsed candidates as pending revisions without ever overwriting confirmed facts (P01)
        for cand in parse_res.candidates:
            source_ref = f"resume:{resume_ver_id}:p{cand.page_number}"
            existing_confirmed = self.get_confirmed_value(
                cand.field_key, entity_key=cand.entity_key
            )

            if existing_confirmed is not None:
                old_val, old_sens, _ = existing_confirmed
                if sha256_text(old_val) == sha256_text(cand.value):
                    skipped_identical.append(f"{cand.entity_key}.{cand.field_key}")
                    continue

            # Also avoid duplicate identical pending revision on repeated import (P01)
            if self._has_identical_pending(cand.field_key, cand.entity_key, cand.value):
                skipped_identical.append(f"{cand.entity_key}.{cand.field_key}")
                continue

            val_plain: str | None = cand.value
            val_vault_ref: str | None = None
            if cand.sensitivity in (SensitivityLevel.PRIVATE, SensitivityLevel.SECRET):
                stored = self._vault.store_secret(
                    record_key=f"profile:{cand.entity_key}:{cand.field_key}",
                    plaintext=cand.value,
                    sensitivity=cand.sensitivity,
                )
                val_plain = None
                val_vault_ref = stored.vault_ref

            rev_id = f"prev-{uuid.uuid4().hex[:12]}"
            with self._db.transaction(immediate=True) as con:
                field_id = self._ensure_field_row(con, cand.field_key, cand.entity_key, now)
                max_v = con.execute(
                    "SELECT COALESCE(MAX(version), 0) AS m FROM profile_revisions WHERE field_id = ?;",
                    (field_id,),
                ).fetchone()["m"]
                con.execute(
                    """
                    INSERT INTO profile_revisions (
                        id, field_id, version, value_plain, value_vault_ref,
                        sensitivity, source_type, source_ref, status, updated_at, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'resume_parse', ?, 'pending', ?, NULL);
                    """,
                    (
                        rev_id,
                        field_id,
                        int(max_v) + 1,
                        val_plain,
                        val_vault_ref,
                        cand.sensitivity.value,
                        source_ref,
                        now,
                    ),
                )
            created_pending_ids.append(rev_id)

            if existing_confirmed is not None:
                old_val, old_sens, _ = existing_confirmed
                diffs.append(
                    ProfileImportDiff(
                        field_key=cand.field_key,
                        entity_key=cand.entity_key,
                        existing_masked=self._redaction.sanitize_text(
                            self._redaction.mask_value(old_val, old_sens)
                        ),
                        incoming_masked=self._redaction.sanitize_text(
                            self._redaction.mask_value(cand.value, cand.sensitivity)
                        ),
                        pending_revision_id=rev_id,
                    )
                )

        return ResumeImportReport(
            resume_version_id=resume_ver_id,
            attachment=attachment,
            parse_result=parse_res,
            created_pending_ids=created_pending_ids,
            skipped_identical=skipped_identical,
            diffs=diffs,
        )

    def _has_identical_pending(
        self, field_key: str, entity_key: str, incoming_val: str
    ) -> bool:
        with self._db.read_connection() as con:
            rows = con.execute(
                """
                SELECT r.value_plain, r.value_vault_ref
                FROM profile_revisions r
                JOIN profile_fields f ON f.id = r.field_id
                WHERE f.field_key = ? AND f.entity_key = ? AND r.status = 'pending';
                """,
                (field_key, entity_key),
            ).fetchall()
        incoming_hash = sha256_text(incoming_val)
        for row in rows:
            val = self._decrypt_or_plain(row["value_plain"], row["value_vault_ref"])
            if sha256_text(val) == incoming_hash:
                return True
        return False

    def confirm_revision(self, revision_id: str) -> ProfileRevisionRecord:
        """Promote a pending revision to confirmed and supersede any prior confirmed version."""
        now = _iso_now()
        with self._db.transaction(immediate=True) as con:
            rev = self._load_revision(con, revision_id)
            con.execute(
                """
                UPDATE profile_revisions
                SET status = 'superseded', updated_at = ?
                WHERE field_id = ? AND status = 'confirmed' AND id != ?;
                """,
                (now, rev.field_id, rev.id),
            )
            con.execute(
                "UPDATE profile_revisions SET status = 'confirmed', updated_at = ? WHERE id = ?;",
                (now, rev.id),
            )
            con.execute(
                "UPDATE profile_fields SET current_revision_id = ?, updated_at = ? WHERE id = ?;",
                (rev.id, now, rev.field_id),
            )
            return self._load_revision(con, rev.id)

    def upsert_confirmed_field(
        self,
        *,
        field_key: str,
        value: str,
        entity_key: str = "self",
        sensitivity: SensitivityLevel = SensitivityLevel.PUBLIC,
        source_type: str = "user_confirmed",
        source_ref: str = "user",
        expires_at: str | None = None,
    ) -> ProfileRevisionRecord:
        """Create and immediately confirm a new version of a profile field (P03)."""
        now = _iso_now()
        val_plain: str | None = value
        val_vault_ref: str | None = None
        if sensitivity in (SensitivityLevel.PRIVATE, SensitivityLevel.SECRET):
            stored = self._vault.store_secret(
                record_key=f"profile:{entity_key}:{field_key}",
                plaintext=value,
                sensitivity=sensitivity,
            )
            val_plain = None
            val_vault_ref = stored.vault_ref

        rev_id = f"prev-{uuid.uuid4().hex[:12]}"
        with self._db.transaction(immediate=True) as con:
            field_id = self._ensure_field_row(con, field_key, entity_key, now)
            max_v = con.execute(
                "SELECT COALESCE(MAX(version), 0) AS m FROM profile_revisions WHERE field_id = ?;",
                (field_id,),
            ).fetchone()["m"]
            con.execute(
                """
                UPDATE profile_revisions
                SET status = 'superseded', updated_at = ?
                WHERE field_id = ? AND status = 'confirmed';
                """,
                (now, field_id),
            )
            con.execute(
                """
                INSERT INTO profile_revisions (
                    id, field_id, version, value_plain, value_vault_ref,
                    sensitivity, source_type, source_ref, status, updated_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'confirmed', ?, ?);
                """,
                (
                    rev_id,
                    field_id,
                    int(max_v) + 1,
                    val_plain,
                    val_vault_ref,
                    sensitivity.value,
                    source_type,
                    source_ref,
                    now,
                    expires_at,
                ),
            )
            con.execute(
                "UPDATE profile_fields SET current_revision_id = ?, updated_at = ? WHERE id = ?;",
                (rev_id, now, field_id),
            )
            return self._load_revision(con, rev_id)

    def get_confirmed_value(
        self,
        field_key: str,
        *,
        entity_key: str = "self",
        now_iso: str | None = None,
    ) -> tuple[str, SensitivityLevel, ProfileRevisionRecord] | None:
        """Retrieve latest confirmed, non-expired profile value (decrypting via Vault if sensitive)."""
        now = now_iso or _iso_now()
        with self._db.read_connection() as con:
            row = con.execute(
                """
                SELECT r.*, f.field_key, f.entity_key
                FROM profile_fields f
                JOIN profile_revisions r ON r.id = f.current_revision_id
                WHERE f.field_key = ? AND f.entity_key = ? AND r.status = 'confirmed';
                """,
                (field_key, entity_key),
            ).fetchone()
        if row is None:
            return None
        if row["expires_at"] is not None and row["expires_at"] <= now:
            return None

        rev = ProfileRevisionRecord(
            id=row["id"],
            field_id=row["field_id"],
            field_key=row["field_key"],
            entity_key=row["entity_key"],
            version=int(row["version"]),
            value_plain=row["value_plain"],
            value_vault_ref=row["value_vault_ref"],
            sensitivity=SensitivityLevel(row["sensitivity"]),
            source_type=row["source_type"],
            source_ref=row["source_ref"],
            status=row["status"],
            updated_at=row["updated_at"],
            expires_at=row["expires_at"],
        )
        plaintext = self._decrypt_or_plain(rev.value_plain, rev.value_vault_ref)
        return plaintext, rev.sensitivity, rev

    def list_revisions(
        self, *, field_key: str | None = None, status: str | None = None
    ) -> list[ProfileRevisionRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if field_key is not None:
            clauses.append("f.field_key = ?")
            params.append(field_key)
        if status is not None:
            clauses.append("r.status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._db.read_connection() as con:
            rows = con.execute(
                f"""
                SELECT r.*, f.field_key, f.entity_key
                FROM profile_revisions r
                JOIN profile_fields f ON f.id = r.field_id
                {where}
                ORDER BY f.entity_key ASC, f.field_key ASC, r.version ASC;
                """,
                params,
            ).fetchall()
        return [
            ProfileRevisionRecord(
                id=row["id"],
                field_id=row["field_id"],
                field_key=row["field_key"],
                entity_key=row["entity_key"],
                version=int(row["version"]),
                value_plain=row["value_plain"],
                value_vault_ref=row["value_vault_ref"],
                sensitivity=SensitivityLevel(row["sensitivity"]),
                source_type=row["source_type"],
                source_ref=row["source_ref"],
                status=row["status"],
                updated_at=row["updated_at"],
                expires_at=row["expires_at"],
            )
            for row in rows
        ]

    def delete_field(self, field_key: str, *, entity_key: str = "self") -> bool:
        """Delete a profile field's revisions and purge associated vault secrets."""
        now = _iso_now()
        vault_refs: list[str] = []
        with self._db.transaction(immediate=True) as con:
            f_row = con.execute(
                "SELECT id FROM profile_fields WHERE field_key = ? AND entity_key = ?;",
                (field_key, entity_key),
            ).fetchone()
            if f_row is None:
                return False
            fid = f_row["id"]
            rev_rows = con.execute(
                "SELECT value_vault_ref FROM profile_revisions WHERE field_id = ?;",
                (fid,),
            ).fetchall()
            for r in rev_rows:
                if r["value_vault_ref"]:
                    vault_refs.append(r["value_vault_ref"])
            con.execute(
                "UPDATE profile_revisions SET status = 'deleted', value_plain = NULL, updated_at = ? WHERE field_id = ?;",
                (now, fid),
            )
            con.execute(
                "UPDATE profile_fields SET current_revision_id = NULL, updated_at = ? WHERE id = ?;",
                (now, fid),
            )
        for ref in vault_refs:
            self._vault.delete_secret(ref)
        return True
