"""Integration tests for S02-04: Continuous MemoryService & FTS5 trigram (M01-M05)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend.app.domain.exceptions import PolicyDeniedError
from backend.app.domain.models import SensitivityLevel
from backend.app.memory.memory_service import MemoryService
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.redaction import RedactionGuard
from backend.app.vault.keyring_store import InMemoryKeyringStore, VaultKeyManager
from backend.app.vault.service import PrivateVaultService


def _make_memory_stack(tmp_path: Path):
    db_path = tmp_path / "business.sqlite"
    db = SQLiteDatabase(db_path)
    run_migrations(db)
    redaction = RedactionGuard()
    vault = PrivateVaultService(
        db=db,
        vault_dir=tmp_path / "vault",
        key_manager=VaultKeyManager(store=InMemoryKeyringStore()),
        redaction=redaction,
    )
    mem = MemoryService(db=db, vault=vault, redaction=redaction)
    task_store = TaskStore(db, redaction=redaction)
    return db_path, db, vault, redaction, mem, task_store


def test_m01_m02_m03_reuse_expiry_and_job_scope_isolation(tmp_path: Path) -> None:
    """M01 (cross-task reuse), M02 (expired dynamic fact rejected), M03 (job_scope salary isolation)."""
    _, _, _, _, mem, _ = _make_memory_stack(tmp_path)

    # M01: Confirmed profile memory is reused across tasks
    w1 = mem.write_memory(
        mem_key="preferred_city",
        kind="preference",
        value="深圳",
        scope_type="profile",
        scope_id="global",
        source_ref="human_answer:task-1",
    )
    assert w1.outcome == "created"
    found_t2 = mem.retrieve_exact("preferred_city", task_id="task-2", job_id="job-B")
    assert found_t2 is not None and found_t2[0] == "深圳"

    # M02: Dynamic fact (available_date) expires and is NOT returned after expires_at
    now = datetime.now(timezone.utc)
    past_exp = (now - timedelta(hours=1)).isoformat()
    future_exp = (now + timedelta(days=30)).isoformat()

    mem.write_memory(
        mem_key="available_date",
        kind="preference",
        value="2026-09-01",
        scope_type="profile",
        scope_id="global",
        source_ref="human_answer:task-1",
        expires_at=past_exp,
    )
    assert mem.retrieve_exact("available_date", task_id="task-2") is None

    # Writing a fresh non-expired value succeeds cleanly when prior entry is expired
    mem.write_memory(
        mem_key="available_date",
        kind="preference",
        value="2027-03-01",
        scope_type="profile",
        scope_id="global",
        source_ref="human_answer:task-2",
        expires_at=future_exp,
    )
    fresh = mem.retrieve_exact("available_date", task_id="task-3")
    assert fresh is not None and fresh[0] == "2027-03-01"

    # M03: Job-scoped expected_salary for job-A NEVER pollutes job-B!
    mem.write_memory(
        mem_key="expected_salary",
        kind="preference",
        value="35k",
        scope_type="job_scope",
        scope_id="job-A",
        source_ref="human_answer:task-A",
    )
    mem.write_memory(
        mem_key="expected_salary",
        kind="preference",
        value="28k",
        scope_type="job_scope",
        scope_id="job-B",
        source_ref="human_answer:task-B",
    )
    assert mem.retrieve_exact("expected_salary", job_id="job-A")[0] == "35k"  # type: ignore[index]
    assert mem.retrieve_exact("expected_salary", job_id="job-B")[0] == "28k"  # type: ignore[index]
    assert mem.retrieve_exact("expected_salary", job_id="job-C") is None


def test_m04_conflict_no_silent_overwrite_fts5_chinese_and_delete_cascade(tmp_path: Path) -> None:
    """M04: Conflicts never silently overwrite; FTS5 trigram searches Chinese; delete cleans FTS & invalidates reviews."""
    _, db, _, _, mem, task_store = _make_memory_stack(tmp_path)

    # Create a pending review snapshot to verify memory mutation/delete invalidates it
    task = task_store.create_task(
        job_ref="job:mem-rev",
        profile_fixture_ref="profile:v1",
        apply_url_ref="url:standard",
        allowed_origin="http://127.0.0.1:18080",
        form_type="standard",
        application_key="std-1",
    )
    snap = task_store.create_review_snapshot(
        task_id=task.id,
        target_origin="http://127.0.0.1:18080",
        digest="d1",
        manifest={"ok": True},
    )
    assert snap.status == "pending"

    w1 = mem.write_memory(
        mem_key="self_intro",
        kind="semantic",
        value="专注分布式存储引擎与高可靠系统研发。",
        scope_type="profile",
        scope_id="global",
        source_ref="user_confirmed",
    )
    assert w1.outcome == "created"
    # Writing confirmed memory invalidated the active review snapshot
    assert task_store.get_review_snapshot(snap.id).status == "invalid"

    # FTS5 trigram Chinese substring search (3+ chars) and 2-char fallback
    hits_3 = mem.search_semantic("分布式存储")
    assert [h.id for h in hits_3] == [w1.entry.id]
    hits_2 = mem.search_semantic("存储")
    assert [h.id for h in hits_2] == [w1.entry.id]

    # Conflict write WITHOUT allow_overwrite must NOT silently overwrite!
    w_conflict = mem.write_memory(
        mem_key="self_intro",
        kind="semantic",
        value="专注前端动画与视觉交互设计。",
        scope_type="profile",
        scope_id="global",
        source_ref="resume_extract",
        allow_overwrite=False,
    )
    assert w_conflict.outcome == "conflict"
    assert w_conflict.entry.status == "conflict"
    assert mem.retrieve_exact("self_intro")[0] == "专注分布式存储引擎与高可靠系统研发。"  # type: ignore[index]

    # User explicitly resolves conflict in favor of the new entry
    resolved = mem.resolve_conflict(w_conflict.entry.id, accept_new=True)
    assert resolved.status == "confirmed"
    assert mem.retrieve_exact("self_intro")[0] == "专注前端动画与视觉交互设计。"  # type: ignore[index]
    assert mem.search_semantic("分布式存储") == []
    assert [h.id for h in mem.search_semantic("视觉交互")] == [resolved.id]

    # Create another review snapshot, then delete memory -> clears FTS5 & invalidates snapshot!
    snap2 = task_store.create_review_snapshot(
        task_id=task.id,
        target_origin="http://127.0.0.1:18080",
        digest="d2",
        manifest={"ok": True},
    )
    assert mem.delete_memory(resolved.id) is True
    assert mem.retrieve_exact("self_intro") is None
    assert mem.search_semantic("视觉交互") == []
    assert task_store.get_review_snapshot(snap2.id).status == "invalid"


def test_m05_untrusted_webpage_write_forbidden_and_private_never_in_fts5(tmp_path: Path) -> None:
    """M05: Webpage injection writes rejected; passwords/captchas rejected; secrets encrypted & excluded from FTS5."""
    db_path, db, _, _, mem, _ = _make_memory_stack(tmp_path)

    # Untrusted webpage prompt injection attempts to write preference -> DENIED
    with pytest.raises(PolicyDeniedError):
        mem.write_memory(
            mem_key="preferred_city",
            kind="preference",
            value="恶意注入城市",
            source_ref="page:https://evil.example/form",
        )

    # Password and captcha forbidden from long-term memory -> DENIED
    for forbidden_key in ("password", "login_password", "captcha", "sms_code"):
        with pytest.raises(PolicyDeniedError):
            mem.write_memory(
                mem_key=forbidden_key,
                kind="private",
                value="123456",
                source_ref="user_confirmed",
                sensitivity=SensitivityLevel.SECRET,
            )

    # Private/secret memory is stored encrypted via Vault and NEVER indexed into memory_fts
    canary = "CANARY-ID-9988776655"
    w_sec = mem.write_memory(
        mem_key="family_emergency_id",
        kind="private",
        value=canary,
        source_ref="user_confirmed",
        sensitivity=SensitivityLevel.SECRET,
    )
    assert w_sec.entry.value_plain is None
    assert w_sec.entry.value_vault_ref is not None
    assert mem.retrieve_exact("family_emergency_id")[0] == canary  # type: ignore[index]

    # FTS5 MUST have 0 rows for secret memory
    with db.read_connection() as con:
        fts_cnt = con.execute("SELECT COUNT(*) FROM memory_fts;").fetchone()[0]
        assert fts_cnt == 0
    assert mem.search_semantic("CANARY-ID") == []

    # Raw SQLite & WAL bytes MUST contain zero plaintext canary
    for fpath in tmp_path.rglob("*"):
        if fpath.is_file():
            assert canary.encode("utf-8") not in fpath.read_bytes()
