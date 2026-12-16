"""Integration tests for S03-01: 0003 migration and LangGraph checkpoints.sqlite isolation."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, StateGraph
from langgraph.types import Command, interrupt

from backend.app.domain.state_machine import TaskState
from backend.app.persistence.checkpoints import LangGraphCheckpointManager
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import DEFAULT_MIGRATIONS_DIR, run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.redaction import RedactionGuard


def test_migration_0003_lossless_upgrade_from_0002_with_backup(tmp_path: Path) -> None:
    """Upgrading an existing 0001+0002 DB to 0003 creates a backup and preserves all data."""
    mig_0102 = tmp_path / "migs_0102"
    mig_0102.mkdir()
    shutil.copy2(DEFAULT_MIGRATIONS_DIR / "0001_sprint01_init.sql", mig_0102)
    shutil.copy2(
        DEFAULT_MIGRATIONS_DIR / "0002_sprint02_vault_profile_memory_registry.sql",
        mig_0102,
    )

    db_path = tmp_path / "business.sqlite"
    db = SQLiteDatabase(db_path)
    applied_initial = run_migrations(db, migrations_dir=mig_0102)
    assert len(applied_initial) == 2

    # Insert an existing task before upgrading to 0003
    store = TaskStore(db, redaction=RedactionGuard())
    old_task = store.create_task(
        job_ref="job:legacy",
        profile_fixture_ref="p:1",
        apply_url_ref="url:s",
        allowed_origin="https://careers.example.com",
        form_type="standard",
        application_key="legacy-k1",
    )

    # Now upgrade to full migrations (including 0003+)
    applied_upgrade = run_migrations(db)
    assert "0003_sprint03_events_and_idempotency.sql" in applied_upgrade
    assert "0004_sprint03_event_revision.sql" in applied_upgrade

    # Backup file must exist
    backups = list(tmp_path.glob("business.pre_mig_*.sqlite"))
    assert len(backups) == 1

    # Idempotent re-run applies nothing
    assert run_migrations(db) == []

    # Existing task preserved & new tables + checkpoint_ref column exist
    with db.read_connection() as con:
        tables = {
            r["name"]
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table';"
            ).fetchall()
        }
        assert {"task_events", "api_idempotency"}.issubset(tables)
        cols = {
            r["name"]
            for r in con.execute("PRAGMA table_info(tasks);").fetchall()
        }
        assert "checkpoint_ref" in cols
        event_cols = {
            r["name"]
            for r in con.execute("PRAGMA table_info(task_events);").fetchall()
        }
        assert "revision" in event_cols
        preserved = con.execute(
            "SELECT id, state FROM tasks WHERE id = ?;", (old_task.id,)
        ).fetchone()
        assert preserved is not None and preserved["state"] == "queued"


class _DemoGraphState(TypedDict):
    task_id: str
    field_progress: dict[str, str]
    human_note: str | None


def test_langgraph_checkpoints_sqlite_interrupt_resume_and_reconcile(tmp_path: Path) -> None:
    """Verify real LangGraph StateGraph + SqliteSaver interrupt/resume + cross-DB reconciliation."""
    biz_db = SQLiteDatabase(tmp_path / "business.sqlite")
    run_migrations(biz_db)
    red = RedactionGuard()
    red.register_sensitive("id_number", "CANARY-ID-9988776655")
    store = TaskStore(biz_db, redaction=red)
    task = store.create_task(
        job_ref="job:cp",
        profile_fixture_ref="p:1",
        apply_url_ref="url:s",
        allowed_origin="https://careers.example.com",
        form_type="standard",
        application_key="cp-key",
    )
    task = store.transition_state(
        task.id, expected_revision=task.revision, target_state=TaskState.RUNNING
    )

    cp_path = tmp_path / "checkpoints.sqlite"
    assert cp_path != biz_db.db_path

    def _build_graph(saver):
        def fill_node(state: _DemoGraphState) -> dict:
            prog = dict(state["field_progress"])
            prog["full_name"] = "verified"
            return {"field_progress": prog}

        def ask_node(state: _DemoGraphState) -> dict:
            ans = interrupt({"kind": "missing_field", "field_key": "available_date"})
            prog = dict(state["field_progress"])
            prog["available_date"] = "verified"
            return {"field_progress": prog, "human_note": str(ans)}

        builder = StateGraph(_DemoGraphState)
        builder.add_node("fill", fill_node)
        builder.add_node("ask", ask_node)
        builder.set_entry_point("fill")
        builder.add_edge("fill", "ask")
        builder.add_edge("ask", END)
        return builder.compile(checkpointer=saver)

    cfg = {"configurable": {"thread_id": task.thread_id}}

    # Session 1: Run until LangGraph interrupt() and close completely (simulating restart)
    with LangGraphCheckpointManager(cp_path) as cp_mgr:
        graph = _build_graph(cp_mgr.saver)
        interrupted = graph.invoke(
            {"task_id": task.id, "field_progress": {}, "human_note": None},
            config=cfg,
        )
        assert "__interrupt__" in interrupted
        assert cp_mgr.get_latest_checkpoint_id(task.thread_id) is not None
        assert cp_mgr.scan_for_canaries(red) == []

    # Session 2: Reopen checkpoints.sqlite cleanly and resume via Command(resume=...)
    with LangGraphCheckpointManager(cp_path) as cp_mgr2:
        graph2 = _build_graph(cp_mgr2.saver)
        resumed = graph2.invoke(Command(resume="2027-03-01"), config=cfg)
        assert resumed["human_note"] == "2027-03-01"
        assert resumed["field_progress"] == {
            "full_name": "verified",
            "available_date": "verified",
        }

        # Now test cross-DB divergence (07_DB §11):
        # checkpoints.sqlite says full_name & available_date are verified,
        # while business.sqlite action_journal has 0 verified entries!
        rec = cp_mgr2.reconcile_with_business_store(task_id=task.id, store=store)
        assert rec.checkpoint_exists is True
        assert rec.checkpoint_diverged is True
        assert rec.action_needed == "reobserve_from_business_journal"

        # If a submission intent exists in business.sqlite, replay is strictly forbidden!
        task = store.transition_state(
            task.id, expected_revision=task.revision, target_state=TaskState.REVIEW
        )
        snap = store.create_review_snapshot(
            task_id=task.id,
            target_origin="https://careers.example.com",
            digest="d-cp",
            manifest={"fields": []},
        )
        store.approve_review_snapshot(
            task_id=task.id,
            review_id=snap.id,
            expected_digest=snap.digest,
            expected_task_revision=task.revision,
        )
        store.consume_review_and_record_submission_intent(
            task_id=task.id,
            review_id=snap.id,
            expected_task_revision=task.revision,
            verified_live_digest=snap.digest,
            lease_owner="worker-test",
        )
        rec_sub = cp_mgr2.reconcile_with_business_store(task_id=task.id, store=store)
        assert rec_sub.checkpoint_diverged is True
        assert rec_sub.action_needed == "verify_only_never_resubmit"
        assert cp_mgr2.scan_for_canaries(red) == []
