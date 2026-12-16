"""Integration tests for S03-07: API + Worker + LangGraph full-stack, recovery & reconciliation."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.agent.graph import HybridLangGraphAgent
from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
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
from backend.app.tasks.executor import SEMANTIC_FIELD_MAP
from backend.app.tasks.review import ReviewManager
from backend.app.vault.keyring_store import InMemoryKeyringStore
from eval.fixtures.synthetic_data import build_synthetic_resolver
from eval.mock_ats.server import MockATSServer
from eval.oracles.sprint01_oracle import Sprint01Oracle
from eval.suites.sprint02 import (
    CANARY_ID,
    CANARY_PHONE,
    make_synthetic_chinese_resume_pdf,
)


def _headers(runtime: AppRuntime) -> dict[str, str]:
    return {"Authorization": f"Bearer {runtime.session_token}"}


def _upload_and_confirm_resume(
    client: TestClient, headers: dict[str, str], pdf_bytes: bytes
) -> str:
    r_res = client.post(
        "/api/v1/resumes",
        headers=headers,
        files={"file": ("resume.pdf", pdf_bytes, "application/pdf")},
    )
    assert r_res.status_code == 201, r_res.text
    resume_id = r_res.json()["resume_id"]
    for rid in r_res.json()["pending_revision_ids"]:
        rc = client.post(
            "/api/v1/profile/revisions/confirm",
            headers=headers,
            json={"revision_id": rid},
        )
        assert rc.status_code == 200, rc.text
    return resume_id


def test_browser_closed_restart_recovers_via_api_worker_langgraph(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """REC01: browser close + process restart -> re-navigate/re-observe -> review -> submit succeeds."""
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
        sse_heartbeat_seconds=0.1,
    )
    keyring = InMemoryKeyringStore()
    pdf_bytes = make_synthetic_chinese_resume_pdf(preferred_city="深圳", include_second_edu=False)
    pdf_sha = sha256_bytes(pdf_bytes)
    oracle = Sprint01Oracle(store=mock_ats_server.store, redaction=RedactionGuard())
    apply_url = (
        f"{mock_ats_server.base_url}/forms/multistep"
        "?step=1&draft_id=gate-d-recover&require_available_date=1"
    )

    # --- Session 1: reach waiting_human, then stop the server (browser is closed) ---
    runtime1 = AppRuntime(
        config=cfg, keyring_store=keyring, allow_explicit_loopback=True
    )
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
                "application_key": "gate-d-recover",
            },
        )
        assert r_create.status_code == 201, r_create.text
        task_id = r_create.json()["task_id"]

        r_start = client1.post(
            f"/api/v1/tasks/{task_id}/start", headers=h1, json={"expected_revision": 0}
        )
        assert r_start.status_code == 202, r_start.text
        assert runtime1.worker.wait_until_idle(timeout_s=30.0) is True
        t_wait = client1.get(f"/api/v1/tasks/{task_id}", headers=h1).json()
        assert t_wait["state"] == "waiting_human"
        assert t_wait["pending_request_count"] == 1
        assert t_wait["checkpoint_ref"] is not None
        reqs = client1.get(f"/api/v1/tasks/{task_id}/requests", headers=h1).json()["items"]
        req_id = reqs[0]["request_id"]

    # --- Session 2: new process/runtime on the same app-data + keyring ---
    runtime2 = AppRuntime(
        config=cfg, keyring_store=keyring, allow_explicit_loopback=True
    )
    with TestClient(create_app(runtime2, allow_testserver_host=True)) as client2:
        h2 = _headers(runtime2)
        t2 = client2.get(f"/api/v1/tasks/{task_id}", headers=h2)
        assert t2.status_code == 200
        assert t2.json()["state"] == "waiting_human"
        assert t2.json()["pending_request_count"] == 1
        # Approved URL refs must be restored across process restart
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
        assert r_ans.status_code == 202, r_ans.text
        rev_after = r_ans.json()["revision"]
        assert r_ans.json()["state"] == "queued"

        r_start2 = client2.post(
            f"/api/v1/tasks/{task_id}/start",
            headers=h2,
            json={"expected_revision": rev_after},
        )
        assert r_start2.status_code == 202, r_start2.text
        assert runtime2.worker.wait_until_idle(timeout_s=30.0) is True

        t_rev = client2.get(f"/api/v1/tasks/{task_id}", headers=h2).json()
        assert t_rev["state"] == "review", t_rev

        r_rev = client2.get(f"/api/v1/tasks/{task_id}/review", headers=h2)
        assert r_rev.status_code == 200, r_rev.text
        rev = r_rev.json()
        r_app = client2.post(
            f"/api/v1/tasks/{task_id}/approve",
            headers=h2,
            json={
                "review_id": rev["review_id"],
                "digest": rev["digest"],
                "expected_revision": t_rev["revision"],
            },
        )
        assert r_app.status_code == 202, r_app.text
        assert runtime2.worker.wait_until_idle(timeout_s=30.0) is True
        t_done = client2.get(f"/api/v1/tasks/{task_id}", headers=h2).json()
        assert t_done["state"] == "succeeded", t_done

    assert runtime2.checkpoints.scan_for_canaries(runtime2.redaction) == []

    verdict = oracle.verify_submission(
        case_id="REC01",
        form_type="multistep",
        application_key="gate-d-recover",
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
    assert verdict.passed is True

    # Zero plaintext canary or session token across all on-disk artifacts
    for fpath in cfg.app_data_dir.rglob("*"):
        if fpath.is_file():
            raw = fpath.read_bytes()
            assert CANARY_ID.encode() not in raw, f"Canary leaked in {fpath}"
            assert CANARY_PHONE.encode() not in raw, f"Phone leaked in {fpath}"


def test_migration_failure_stops_app_runtime_startup_and_preserves_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MIG01: broken pending migration -> startup stops, DB intact, pre-upgrade backup restorable."""
    mig_ok = tmp_path / "migs_ok"
    mig_ok.mkdir()
    shutil.copy2(DEFAULT_MIGRATIONS_DIR / "0001_sprint01_init.sql", mig_ok)
    shutil.copy2(
        DEFAULT_MIGRATIONS_DIR / "0002_sprint02_vault_profile_memory_registry.sql", mig_ok
    )

    cfg = AppConfig(app_data_dir=tmp_path / "app-data", headless=True)
    cfg.app_data_dir.mkdir(parents=True, exist_ok=True)
    db = SQLiteDatabase(cfg.db_path)
    assert len(run_migrations(db, migrations_dir=mig_ok)) == 2
    legacy = TaskStore(db, redaction=RedactionGuard()).create_task(
        job_ref="job:legacy",
        profile_fixture_ref="p:1",
        apply_url_ref="url:s",
        allowed_origin="https://careers.example.com",
        form_type="standard",
        application_key="legacy-mig",
    )

    mig_bad = tmp_path / "migs_bad"
    mig_bad.mkdir()
    shutil.copy2(DEFAULT_MIGRATIONS_DIR / "0001_sprint01_init.sql", mig_bad)
    shutil.copy2(
        DEFAULT_MIGRATIONS_DIR / "0002_sprint02_vault_profile_memory_registry.sql", mig_bad
    )
    (mig_bad / "0003_broken.sql").write_text(
        "CREATE TABLE broken_temp (id TEXT);\nINSERT INTO missing_table VALUES ('x');\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "backend.app.persistence.migrator.DEFAULT_MIGRATIONS_DIR", mig_bad
    )

    with pytest.raises(sqlite3.OperationalError):
        AppRuntime(config=cfg, keyring_store=InMemoryKeyringStore())

    backups = sorted(cfg.app_data_dir.glob("business.pre_mig_*.sqlite"))
    assert len(backups) == 1

    # Backup is a valid recoverable DB with the legacy task and only 2 applied migrations
    con_bak = sqlite3.connect(str(backups[0]))
    try:
        assert con_bak.execute("SELECT COUNT(*) FROM schema_migrations;").fetchone()[0] == 2
        assert (
            con_bak.execute("SELECT id FROM tasks WHERE id = ?;", (legacy.id,)).fetchone()
            is not None
        )
    finally:
        con_bak.close()

    # Original DB rolled back: no broken_temp table, still at 2 migrations, task preserved
    con = sqlite3.connect(str(cfg.db_path))
    try:
        tables = {
            r[0]
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
        }
        assert "broken_temp" not in tables
        assert con.execute("SELECT COUNT(*) FROM schema_migrations;").fetchone()[0] == 2
        assert (
            con.execute("SELECT id FROM tasks WHERE id = ?;", (legacy.id,)).fetchone()
            is not None
        )
    finally:
        con.close()


