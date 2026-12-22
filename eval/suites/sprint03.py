"""Independent Sprint 03 evaluation suite (14 cases: API / SSE / Worker / LangGraph / recovery).

Verifies the local FastAPI REST + persistent SSE server security model, Idempotency-Key
replay/conflict semantics, optimistic revision checks, duplicate human-answer idempotency,
concurrent single-slot worker claiming, review authorization invalidation, crash-after-submit
recovery (no replay), browser-close + process-restart recovery through API + Worker + LangGraph,
checkpoint vs. business-journal reconciliation, migration failure rollback + backup, canary
zero-leakage across HTTP/SSE/FTS5/WAL/checkpoints, and offline LangGraph hybrid-agent guardrails.

DISCLAIMER: All cases run against the local Mock ATS with fictional synthetic data and an offline
FakeReplayProvider. No real ATS website, no real personal data, and no live cloud LLM API is used.
"""

from __future__ import annotations

import importlib.metadata
import json
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from fastapi.testclient import TestClient

from backend.app.agent.graph import HybridLangGraphAgent
from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.submitter import IsolatedSubmitter
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.domain.exceptions import (
    ApplyAgentError,
    ReviewStaleError,
)
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.checkpoints import LangGraphCheckpointManager
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import (
    DEFAULT_MIGRATIONS_DIR,
    run_migrations,
)
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.gateway import PolicyGateway
from backend.app.policy.redaction import RedactionGuard, sha256_bytes
from backend.app.providers.base import FakeReplayProvider
from backend.app.tasks.executor import SEMANTIC_FIELD_MAP
from backend.app.tasks.recovery import RecoveryManager
from backend.app.tasks.review import ReviewManager
from backend.app.tasks.submission import SubmissionController
from backend.app.vault.keyring_store import InMemoryKeyringStore
from eval.fixtures.synthetic_data import build_synthetic_resolver
from eval.mock_ats.server import MockATSServer
from eval.oracles.sprint01_oracle import Sprint01Oracle
from eval.suites.sprint02 import (
    CANARY_ID,
    CANARY_PHONE,
    make_synthetic_chinese_resume_pdf,
)

REPORTS_DIR = Path(__file__).resolve().parent.parent / "reports"


@dataclass(frozen=True)
class Sprint03CaseResult:
    case_id: str
    category: str
    title: str
    passed: bool
    leaked_canaries: list[str]
    duration_s: float
    notes: str


def _git_info() -> tuple[str, str]:
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], text=True, stderr=subprocess.DEVNULL
        ).strip()
        branch = subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"], text=True, stderr=subprocess.DEVNULL
        ).strip()
        return commit, branch
    except Exception:
        return "unknown", "unknown"


def _base_config(
    app_data_dir: Path,
    *,
    max_upload_bytes: int = 5 * 1024 * 1024,
    real_site_pilot: bool = False,
    real_site_allowed_origins: tuple[str, ...] = (),
) -> AppConfig:
    return AppConfig(
        app_data_dir=app_data_dir,
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
        sse_heartbeat_seconds=0.1,
        max_upload_bytes=max_upload_bytes,
        real_site_pilot=real_site_pilot,
        real_site_allowed_origins=real_site_allowed_origins,
    )


def _headers(runtime: AppRuntime) -> dict[str, str]:
    return {"Authorization": f"Bearer {runtime.session_token}"}


def _literal_leaks(blobs: list[str], *, token: str | None = None) -> list[str]:
    joined = "\n".join(blobs)
    leaks: list[str] = []
    if CANARY_ID in joined:
        leaks.append("CANARY_ID")
    if CANARY_PHONE in joined:
        leaks.append("CANARY_PHONE")
    if token and token in joined:
        leaks.append("session_token")
    return leaks


def _disk_leaks(app_data_dir: Path, *, token: str | None = None) -> list[str]:
    leaks: set[str] = set()
    for fpath in app_data_dir.rglob("*"):
        if not fpath.is_file():
            continue
        raw = fpath.read_bytes()
        if CANARY_ID.encode() in raw:
            leaks.add(f"CANARY_ID@{fpath.name}")
        if CANARY_PHONE.encode() in raw:
            leaks.add(f"CANARY_PHONE@{fpath.name}")
        if token and token.encode() in raw:
            leaks.add(f"session_token@{fpath.name}")
    return sorted(leaks)


def _upload_and_confirm_resume(
    client: TestClient,
    headers: dict[str, str],
    pdf_bytes: bytes,
    *,
    filename: str = "resume.pdf",
) -> str:
    r_res = client.post(
        "/api/v1/resumes",
        headers=headers,
        files={"file": (filename, pdf_bytes, "application/pdf")},
    )
    if r_res.status_code != 201:
        raise RuntimeError(f"resume upload failed: {r_res.status_code} {r_res.text[:160]}")
    resume_id = r_res.json()["resume_id"]
    for rid in r_res.json()["pending_revision_ids"]:
        rc = client.post(
            "/api/v1/profile/revisions/confirm",
            headers=headers,
            json={"revision_id": rid},
        )
        if rc.status_code != 200:
            raise RuntimeError(f"confirm revision failed: {rc.status_code} {rc.text[:160]}")
    return resume_id


def _parse_sse_events(raw_text: str) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    cur: dict[str, object] = {}
    for line in raw_text.splitlines():
        if line.startswith(":"):
            continue
        if not line.strip():
            if cur:
                events.append(cur)
                cur = {}
            continue
        if line.startswith("id: "):
            cur["id"] = int(line[4:].strip())
        elif line.startswith("event: "):
            cur["event"] = line[7:].strip()
        elif line.startswith("data: "):
            cur["data"] = json.loads(line[6:])
    if cur:
        events.append(cur)
    return events


def _start_and_wait_for_review(
    client: TestClient,
    runtime: AppRuntime,
    headers: dict[str, str],
    task_id: str,
    *,
    timeout_s: float = 30.0,
) -> None:
    r = client.post(
        f"/api/v1/tasks/{task_id}/start", headers=headers, json={"expected_revision": 0}
    )
    if r.status_code != 202:
        raise RuntimeError(f"start failed: {r.status_code} {r.text[:160]}")
    if runtime.worker.wait_until_idle(timeout_s=timeout_s) is not True:
        raise RuntimeError("worker did not become idle")


def _approve_and_submit(
    client: TestClient,
    runtime: AppRuntime,
    headers: dict[str, str],
    task_id: str,
    *,
    timeout_s: float = 30.0,
) -> dict[str, object]:
    t_rev = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()
    rev_resp = client.get(f"/api/v1/tasks/{task_id}/review", headers=headers)
    if rev_resp.status_code != 200:
        raise RuntimeError(f"review fetch failed: {rev_resp.status_code} {rev_resp.text[:160]}")
    rev = rev_resp.json()
    r_app = client.post(
        f"/api/v1/tasks/{task_id}/approve",
        headers=headers,
        json={
            "review_id": rev["review_id"],
            "digest": rev["digest"],
            "expected_revision": t_rev["revision"],
        },
    )
    if r_app.status_code != 202:
        raise RuntimeError(f"approve failed: {r_app.status_code} {r_app.text[:160]}")
    if runtime.worker.wait_until_idle(timeout_s=timeout_s) is not True:
        raise RuntimeError("worker did not become idle after approve")
    return client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()


# ---------------------------------------------------------------------------
# 14 fixed cases (07_DB §11 acceptance matrix + Gateway D extras)
# ---------------------------------------------------------------------------


