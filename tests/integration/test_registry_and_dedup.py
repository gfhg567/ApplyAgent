"""Integration tests for S02-06: CompanyRegistryService & Job Deduplication (C01, C02)."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.app.domain.exceptions import PolicyDeniedError
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.registry.service import CompanyRegistryService


def test_c01_company_directory_search_validity_and_dangerous_url_rejection(tmp_path: Path) -> None:
    """C01: Official directory search/filter/source traceability + invalid/dangerous URL rejection."""
    db = SQLiteDatabase(tmp_path / "reg.sqlite")
    run_migrations(db)
    reg = CompanyRegistryService(db)

    c1 = reg.register_company(
        name="星海科技集团",
        group_name="星海控股",
        category="互联网科技",
        industry="人工智能",
        career_url="https://careers.xinghai.example.org/campus?utm_source=ads",
        ats_hint=None,
        source="official_verified",
    )
    c2 = reg.register_company(
        name="南风能源研究院",
        category="央国企",
        industry="新能源",
        career_url="https://hr.nanfeng.example.org/jobs",
        source="official_verified",
    )
    assert c1.career_url == "https://careers.xinghai.example.org:443/campus"
    assert c1.ats_hint is None and c1.verified_at is not None

    # Filter by category & keyword
    tech = reg.search_companies(category="互联网科技")
    assert [c.id for c in tech] == [c1.id]
    by_group = reg.search_companies(q="星海控股")
    assert [c.id for c in by_group] == [c1.id]

    # Mark broken link invalid -> excluded from active search
    reg.mark_company_validity(c2.id, "invalid")
    assert [c.id for c in reg.search_companies(validity_status="active")] == [c1.id]

    # Dangerous protocols & private/loopback URLs rejected under default policy
    for bad_url in (
        "file:///C:/Windows/win.ini",
        "javascript:alert(1)",
        "data:text/html,<h1>x</h1>",
        "http://127.0.0.1:8080/internal",
        "http://192.168.1.10/admin",
    ):
        with pytest.raises(PolicyDeniedError):
            reg.import_job(company_name="星海科技", title="研发", apply_url=bad_url)


def test_c02_duplicate_application_warning_without_merging_different_jobs(tmp_path: Path) -> None:
    """C02: Duplicate same job triggers DUPLICATE_APPLICATION; same company different jobs are NOT merged."""
    db = SQLiteDatabase(tmp_path / "dedup.sqlite")
    run_migrations(db)
    reg = CompanyRegistryService(db)
    store = TaskStore(db)

    # Import Job A at 星海科技
    res_a1 = reg.import_job(
        company_name="星海科技",
        title="后端研发工程师",
        apply_url="https://careers.xinghai.example.org/apply?jobId=1001&utm_source=wechat",
        external_id="1001",
        batch_name="2027秋招",
    )
    assert res_a1.is_existing_job is False
    assert res_a1.duplicate_warning is None

    # Create and succeed a task for Job A
    t = store.create_task(
        job_ref=res_a1.job.id,
        profile_fixture_ref="profile:v1",
        apply_url_ref="url:job_a",
        allowed_origin="https://careers.xinghai.example.org:443",
        form_type="standard",
        application_key="app-1001",
    )
    t = store.claim_task(t.id, lease_owner="w1", expected_revision=t.revision)
    t = store.transition_state(t.id, expected_revision=t.revision, target_state=TaskState.REVIEW, clear_lease=True)
    snap = store.create_review_snapshot(
        task_id=t.id, target_origin="https://careers.xinghai.example.org:443", digest="d1", manifest={}
    )
    store.approve_review_snapshot(
        task_id=t.id, review_id=snap.id, expected_digest="d1", expected_task_revision=t.revision
    )
    att, t_sub = store.consume_review_and_record_submission_intent(
        task_id=t.id,
        expected_task_revision=t.revision,
        review_id=snap.id,
        verified_live_digest="d1",
        lease_owner="w1",
    )
    store.finalize_submission_attempt(
        attempt_id=att.id,
        task_id=t.id,
        expected_task_revision=t_sub.revision,
        attempt_status="verified_success",
        target_task_state=TaskState.SUCCEEDED,
        evidence={"receipt_id": "RCPT-1001"},
        receipt_id="RCPT-1001",
    )

    # Re-importing the SAME job (even with different utm tracking param) triggers DUPLICATE_APPLICATION!
    res_a2 = reg.import_job(
        company_name="星海科技",
        title="后端研发工程师",
        apply_url="https://careers.xinghai.example.org/apply?jobId=1001&utm_campaign=campus",
        external_id="1001",
        batch_name="2027秋招",
    )
    assert res_a2.is_existing_job is True
    assert res_a2.job.id == res_a1.job.id
    assert res_a2.duplicate_warning is not None
    assert res_a2.duplicate_warning.code == "DUPLICATE_APPLICATION"
    assert res_a2.duplicate_warning.existing_result == "verified_success"

    # Importing a DIFFERENT job at the SAME company MUST NOT merge or trigger duplicate warning!
    res_b = reg.import_job(
        company_name="星海科技",
        title="大模型算法工程师",
        apply_url="https://careers.xinghai.example.org/apply?jobId=1002",
        external_id="1002",
        batch_name="2027秋招",
    )
    assert res_b.is_existing_job is False
    assert res_b.job.id != res_a1.job.id
    assert res_b.duplicate_warning is None