def test_langgraph_checkpoint_reconciles_with_business_journal(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """CP01: aligned checkpoint vs divergent checkpoint -> business action_journal is authoritative."""
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
    )
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url=mock_ats_server.base_url, files_dir=tmp_path / "files"
    )
    resolver.register_url(
        "url:ms_cp",
        f"{mock_ats_server.base_url}/forms/multistep?step=1&draft_id=gate-d-cp&require_available_date=1",
    )
    policy = PolicyGateway(
        allowed_origins={mock_ats_server.base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    store = TaskStore(db, redaction=redaction)
    task = store.create_task(
        job_ref="eval:CP01",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:ms_cp",
        allowed_origin=mock_ats_server.base_url,
        form_type="multistep",
        application_key="gate-d-cp",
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
            outcome = agent.run_until_review_or_wait(task.id)
            assert outcome.task.state == TaskState.WAITING_HUMAN

            rec_ok = cp_mgr.reconcile_with_business_store(task_id=task.id, store=store)
            assert rec_ok.checkpoint_exists is True
            assert rec_ok.checkpoint_diverged is False
            assert rec_ok.action_needed == "resume_checkpoint"

            # Tamper checkpoint field_progress (simulating checkpoint/business divergence)
            lg_cfg = {"configurable": {"thread_id": task.thread_id}}
            snap = agent._graph.get_state(lg_cfg)
            tampered = dict(snap.values["field_progress"])
            tampered["ghost_field"] = "verified"
            agent._graph.update_state(lg_cfg, {"field_progress": tampered})

            rec_div = cp_mgr.reconcile_with_business_store(task_id=task.id, store=store)
            assert rec_div.checkpoint_diverged is True
            assert rec_div.action_needed == "reobserve_from_business_journal"
            assert "ghost_field" in rec_div.notes
        assert cp_mgr.scan_for_canaries(redaction) == []