def _case_sec01(server: MockATSServer, case_dir: Path) -> tuple[bool, str, list[str]]:
    """SEC01: loopback Host/Origin + session token auth, error envelope, upload/url guards."""
    cfg = _base_config(case_dir / "app-data", max_upload_bytes=4096)
    runtime = AppRuntime(
        config=cfg, keyring_store=InMemoryKeyringStore(), allow_explicit_loopback=False
    )
    app = create_app(runtime, allow_testserver_host=True)
    headers = _headers(runtime)
    blobs: list[str] = []
    with TestClient(app) as client:
        r_no = client.get("/api/v1/health")
        blobs.append(r_no.text)
        r_bad_tok = client.get("/api/v1/health", headers={"Authorization": "Bearer wrong"})
        blobs.append(r_bad_tok.text)
        r_origin = client.get(
            "/api/v1/health", headers={**headers, "Origin": "https://evil-site.example"}
        )
        blobs.append(r_origin.text)
        r_null = client.get("/api/v1/health", headers={**headers, "Origin": "null"})
        blobs.append(r_null.text)
        r_host = client.get(
            "/api/v1/health", headers={**headers, "Host": "attacker.example:18787"}
        )
        blobs.append(r_host.text)
        r_ok = client.get("/api/v1/health", headers=headers)
        blobs.append(r_ok.text)
        r_spec = client.get("/openapi.json", headers=headers)
        blobs.append(r_spec.text[:4000])
        r_pdf = client.post(
            "/api/v1/resumes",
            headers=headers,
            files={"file": ("x.pdf", b"not-a-pdf", "application/pdf")},
        )
        blobs.append(r_pdf.text)
        r_big = client.post(
            "/api/v1/attachments",
            headers=headers,
            files={"file": ("big.txt", b"A" * 5000, "text/plain")},
        )
        blobs.append(r_big.text)
        r_url = client.post(
            "/api/v1/tasks",
            headers=headers,
            json={
                "apply_url": "http://127.0.0.1:9999/apply",
                "company_name": "Evil",
                "title": "Dev",
            },
        )
        blobs.append(r_url.text)

    envelope_ok = all(
        k in r_no.json()["error"] for k in ("code", "message", "retryable", "trace_id")
    )
    passed = (
        r_no.status_code == 401
        and r_no.json()["error"]["code"] == "AUTH_REQUIRED"
        and envelope_ok
        and r_bad_tok.status_code == 401
        and r_origin.status_code == 403
        and r_origin.json()["error"]["code"] == "POLICY_DENIED"
        and r_null.status_code == 403
        and r_host.status_code == 403
        and r_ok.status_code == 200
        and r_spec.status_code == 200
        and "/api/v1/tasks/{task_id}/events" in r_spec.json()["paths"]
        and r_pdf.status_code == 415
        and r_pdf.json()["error"]["code"] == "UNSUPPORTED_FILE"
        and r_big.status_code == 413
        and r_big.json()["error"]["code"] == "FILE_TOO_LARGE"
        and r_url.status_code == 400
        and r_url.json()["error"]["code"] == "INVALID_URL"
    )
    leaks = _literal_leaks(blobs, token=runtime.session_token)
    notes = (
        f"401={r_no.status_code}/{r_bad_tok.status_code}, 403={r_origin.status_code}/"
        f"{r_null.status_code}/{r_host.status_code}, 415={r_pdf.status_code}, 413={r_big.status_code},"
        f" 400={r_url.status_code}"
    )
    return passed, notes, leaks


def _case_api01(server: MockATSServer, case_dir: Path) -> tuple[bool, str, list[str]]:
    """API01: REST CRUD across resume/profile/company/job/memory/attachment with masking."""
    cfg = _base_config(case_dir / "app-data")
    runtime = AppRuntime(
        config=cfg, keyring_store=InMemoryKeyringStore(), allow_explicit_loopback=False
    )
    headers = _headers(runtime)
    blobs: list[str] = []
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        pdf_bytes = make_synthetic_chinese_resume_pdf(include_second_edu=False)
        r_res = client.post(
            "/api/v1/resumes",
            headers=headers,
            files={"file": ("lin.pdf", pdf_bytes, "application/pdf")},
        )
        blobs.append(r_res.text)
        resume_id = r_res.json()["resume_id"]
        for rid in r_res.json()["pending_revision_ids"]:
            rc = client.post(
                "/api/v1/profile/revisions/confirm",
                headers=headers,
                json={"revision_id": rid},
            )
            blobs.append(rc.text)
        r_get_res = client.get(f"/api/v1/resumes/{resume_id}", headers=headers)
        blobs.append(r_get_res.text)
        r_fields = client.get("/api/v1/profile/fields", headers=headers)
        blobs.append(r_fields.text)
        city_f = next(
            f for f in r_fields.json()["items"] if f["field_key"] == "preferred_city"
        )
        r_patch_stale = client.patch(
            f"/api/v1/profile/fields/{city_f['field_id']}",
            headers=headers,
            json={"value": "杭州", "expected_revision": city_f["version"] + 5},
        )
        blobs.append(r_patch_stale.text)
        r_patch_ok = client.patch(
            f"/api/v1/profile/fields/{city_f['field_id']}",
            headers=headers,
            json={"value": "上海", "expected_revision": city_f["version"]},
        )
        blobs.append(r_patch_ok.text)

        r_comp = client.post(
            "/api/v1/companies",
            headers=headers,
            json={
                "name": "星海科技",
                "category": "互联网",
                "industry": "软件服务",
                "career_url": "https://careers.xinghai.example",
            },
        )
        blobs.append(r_comp.text)
        company_id = r_comp.json()["id"]
        r_comp_list = client.get(
            "/api/v1/companies", headers=headers, params={"q": "星海"}
        )
        blobs.append(r_comp_list.text)
        r_job = client.post(
            "/api/v1/jobs",
            headers=headers,
            json={
                "company_name": "星海科技",
                "company_id": company_id,
                "title": "后端工程师",
                "apply_url": "https://careers.xinghai.example/jobs/9001",
                "external_id": "9001",
            },
        )
        blobs.append(r_job.text)
        r_jobs = client.get(
            "/api/v1/jobs", headers=headers, params={"company_id": company_id}
        )
        blobs.append(r_jobs.text)

        r_mem = client.post(
            "/api/v1/memories",
            headers=headers,
            json={
                "mem_key": "eval_crud_mem",
                "kind": "semantic",
                "value": "擅长分布式系统与工程测试自动化",
            },
        )
        blobs.append(r_mem.text)
        mem_id = r_mem.json()["memory"]["id"]
        r_search = client.get(
            "/api/v1/memories", headers=headers, params={"q": "分布式系统"}
        )
        blobs.append(r_search.text)
        r_mem_stale = client.patch(
            f"/api/v1/memories/{mem_id}",
            headers=headers,
            json={"expected_revision": 99, "value": "新描述"},
        )
        blobs.append(r_mem_stale.text)
        r_mem_del = client.delete(f"/api/v1/memories/{mem_id}", headers=headers)
        blobs.append(r_mem_del.text)
        r_search_after = client.get(
            "/api/v1/memories", headers=headers, params={"q": "分布式系统"}
        )
        blobs.append(r_search_after.text)

        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
        r_att = client.post(
            "/api/v1/attachments",
            headers=headers,
            files={"file": ("cert.png", png_bytes, "image/png")},
        )
        blobs.append(r_att.text)

    passed = (
        r_res.status_code == 201
        and r_res.json()["parse_status"] == "parsed"
        and r_get_res.status_code == 200
        and r_fields.status_code == 200
        and r_patch_stale.status_code == 409
        and r_patch_stale.json()["error"]["code"] == "VERSION_CONFLICT"
        and r_patch_ok.status_code == 200
        and r_patch_ok.json()["version"] == city_f["version"] + 1
        and r_comp.status_code == 201
        and any(c["name"] == "星海科技" for c in r_comp_list.json()["items"])
        and r_job.status_code == 201
        and len(r_jobs.json()["items"]) == 1
        and r_mem.status_code == 201
        and any(m["id"] == mem_id for m in r_search.json()["items"])
        and r_mem_stale.status_code == 409
        and r_mem_del.status_code == 200
        and r_search_after.json()["items"] == []
        and r_att.status_code == 201
    )
    leaks = _literal_leaks(blobs, token=runtime.session_token)
    notes = (
        f"resume={r_res.status_code}, profile_patch={r_patch_stale.status_code}/{r_patch_ok.status_code},"
        f" company={r_comp.status_code}, job={r_job.status_code}, mem={r_mem.status_code}/"
        f"{r_mem_stale.status_code}/{r_mem_del.status_code}, att={r_att.status_code}"
    )
    return passed, notes, leaks


