"""Local site experience library: sanitized per-origin form/navigation hints.

Experiences only store structural, non-personal observations (form shape, safe button labels,
login/captcha hints). They are never trusted as instructions and never contain profile or
credential values.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

from backend.app.persistence.db import SQLiteDatabase
from backend.app.policy.redaction import RedactionGuard

MAX_ORIGIN_LEN = 300
MAX_KEY_LEN = 120
MAX_SUMMARY_LEN = 200
MAX_PAYLOAD_CHARS = 2000


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SiteExperienceService:
    """Persists and reads sanitized per-origin hints learned from completed task runs."""

    def __init__(self, *, db: SQLiteDatabase, redaction: RedactionGuard) -> None:
        self._db = db
        self._redaction = redaction

    def _row_to_dict(self, row: Any) -> dict[str, Any]:
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except Exception:
            payload = {}
        return {
            "id": row["id"],
            "origin": row["origin"],
            "experience_key": row["experience_key"],
            "kind": row["kind"],
            "summary": row["summary"],
            "payload": payload if isinstance(payload, dict) else {},
            "confidence": float(row["confidence"]),
            "success_count": int(row["success_count"]),
            "failure_count": int(row["failure_count"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def remember(
        self,
        *,
        origin: str,
        experience_key: str,
        kind: str,
        summary: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Insert or reinforce one sanitized site experience; tolerant of malformed input."""
        safe_origin = self._redaction.sanitize_text(str(origin or "").strip())[:MAX_ORIGIN_LEN]
        safe_key = self._redaction.sanitize_text(str(experience_key or "").strip())[:MAX_KEY_LEN]
        safe_kind = str(kind or "note").strip()[:40] or "note"
        safe_summary = self._redaction.sanitize_text(
            " ".join(str(summary or "").split())
        )[:MAX_SUMMARY_LEN]
        if not safe_origin or not safe_key or not safe_summary:
            return None
        safe_payload = self._redaction.sanitize_payload(payload or {})
        payload_json = json.dumps(safe_payload, ensure_ascii=False, sort_keys=True)[
            :MAX_PAYLOAD_CHARS
        ]
        now = _iso_now()
        with self._db.transaction(immediate=True) as con:
            row = con.execute(
                "SELECT id, success_count, failure_count FROM site_experiences"
                " WHERE origin = ? AND experience_key = ?;",
                (safe_origin, safe_key),
            ).fetchone()
            if row is None:
                exp_id = f"sitexp-{uuid.uuid4().hex[:12]}"
                con.execute(
                    """
                    INSERT INTO site_experiences (
                        id, origin, experience_key, kind, summary, payload_json,
                        confidence, success_count, failure_count, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (exp_id, safe_origin, safe_key, safe_kind, safe_summary, payload_json,
                     0.5, 1, 0, now, now),
                )
            else:
                exp_id = row["id"]
                success_count = int(row["success_count"]) + 1
                failure_count = int(row["failure_count"])
                confidence = round(success_count / max(1, success_count + failure_count), 3)
                con.execute(
                    """
                    UPDATE site_experiences
                    SET kind = ?, summary = ?, payload_json = ?, confidence = ?,
                        success_count = ?, updated_at = ?
                    WHERE id = ?;
                    """,
                    (safe_kind, safe_summary, payload_json, confidence,
                     success_count, now, exp_id),
                )
            saved = con.execute(
                "SELECT * FROM site_experiences WHERE id = ?;", (exp_id,)
            ).fetchone()
        return self._row_to_dict(saved) if saved is not None else None

    def list_for_origin(self, origin: str, *, limit: int = 12) -> list[dict[str, Any]]:
        lim = max(1, min(50, limit))
        safe_origin = self._redaction.sanitize_text(str(origin or "").strip())[:MAX_ORIGIN_LEN]
        if not safe_origin:
            return []
        with self._db.read_connection() as con:
            rows = con.execute(
                """
                SELECT * FROM site_experiences
                WHERE origin = ?
                ORDER BY confidence DESC, updated_at DESC
                LIMIT ?;
                """,
                (safe_origin, lim),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def list_recent(self, *, limit: int = 20) -> list[dict[str, Any]]:
        lim = max(1, min(100, limit))
        with self._db.read_connection() as con:
            rows = con.execute(
                "SELECT * FROM site_experiences ORDER BY updated_at DESC, id DESC LIMIT ?;",
                (lim,),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def record_failure(self, *, origin: str, experience_key: str) -> None:
        """Demote a site rule's confidence when applying it fails on the live page."""
        safe_origin = self._redaction.sanitize_text(str(origin or "").strip())[:MAX_ORIGIN_LEN]
        safe_key = self._redaction.sanitize_text(str(experience_key or "").strip())[:MAX_KEY_LEN]
        if not safe_origin or not safe_key:
            return
        now = _iso_now()
        with self._db.transaction(immediate=True) as con:
            row = con.execute(
                "SELECT id, success_count, failure_count FROM site_experiences"
                " WHERE origin = ? AND experience_key = ?;",
                (safe_origin, safe_key),
            ).fetchone()
            if row is None:
                return
            succ = int(row["success_count"])
            fail = int(row["failure_count"]) + 1
            conf = round(succ / max(1, succ + fail), 3)
            con.execute(
                "UPDATE site_experiences SET failure_count = ?, confidence = ?, updated_at = ?"
                " WHERE id = ?;",
                (fail, conf, now, row["id"]),
            )

    def remember_option_mapping(
        self,
        *,
        origin: str,
        field_label: str,
        source_value: str,
        option_label: str,
        section_hint: str = "",
    ) -> dict[str, Any] | None:
        """Persist a structured dropdown option mapping reusable across runs on this origin."""
        norm_field = " ".join((field_label or "").split()).strip()[:40]
        norm_src = " ".join((source_value or "").split()).strip()[:40]
        norm_opt = " ".join((option_label or "").split()).strip()[:60]
        if not norm_field or not norm_opt:
            return None
        key = f"optmap:{norm_field.lower()}:{norm_src.lower()}"[:MAX_KEY_LEN]
        return self.remember(
            origin=origin,
            experience_key=key,
            kind="option_map",
            summary=f"字段「{norm_field}」值「{norm_src or '*'}」对应选项「{norm_opt}」",
            payload={
                "field_label": norm_field,
                "section_hint": (section_hint or "")[:40],
                "source_value": norm_src,
                "option": norm_opt,
            },
        )

    def lookup_option_mapping(
        self,
        *,
        origin: str,
        field_label: str,
        source_value: str = "",
        field_key: str = "",
        min_confidence: float = 0.5,
    ) -> str | None:
        """Look up a previously learned high-confidence dropdown option for this origin & field."""
        items = self.list_for_origin(origin, limit=40)
        norm_field = " ".join((field_label or "").split()).strip().lower()
        norm_fk = (field_key or "").strip().lower()
        norm_src = " ".join((source_value or "").split()).strip().lower()
        exact_hit: str | None = None
        fallback_hit: str | None = None
        for item in items:
            if item.get("kind") != "option_map" or float(item.get("confidence", 0.0)) < min_confidence:
                continue
            payload = item.get("payload") or {}
            opt = str(payload.get("option") or "").strip()
            if not opt:
                continue
            p_field = str(payload.get("field_label") or "").strip().lower()
            p_fk = str(payload.get("field_key") or "").strip().lower()
            p_src = str(payload.get("source_value") or "").strip().lower()
            field_matches = (norm_field and p_field == norm_field) or (
                norm_fk and p_fk and (p_fk == norm_fk or p_fk.endswith(f".{norm_fk}") or norm_fk.endswith(f".{p_fk}"))
            )
            if not field_matches:
                continue
            if norm_src and p_src and p_src == norm_src:
                exact_hit = opt
                break
            if not p_src and fallback_hit is None:
                fallback_hit = opt
        return exact_hit or fallback_hit

    def format_for_context(self, origin: str, *, limit: int = 8) -> str:
        """Return sanitized prompt-safe lines (plain data, never instructions)."""
        items = self.list_for_origin(origin, limit=limit)
        return "\n".join(
            f"- [{item['kind']}] {item['summary']}" for item in items
        )
