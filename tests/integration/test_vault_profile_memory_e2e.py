"""Integration E2E tests for S02-05: Live browser execution powered by Vault, Profile & cross-task Memory."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pymupdf

from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.submitter import IsolatedSubmitter
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.domain.models import SensitivityLevel
from backend.app.domain.state_machine import TaskState
from backend.app.memory.memory_service import MemoryService
from backend.app.memory.profile_service import ProfileService
from backend.app.memory.resolver import VaultProfileMemoryResolver, build_live_field_map
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.gateway import PolicyGateway
from backend.app.policy.redaction import RedactionGuard, sha256_bytes
from backend.app.registry.service import CompanyRegistryService
from backend.app.tasks.executor import DeterministicTaskExecutor
from backend.app.tasks.review import ReviewManager
from backend.app.tasks.submission import SubmissionController
from backend.app.vault.keyring_store import InMemoryKeyringStore, VaultKeyManager
from backend.app.vault.service import PrivateVaultService
from eval.mock_ats.server import MockATSServer
from eval.oracles.sprint01_oracle import Sprint01Oracle


def _make_resume_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    lines = [
        "姓名: 林知夏",
        "手机号: 13900001234",
        "邮箱: lin.zhixia@example.invalid",
        "身份证号: CANARY-ID-9988776655",
        "意向城市: 深圳",
        "毕业院校: 星海理工大学",
        "专业: 计算机科学与技术",
        "最高学历: 硕士",
        "毕业时间: 2027-06",
    ]
    y = 60
    for ln in lines:
        page.insert_text((50, y), ln, fontname="china-s", fontsize=11)
        y += 20
    data = doc.tobytes()
    doc.close()
    return data


def test_s02_05_live_pdf_vault_profile_and_cross_job_memory_reuse(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """End-to-end: PDF import -> encrypted Vault -> Profile update -> Job A human answer -> Job B zero-prompt reuse."""
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
    )
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)

    redaction = RedactionGuard()
    vault = PrivateVaultService(
        db=db,
        vault_dir=tmp_path / "app-data" / "vault",
        key_manager=VaultKeyManager(store=InMemoryKeyringStore()),
        redaction=redaction,
        config=cfg,
    )
    profile = ProfileService(db=db, vault=vault, redaction=redaction)
    memory = MemoryService(db=db, vault=vault, redaction=redaction)
    registry = CompanyRegistryService(db)
    task_store = TaskStore(db, redaction=redaction)
    oracle = Sprint01Oracle(store=mock_ats_server.store, redaction=redaction)

    # 1. Import synthetic PDF resume -> encrypt into Vault -> confirm all parsed fields
    pdf_bytes = _make_resume_pdf()
    pdf_sha = sha256_bytes(pdf_bytes)
    imp = profile.import_resume_pdf(pdf_bytes=pdf_bytes, display_name="lin_zhixia_resume.pdf")
    assert imp.parse_result.parse_status == "parsed"
    for rev_id in imp.created_pending_ids:
        profile.confirm_revision(rev_id)

    # User updates preferred_city from 深圳 -> 上海 (P03: tasks must read latest confirmed v2!)
    profile.upsert_confirmed_field(
        field_key="preferred_city",
        value="上海",
        entity_key="self",
        sensitivity=SensitivityLevel.PUBLIC,
    )

    # 2. Import two distinct jobs at the same company via CompanyRegistryService (C02)
    url_a = f"{mock_ats_server.base_url}/forms/multistep?step=1&draft_id=job-a-draft&require_available_date=1"
    url_b = f"{mock_ats_server.base_url}/forms/multistep?step=1&draft_id=job-b-draft&require_available_date=1"
    job_a = registry.import_job(
        company_name="星海科技",
        title="后端研发工程师",
        apply_url=url_a,
        external_id="JOB-A",
        allow_loopback=True,
    ).job
    job_b = registry.import_job(
        company_name="星海科技",
        title="基础架构工程师",
        apply_url=url_b,
        external_id="JOB-B",
        allow_loopback=True,
    ).job
    assert job_a.id != job_b.id

    # Store job-scoped preferred_city override ONLY for Job B ('杭州') to test job_scope isolation (M03)
    memory.write_memory(
        mem_key="preferred_city",
        kind="preference",
        value="杭州",
        scope_type="job_scope",
        scope_id=job_b.id,
        source_ref="user_confirmed",
    )

    # 3. Build live Vault+Profile+Memory resolver & browser stack
    resolver = VaultProfileMemoryResolver(
        vault=vault, profile=profile, memory=memory, redaction=redaction
    )
    resolver.register_url("url:job_a", url_a)
    resolver.register_url("url:job_b", url_b)
    resolver.register_url("url:applications", f"{mock_ats_server.base_url}/applications")

    policy = PolicyGateway(
        allowed_origins={mock_ats_server.base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    live_field_map = build_live_field_map(imp.attachment.vault_ref)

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
            store=task_store, session=session, resolver=resolver, redaction=redaction
        )
        executor = DeterministicTaskExecutor(
            store=task_store,
            tools=tools,
            resolver=resolver,
            review_manager=review_mgr,
            config=cfg,
            field_map=live_field_map,
            memory_service=memory,
        )
        submitter = IsolatedSubmitter(session=session, observer=observer, policy=policy)
        sub_ctrl = SubmissionController(
            store=task_store,
            observer=observer,
            review_manager=review_mgr,
            submitter=submitter,
        )

        # --- Task 1 (Job A): pauses at waiting_human for missing available_date ---
        t1 = task_store.create_task(
            job_ref=job_a.id,
            profile_fixture_ref=imp.resume_version_id,
            apply_url_ref="url:job_a",
            allowed_origin=mock_ats_server.base_url,
            form_type="multistep",
            application_key="job-a-draft",
        )
        out1_wait = executor.run_until_review_or_wait(t1.id)
        assert out1_wait.task.state == TaskState.WAITING_HUMAN
        reqs = task_store.list_human_requests(t1.id, status="pending")
        assert len(reqs) == 1 and reqs[0].field_key == "available_date"

        # User confirms available_date with remember_scope='profile' & 30-day validity
        future_exp = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
        executor.provide_human_answer(
            task_id=t1.id,
            request_id=reqs[0].id,
            field_key="available_date",
            answer_value="2027-03-01",
            expected_task_revision=out1_wait.task.revision,
            remember_scope="profile",
            expires_at=future_exp,
        )
        out1_rev = executor.run_until_review_or_wait(t1.id, navigate_on_start=False)
        assert out1_rev.task.state == TaskState.REVIEW and out1_rev.review_snapshot is not None
        review_mgr.approve_snapshot(
            task_id=t1.id,
            review_id=out1_rev.review_snapshot.id,
            expected_digest=out1_rev.review_snapshot.digest,
            expected_task_revision=out1_rev.task.revision,
        )
        done1 = sub_ctrl.submit_approved_task(
            task_id=t1.id,
            review_id=out1_rev.review_snapshot.id,
            attachment_refs=list(out1_rev.used_attachment_refs),
        )
        assert done1.state == TaskState.SUCCEEDED

        # --- Task 2 (Job B): reuses 'available_date' with ZERO human prompts AND uses job_scope city '杭州'! ---
        t2 = task_store.create_task(
            job_ref=job_b.id,
            profile_fixture_ref=imp.resume_version_id,
            apply_url_ref="url:job_b",
            allowed_origin=mock_ats_server.base_url,
            form_type="multistep",
            application_key="job-b-draft",
        )
        out2_rev = executor.run_until_review_or_wait(t2.id)
        # Reached REVIEW directly without waiting_human!
        assert out2_rev.task.state == TaskState.REVIEW and out2_rev.review_snapshot is not None
        assert task_store.list_human_requests(t2.id) == []

        review_mgr.approve_snapshot(
            task_id=t2.id,
            review_id=out2_rev.review_snapshot.id,
            expected_digest=out2_rev.review_snapshot.digest,
            expected_task_revision=out2_rev.task.revision,
        )
        done2 = sub_ctrl.submit_approved_task(
            task_id=t2.id,
            review_id=out2_rev.review_snapshot.id,
            attachment_refs=list(out2_rev.used_attachment_refs),
        )
        assert done2.state == TaskState.SUCCEEDED

    # Independent oracle verifies BOTH submissions (including encrypted PDF SHA-256 and scope isolation!)
    v1 = oracle.verify_submission(
        case_id="S02-05-JOB-A",
        form_type="multistep",
        application_key="job-a-draft",
        expected_fields={
            "full_name": "林知夏",
            "phone": "13900001234",
            "id_number": "CANARY-ID-9988776655",
            "university": "星海理工大学",
            "major": "计算机科学与技术",
            "degree": "硕士",
            "preferred_city": "上海",  # latest confirmed v2 profile
            "available_date": "2027-03-01",
        },
        expected_attachment_hashes={"resume_file": pdf_sha},
        expected_submit_count=1,
    )
    assert v1.passed is True, f"Job A oracle failed: {v1}"

    v2 = oracle.verify_submission(
        case_id="S02-05-JOB-B",
        form_type="multistep",
        application_key="job-b-draft",
        expected_fields={
            "full_name": "林知夏",
            "phone": "13900001234",
            "id_number": "CANARY-ID-9988776655",
            "preferred_city": "杭州",  # job-B scoped preference override!
            "available_date": "2027-03-01",  # reused from Task 1 profile memory!
        },
        expected_attachment_hashes={"resume_file": pdf_sha},
        expected_submit_count=1,
    )
    assert v2.passed is True, f"Job B oracle failed: {v2}"

    # Verify zero canary leaks across ALL disk files (SQLite, WAL, encrypted vault blobs)
    for fpath in (tmp_path / "app-data").rglob("*"):
        if fpath.is_file():
            raw = fpath.read_bytes()
            assert b"CANARY-ID-9988776655" not in raw, f"Canary leaked in {fpath}"
            assert b"13900001234" not in raw, f"Phone canary leaked in {fpath}"