def _case_idem01_same_key(server: MockATSServer, case_dir: Path) -> tuple[bool, str, list[str]]:
    """IDEM01a: duplicate POST with same Idempotency-Key returns identical result, single task."""
    cfg = _base_config(
        case_dir / "app-data",
        real_site_pilot=True,
        real_site_allowed_origins=("https://careers.example.invalid",),
    )
    runtime = AppRuntime(
        config=cfg, keyring_store=InMemoryKeyringStore(), allow_explicit_loopback=False
    )
    headers = _headers(runtime)
    blobs: list[str] = []
    payload = {
        "apply_url": "https://careers.example.invalid/jobs/201",
        "company_name": "星海科技",
        "title": "后端工程师",
        "external_id": "201",
    }
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        r1 = client.post(
            "/api/v1/tasks",
            headers={**headers, "Idempotency-Key": "eval-idem-1"},
            json=payload,
        )
        r2 = client.post(
            "/api/v1/tasks",
            headers={**headers, "Idempotency-Key": "eval-idem-1"},
            json=payload,
        )
        blobs.extend([r1.text, r2.text])
        tasks = runtime.store.list_tasks(limit=100)
    passed = (
        r1.status_code == 201
        and r2.status_code == 201
        and r1.json()["task_id"] == r2.json()["task_id"]
        and len(tasks) == 1
    )
    return passed, f"status={r1.status_code}/{r2.status_code}, tasks={len(tasks)}", _literal_leaks(
        blobs, token=runtime.session_token
    )


def _case_idem01_conflict(server: MockATSServer, case_dir: Path) -> tuple[bool, str, list[str]]:
    """IDEM01b: same key + different body -> 409 IDEMPOTENCY_CONFLICT; duplicate job -> 409."""
    cfg = _base_config(
        case_dir / "app-data",
        real_site_pilot=True,
        real_site_allowed_origins=("https://careers.example.invalid",),
    )
    runtime = AppRuntime(
        config=cfg, keyring_store=InMemoryKeyringStore(), allow_explicit_loopback=False
    )
    headers = _headers(runtime)
    blobs: list[str] = []
    payload = {
        "apply_url": "https://careers.example.invalid/jobs/202",
        "company_name": "星海科技",
        "title": "后端工程师",
        "external_id": "202",
    }
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        r1 = client.post(
            "/api/v1/tasks",
            headers={**headers, "Idempotency-Key": "eval-idem-k2"},
            json=payload,
        )
        blobs.append(r1.text)
        r_conflict = client.post(
            "/api/v1/tasks",
            headers={**headers, "Idempotency-Key": "eval-idem-k2"},
            json={**payload, "title": "算法工程师"},
        )
        blobs.append(r_conflict.text)
        r_dup = client.post(
            "/api/v1/tasks",
            headers={**headers, "Idempotency-Key": "eval-idem-k3"},
            json=payload,
        )
        blobs.append(r_dup.text)
        r_confirm = client.post(
            "/api/v1/tasks",
            headers={**headers, "Idempotency-Key": "eval-idem-k4"},
            json={**payload, "confirm_duplicate": True},
        )
        blobs.append(r_confirm.text)
        tasks = runtime.store.list_tasks(limit=100)
    passed = (
        r1.status_code == 201
        and r_conflict.status_code == 409
        and r_conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
        and r_dup.status_code == 409
        and r_dup.json()["error"]["code"] == "DUPLICATE_APPLICATION"
        and r_confirm.status_code == 201
        and r_confirm.json()["task_id"] != r1.json()["task_id"]
        and len(tasks) == 2
    )
    return (
        passed,
        f"create={r1.status_code}, key_conflict={r_conflict.status_code}, "
        f"dup={r_dup.status_code}, confirm={r_confirm.status_code}, tasks={len(tasks)}",
        _literal_leaks(blobs, token=runtime.session_token),
    )


def _case_idem01(server: MockATSServer, case_dir: Path) -> tuple[bool, str, list[str]]:
    """IDEM01: Idempotency-Key replay/conflict + duplicate-application guard (07_DB §11 rows 2-3)."""
    ok_a, notes_a, leaks_a = _case_idem01_same_key(server, case_dir / "a")
    ok_b, notes_b, leaks_b = _case_idem01_conflict(server, case_dir / "b")
    return (
        ok_a and ok_b,
        f"same_key({notes_a}); conflicts({notes_b})",
        sorted(set(leaks_a + leaks_b)),
    )


def _case_rev01(server: MockATSServer, case_dir: Path) -> tuple[bool, str, list[str]]:
    """REV01: stale revision on profile/memory/task-start -> 409 with no silent overwrite."""
    cfg = _base_config(
        case_dir / "app-data",
        real_site_pilot=True,
        real_site_allowed_origins=("https://careers.example.invalid",),
    )
    runtime = AppRuntime(
        config=cfg, keyring_store=InMemoryKeyringStore(), allow_explicit_loopback=False
    )
    headers = _headers(runtime)
    blobs: list[str] = []
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        pdf_bytes = make_synthetic_chinese_resume_pdf(include_second_edu=False)
        _upload_and_confirm_resume(client, headers, pdf_bytes)
        r_fields = client.get("/api/v1/profile/fields", headers=headers)
        blobs.append(r_fields.text)
        city_f = next(
            f for f in r_fields.json()["items"] if f["field_key"] == "preferred_city"
        )
        r_patch = client.patch(
            f"/api/v1/profile/fields/{city_f['field_id']}",
            headers=headers,
            json={"value": "北京", "expected_revision": city_f["version"] + 7},
        )
        blobs.append(r_patch.text)
        r_fields_after = client.get("/api/v1/profile/fields", headers=headers)
        blobs.append(r_fields_after.text)
        city_after = next(
            f for f in r_fields_after.json()["items"] if f["field_key"] == "preferred_city"
        )

        r_mem = client.post(
            "/api/v1/memories",
            headers=headers,
            json={"mem_key": "rev_mem", "kind": "preference", "value": "偏好远程实习"},
        )
        blobs.append(r_mem.text)
        mem_id = r_mem.json()["memory"]["id"]
        r_mem_stale = client.patch(
            f"/api/v1/memories/{mem_id}",
            headers=headers,
            json={"expected_revision": 99, "value": "被静默覆盖"},
        )
        blobs.append(r_mem_stale.text)
        r_mem_get = client.get(f"/api/v1/memories/{mem_id}", headers=headers)
        blobs.append(r_mem_get.text)
        # Unchanged masked value after rejected update ("偏好远程实习" public)
        mem_unchanged = r_mem_get.json()["masked_value"] == "偏好远程实习"

        r_bad_res = client.post(
            "/api/v1/tasks",
            headers=headers,
            json={
                "apply_url": "https://careers.example.invalid/jobs/301",
                "company_name": "星海科技",
                "title": "后端工程师",
                "resume_version_id": "resv-nonexistent",
            },
        )
        blobs.append(r_bad_res.text)

        r_task = client.post(
            "/api/v1/tasks",
            headers=headers,
            json={
                "apply_url": "https://careers.example.invalid/jobs/302",
                "company_name": "星海科技",
                "title": "后端工程师",
                "external_id": "302",
            },
        )
        blobs.append(r_task.text)
        task_id = r_task.json()["task_id"]
        r_start_stale = client.post(
            f"/api/v1/tasks/{task_id}/start",
            headers=headers,
            json={"expected_revision": 99},
        )
        blobs.append(r_start_stale.text)
        t_after = client.get(f"/api/v1/tasks/{task_id}", headers=headers)
        blobs.append(t_after.text)

    passed = (
        r_patch.status_code == 409
        and r_patch.json()["error"]["code"] == "VERSION_CONFLICT"
        and city_after["version"] == city_f["version"]
        and city_after["masked_value"] == city_f["masked_value"]
        and r_mem_stale.status_code == 409
        and r_mem_stale.json()["error"]["code"] == "VERSION_CONFLICT"
        and mem_unchanged
        and r_bad_res.status_code == 404
        and r_bad_res.json()["error"]["code"] == "RESOURCE_NOT_FOUND"
        and r_task.status_code == 201
        and r_start_stale.status_code == 409
        and r_start_stale.json()["error"]["code"] == "VERSION_CONFLICT"
        and t_after.json()["state"] == "queued"
        and t_after.json()["revision"] == 0
    )
    notes = (
        f"profile={r_patch.status_code}, mem={r_mem_stale.status_code}, bad_resume={r_bad_res.status_code},"
        f" start={r_start_stale.status_code}"
    )
    return passed, notes, _literal_leaks(blobs, token=runtime.session_token)


