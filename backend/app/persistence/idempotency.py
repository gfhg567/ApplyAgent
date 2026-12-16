"""API Idempotency-Key persistence store with SHA-256 request digest verification (S03-02 / 07_DB §7)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.app.domain.exceptions import IdempotencyConflictError
from backend.app.persistence.db import SQLiteDatabase
from backend.app.policy.redaction import RedactionGuard


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def compute_request_digest(payload: Any) -> str:
    """Compute a deterministic SHA-256 digest of a JSON-serializable request body."""
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class IdempotencyRecord:
    id: str
    route: str
    request_key: str
    request_digest: str
    status_code: int
    response_body: dict[str, Any]
    created_at: str
    expires_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> IdempotencyRecord:
        return cls(
            id=row["id"],
            route=row["route"],
            request_key=row["request_key"],
            request_digest=row["request_digest"],
            status_code=int(row["status_code"]),
            response_body=json.loads(row["response_json"]),
            created_at=row["created_at"],
            expires_at=row["expires_at"],
        )


class IdempotencyStore:
    """Persists API idempotency keys in `api_idempotency` (07_DB §4, §7, §11)."""

    def __init__(
        self,
        db: SQLiteDatabase,
        *,
        redaction: RedactionGuard | None = None,
    ) -> None:
        self._db = db
        self._redaction = redaction or RedactionGuard()

    def lookup(
        self,
        *,
        route: str,
        request_key: str,
        request_digest: str,
        now_iso: str | None = None,
    ) -> IdempotencyRecord | None:
        """Return cached response if (route, request_key) matches digest; raise 409 on digest mismatch."""
        now = now_iso or _utc_now().isoformat()
        with self._db.read_connection() as con:
            row = con.execute(
                """
                SELECT * FROM api_idempotency
                WHERE route = ? AND request_key = ?;
                """,
                (route, request_key),
            ).fetchone()
        if row is None:
            return None
        rec = IdempotencyRecord.from_row(row)
        if rec.expires_at <= now:
            return None
        if rec.request_digest != request_digest:
            raise IdempotencyConflictError(
                f"Idempotency-Key '{request_key}' on '{route}' was already used with a different request payload"
            )
        return rec

    def save(
        self,
        *,
        route: str,
        request_key: str,
        request_digest: str,
        status_code: int,
        response_body: dict[str, Any],
        ttl_seconds: int = 86_400,
    ) -> IdempotencyRecord:
        """Atomically persist a sanitized idempotent response; raises 409 on concurrent mismatch."""
        now_dt = _utc_now()
        now_iso = now_dt.isoformat()
        expires_iso = (now_dt + timedelta(seconds=ttl_seconds)).isoformat()
        safe_body = self._redaction.sanitize_payload(response_body)
        resp_json = json.dumps(safe_body, ensure_ascii=False, sort_keys=True)
        rec_id = f"idemp-{uuid.uuid4().hex[:12]}"

        with self._db.transaction(immediate=True) as con:
            existing = con.execute(
                "SELECT * FROM api_idempotency WHERE route = ? AND request_key = ?;",
                (route, request_key),
            ).fetchone()
            if existing is not None:
                prev = IdempotencyRecord.from_row(existing)
                if prev.expires_at > now_iso:
                    if prev.request_digest != request_digest:
                        raise IdempotencyConflictError(
                            f"Idempotency-Key '{request_key}' on '{route}' conflicts with existing request"
                        )
                    return prev
                con.execute(
                    "DELETE FROM api_idempotency WHERE id = ?;",
                    (prev.id,),
                )

            con.execute(
                """
                INSERT INTO api_idempotency (
                    id, route, request_key, request_digest, status_code,
                    response_json, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    rec_id,
                    route,
                    request_key,
                    request_digest,
                    status_code,
                    resp_json,
                    now_iso,
                    expires_iso,
                ),
            )
            row = con.execute(
                "SELECT * FROM api_idempotency WHERE id = ?;", (rec_id,)
            ).fetchone()
            return IdempotencyRecord.from_row(row)

    def purge_expired(self, *, now_iso: str | None = None) -> int:
        now = now_iso or _utc_now().isoformat()
        with self._db.transaction(immediate=True) as con:
            cur = con.execute(
                "DELETE FROM api_idempotency WHERE expires_at <= ?;",
                (now,),
            )
            return int(cur.rowcount)
