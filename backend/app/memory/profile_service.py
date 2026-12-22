"""Versioned structured profile & PDF resume import service (S02-03 / FR-01)."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from backend.app.domain.exceptions import ApplyAgentError, RevisionConflictError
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
                """
                UPDATE profile_revisions
                SET status = 'deleted', value_plain = '', value_vault_ref = NULL, updated_at = ?
                WHERE field_id = ?;
                """,
                (now, fid),
            )
            con.execute(
                "UPDATE profile_fields SET current_revision_id = NULL, updated_at = ? WHERE id = ?;",
                (now, fid),
            )
        for ref in vault_refs:
            self._vault.delete_secret(ref)
        return True

    def delete_entity(self, entity_key: str) -> int:
        """Delete all profile fields belonging to one entity (for example a family member)."""
        with self._db.read_connection() as con:
            rows = con.execute(
                "SELECT DISTINCT field_key FROM profile_fields WHERE entity_key = ?;",
                (entity_key,),
            ).fetchall()
        deleted = 0
        for row in rows:
            if self.delete_field(row["field_key"], entity_key=entity_key):
                deleted += 1
        return deleted

    def get_resume_version(self, resume_version_id: str) -> dict[str, Any]:
        """Return sanitized resume version metadata and pending revisions (07_DB §7)."""
        with self._db.read_connection() as con:
            row = con.execute(
                """
                SELECT rv.*, a.vault_ref, a.display_name, a.sha256, a.size_bytes
                FROM resume_versions rv
                JOIN attachments a ON a.id = rv.attachment_id
                WHERE rv.id = ?;
                """,
                (resume_version_id,),
            ).fetchone()
            if row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message=f"Resume version '{resume_version_id}' not found",
                )
            pending_rows = con.execute(
                """
                SELECT r.*, f.field_key, f.entity_key
                FROM profile_revisions r
                JOIN profile_fields f ON f.id = r.field_id
                WHERE r.source_ref LIKE ? AND r.status = 'pending'
                ORDER BY f.entity_key ASC, f.field_key ASC, r.version ASC;
                """,
                (f"resume:{resume_version_id}%",),
            ).fetchall()

        pending_list: list[dict[str, Any]] = []
        for pr in pending_rows:
            sens = SensitivityLevel(pr["sensitivity"])
            masked = (
                "[SENSITIVE_MASKED]"
                if sens in (SensitivityLevel.PRIVATE, SensitivityLevel.SECRET)
                else self._redaction.sanitize_text(pr["value_plain"] or "")
            )
            pending_list.append(
                {
                    "revision_id": pr["id"],
                    "field_id": pr["field_id"],
                    "field_key": pr["field_key"],
                    "entity_key": pr["entity_key"],
                    "version": int(pr["version"]),
                    "masked_value": masked,
                    "sensitivity": sens.value,
                    "source_ref": pr["source_ref"],
                    "status": pr["status"],
                }
            )
        return {
            "resume_id": row["id"],
            "attachment_id": row["attachment_id"],
            "vault_ref": row["vault_ref"],
            "display_name": row["display_name"],
            "sha256": row["sha256"],
            "size_bytes": int(row["size_bytes"]),
            "parse_status": row["parse_status"],
            "created_at": row["created_at"],
            "pending_fields": pending_list,
        }

    def list_resume_versions(self, *, limit: int = 30) -> list[dict[str, Any]]:
        """List sanitized resume versions (newest first) for the desktop workbench."""
        with self._db.read_connection() as con:
            rows = con.execute(
                """
                SELECT rv.id, rv.attachment_id, rv.parse_status, rv.extracted_json, rv.created_at,
                       a.display_name, a.size_bytes,
                       (SELECT COUNT(*) FROM profile_revisions r
                        WHERE r.source_ref LIKE 'resume:' || rv.id || '%' AND r.status = 'pending')
                           AS pending_count
                FROM resume_versions rv
                JOIN attachments a ON a.id = rv.attachment_id
                WHERE a.status = 'active'
                ORDER BY rv.created_at DESC
                LIMIT ?;
                """,
                (max(1, min(limit, 100)),),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            page_count: int | None = None
            try:
                parsed = json.loads(row["extracted_json"] or "{}")
                if isinstance(parsed.get("page_count"), int):
                    page_count = parsed["page_count"]
            except (ValueError, TypeError):
                page_count = None
            out.append(
                {
                    "resume_id": row["id"],
                    "attachment_id": row["attachment_id"],
                    "display_name": row["display_name"],
                    "parse_status": row["parse_status"],
                    "page_count": page_count,
                    "size_bytes": int(row["size_bytes"]),
                    "pending_count": int(row["pending_count"]),
                    "created_at": row["created_at"],
                }
            )
        return out

    def list_fields(self, *, entity_key: str | None = None) -> list[dict[str, Any]]:
        """List profile fields with sanitized previews and current version (never returns private plaintext)."""
        clauses = ["1=1"]
        params: list[Any] = []
        if entity_key:
            clauses.append("f.entity_key = ?")
            params.append(entity_key)
        where = " AND ".join(clauses)
        with self._db.read_connection() as con:
            rows = con.execute(
                f"""
                SELECT f.id AS fid, f.field_key, f.entity_key, f.current_revision_id,
                       r.version, r.value_plain, r.value_vault_ref, r.sensitivity,
                       r.status, r.updated_at, r.expires_at
                FROM profile_fields f
                LEFT JOIN profile_revisions r ON r.id = f.current_revision_id
                WHERE {where}
                ORDER BY f.entity_key ASC, f.field_key ASC;
                """,
                params,
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            sens = row["sensitivity"] or "public"
            if row["current_revision_id"] is None:
                masked = None
                ver = 0
                status = "unconfirmed"
            elif sens in ("private", "secret") or row["value_vault_ref"]:
                masked = "[SENSITIVE_MASKED]"
                ver = int(row["version"])
                status = row["status"]
            else:
                masked = self._redaction.sanitize_text(row["value_plain"] or "")
                ver = int(row["version"])
                status = row["status"]
            out.append(
                {
                    "field_id": row["fid"],
                    "field_key": row["field_key"],
                    "entity_key": row["entity_key"],
                    "current_revision_id": row["current_revision_id"],
                    "version": ver,
                    "masked_value": masked,
                    "sensitivity": sens,
                    "status": status,
                    "updated_at": row["updated_at"],
                    "expires_at": row["expires_at"],
                }
            )
        return out

    def update_field_by_id(
        self,
        field_id: str,
        *,
        value: str,
        expected_revision: int,
        sensitivity: SensitivityLevel | None = None,
        expires_at: str | None = None,
    ) -> ProfileRevisionRecord:
        """Update and confirm a profile field by field_id with optimistic expected_revision check (07_DB §7)."""
        with self._db.read_connection() as con:
            row = con.execute(
                """
                SELECT f.id, f.field_key, f.entity_key, f.current_revision_id,
                       r.version, r.sensitivity
                FROM profile_fields f
                LEFT JOIN profile_revisions r ON r.id = f.current_revision_id
                WHERE f.id = ?;
                """,
                (field_id,),
            ).fetchone()
        if row is None:
            raise ApplyAgentError(
                code="RESOURCE_NOT_FOUND",
                safe_message=f"Profile field '{field_id}' not found",
            )
        current_ver = int(row["version"]) if row["version"] is not None else 0
        if current_ver != expected_revision:
            raise RevisionConflictError(
                f"Profile field '{field_id}' revision mismatch: expected {expected_revision}, actual {current_ver}"
            )
        eff_sens = sensitivity or SensitivityLevel(row["sensitivity"] or "public")
        return self.upsert_confirmed_field(
            field_key=row["field_key"],
            entity_key=row["entity_key"],
            value=value,
            sensitivity=eff_sens,
            source_ref="api:user_edit",
            expires_at=expires_at,
        )