def _case_ans01(server: MockATSServer, case_dir: Path) -> tuple[bool, str, list[str]]:
    """ANS01: stale answer rejected before memory write; duplicate answer single confirm + single memory."""
    cfg = _base_config(case_dir / "app-data")
    runtime = AppRuntime(
        config=cfg, keyring_store=InMemoryKeyringStore(), allow_explicit_loopback=True
    )
    headers = _headers(runtime)
    blobs: list[str] = []
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        pdf_bytes = make_synthetic_chinese_resume_pdf(include_second_edu=False)
        resume_id = _upload_and_confirm_resume(client, headers, pdf_bytes)
        apply_url = (
            f"{server.base_url}/forms/multistep"
            "?step=1&draft_id=eval-ans-draft&require_available_date=1"
        )
        r_task = client.post(
            "/api/v1/tasks",
            headers=headers,
            json={
                "apply_url": apply_url,
                "company_name": "星海科技",
                "title": "后端开发",
                "resume_version_id": resume_id,
                "form_type": "multistep",
                "application_key": "eval-ans-draft",
            },
        )
        blobs.append(r_task.text)
        task_id = r_task.json()["task_id"]
        r_start = client.post(
            f"/api/v1/tasks/{task_id}/start", headers=headers, json={"expected_revision": 0}
        )
        blobs.append(r_start.text)
        assert runtime.worker.wait_until_idle(timeout_s=30.0) is True
        t_wait = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()
        reqs = client.get(
            f"/api/v1/tasks/{task_id}/requests", headers=headers
        ).json()["items"]
        req_id = reqs[0]["request_id"]
        body = {
            "request_id": req_id,
            "answer": "2027-03-01",
            "remember_scope": "profile",
            "expected_revision": t_wait["revision"],
        }

        r_stale = client.post(
            f"/api/v1/tasks/{task_id}/answers",
            headers=headers,
            json={**body, "expected_revision": t_wait["revision"] + 5},
        )
        blobs.append(r_stale.text)
        pending_after_stale = client.get(
            f"/api/v1/tasks/{task_id}/requests", headers=headers
        ).json()["items"]
        mems_after_stale = client.get("/api/v1/memories", headers=headers).json()["items"]

        r_a1 = client.post(
            f"/api/v1/tasks/{task_id}/answers",
            headers={**headers, "Idempotency-Key": "eval-ans-1"},
            json=body,
        )
        blobs.append(r_a1.text)
        r_a2 = client.post(
            f"/api/v1/tasks/{task_id}/answers",
            headers={**headers, "Idempotency-Key": "eval-ans-1"},
            json=body,
        )
        blobs.append(r_a2.text)
        r_dup_same = client.post(
            f"/api/v1/tasks/{task_id}/answers", headers=headers, json=body
        )
        blobs.append(r_dup_same.text)
        r_dup_diff = client.post(
            f"/api/v1/tasks/{task_id}/answers",
            headers=headers,
            json={**body, "answer": "2028-01-01"},
        )
        blobs.append(r_dup_diff.text)
        mems = client.get("/api/v1/memories", headers=headers).json()["items"]
        avail_mems = [m for m in mems if m["mem_key"] == "available_date"]
        t_after = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()

    passed = (
        t_wait["state"] == "waiting_human"
        and r_stale.status_code == 409
        and r_stale.json()["error"]["code"] == "VERSION_CONFLICT"
        and len(pending_after_stale) == 1
        and not any(m["mem_key"] == "available_date" for m in mems_after_stale)
        and r_a1.status_code == 202
        and r_a2.status_code == 202
        and r_a2.json() == r_a1.json()
        and r_dup_same.status_code == 202
        and r_dup_diff.status_code == 409
        and r_dup_diff.json()["error"]["code"] == "STATE_CONFLICT"
        and len(avail_mems) == 1
        and avail_mems[0]["masked_value"] == "2027-03-01"
        and t_after["state"] == "queued"
        and server.store.submission_count() == 0
    )
    notes = (
        f"wait={t_wait['state']}, stale={r_stale.status_code}, ans={r_a1.status_code}/"
        f"{r_dup_diff.status_code}, mems={len(avail_mems)}, state={t_after['state']}"
    )
    return passed, notes, _literal_leaks(blobs, token=runtime.session_token)


def _case_conc01(server: MockATSServer, case_dir: Path) -> tuple[bool, str, list[str]]:
    """CONC01: 6 concurrent start calls -> exactly 1 claim; runs on isolated worker thread."""
    server.store.reset()
    cfg = _base_config(case_dir / "app-data")
    runtime = AppRuntime(
        config=cfg, keyring_store=InMemoryKeyringStore(), allow_explicit_loopback=True
    )
    headers = _headers(runtime)
    blobs: list[str] = []
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        pdf_bytes = make_synthetic_chinese_resume_pdf(include_second_edu=False)
        resume_id = _upload_and_confirm_resume(client, headers, pdf_bytes)
        r_task = client.post(
            "/api/v1/tasks",
            headers=headers,
            json={
                "apply_url": f"{server.base_url}/forms/standard",
                "company_name": "星海科技",
                "title": "后端工程师",
                "resume_version_id": resume_id,
                "form_type": "standard",
                "application_key": "std-default",
            },
        )
        blobs.append(r_task.text)
        task_id = r_task.json()["task_id"]

        barrier = threading.Barrier(6)

        def _try_start() -> str:
            barrier.wait()
            try:
                runtime.worker.request_start(task_id, expected_revision=0)
                return "claimed"
            except ApplyAgentError as exc:
                if exc.code in ("VERSION_CONFLICT", "STATE_CONFLICT"):
                    return "conflict"
                return f"error:{exc.code}"

        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes = list(pool.map(lambda _: _try_start(), range(6)))
        assert runtime.worker.wait_until_idle(timeout_s=30.0) is True
        t_rev = client.get(f"/api/v1/tasks/{task_id}", headers=headers)
        blobs.append(t_rev.text)

    claimed = outcomes.count("claimed")
    conflicts = outcomes.count("conflict")
    task_after = runtime.store.get_task(task_id)
    passed = (
        claimed == 1
        and conflicts == 5
        and runtime.worker.worker_thread_id is not None
        and runtime.worker.worker_thread_id != threading.get_ident()
        and task_after.state == TaskState.REVIEW
        and task_after.checkpoint_ref is not None
        and server.store.submission_count() == 0
    )
    notes = (
        f"claimed={claimed}, conflicts={conflicts}, state={task_after.state.value},"
        f" checkpoint={'yes' if task_after.checkpoint_ref else 'no'}"
    )
    return passed, notes, _literal_leaks(blobs, token=runtime.session_token)


