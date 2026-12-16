"""Integration test for S02-01: lossless upgrade from 0001 to 0002 migration + FTS5 trigram."""

from __future__ import annotations

from pathlib import Path

from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import DEFAULT_MIGRATIONS_DIR, run_migrations
from backend.app.persistence.repositories import TaskStore


def test_migration_0002_upgrades_from_0001_with_backup_and_fts5_trigram(tmp_path: Path) -> None:
    db_file = tmp_path / "upgrade.sqlite"
    mig_only_0001 = tmp_path / "migs_v1"
    mig_only_0001.mkdir()
    src_0001 = DEFAULT_MIGRATIONS_DIR / "0001_sprint01_init.sql"
    (mig_only_0001 / src_0001.name).write_text(
        src_0001.read_text(encoding="utf-8"), encoding="utf-8"
    )

    db = SQLiteDatabase(db_file)
    assert run_migrations(db, migrations_dir=mig_only_0001) == ["0001_sprint01_init.sql"]

    # Seed existing Sprint 01 task before upgrading
    store = TaskStore(db)
    t = store.create_task(
        job_ref="job:legacy",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:standard",
        allowed_origin="http://127.0.0.1:18080",
        form_type="standard",
        application_key="legacy-1",
    )

    # Now run full migrations including 0002 -> should create pre-upgrade backup and apply 0002
    newly = run_migrations(db)
    assert newly == ["0002_sprint02_vault_profile_memory_registry.sql"]
    assert run_migrations(db) == []  # idempotent

    backups = list(tmp_path.glob("upgrade.pre_mig_*.sqlite"))
    assert len(backups) == 1

    # Legacy Sprint 01 task preserved intact
    assert store.get_task(t.id).application_key == "legacy-1"

    # Verify all new tables & FTS5 trigram Chinese substring search work
    with db.transaction(immediate=True) as con:
        con.execute(
            "INSERT INTO memory_fts(entry_id, mem_key, searchable_text) VALUES (?, ?, ?);",
            ("mem-1", "self_intro", "星海理工大学 计算机科学与技术 分布式系统"),
        )
        hits = con.execute(
            "SELECT entry_id FROM memory_fts WHERE memory_fts MATCH ?;",
            ("星海理",),
        ).fetchall()
        assert [r["entry_id"] for r in hits] == ["mem-1"]
