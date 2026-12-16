"""SQLite connection manager enforcing foreign keys, WAL, and short explicit transactions."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


class SQLiteDatabase:
    """Local-first SQLite database wrapper with WAL and foreign-key enforcement."""

    def __init__(self, db_path: Path, *, busy_timeout_ms: int = 5000) -> None:
        self.db_path = db_path.resolve()
        self._busy_timeout_ms = busy_timeout_ms
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._configure_wal()

    def _configure_wal(self) -> None:
        con = self.connect()
        try:
            con.execute("PRAGMA journal_mode = WAL;")
            con.commit()
        finally:
            con.close()

    def connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(
            str(self.db_path),
            timeout=self._busy_timeout_ms / 1000.0,
            isolation_level=None,  # Explicit transaction control
        )
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON;")
        con.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms};")
        return con

    @contextmanager
    def transaction(self, *, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        """Short explicit transaction; uses BEGIN IMMEDIATE for write serialization."""
        con = self.connect()
        try:
            con.execute("BEGIN IMMEDIATE;" if immediate else "BEGIN;")
            yield con
            con.execute("COMMIT;")
        except Exception:
            try:
                con.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()

    @contextmanager
    def read_connection(self) -> Iterator[sqlite3.Connection]:
        con = self.connect()
        try:
            yield con
        finally:
            con.close()

    def backup_to(self, destination: Path) -> Path:
        """Create a consistent backup via SQLite backup API (07_DB §2)."""
        dest = destination.resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        src_con = self.connect()
        dst_con = sqlite3.connect(str(dest))
        try:
            src_con.backup(dst_con)
        finally:
            dst_con.close()
            src_con.close()
        return dest