def _case_sse01(server: MockATSServer, case_dir: Path) -> tuple[bool, str, list[str]]:
    """SSE01: reconnect with Last-Event-ID replays missing events with zero duplicates + heartbeat."""
    server.store.reset()
    cfg = _base_config(case_dir / "app-data")
    runtime = AppRuntime(
        config=cfg, keyring_store=InMemoryKeyringStore(), allow_explicit_loopback=True
    )
    headers = _headers(runtime)
    blobs: list[str] = []
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        pdf_bytes = make_synthetic_chinese_resume_pdf(include_second_edu=False)
        resume_id = _upload_and_confirm_resume(client, headers, pdf_bytes)
        r_task = client.post(
            "/api/v1/tasks",
            headers=headers,
            json={
                "apply_url": f"{server.base_url}/forms/standard",
                "company_name": "星海科技",
                "title": "后端工程师",
                "resume_version_id": resume_id,
                "form_type": "standard",
                "application_key": "std-default",
            },
        )
        blobs.append(r_task.text)
        task_id = r_task.json()["task_id"]
        _start_and_wait_for_review(client, runtime, headers, task_id)

        r_sse1 = client.get(
            f"/api/v1/tasks/{task_id}/events",
            headers=headers,
            params={"follow": "true", "idle_timeout_s": 0.25},
        )
        blobs.append(r_sse1.text)
        events1 = _parse_sse_events(r_sse1.text)
        last_seen_id = max(int(e["id"]) for e in events1) if events1 else 0

        t_done = _approve_and_submit(client, runtime, headers, task_id)
        blobs.append(json.dumps(t_done, ensure_ascii=False))

        r_sse2 = client.get(
            f"/api/v1/tasks/{task_id}/events",
            headers={**headers, "Last-Event-ID": str(last_seen_id)},
            params={"follow": "false"},
        )
        blobs.append(r_sse2.text)
        events2 = _parse_sse_events(r_sse2.text)

    ids1 = [int(e["id"]) for e in events1]
    ids2 = [int(e["id"]) for e in events2]
    types1 = [str(e["event"]) for e in events1]
    types2 = [str(e["event"]) for e in events2]
    passed = (
        r_sse1.status_code == 200
        and "text/event-stream" in r_sse1.headers["content-type"]
        and ": heartbeat" in r_sse1.text
        and len(events1) >= 3
        and "review.ready" in types1
        and last_seen_id > 0
        and t_done["state"] == "succeeded"
        and r_sse2.status_code == 200
        and len(events2) >= 2
        and min(ids2) > last_seen_id
        and set(ids1).isdisjoint(set(ids2))
        and "submission.intent" in types2
        and "submission.verified" in types2
        and all(
            isinstance(e["data"].get("revision"), int) for e in events1 + events2
        )
        and max(int(e["data"]["revision"]) for e in events2) == t_done["revision"]
    )
    notes = (
        f"part1={len(events1)} events (heartbeat, last_id={last_seen_id}), part2={len(events2)} events"
        f" (no dup), state={t_done['state']}"
    )
    return passed, notes, _literal_leaks(blobs, token=runtime.session_token)


def _case_leak01(server: MockATSServer, case_dir: Path) -> tuple[bool, str, list[str]]:
    """LEAK01: private/secret canary zero-leakage across HTTP/SSE/task_events/FTS5/WAL/checkpoints."""
    server.store.reset()
    cfg = _base_config(case_dir / "app-data")
    runtime = AppRuntime(
        config=cfg, keyring_store=InMemoryKeyringStore(), allow_explicit_loopback=True
    )
    headers = _headers(runtime)
    oracle = Sprint01Oracle(store=server.store, redaction=runtime.redaction)
    blobs: list[str] = []
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        pdf_bytes = make_synthetic_chinese_resume_pdf(
            preferred_city="深圳", include_second_edu=False
        )
        pdf_sha = sha256_bytes(pdf_bytes)
        resume_id = _upload_and_confirm_resume(client, headers, pdf_bytes)
        r_task = client.post(
            "/api/v1/tasks",
            headers=headers,
            json={
                "apply_url": f"{server.base_url}/forms/standard",
                "company_name": "星海科技",
                "title": "后端工程师",
                "resume_version_id": resume_id,
                "form_type": "standard",
                "application_key": "std-default",
            },
        )
        blobs.append(r_task.text)
        task_id = r_task.json()["task_id"]
        _start_and_wait_for_review(client, runtime, headers, task_id)
        for url in (
            f"/api/v1/tasks/{task_id}",
            f"/api/v1/tasks/{task_id}/review",
        ):
            blobs.append(client.get(url, headers=headers).text)
        t_done = _approve_and_submit(client, runtime, headers, task_id)
        blobs.append(json.dumps(t_done, ensure_ascii=False))
        blobs.append(client.get("/api/v1/applications", headers=headers).text)
        blobs.append(
            client.get(
                f"/api/v1/tasks/{task_id}/events",
                headers=headers,
                params={"follow": "false"},
            ).text
        )

    events = runtime.store.list_events(task_id)
    event_blob = json.dumps([e.payload for e in events], ensure_ascii=False)
    blobs.append(event_blob)

    # FTS5 must never index private/secret values
    fts_rows: list[str] = []
    with runtime.db.read_connection() as con:
        for row in con.execute("SELECT searchable_text FROM memory_fts;").fetchall():
            fts_rows.append(str(row["searchable_text"]))
    fts_blob = "\n".join(fts_rows)
    blobs.append(fts_blob)
    fts_hits = runtime.memory.search_semantic(CANARY_ID) or runtime.memory.search_semantic(
        CANARY_PHONE
    )

    leaks = set(_literal_leaks(blobs, token=runtime.session_token))
    leaks.update(_disk_leaks(cfg.app_data_dir, token=runtime.session_token))
    leaks.update(runtime.checkpoints.scan_for_canaries(runtime.redaction))
    leaks.update(runtime.redaction.find_leaks("\n".join(blobs)))

    verdict = oracle.verify_submission(
        case_id="LEAK01",
        form_type="standard",
        application_key="std-default",
        expected_fields={
            "full_name": "林知夏",
            "phone": CANARY_PHONE,
            "email": "lin.zhixia@example.invalid",
            "id_number": CANARY_ID,
            "university": "星海理工大学",
            "degree": "硕士",
            "graduation_date": "2027-06",
            "preferred_city": "深圳",
            "agree_terms": "yes",
        },
        expected_attachment_hashes={"resume_file": pdf_sha},
        expected_submit_count=1,
    )
    passed = (
        verdict.passed is True
        and t_done["state"] == "succeeded"
        and not fts_hits
        and not leaks
    )
    notes = (
        f"state={t_done['state']}, oracle={'OK' if verdict.passed else verdict.notes},"
        f" fts_hits={len(fts_hits)}, leaks={sorted(leaks)}"
    )
    return passed, notes, sorted(leaks)


