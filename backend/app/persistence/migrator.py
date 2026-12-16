"""Idempotent versioned SQL migration runner with pre-upgrade backup (07_DB §2)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from backend.app.persistence.db import SQLiteDatabase

DEFAULT_MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def run_migrations(
    db: SQLiteDatabase,
    *,
    migrations_dir: Path | None = None,
    backup_before_upgrade: bool = True,
) -> list[str]:
    """Apply pending SQL migrations in lexical version order; idempotent on re-run."""
    mig_dir = (migrations_dir or DEFAULT_MIGRATIONS_DIR).resolve()
    sql_files = sorted(mig_dir.glob("*.sql"))

    with db.transaction(immediate=True) as con:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL
            );
            """
        )
        applied = {
            row["version"]
            for row in con.execute("SELECT version FROM schema_migrations;").fetchall()
        }

    pending = [f for f in sql_files if f.name not in applied]
    if not pending:
        return []

    if backup_before_upgrade and db.db_path.exists() and applied:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_path = db.db_path.with_name(f"{db.db_path.stem}.pre_mig_{ts}.sqlite")
        db.backup_to(backup_path)

    newly_applied: list[str] = []
    for sql_file in pending:
        sql_text = sql_file.read_text(encoding="utf-8")
        now = datetime.now(timezone.utc).isoformat()
        with db.transaction(immediate=True) as con:
            # Execute individual statements inside our explicit transaction
            for stmt in _split_sql_statements(sql_text):
                con.execute(stmt)
            con.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?);",
                (sql_file.name, now),
            )
        newly_applied.append(sql_file.name)

    return newly_applied


def _split_sql_statements(sql_text: str) -> list[str]:
    """Split a SQL file into executable statements safely using sqlite3.complete_statement."""
    import sqlite3

    statements: list[str] = []
    buf: list[str] = []
    for line in sql_text.splitlines():
        stripped = line.strip()
        if not buf and (not stripped or stripped.startswith("--")):
            continue
        buf.append(line)
        joined = "\n".join(buf).strip()
        if joined and sqlite3.complete_statement(joined):
            statements.append(joined)
            buf.clear()
    leftover = "\n".join(buf).strip()
    if leftover:
        statements.append(leftover)
    return statements
