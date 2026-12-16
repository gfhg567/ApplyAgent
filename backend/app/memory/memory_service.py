"""Continuous MemoryService with scope isolation, expiry, conflict detection, and FTS5 trigram (S02-04 / FR-03)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from backend.app.domain.exceptions import (
    ApplyAgentError,
    PolicyDeniedError,
    RevisionConflictError,
)
from backend.app.domain.models import SensitivityLevel
from backend.app.persistence.db import SQLiteDatabase
from backend.app.policy.redaction import RedactionGuard, sha256_text
from backend.app.vault.service import PrivateVaultService

MemoryKind = Literal["profile", "private", "preference", "semantic", "episodic"]
ScopeType = Literal["task_only", "job_scope", "profile"]

_FORBIDDEN_MEMORY_KEYS = {
    "password",
    "passwd",
    "pwd",
    "captcha",
    "sms_code",
    "otp",
    "verification_code",
    "auth_code",
    "pin",
}

_UNTRUSTED_SOURCE_PREFIXES = ("page:", "web:", "dom:", "untrusted:", "webpage:")


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _escape_fts_phrase(query: str) -> str:
    """Safely quote a query for SQLite FTS5 MATCH so punctuation cannot break syntax."""
    cleaned = query.replace('"', '""').strip()
    return f'"{cleaned}"'


@dataclass(frozen=True)
class MemoryEntryRecord:
    id: str
    mem_key: str
    kind: str
    value_plain: str | None
    value_vault_ref: str | None
    scope_type: str
    scope_id: str
    source_ref: str
    sensitivity: SensitivityLevel
    status: str
    version: int
    expires_at: str | None
    updated_at: str


@dataclass(frozen=True)
class MemoryWriteResult:
    outcome: Literal["created", "identical_noop", "conflict"]
    entry: MemoryEntryRecord
    existing: MemoryEntryRecord | None = None


class MemoryService:
    """Manages versioned, scoped, auditable memories with strict privacy & FTS5 guardrails."""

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
        self._cache: dict[tuple[str, str | None, str | None], MemoryEntryRecord] = {}

    def _row_to_entry(self, row) -> MemoryEntryRecord:
        return MemoryEntryRecord(
            id=row["id"],
            mem_key=row["mem_key"],
            kind=row["kind"],
            value_plain=row["value_plain"],
            value_vault_ref=row["value_vault_ref"],
            scope_type=row["scope_type"],
            scope_id=row["scope_id"],
            source_ref=row["source_ref"],
            sensitivity=SensitivityLevel(row["sensitivity"]),
            status=row["status"],
            version=int(row["version"]),
            expires_at=row["expires_at"],
            updated_at=row["updated_at"],
        )

    def _decrypt_entry(self, entry: MemoryEntryRecord) -> str:
        if entry.value_vault_ref:
            plain, _ = self._vault.decrypt_secret(entry.value_vault_ref)
            return plain
        return entry.value_plain or ""

    def _validate_write_policy(
        self, mem_key: str, source_ref: str, scope_type: str, scope_id: str
    ) -> None:
        key_l = mem_key.strip().lower()
        if not key_l or key_l in _FORBIDDEN_MEMORY_KEYS or any(
            bad in key_l for bad in ("password", "captcha", "sms_code", "otp")
        ):
            raise PolicyDeniedError(
                f"Key '{mem_key}' is forbidden from entering memory storage"
            )

        src_l = source_ref.strip().lower()
        if not src_l or any(src_l.startswith(p) for p in _UNTRUSTED_SOURCE_PREFIXES):
            raise PolicyDeniedError(
                "Untrusted webpage content cannot be written directly into user memory"
            )

        if scope_type == "profile" and scope_id != "global":
            raise PolicyDeniedError("Profile-scoped memory must use scope_id='global'")
        if scope_type in ("task_only", "job_scope") and (not scope_id or scope_id == "global"):
            raise PolicyDeniedError(
                f"Scope '{scope_type}' requires an explicit non-global scope_id"
            )

    def _invalidate_active_reviews(self, con) -> None:
        """Invalidate any pending/approved review snapshots when memory mutates (08_Agent §8)."""
        con.execute(
            "UPDATE review_snapshots SET status = 'invalid' WHERE status IN ('pending', 'approved');"
        )

    def write_memory(
        self,
        *,
        mem_key: str,
        kind: MemoryKind,
        value: str,
        scope_type: ScopeType = "profile",
        scope_id: str = "global",
        source_ref: str = "user_confirmed",
        sensitivity: SensitivityLevel = SensitivityLevel.PUBLIC,
        confirm: bool = True,
        allow_overwrite: bool = False,
        expires_at: str | None = None,
    ) -> MemoryWriteResult:
        """Write a scoped, versioned memory with conflict detection and Vault/FTS5 privacy isolation."""
        self._validate_write_policy(mem_key, source_ref, scope_type, scope_id)
        if kind == "private" and sensitivity == SensitivityLevel.PUBLIC:
            sensitivity = SensitivityLevel.PRIVATE

        now = _iso_now()
        self._cache.clear()

        # Check existing active confirmed entry in the same scope
        with self._db.read_connection() as con:
            existing_row = con.execute(
                """
                SELECT * FROM memory_entries
                WHERE mem_key = ? AND scope_type = ? AND scope_id = ? AND status = 'confirmed'
                ORDER BY version DESC LIMIT 1;
                """,
                (mem_key, scope_type, scope_id),
            ).fetchone()

        existing = self._row_to_entry(existing_row) if existing_row is not None else None
        if existing is not None:
            # Expired confirmed entries do not block writing a fresh value
            is_expired = existing.expires_at is not None and existing.expires_at <= now
            if not is_expired:
                old_val = self._decrypt_entry(existing)
                if sha256_text(old_val) == sha256_text(value) and existing.expires_at == expires_at:
                    return MemoryWriteResult(
                        outcome="identical_noop", entry=existing, existing=existing
                    )
                if not allow_overwrite:
                    # M04: Conflict detected -> NEVER silently overwrite; persist candidate with status='conflict'
                    cand_entry = self._insert_entry(
                        mem_key=mem_key,
                        kind=kind,
                        value=value,
                        scope_type=scope_type,
                        scope_id=scope_id,
                        source_ref=source_ref,
                        sensitivity=sensitivity,
                        status="conflict",
                        expires_at=expires_at,
                        now=now,
                        supersede_existing_id=None,
                    )
                    return MemoryWriteResult(
                        outcome="conflict", entry=cand_entry, existing=existing
                    )

        target_status = "confirmed" if confirm else "pending"
        entry = self._insert_entry(
            mem_key=mem_key,
            kind=kind,
            value=value,
            scope_type=scope_type,
            scope_id=scope_id,
            source_ref=source_ref,
            sensitivity=sensitivity,
            status=target_status,
            expires_at=expires_at,
            now=now,
            supersede_existing_id=existing.id if (existing and confirm) else None,
        )
        return MemoryWriteResult(outcome="created", entry=entry, existing=existing)

    def _insert_entry(
        self,
        *,
        mem_key: str,
        kind: str,
        value: str,
        scope_type: str,
        scope_id: str,
        source_ref: str,
        sensitivity: SensitivityLevel,
        status: str,
        expires_at: str | None,
        now: str,
        supersede_existing_id: str | None,
    ) -> MemoryEntryRecord:
        val_plain: str | None = value
        val_vault_ref: str | None = None
        if sensitivity in (SensitivityLevel.PRIVATE, SensitivityLevel.SECRET):
            stored = self._vault.store_secret(
                record_key=f"memory:{scope_type}:{scope_id}:{mem_key}",
                plaintext=value,
                sensitivity=sensitivity,
            )
            val_plain = None
            val_vault_ref = stored.vault_ref

        entry_id = f"mem-{uuid.uuid4().hex[:12]}"
        with self._db.transaction(immediate=True) as con:
            max_v = con.execute(
                """
                SELECT COALESCE(MAX(version), 0) AS m FROM memory_entries
                WHERE mem_key = ? AND scope_type = ? AND scope_id = ?;
                """,
                (mem_key, scope_type, scope_id),
            ).fetchone()["m"]
            next_v = int(max_v) + 1

            if supersede_existing_id is not None:
                con.execute(
                    "UPDATE memory_entries SET status = 'superseded', updated_at = ? WHERE id = ?;",
                    (now, supersede_existing_id),
                )
                con.execute(
                    "DELETE FROM memory_fts WHERE entry_id = ?;",
                    (supersede_existing_id,),
                )

            con.execute(
                """
                INSERT INTO memory_entries (
                    id, mem_key, kind, value_plain, value_vault_ref,
                    scope_type, scope_id, source_ref, sensitivity, status,
                    version, expires_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    entry_id,
                    mem_key,
                    kind,
                    val_plain,
                    val_vault_ref,
                    scope_type,
                    scope_id,
                    source_ref,
                    sensitivity.value,
                    status,
                    next_v,
                    expires_at,
                    now,
                ),
            )

            # SECURITY INVARIANT (M05 / ADR-005): ONLY confirmed PUBLIC text enters FTS5!
            if (
                status == "confirmed"
                and sensitivity == SensitivityLevel.PUBLIC
                and val_plain is not None
            ):
                con.execute(
                    "INSERT INTO memory_fts (entry_id, mem_key, searchable_text) VALUES (?, ?, ?);",
                    (entry_id, mem_key, val_plain),
                )
                self._invalidate_active_reviews(con)
            elif status == "confirmed":
                self._invalidate_active_reviews(con)

            row = con.execute(
                "SELECT * FROM memory_entries WHERE id = ?;", (entry_id,)
            ).fetchone()
            return self._row_to_entry(row)

    def resolve_conflict(
        self, conflict_entry_id: str, *, accept_new: bool
    ) -> MemoryEntryRecord:
        """Explicitly resolve a 'conflict' memory entry by accepting or rejecting the incoming value."""
        now = _iso_now()
        self._cache.clear()
        with self._db.transaction(immediate=True) as con:
            row = con.execute(
                "SELECT * FROM memory_entries WHERE id = ?;", (conflict_entry_id,)
            ).fetchone()
            if row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message=f"Memory entry '{conflict_entry_id}' not found",
                )
            cand = self._row_to_entry(row)
            if cand.status != "conflict":
                raise PolicyDeniedError(
                    f"Memory entry '{conflict_entry_id}' is not in conflict state"
                )

            if not accept_new:
                con.execute(
                    "UPDATE memory_entries SET status = 'superseded', updated_at = ? WHERE id = ?;",
                    (now, cand.id),
                )
            else:
                # Supersede previous confirmed entries in same scope and remove from FTS
                old_rows = con.execute(
                    """
                    SELECT id FROM memory_entries
                    WHERE mem_key = ? AND scope_type = ? AND scope_id = ? AND status = 'confirmed';
                    """,
                    (cand.mem_key, cand.scope_type, cand.scope_id),
                ).fetchall()
                for old in old_rows:
                    con.execute(
                        "UPDATE memory_entries SET status = 'superseded', updated_at = ? WHERE id = ?;",
                        (now, old["id"]),
                    )
                    con.execute("DELETE FROM memory_fts WHERE entry_id = ?;", (old["id"],))

                con.execute(
                    "UPDATE memory_entries SET status = 'confirmed', updated_at = ? WHERE id = ?;",
                    (now, cand.id),
                )
                if cand.sensitivity == SensitivityLevel.PUBLIC and cand.value_plain is not None:
                    con.execute(
                        "INSERT INTO memory_fts (entry_id, mem_key, searchable_text) VALUES (?, ?, ?);",
                        (cand.id, cand.mem_key, cand.value_plain),
                    )
                self._invalidate_active_reviews(con)

            updated = con.execute(
                "SELECT * FROM memory_entries WHERE id = ?;", (cand.id,)
            ).fetchone()
            return self._row_to_entry(updated)

    def retrieve_exact(
        self,
        mem_key: str,
        *,
        task_id: str | None = None,
        job_id: str | None = None,
        now_iso: str | None = None,
    ) -> tuple[str, SensitivityLevel, MemoryEntryRecord] | None:
        """Retrieve highest-priority confirmed, non-expired memory: task_only -> job_scope -> profile."""
        now = now_iso or _iso_now()
        scopes: list[tuple[str, str]] = []
        if task_id:
            scopes.append(("task_only", task_id))
        if job_id:
            scopes.append(("job_scope", job_id))
        scopes.append(("profile", "global"))

        with self._db.read_connection() as con:
            for scope_type, scope_id in scopes:
                row = con.execute(
                    """
                    SELECT * FROM memory_entries
                    WHERE mem_key = ? AND scope_type = ? AND scope_id = ?
                      AND status = 'confirmed'
                      AND (expires_at IS NULL OR expires_at > ?)
                    ORDER BY version DESC LIMIT 1;
                    """,
                    (mem_key, scope_type, scope_id, now),
                ).fetchone()
                if row is not None:
                    entry = self._row_to_entry(row)
                    plain = self._decrypt_entry(entry)
                    return plain, entry.sensitivity, entry
        return None

    def search_semantic(
        self,
        query: str,
        *,
        task_id: str | None = None,
        job_id: str | None = None,
        now_iso: str | None = None,
        limit: int = 10,
    ) -> list[MemoryEntryRecord]:
        """Search confirmed, non-expired PUBLIC memories via FTS5 trigram (or LIKE for 1-2 char terms)."""
        q = query.strip()
        if not q:
            return []
        now = now_iso or _iso_now()

        scope_clauses = ["(m.scope_type = 'profile' AND m.scope_id = 'global')"]
        scope_params: list[str] = []
        if job_id:
            scope_clauses.append("(m.scope_type = 'job_scope' AND m.scope_id = ?)")
            scope_params.append(job_id)
        if task_id:
            scope_clauses.append("(m.scope_type = 'task_only' AND m.scope_id = ?)")
            scope_params.append(task_id)
        scope_sql = " OR ".join(scope_clauses)

        with self._db.read_connection() as con:
            if len(q) >= 3:
                rows = con.execute(
                    f"""
                    SELECT m.*
                    FROM memory_fts f
                    JOIN memory_entries m ON m.id = f.entry_id
                    WHERE memory_fts MATCH ?
                      AND m.status = 'confirmed'
                      AND m.sensitivity = 'public'
                      AND (m.expires_at IS NULL OR m.expires_at > ?)
                      AND ({scope_sql})
                    ORDER BY m.updated_at DESC
                    LIMIT ?;
                    """,
                    (_escape_fts_phrase(q), now, *scope_params, limit),
                ).fetchall()
            else:
                like_pat = f"%{q}%"
                rows = con.execute(
                    f"""
                    SELECT m.*
                    FROM memory_entries m
                    WHERE (m.mem_key LIKE ? OR m.value_plain LIKE ?)
                      AND m.status = 'confirmed'
                      AND m.sensitivity = 'public'
                      AND (m.expires_at IS NULL OR m.expires_at > ?)
                      AND ({scope_sql})
                    ORDER BY m.updated_at DESC
                    LIMIT ?;
                    """,
                    (like_pat, like_pat, now, *scope_params, limit),
                ).fetchall()
        return [self._row_to_entry(r) for r in rows]

    def delete_memory(self, entry_id: str) -> bool:
        """Delete a memory entry, remove from FTS5, purge vault secret, and invalidate active review snapshots."""
        now = _iso_now()
        self._cache.clear()
        vault_ref: str | None = None
        with self._db.transaction(immediate=True) as con:
            row = con.execute(
                "SELECT id, value_vault_ref FROM memory_entries WHERE id = ?;",
                (entry_id,),
            ).fetchone()
            if row is None:
                return False
            vault_ref = row["value_vault_ref"]
            con.execute(
                "UPDATE memory_entries SET status = 'deleted', value_plain = NULL, updated_at = ? WHERE id = ?;",
                (now, entry_id),
            )
            con.execute("DELETE FROM memory_fts WHERE entry_id = ?;", (entry_id,))
            self._invalidate_active_reviews(con)
        if vault_ref:
            self._vault.delete_secret(vault_ref)
        return True

    def get_memory(self, entry_id: str) -> MemoryEntryRecord:
        with self._db.read_connection() as con:
            row = con.execute(
                "SELECT * FROM memory_entries WHERE id = ?;", (entry_id,)
            ).fetchone()
            if row is None or row["status"] == "deleted":
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message=f"Memory entry '{entry_id}' not found",
                )
            return self._row_to_entry(row)

    def get_entry_by_source_ref(self, source_ref: str) -> tuple[str, MemoryEntryRecord] | None:
        """Return decrypted value + entry for the latest non-deleted memory written by source_ref."""
        with self._db.read_connection() as con:
            row = con.execute(
                """
                SELECT * FROM memory_entries
                WHERE source_ref = ? AND status != 'deleted'
                ORDER BY version DESC, updated_at DESC LIMIT 1;
                """,
                (source_ref,),
            ).fetchone()
        if row is None:
            return None
        entry = self._row_to_entry(row)
        return self._decrypt_entry(entry), entry

    def list_memories(
        self,
        *,
        kind: str | None = None,
        status: str | None = None,
        limit: int = 30,
        cursor: str | None = None,
    ) -> list[MemoryEntryRecord]:
        lim = max(1, min(100, limit))
        clauses: list[str] = ["status != 'deleted'"]
        params: list[object] = []
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if status:
            clauses = [c for c in clauses if c != "status != 'deleted'"]
            clauses.append("status = ?")
            params.append(status)
        if cursor:
            clauses.append("updated_at < ?")
            params.append(cursor)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(lim)
        with self._db.read_connection() as con:
            rows = con.execute(
                f"SELECT * FROM memory_entries {where} ORDER BY updated_at DESC, id DESC LIMIT ?;",
                params,
            ).fetchall()
        return [self._row_to_entry(r) for r in rows]

    def update_memory(
        self,
        entry_id: str,
        *,
        expected_revision: int,
        value: str | None = None,
        accept_conflict: bool | None = None,
        expires_at: str | None = None,
    ) -> MemoryEntryRecord:
        """Update a memory entry in place (stable resource id) or resolve a conflict (07_DB §7)."""
        current = self.get_memory(entry_id)
        if current.version != expected_revision:
            raise RevisionConflictError(
                f"Memory entry '{entry_id}' version mismatch: expected {expected_revision}, actual {current.version}"
            )
        if accept_conflict is not None:
            return self.resolve_conflict(entry_id, accept_new=accept_conflict)
        if value is None:
            raise ApplyAgentError(
                code="INVALID_INPUT",
                safe_message="Either 'value' or 'accept_conflict' must be provided",
            )
        source_ref = "api:user_edit"
        self._validate_write_policy(
            current.mem_key, source_ref, current.scope_type, current.scope_id
        )
        self._cache.clear()
        now = _iso_now()
        eff_expires = expires_at if expires_at is not None else current.expires_at

        new_plain: str | None = value
        new_vault_ref: str | None = None
        old_vault_ref = current.value_vault_ref
        if current.sensitivity in (SensitivityLevel.PRIVATE, SensitivityLevel.SECRET):
            stored = self._vault.store_secret(
                record_key=f"memory:{current.scope_type}:{current.scope_id}:{current.mem_key}",
                plaintext=value,
                sensitivity=current.sensitivity,
            )
            new_plain = None
            new_vault_ref = stored.vault_ref

        with self._db.transaction(immediate=True) as con:
            row = con.execute(
                "SELECT * FROM memory_entries WHERE id = ?;", (entry_id,)
            ).fetchone()
            if row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message=f"Memory entry '{entry_id}' not found",
                )
            live = self._row_to_entry(row)
            if live.version != expected_revision:
                raise RevisionConflictError(
                    f"Memory entry '{entry_id}' version mismatch: expected {expected_revision}, actual {live.version}"
                )
            max_v = con.execute(
                """
                SELECT COALESCE(MAX(version), 0) AS m FROM memory_entries
                WHERE mem_key = ? AND scope_type = ? AND scope_id = ?;
                """,
                (live.mem_key, live.scope_type, live.scope_id),
            ).fetchone()["m"]
            next_v = max(int(max_v), live.version) + 1

            # If a non-confirmed row is promoted to confirmed, supersede other confirmed rows in scope
            if live.status != "confirmed":
                others = con.execute(
                    """
                    SELECT id FROM memory_entries
                    WHERE mem_key = ? AND scope_type = ? AND scope_id = ?
                      AND status = 'confirmed' AND id != ?;
                    """,
                    (live.mem_key, live.scope_type, live.scope_id, entry_id),
                ).fetchall()
                for other in others:
                    con.execute(
                        "UPDATE memory_entries SET status = 'superseded', updated_at = ? WHERE id = ?;",
                        (now, other["id"]),
                    )
                    con.execute(
                        "DELETE FROM memory_fts WHERE entry_id = ?;", (other["id"],)
                    )

            con.execute(
                """
                UPDATE memory_entries
                SET value_plain = ?, value_vault_ref = ?, source_ref = ?, status = 'confirmed',
                    version = ?, expires_at = ?, updated_at = ?
                WHERE id = ? AND version = ?;
                """,
                (
                    new_plain,
                    new_vault_ref,
                    source_ref,
                    next_v,
                    eff_expires,
                    now,
                    entry_id,
                    expected_revision,
                ),
            )
            con.execute("DELETE FROM memory_fts WHERE entry_id = ?;", (entry_id,))
            if current.sensitivity == SensitivityLevel.PUBLIC and new_plain is not None:
                con.execute(
                    "INSERT INTO memory_fts (entry_id, mem_key, searchable_text) VALUES (?, ?, ?);",
                    (entry_id, live.mem_key, new_plain),
                )
            self._invalidate_active_reviews(con)
            updated_row = con.execute(
                "SELECT * FROM memory_entries WHERE id = ?;", (entry_id,)
            ).fetchone()
            updated = self._row_to_entry(updated_row)

        if old_vault_ref and old_vault_ref != new_vault_ref:
            try:
                self._vault.delete_secret(old_vault_ref)
            except Exception:
                pass
        return updated