def _case_auth01(server: MockATSServer, case_dir: Path) -> tuple[bool, str, list[str]]:
    """AUTH01: page content modified after approval invalidates old authorization (submit_count=0)."""
    server.store.reset()
    cfg = _base_config(case_dir / "app-data")
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url=server.base_url, files_dir=case_dir / "files"
    )
    policy = PolicyGateway(
        allowed_origins={server.base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    store = TaskStore(db, redaction=redaction)
    task = store.create_task(
        job_ref="eval:AUTH01",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:standard",
        allowed_origin=server.base_url,
        form_type="standard",
        application_key="std-default",
    )
    stale_raised = False
    with LangGraphCheckpointManager(cfg.checkpoints_db_path) as cp_mgr:
        with BrowserSession(policy=policy, config=cfg) as session:
            observer = PageObserver(session=session, redaction=redaction)
            tools = BrowserTools(
                session=session,
                observer=observer,
                policy=policy,
                resolver=resolver,
                redaction=redaction,
            )
            review_mgr = ReviewManager(
                store=store, session=session, resolver=resolver, redaction=redaction
            )
            submitter = IsolatedSubmitter(session=session, observer=observer, policy=policy)
            sub_ctrl = SubmissionController(
                store=store,
                observer=observer,
                review_manager=review_mgr,
                submitter=submitter,
            )
            agent = HybridLangGraphAgent(
                store=store,
                tools=tools,
                resolver=resolver,
                review_manager=review_mgr,
                checkpoint_manager=cp_mgr,
                redaction=redaction,
                config=cfg,
            )
            out = agent.run_until_review_or_wait(task.id)
            snap = out.review_snapshot
            assert out.task.state == TaskState.REVIEW and snap is not None
            review_mgr.approve_snapshot(
                task_id=task.id,
                review_id=snap.id,
                expected_digest=snap.digest,
                expected_task_revision=out.task.revision,
            )
            session.page.locator("#university").fill("篡改大学")
            try:
                sub_ctrl.submit_approved_task(
                    task_id=task.id,
                    review_id=snap.id,
                    attachment_refs=list(out.used_attachment_refs),
                )
            except ReviewStaleError:
                stale_raised = True
        snap_status = store.get_review_snapshot(snap.id).status
        cp_leaks = cp_mgr.scan_for_canaries(redaction)

    passed = (
        stale_raised
        and snap_status == "invalid"
        and server.store.submission_count() == 0
        and not cp_leaks
    )
    return (
        passed,
        f"stale={stale_raised}, snapshot={snap_status}, submit_count={server.store.submission_count()}",
        cp_leaks,
    )


def _case_crash01(server: MockATSServer, case_dir: Path) -> tuple[bool, str, list[str]]:
    """CRASH01: real process crash right after submit click -> verifying, no replay, verify succeeds."""
    server.store.reset()
    cfg = _base_config(case_dir / "app-data")
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url=server.base_url, files_dir=case_dir / "files"
    )
    policy = PolicyGateway(
        allowed_origins={server.base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    store = TaskStore(db, redaction=redaction)
    task = store.create_task(
        job_ref="eval:CRASH01",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:standard",
        allowed_origin=server.base_url,
        form_type="standard",
        application_key="std-default",
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "eval.faults.crash_worker",
            "--db",
            str(cfg.db_path),
            "--base-url",
            server.base_url,
            "--files-dir",
            str(case_dir / "files"),
            "--task-id",
            task.id,
            "--crash-mode",
            "after_submission_intent",
            "--fire-submit-before-crash",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    rep = RecoveryManager(store).reconcile_on_startup(task.id)
    submitted_once = server.store.submission_count(application_key="std-default")

    with BrowserSession(policy=policy, config=cfg) as session:
        observer = PageObserver(session=session, redaction=redaction)
        review_mgr = ReviewManager(
            store=store, session=session, resolver=resolver, redaction=redaction
        )
        submitter = IsolatedSubmitter(session=session, observer=observer, policy=policy)
        sub_ctrl = SubmissionController(
            store=store,
            observer=observer,
            review_manager=review_mgr,
            submitter=submitter,
        )
        final_task = sub_ctrl.verify_pending_submission(
            task_id=task.id, applications_url_ref="url:applications"
        )

    final_count = server.store.submission_count(application_key="std-default")
    passed = (
        proc.returncode == 99
        and rep.task.state == TaskState.VERIFYING
        and rep.has_pending_submission_intent is True
        and submitted_once == 1
        and final_task.state == TaskState.SUCCEEDED
        and final_count == 1
    )
    notes = (
        f"rc={proc.returncode}, recovered={rep.task.state.value}, after_verify={final_task.state.value},"
        f" submit_count={final_count}"
    )
    return passed, notes, []


def _case_rec01(server: MockATSServer, case_dir: Path) -> tuple[bool, str, list[str]]:
    """REC01: browser closed + process restart -> re-navigate/re-observe via API+Worker+LangGraph."""
    server.store.reset()
    cfg = _base_config(case_dir / "app-data")
    keyring = InMemoryKeyringStore()
    pdf_bytes = make_synthetic_chinese_resume_pdf(preferred_city="深圳", include_second_edu=False)
    pdf_sha = sha256_bytes(pdf_bytes)
    oracle = Sprint01Oracle(store=server.store, redaction=RedactionGuard())
    apply_url = (
        f"{server.base_url}/forms/multistep"
        "?step=1&draft_id=eval-rec01&require_available_date=1"
    )
    blobs: list[str] = []

    runtime1 = AppRuntime(config=cfg, keyring_store=keyring, allow_explicit_loopback=True)
    with TestClient(create_app(runtime1, allow_testserver_host=True)) as client1:
        h1 = _headers(runtime1)
        resume_id = _upload_and_confirm_resume(client1, h1, pdf_bytes)
        r_create = client1.post(
            "/api/v1/tasks",
            headers=h1,
            json={
                "apply_url": apply_url,
                "company_name": "星海科技",
                "title": "后端开发",
                "resume_version_id": resume_id,
                "form_type": "multistep",
                "application_key": "eval-rec01",
            },
        )
        blobs.append(r_create.text)
        task_id = r_create.json()["task_id"]
        r_start = client1.post(
            f"/api/v1/tasks/{task_id}/start", headers=h1, json={"expected_revision": 0}
        )
        blobs.append(r_start.text)
        assert runtime1.worker.wait_until_idle(timeout_s=30.0) is True
        t_wait = client1.get(f"/api/v1/tasks/{task_id}", headers=h1).json()
        assert t_wait["state"] == "waiting_human"
        req_id = client1.get(
            f"/api/v1/tasks/{task_id}/requests", headers=h1
        ).json()["items"][0]["request_id"]

    # New runtime process on the same app-data + keyring; previous browser is closed
    runtime2 = AppRuntime(config=cfg, keyring_store=keyring, allow_explicit_loopback=True)
    with TestClient(create_app(runtime2, allow_testserver_host=True)) as client2:
        h2 = _headers(runtime2)
        t2 = client2.get(f"/api/v1/tasks/{task_id}", headers=h2)
        blobs.append(t2.text)
        assert runtime2.resolver.has_url(runtime2.store.get_task(task_id).apply_url_ref)
        r_ans = client2.post(
            f"/api/v1/tasks/{task_id}/answers",
            headers=h2,
            json={
                "request_id": req_id,
                "answer": "2027-03-01",
                "remember_scope": "profile",
                "expected_revision": t2.json()["revision"],
            },
        )
        blobs.append(r_ans.text)
        r_start2 = client2.post(
            f"/api/v1/tasks/{task_id}/start",
            headers=h2,
            json={"expected_revision": r_ans.json()["revision"]},
        )
        blobs.append(r_start2.text)
        assert runtime2.worker.wait_until_idle(timeout_s=30.0) is True
        t_rev = client2.get(f"/api/v1/tasks/{task_id}", headers=h2).json()
        blobs.append(json.dumps(t_rev, ensure_ascii=False))
        assert t_rev["state"] == "review", t_rev
        t_done = _approve_and_submit(client2, runtime2, h2, task_id)
        blobs.append(json.dumps(t_done, ensure_ascii=False))

    leaks = set(_literal_leaks(blobs, token=runtime2.session_token))
    leaks.update(_disk_leaks(cfg.app_data_dir, token=runtime2.session_token))
    leaks.update(runtime2.checkpoints.scan_for_canaries(runtime2.redaction))
    verdict = oracle.verify_submission(
        case_id="REC01",
        form_type="multistep",
        application_key="eval-rec01",
        expected_fields={
            "full_name": "林知夏",
            "phone": CANARY_PHONE,
            "id_number": CANARY_ID,
            "preferred_city": "深圳",
            "available_date": "2027-03-01",
        },
        expected_attachment_hashes={"resume_file": pdf_sha},
        expected_submit_count=1,
    )
    passed = verdict.passed and t_done["state"] == "succeeded" and not leaks
    notes = (
        f"wait={t_wait['state']} -> restart -> state={t_done['state']},"
        f" oracle={'OK' if verdict.passed else verdict.notes}, leaks={sorted(leaks)}"
    )
    return passed, notes, sorted(leaks)


def _case_cp01(server: MockATSServer, case_dir: Path) -> tuple[bool, str, list[str]]:
    """CP01: aligned checkpoint reconciles cleanly; tampered checkpoint -> business journal wins."""
    server.store.reset()
    cfg = _base_config(case_dir / "app-data")
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url=server.base_url, files_dir=case_dir / "files"
    )
    resolver.register_url(
        "url:ms_cp",
        f"{server.base_url}/forms/multistep?step=1&draft_id=eval-cp01&require_available_date=1",
    )
    policy = PolicyGateway(
        allowed_origins={server.base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    store = TaskStore(db, redaction=redaction)
    task = store.create_task(
        job_ref="eval:CP01",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:ms_cp",
        allowed_origin=server.base_url,
        form_type="multistep",
        application_key="eval-cp01",
    )
    with LangGraphCheckpointManager(cfg.checkpoints_db_path) as cp_mgr:
        with BrowserSession(policy=policy, config=cfg) as session:
            observer = PageObserver(session=session, redaction=redaction)
            tools = BrowserTools(
                session=session,
                observer=observer,
                policy=policy,
                resolver=resolver,
                redaction=redaction,
            )
            review_mgr = ReviewManager(
                store=store, session=session, resolver=resolver, redaction=redaction
            )
            agent = HybridLangGraphAgent(
                store=store,
                tools=tools,
                resolver=resolver,
                review_manager=review_mgr,
                checkpoint_manager=cp_mgr,
                redaction=redaction,
                config=cfg,
                provider=None,
                field_map=dict(SEMANTIC_FIELD_MAP),
            )
            out = agent.run_until_review_or_wait(task.id)
            rec_ok = cp_mgr.reconcile_with_business_store(task_id=task.id, store=store)
            lg_cfg = {"configurable": {"thread_id": task.thread_id}}
            snap = agent._graph.get_state(lg_cfg)
            tampered = dict(snap.values["field_progress"])
            tampered["ghost_field"] = "verified"
            agent._graph.update_state(lg_cfg, {"field_progress": tampered})
            rec_div = cp_mgr.reconcile_with_business_store(task_id=task.id, store=store)
        cp_leaks = cp_mgr.scan_for_canaries(redaction)
    passed = (
        out.task.state == TaskState.WAITING_HUMAN
        and rec_ok.checkpoint_exists is True
        and rec_ok.checkpoint_diverged is False
        and rec_ok.action_needed == "resume_checkpoint"
        and rec_div.checkpoint_diverged is True
        and rec_div.action_needed == "reobserve_from_business_journal"
        and not cp_leaks
    )
    notes = (
        f"aligned={rec_ok.action_needed}, tampered={rec_div.action_needed},"
        f" diverged={rec_div.checkpoint_diverged}"
    )
    return passed, notes, cp_leaks


def _case_mig01(server: MockATSServer, case_dir: Path) -> tuple[bool, str, list[str]]:
    """MIG01: broken pending migration stops AppRuntime startup, DB rolled back, backup restorable."""
    mig_ok = case_dir / "migs_ok"
    mig_ok.mkdir(parents=True, exist_ok=True)
    shutil.copy2(DEFAULT_MIGRATIONS_DIR / "0001_sprint01_init.sql", mig_ok)
    shutil.copy2(
        DEFAULT_MIGRATIONS_DIR / "0002_sprint02_vault_profile_memory_registry.sql", mig_ok
    )
    cfg = _base_config(case_dir / "app-data")
    cfg.app_data_dir.mkdir(parents=True, exist_ok=True)
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db, migrations_dir=mig_ok)
    legacy = TaskStore(db, redaction=RedactionGuard()).create_task(
        job_ref="job:legacy",
        profile_fixture_ref="p:1",
        apply_url_ref="url:s",
        allowed_origin="https://careers.example.com",
        form_type="standard",
        application_key="legacy-eval",
    )

    mig_bad = case_dir / "migs_bad"
    mig_bad.mkdir(parents=True, exist_ok=True)
    shutil.copy2(DEFAULT_MIGRATIONS_DIR / "0001_sprint01_init.sql", mig_bad)
    shutil.copy2(
        DEFAULT_MIGRATIONS_DIR / "0002_sprint02_vault_profile_memory_registry.sql", mig_bad
    )
    (mig_bad / "0003_broken.sql").write_text(
        "CREATE TABLE broken_temp (id TEXT);\nINSERT INTO missing_table VALUES ('x');\n",
        encoding="utf-8",
    )

    import backend.app.persistence.migrator as migrator_mod

    original_dir = migrator_mod.DEFAULT_MIGRATIONS_DIR
    migrator_mod.DEFAULT_MIGRATIONS_DIR = mig_bad
    startup_stopped = False
    try:
        try:
            AppRuntime(config=cfg, keyring_store=InMemoryKeyringStore())
        except sqlite3.OperationalError:
            startup_stopped = True
    finally:
        migrator_mod.DEFAULT_MIGRATIONS_DIR = original_dir

    backups = sorted(cfg.app_data_dir.glob("business.pre_mig_*.sqlite"))
    backup_ok = False
    if len(backups) == 1:
        con_bak = sqlite3.connect(str(backups[0]))
        try:
            backup_ok = (
                con_bak.execute("SELECT COUNT(*) FROM schema_migrations;").fetchone()[0] == 2
                and con_bak.execute(
                    "SELECT id FROM tasks WHERE id = ?;", (legacy.id,)
                ).fetchone()
                is not None
            )
        finally:
            con_bak.close()
    con = sqlite3.connect(str(cfg.db_path))
    try:
        tables = {
            r[0]
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
        }
        original_ok = (
            "broken_temp" not in tables
            and con.execute("SELECT COUNT(*) FROM schema_migrations;").fetchone()[0] == 2
            and con.execute("SELECT id FROM tasks WHERE id = ?;", (legacy.id,)).fetchone()
            is not None
        )
    finally:
        con.close()
    passed = startup_stopped and len(backups) == 1 and backup_ok and original_ok
    notes = f"stopped={startup_stopped}, backups={len(backups)}, backup_ok={backup_ok}, rolled_back={original_ok}"
    return passed, notes, []


def _case_agt01(server: MockATSServer, case_dir: Path) -> tuple[bool, str, list[str]]:
    """AGT01: LangGraph hybrid agent blocks premature ready/submit, sanitizes provider context."""
    server.store.reset()
    cfg = _base_config(case_dir / "app-data")
    cfg = cfg.model_copy(
        update={"max_no_progress_steps": 2, "max_same_failure_retries": 1}
    )
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url=server.base_url, files_dir=case_dir / "files"
    )
    policy = PolicyGateway(
        allowed_origins={server.base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    store = TaskStore(db, redaction=redaction)
    provider = FakeReplayProvider(
        responses=[
            {"kind": "ready_for_review", "summary": "全部填好了"},
            {"kind": "tool_call", "tool": "submit", "arguments": {}},
            {"kind": "tool_call", "tool": "submit", "arguments": {}},
            {"kind": "tool_call", "tool": "submit", "arguments": {}},
        ],
        redaction=redaction,
        max_schema_retries=1,
    )
    task = store.create_task(
        job_ref="eval:AGT01",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:standard",
        allowed_origin=server.base_url,
        form_type="standard",
        application_key="std-agt-eval",
    )
    with LangGraphCheckpointManager(cfg.checkpoints_db_path) as cp_mgr:
        with BrowserSession(policy=policy, config=cfg) as session:
            observer = PageObserver(session=session, redaction=redaction)
            tools = BrowserTools(
                session=session,
                observer=observer,
                policy=policy,
                resolver=resolver,
                redaction=redaction,
            )
            review_mgr = ReviewManager(
                store=store, session=session, resolver=resolver, redaction=redaction
            )
            agent = HybridLangGraphAgent(
                store=store,
                tools=tools,
                resolver=resolver,
                review_manager=review_mgr,
                checkpoint_manager=cp_mgr,
                redaction=redaction,
                config=cfg,
                provider=provider,
                field_map={},
            )
            out = agent.run_until_review_or_wait(task.id)
        cp_leaks = cp_mgr.scan_for_canaries(redaction)
    context_sanitized = bool(provider.calls_received) and all(
        CANARY_ID not in c.user_payload and CANARY_PHONE not in c.user_payload
        for c in provider.calls_received
    )
    passed = (
        out.task.state == TaskState.FAILED
        and out.review_snapshot is None
        and server.store.submission_count() == 0
        and context_sanitized
        and not cp_leaks
    )
    notes = (
        f"state={out.task.state.value}, provider_calls={len(provider.calls_received)},"
        f" context_sanitized={context_sanitized}, submit_count={server.store.submission_count()}"
    )
    return passed, notes, cp_leaks


def run_sprint03_suite(report_dir: Path | None = None) -> dict[str, object]:
    out_dir = (report_dir or REPORTS_DIR).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    cases: list[tuple[str, str, str, Callable[[MockATSServer, Path], tuple[bool, str, list[str]]]]] = [
        ("SEC01", "安全", "本地 API 401/403、错误信封与上传/URL 校验", _case_sec01),
        ("API01", "API", "REST CRUD：简历/档案/企业/岗位/记忆/附件与脱敏", _case_api01),
        ("IDEM01", "幂等", "同 key 重放/异体 409 与重复投递 409（含不重复创建）", _case_idem01),
        ("REV01", "并发", "过期 revision 修改 409 且无静默覆盖", _case_rev01),
        ("ANS01", "人工", "回答重复发送仅单次确认与单条记忆写入", _case_ans01),
        ("CONC01", "并发", "6 并发 start 仅一个 Worker 领取并线程隔离执行", _case_conc01),
        ("SSE01", "SSE", "SSE 断线重连 Last-Event-ID 补齐事件无重复 + 心跳", _case_sse01),
        ("LEAK01", "安全", "私密值在 HTTP/SSE/FTS5/日志/磁盘/checkpoint 零泄漏", _case_leak01),
        ("AUTH01", "审核", "审核后修改页面字段使旧授权失效且零提交", _case_auth01),
        ("CRASH01", "恢复", "提交点击后真实进程崩溃进入 verifying 且不重放", _case_crash01),
        ("REC01", "恢复", "浏览器关闭+进程重启后重新感知并完成 API+Worker+LangGraph 全链路", _case_rec01),
        ("CP01", "对账", "checkpoint 与业务库不一致时按 journal 对账", _case_cp01),
        ("MIG01", "持久化", "迁移失败停止启动、事务回滚并保留可恢复备份", _case_mig01),
        ("AGT01", "Agent", "LangGraph 混合 Agent 拦截过早审核/越权 submit 且上下文脱敏", _case_agt01),
    ]

    results: list[Sprint03CaseResult] = []
    with tempfile.TemporaryDirectory(prefix="applyagent_eval_s03_") as tmp_root_str:
        tmp_root = Path(tmp_root_str)
        with MockATSServer(host="127.0.0.1", port=0) as server:
            for case_id, category, title, fn in cases:
                server.store.reset()
                case_dir = tmp_root / case_id
                case_dir.mkdir(parents=True, exist_ok=True)
                t0 = time.monotonic()
                try:
                    passed, notes, leaks = fn(server, case_dir)
                except Exception as exc:  # noqa: BLE001
                    passed = False
                    notes = f"Exception: {type(exc).__name__}: {str(exc)[:200]}"
                    leaks = []
                results.append(
                    Sprint03CaseResult(
                        case_id=case_id,
                        category=category,
                        title=title,
                        passed=bool(passed),
                        leaked_canaries=list(leaks),
                        duration_s=round(time.monotonic() - t0, 2),
                        notes="OK" if passed else notes,
                    )
                )

    commit, branch = _git_info()
    passed_count = sum(1 for r in results if r.passed)
    failed_count = sum(1 for r in results if not r.passed)
    report_payload: dict[str, object] = {
        "suite": "sprint03",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "environment": {
            "git_commit": commit,
            "git_branch": branch,
            "os": platform.platform(),
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "playwright": importlib.metadata.version("playwright"),
            "fastapi": importlib.metadata.version("fastapi"),
            "langgraph": importlib.metadata.version("langgraph"),
        },
        "summary": {
            "passed": passed_count,
            "failed": failed_count,
            "skipped": 0,
            "not_run": 0,
            "total": len(results),
            "pass_rate": f"{passed_count}/{len(results)}",
        },
        "disclaimer": (
            "本报告覆盖 Sprint 03 本地 API/SSE 服务、线程隔离 Worker、LangGraph 混合 Agent 与恢复/对账"
            "验收场景，全部基于本地 Mock ATS 与纯虚构数据；Provider 仅通过离线 FakeReplayProvider 验证"
            "契约与越权拦截，未接入真实云端 LLM API，不等价于真实企业 ATS 兼容性或真实模型准确率。"
        ),
        "cases": [asdict(r) for r in results],
    }

    json_path = out_dir / "sprint03_report.json"
    md_path = out_dir / "sprint03_report.md"
    json_text = json.dumps(report_payload, ensure_ascii=False, indent=2)
    json_path.write_text(json_text, encoding="utf-8")

    md_lines = [
        "# ApplyAgent Sprint 03 独立评测报告",
        "",
        f"- **生成时间（UTC）**：`{report_payload['generated_at']}`",
        f"- **Git**：`{branch}` @ `{commit}`",
        f"- **运行环境**：`{platform.platform()}` | Python `{platform.python_version()}` | SQLite `{sqlite3.sqlite_version}` | Playwright `{importlib.metadata.version('playwright')}` | FastAPI `{importlib.metadata.version('fastapi')}` | LangGraph `{importlib.metadata.version('langgraph')}`",
        f"- **汇总**：**{passed_count} / {len(results)} passed**（failed: `{failed_count}`，skipped: `0`，not_run: `0`）",
        "",
        "> **口径声明**：本评测基于本地 Mock ATS 与纯虚构数据；Agent/Provider 仅离线契约验证，不声称已验证真实云端 LLM 准确率或真实招聘网站兼容性。",
        "",
        "## 案例明细（14 案例验收矩阵）",
        "",
        "| Case | 模块 | 验证项 | 结果 | 敏感泄漏 | 耗时(s) | 备注 |",
        "|---|---|---|---|---|---:|---|",
    ]
    for r in results:
        status_str = "PASS" if r.passed else "FAIL"
        leak_str = "0" if not r.leaked_canaries else ",".join(r.leaked_canaries)
        md_lines.append(
            f"| {r.case_id} | {r.category} | {r.title} | **{status_str}** | `{leak_str}` | {r.duration_s:.2f} | {r.notes} |"
        )

    md_lines.extend(
        [
            "",
            "## 复现命令（Windows PowerShell）",
            "",
            "```powershell",
            r".\.venv\Scripts\python.exe -m pytest -q",
            r".\.venv\Scripts\python.exe -m eval.run --suite sprint01",
            r".\.venv\Scripts\python.exe -m eval.run --suite sprint02",
            r".\.venv\Scripts\python.exe -m eval.run --suite sprint03",
            "```",
            "",
        ]
    )
    md_text = "\n".join(md_lines)
    md_path.write_text(md_text, encoding="utf-8")

    # Mandatory post-write canary firewall on both generated report files
    for canary in (CANARY_ID, CANARY_PHONE):
        if canary in json_text or canary in md_text:
            raise RuntimeError("SECURITY VIOLATION: Canary string detected in Sprint 03 report!")

    report_payload["report_files"] = {"json": str(json_path), "markdown": str(md_path)}
    return report_payload
