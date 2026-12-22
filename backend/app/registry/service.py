"""CompanyRegistryService: official career directory, URL validation, and duplicate detection (S02-06)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

from backend.app.domain.exceptions import ApplyAgentError, PolicyDeniedError
from backend.app.persistence.db import SQLiteDatabase
from backend.app.policy.gateway import canonical_origin, is_private_or_loopback_host

# Only tracking parameters are stripped during URL normalization; job-identifying params are preserved (07_DB §7.1)
_TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "fbclid",
    "gclid",
    "spm",
    "from",
}


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_apply_url(url: str, *, allow_loopback: bool = False) -> tuple[str, str]:
    """Validate URL safety and return (canonical_origin, normalized_url_preserving_job_params)."""
    origin = canonical_origin(url)
    parsed = urlsplit(url.strip())
    host = (parsed.hostname or "").lower()
    if is_private_or_loopback_host(host) and not allow_loopback:
        raise PolicyDeniedError(
            f"Loopback/private job URL is forbidden in production policy: {origin}",
            code="INVALID_URL",
        )

    kept_params = sorted(
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS
    )
    path = parsed.path or "/"
    # Beisen/Zhiye embedded shell URLs (/custom/xq?hideAll=true&jobAdId=...) render blank when
    # opened directly; rewrite them to the official same-origin /form application page.
    if host.endswith(".zhiye.com") and "/custom/xq" in path.lower():
        job_ad_id = next(
            (v.strip() for k, v in kept_params if k.lower() == "jobadid" and v.strip()),
            "",
        )
        if job_ad_id:
            path = "/form"
            kept_params = [("fromPage", "job"), ("jobAdId", job_ad_id)]
    query_str = urlencode(kept_params)
    fragment = parsed.fragment
    if fragment and any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in fragment):
        raise PolicyDeniedError(
            "URL fragment contains unsafe whitespace/control characters",
            code="INVALID_URL",
        )
    hash_part = f"#{fragment}" if fragment else ""
    normalized = f"{origin}{path}" + (f"?{query_str}" if query_str else "") + hash_part
    return origin, normalized


def derive_application_key(apply_url: str, fallback_job_id: str) -> str:
    """Derive the stable application key shared by task creation and application lists."""
    parsed = urlsplit(apply_url)
    qs = parse_qs(parsed.query)
    if "draft_id" in qs and qs["draft_id"]:
        return qs["draft_id"][0]
    if "/forms/standard" in parsed.path:
        return "std-default"
    if "/forms/dynamic" in parsed.path:
        return "dyn-default"
    if "/forms/multistep" in parsed.path:
        return "draft-default"
    return fallback_job_id


def build_canonical_job_key(
    *,
    company_name: str,
    normalized_url: str,
    external_id: str | None = None,
    batch_name: str | None = None,
) -> str:
    """Compute canonical deduplication key (company + external_id/batch, else normalized URL)."""
    comp_norm = company_name.strip().lower()
    batch_norm = (batch_name or "default").strip().lower()
    if external_id and external_id.strip():
        return f"ext::{comp_norm}::{external_id.strip()}::{batch_norm}"
    return f"url::{comp_norm}::{normalized_url}::{batch_norm}"


@dataclass(frozen=True)
class CompanyRecord:
    id: str
    name: str
    group_name: str | None
    category: str
    industry: str
    career_url: str
    ats_hint: str | None
    source: str
    validity_status: str
    verified_at: str | None
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class JobRecord:
    id: str
    company_id: str | None
    company_name: str
    external_id: str | None
    title: str
    batch_name: str | None
    apply_url: str
    canonical_key: str
    location: str | None
    source: str
    observed_at: str


@dataclass(frozen=True)
class DuplicateWarning:
    code: str
    existing_job_id: str
    existing_task_id: str | None
    existing_application_id: str | None
    existing_result: str | None
    safe_message: str


@dataclass(frozen=True)
class JobImportResult:
    job: JobRecord
    is_existing_job: bool
    duplicate_warning: DuplicateWarning | None


class CompanyRegistryService:
    """Manages official enterprise career directory and single-job import with deduplication."""

    def __init__(self, db: SQLiteDatabase) -> None:
        self._db = db

    def _row_to_company(self, row) -> CompanyRecord:
        return CompanyRecord(
            id=row["id"],
            name=row["name"],
            group_name=row["group_name"],
            category=row["category"],
            industry=row["industry"],
            career_url=row["career_url"],
            ats_hint=row["ats_hint"],
            source=row["source"],
            validity_status=row["validity_status"],
            verified_at=row["verified_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _row_to_job(self, row) -> JobRecord:
        return JobRecord(
            id=row["id"],
            company_id=row["company_id"],
            company_name=row["company_name"],
            external_id=row["external_id"],
            title=row["title"],
            batch_name=row["batch_name"],
            apply_url=row["apply_url"],
            canonical_key=row["canonical_key"],
            location=row["location"],
            source=row["source"],
            observed_at=row["observed_at"],
        )

    def register_company(
        self,
        *,
        name: str,
        category: str,
        industry: str,
        career_url: str,
        source: str,
        group_name: str | None = None,
        ats_hint: str | None = None,
        verified_at: str | None = None,
        allow_loopback: bool = False,
    ) -> CompanyRecord:
        """Create or update an official enterprise career entry with URL validation."""
        _, norm_url = normalize_apply_url(career_url, allow_loopback=allow_loopback)
        now = _iso_now()
        ver_ts = verified_at or now
        cid = f"comp-{uuid.uuid4().hex[:12]}"

        with self._db.transaction(immediate=True) as con:
            existing = con.execute(
                "SELECT id FROM companies WHERE name = ?;", (name.strip(),)
            ).fetchone()
            if existing is not None:
                cid = existing["id"]
                con.execute(
                    """
                    UPDATE companies
                    SET group_name = ?, category = ?, industry = ?, career_url = ?,
                        ats_hint = ?, source = ?, validity_status = 'active',
                        verified_at = ?, updated_at = ?
                    WHERE id = ?;
                    """,
                    (
                        group_name,
                        category,
                        industry,
                        norm_url,
                        ats_hint,
                        source,
                        ver_ts,
                        now,
                        cid,
                    ),
                )
            else:
                con.execute(
                    """
                    INSERT INTO companies (
                        id, name, group_name, category, industry, career_url,
                        ats_hint, source, validity_status, verified_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?);
                    """,
                    (
                        cid,
                        name.strip(),
                        group_name,
                        category,
                        industry,
                        norm_url,
                        ats_hint,
                        source,
                        ver_ts,
                        now,
                        now,
                    ),
                )
            row = con.execute("SELECT * FROM companies WHERE id = ?;", (cid,)).fetchone()
            return self._row_to_company(row)

    def search_companies(
        self,
        *,
        q: str | None = None,
        category: str | None = None,
        industry: str | None = None,
        validity_status: str | None = "active",
    ) -> list[CompanyRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if q and q.strip():
            like = f"%{q.strip()}%"
            clauses.append("(name LIKE ? OR COALESCE(group_name, '') LIKE ? OR industry LIKE ?)")
            params.extend([like, like, like])
        if category:
            clauses.append("category = ?")
            params.append(category)
        if industry:
            clauses.append("industry = ?")
            params.append(industry)
        if validity_status:
            clauses.append("validity_status = ?")
            params.append(validity_status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._db.read_connection() as con:
            rows = con.execute(
                f"SELECT * FROM companies {where} ORDER BY name ASC;", params
            ).fetchall()
        return [self._row_to_company(r) for r in rows]

    def mark_company_validity(self, company_id: str, validity_status: str) -> CompanyRecord:
        if validity_status not in ("active", "invalid", "unknown"):
            raise PolicyDeniedError(f"Invalid company validity_status: {validity_status}")
        now = _iso_now()
        with self._db.transaction(immediate=True) as con:
            cur = con.execute(
                "UPDATE companies SET validity_status = ?, updated_at = ? WHERE id = ?;",
                (validity_status, now, company_id),
            )
            if cur.rowcount != 1:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message=f"Company '{company_id}' not found",
                )
            row = con.execute("SELECT * FROM companies WHERE id = ?;", (company_id,)).fetchone()
            return self._row_to_company(row)

    def import_job(
        self,
        *,
        company_name: str,
        title: str,
        apply_url: str,
        company_id: str | None = None,
        external_id: str | None = None,
        batch_name: str | None = None,
        location: str | None = None,
        source: str = "manual_url",
        allow_loopback: bool = False,
    ) -> JobImportResult:
        """Import a single job link with URL validation and duplicate application checking (FR-05)."""
        _, norm_url = normalize_apply_url(apply_url, allow_loopback=allow_loopback)
        canonical_key = build_canonical_job_key(
            company_name=company_name,
            normalized_url=norm_url,
            external_id=external_id,
            batch_name=batch_name,
        )
        now = _iso_now()

        with self._db.transaction(immediate=True) as con:
            existing_row = con.execute(
                "SELECT * FROM jobs WHERE canonical_key = ?;", (canonical_key,)
            ).fetchone()
            if existing_row is not None:
                job = self._row_to_job(existing_row)
                is_existing = True
            else:
                jid = f"job-{uuid.uuid4().hex[:12]}"
                con.execute(
                    """
                    INSERT INTO jobs (
                        id, company_id, company_name, external_id, title,
                        batch_name, apply_url, canonical_key, location, source, observed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        jid,
                        company_id,
                        company_name.strip(),
                        external_id.strip() if external_id else None,
                        title.strip(),
                        batch_name.strip() if batch_name else None,
                        norm_url,
                        canonical_key,
                        location,
                        source,
                        now,
                    ),
                )
                row = con.execute("SELECT * FROM jobs WHERE id = ?;", (jid,)).fetchone()
                job = self._row_to_job(row)
                is_existing = False

            # Check duplicate applications in application_records or non-cancelled tasks referencing this exact job
            app_row = con.execute(
                """
                SELECT id, task_id, result FROM application_records
                WHERE job_ref = ? OR job_ref = ?
                ORDER BY submitted_at DESC LIMIT 1;
                """,
                (job.id, job.canonical_key),
            ).fetchone()
            task_row = con.execute(
                """
                SELECT id, state FROM tasks
                WHERE (job_ref = ? OR job_ref = ?) AND state NOT IN ('cancelled', 'failed')
                ORDER BY created_at DESC LIMIT 1;
                """,
                (job.id, job.canonical_key),
            ).fetchone()

        warning: DuplicateWarning | None = None
        if app_row is not None:
            warning = DuplicateWarning(
                code="DUPLICATE_APPLICATION",
                existing_job_id=job.id,
                existing_task_id=app_row["task_id"],
                existing_application_id=app_row["id"],
                existing_result=app_row["result"],
                safe_message=f"已存在同一岗位的历史投递记录（result={app_row['result']}），请确认是否重复申请",
            )
        elif task_row is not None:
            warning = DuplicateWarning(
                code="DUPLICATE_APPLICATION",
                existing_job_id=job.id,
                existing_task_id=task_row["id"],
                existing_application_id=None,
                existing_result=task_row["state"],
                safe_message=f"已存在同一岗位的进行中/待核验任务（state={task_row['state']}）",
            )

        return JobImportResult(
            job=job,
            is_existing_job=is_existing,
            duplicate_warning=warning,
        )

    def get_job(self, job_id: str) -> JobRecord:
        with self._db.read_connection() as con:
            row = con.execute("SELECT * FROM jobs WHERE id = ?;", (job_id,)).fetchone()
            if row is None:
                raise ApplyAgentError(
                    code="RESOURCE_NOT_FOUND",
                    safe_message=f"Job '{job_id}' not found",
                )
            return self._row_to_job(row)

    def list_jobs_by_source_prefix(
        self, prefix: str, *, limit: int = 50
    ) -> list[JobRecord]:
        """List jobs whose ``source`` starts with ``prefix`` (e.g. ``discovery:``)."""
        lim = max(1, min(100, limit))
        escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with self._db.read_connection() as con:
            rows = con.execute(
                "SELECT * FROM jobs WHERE source LIKE ? ESCAPE '\\' "
                "ORDER BY observed_at DESC, id DESC LIMIT ?;",
                (f"{escaped}%", lim),
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def list_jobs(
        self,
        *,
        company_id: str | None = None,
        limit: int = 30,
        cursor: str | None = None,
    ) -> list[JobRecord]:
        lim = max(1, min(100, limit))
        clauses: list[str] = []
        params: list[Any] = []
        if company_id:
            clauses.append("company_id = ?")
            params.append(company_id)
        if cursor:
            clauses.append("observed_at < ?")
            params.append(cursor)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(lim)
        with self._db.read_connection() as con:
            rows = con.execute(
                f"SELECT * FROM jobs {where} ORDER BY observed_at DESC, id DESC LIMIT ?;",
                params,
            ).fetchall()
        return [self._row_to_job(r) for r in rows]
