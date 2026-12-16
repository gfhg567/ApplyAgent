"""Independent LangGraph SQLite checkpointer and business-journal reconciler (S03-01 / ADR-008).

Per 07_DB §2 & 08_Agent §3:
- LangGraph checkpoints live in a dedicated `checkpoints.sqlite` file with its own lifecycle,
  completely separate from `business.sqlite`.
- Checkpoints NEVER store raw DOM, screenshots, plaintext private/secret values, or raw model IO.
- Cross-database atomicity is NOT assumed; `business.sqlite` (`action_journal` and
  `submission_attempts`) is ALWAYS the authoritative source of truth for external side effects.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver

from backend.app.domain.state_machine import TaskState
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.redaction import RedactionGuard


@dataclass(frozen=True)
class CheckpointReconciliationResult:
    task_id: str
    thread_id: str
    checkpoint_exists: bool
    checkpoint_id: str | None
    checkpoint_diverged: bool
    authoritative_state: TaskState
    action_needed: str
    notes: str


class LangGraphCheckpointManager:
    """Lifecycle wrapper around LangGraph's SqliteSaver on an isolated SQLite database."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path.resolve()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(self._db_path),
            check_same_thread=False,
            timeout=10.0,
        )
        self._conn.execute("PRAGMA journal_mode = WAL;")
        self._conn.execute("PRAGMA synchronous = NORMAL;")
        self._conn.execute("PRAGMA busy_timeout = 5000;")
        self._saver = SqliteSaver(self._conn)
        self._saver.setup()

    @property
    def db_path(self) -> Path:
        return self._db_path

    @property
    def saver(self) -> SqliteSaver:
        return self._saver

    def get_latest_checkpoint_tuple(self, thread_id: str):
        """Return the latest LangGraph CheckpointTuple for a thread_id, or None."""
        return self._saver.get_tuple({"configurable": {"thread_id": thread_id}})

    def get_latest_checkpoint_id(self, thread_id: str) -> str | None:
        tup = self.get_latest_checkpoint_tuple(thread_id)
        if tup is None:
            return None
        cfg = tup.config.get("configurable", {})
        cid = cfg.get("checkpoint_id")
        return str(cid) if cid else None

    def get_latest_channel_values(self, thread_id: str) -> dict[str, Any] | None:
        tup = self.get_latest_checkpoint_tuple(thread_id)
        if tup is None:
            return None
        vals = tup.checkpoint.get("channel_values")
        return dict(vals) if isinstance(vals, dict) else {}

    def scan_for_canaries(self, redaction: RedactionGuard) -> list[str]:
        """Scan checkpoints.sqlite (and WAL/SHM siblings) for any leaked sensitive canary."""
        leaks: set[str] = set()
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{self._db_path}{suffix}")
            if not p.is_file():
                continue
            text = p.read_bytes().decode("utf-8", errors="ignore")
            for lbl in redaction.find_leaks(text):
                leaks.add(f"{lbl}@{p.name}")
        return sorted(leaks)

    def reconcile_with_business_store(
        self,
        *,
        task_id: str,
        store: TaskStore,
    ) -> CheckpointReconciliationResult:
        """Reconcile LangGraph checkpoint metadata against authoritative business.sqlite (07_DB §11).

        Whenever checkpoints.sqlite disagrees with business.sqlite (e.g. crash between DB commits),
        business.sqlite (`tasks`, `action_journal`, `submission_attempts`) ALWAYS wins.
        """
        task = store.get_task(task_id)
        tup = self.get_latest_checkpoint_tuple(task.thread_id)
        if tup is None:
            return CheckpointReconciliationResult(
                task_id=task.id,
                thread_id=task.thread_id,
                checkpoint_exists=False,
                checkpoint_id=None,
                checkpoint_diverged=False,
                authoritative_state=task.state,
                action_needed="none" if task.state in (TaskState.SUCCEEDED, TaskState.CANCELLED) else "reobserve",
                notes="No LangGraph checkpoint present; rely strictly on business.sqlite state & journal.",
            )

        cid = str(tup.config.get("configurable", {}).get("checkpoint_id", "")) or None
        ch = tup.checkpoint.get("channel_values") or {}
        cp_progress = ch.get("field_progress") if isinstance(ch, dict) else None
        cp_progress_dict = cp_progress if isinstance(cp_progress, dict) else {}

        journal = store.list_journal(task.id)
        # Navigation is an approved URL action, not a form-field verification; exclude it so
        # checkpoint field_progress aligns with verified field journal entries.
        verified_keys = {
            j.action_key.split(":", 1)[-1]
            for j in journal
            if j.status == "verified" and j.operation != "navigate"
        }
        unknown_journal = [j for j in journal if j.status == "unknown"]
        attempts = store.list_submission_attempts(task.id)
        has_pending_submit = any(a.status in ("intent", "unknown") for a in attempts)

        diverged = False
        reasons: list[str] = []

        # 1. Check submission safety first: business submission intent ALWAYS overrides checkpoint
        if has_pending_submit or task.state in (TaskState.SUBMITTING, TaskState.VERIFYING):
            diverged = True
            reasons.append("Submission intent/verifying exists in business.sqlite; replay forbidden")
            return CheckpointReconciliationResult(
                task_id=task.id,
                thread_id=task.thread_id,
                checkpoint_exists=True,
                checkpoint_id=cid,
                checkpoint_diverged=True,
                authoritative_state=task.state,
                action_needed="verify_only_never_resubmit",
                notes="; ".join(reasons),
            )

        # 2. Check field_progress mismatch vs verified action_journal entries
        cp_verified = {k for k, v in cp_progress_dict.items() if v == "verified"}
        if cp_verified != verified_keys:
            diverged = True
            reasons.append(
                f"Checkpoint field_progress ({sorted(cp_verified)}) != business action_journal ({sorted(verified_keys)})"
            )

        # 3. Check unknown journal rows (crash between external action and journal confirm)
        if unknown_journal:
            diverged = True
            reasons.append(f"{len(unknown_journal)} unknown action_journal entries require live page re-observation")

        action_needed = "reobserve_from_business_journal" if diverged else "resume_checkpoint"
        return CheckpointReconciliationResult(
            task_id=task.id,
            thread_id=task.thread_id,
            checkpoint_exists=True,
            checkpoint_id=cid,
            checkpoint_diverged=diverged,
            authoritative_state=task.state,
            action_needed=action_needed,
            notes="; ".join(reasons) if reasons else "Checkpoint aligned with business action_journal.",
        )

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> LangGraphCheckpointManager:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
