"""Persistent user-authorized HTTPS origins for real-site tasks.

A real site (outside the legacy static pilot allowlist) may be accessed only after the
user explicitly confirms authorization for that origin when creating a task. The confirmed
origin is stored locally so the user can review/revoke it in settings; revocation prevents
new tasks (and worker start/resume) until the user confirms again.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from backend.app.domain.exceptions import ApplyAgentError
from backend.app.persistence.db import SQLiteDatabase


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical_https_origin(value: str) -> str:
    """Validate a bare https origin ('https://host[:port]') and return canonical form."""
    parsed = urlsplit((value or "").strip())
    if (
        parsed.scheme.lower() != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
    ):
        raise ApplyAgentError(
            code="INVALID_INPUT",
            safe_message="站点授权地址必须是标准的 https:// 开头网站地址",
            retryable=False,
        )
    try:
        port = parsed.port or 443
    except ValueError as exc:
        raise ApplyAgentError(
            code="INVALID_INPUT",
            safe_message="站点授权地址端口不合法",
            retryable=False,
        ) from exc
    return f"https://{parsed.hostname.lower()}:{port}"


class SiteAuthorizationService:
    """Stores/revokes explicit user authorization for arbitrary public HTTPS origins."""

    def __init__(self, *, db: SQLiteDatabase) -> None:
        self._db = db

    def list_origins(self) -> list[dict[str, Any]]:
        with self._db.read_connection() as con:
            rows = con.execute(
                """
                SELECT origin, host, source, authorized_at, last_used_at
                FROM authorized_origins
                ORDER BY last_used_at DESC, origin ASC;
                """
            ).fetchall()
        return [
            {
                "origin": row["origin"],
                "host": row["host"],
                "source": row["source"],
                "authorized_at": row["authorized_at"],
                "last_used_at": row["last_used_at"],
            }
            for row in rows
        ]

    def is_authorized(self, origin: str) -> bool:
        try:
            canonical = canonical_https_origin(origin)
        except ApplyAgentError:
            return False
        with self._db.read_connection() as con:
            row = con.execute(
                "SELECT 1 FROM authorized_origins WHERE origin = ?;", (canonical,)
            ).fetchone()
        return row is not None

    def authorize(self, origin: str, *, source: str = "task_create") -> dict[str, Any]:
        canonical = canonical_https_origin(origin)
        host = (urlsplit(canonical).hostname or "").lower()
        now = _iso_now()
        with self._db.transaction(immediate=True) as con:
            con.execute(
                """
                INSERT INTO authorized_origins(origin, host, source, authorized_at, last_used_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(origin) DO UPDATE SET
                    last_used_at = excluded.last_used_at,
                    source = excluded.source;
                """,
                (canonical, host, source, now, now),
            )
            row = con.execute(
                "SELECT origin, host, source, authorized_at, last_used_at FROM authorized_origins WHERE origin = ?;",
                (canonical,),
            ).fetchone()
        return {
            "origin": row["origin"],
            "host": row["host"],
            "source": row["source"],
            "authorized_at": row["authorized_at"],
            "last_used_at": row["last_used_at"],
        }

    def touch(self, origin: str) -> None:
        canonical = canonical_https_origin(origin)
        with self._db.transaction(immediate=True) as con:
            con.execute(
                "UPDATE authorized_origins SET last_used_at = ? WHERE origin = ?;",
                (_iso_now(), canonical),
            )

    def revoke(self, origin: str) -> bool:
        canonical = canonical_https_origin(origin)
        with self._db.transaction(immediate=True) as con:
            cur = con.execute(
                "DELETE FROM authorized_origins WHERE origin = ?;", (canonical,)
            )
        return cur.rowcount > 0
