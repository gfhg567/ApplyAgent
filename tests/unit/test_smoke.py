"""Sprint 01 S01-01 environment and configuration smoke tests."""

from __future__ import annotations

import sqlite3

import pytest
from pydantic import ValidationError

from backend.app.config import AppConfig
from backend.app.domain.models import FillArgs, ToolResult


def test_sqlite_wal_fk_and_fts5_available(tmp_path) -> None:
    db_file = tmp_path / "smoke.sqlite"
    con = sqlite3.connect(db_file)
    try:
        con.execute("PRAGMA foreign_keys = ON;")
        con.execute("PRAGMA journal_mode = WAL;")
        fk = con.execute("PRAGMA foreign_keys;").fetchone()[0]
        mode = con.execute("PRAGMA journal_mode;").fetchone()[0]
        con.execute("CREATE VIRTUAL TABLE smoke_fts USING fts5(content);")
        con.execute("INSERT INTO smoke_fts(content) VALUES ('applyagent');")
        count = con.execute("SELECT count(*) FROM smoke_fts;").fetchone()[0]
        assert fk == 1
        assert mode.lower() == "wal"
        assert count == 1
    finally:
        con.close()


def test_strict_config_and_tool_schemas() -> None:
    cfg = AppConfig()
    assert cfg.mock_ats_host == "127.0.0.1"
    assert cfg.bypass_proxy_for_loopback is True

    with pytest.raises(ValidationError):
        AppConfig(unexpected_field="boom")  # type: ignore[call-arg]

    with pytest.raises(ValidationError):
        FillArgs(
            observation_id="obs_1",
            element_id="e1",
            value_ref="fixture:profile:name",
            extra_injected="no",  # type: ignore[call-arg]
        )

    res = ToolResult(
        status="ok",
        code="FIELD_VERIFIED",
        observation_id="obs_2",
        evidence_ref="local:1",
        safe_message="Field verified",
    )
    assert res.status == "ok"
