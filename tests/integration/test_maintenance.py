"""Integration tests for local maintenance: diagnostics, backup, restore and cleanup."""

from __future__ import annotations

import json
import shutil
import time
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.config import AppConfig
from backend.app.maintenance import BACKUP_FILENAME_RE
from backend.app.vault.keyring_store import InMemoryKeyringStore


def _make_runtime(tmp_path: Path) -> AppRuntime:
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        real_site_pilot=False,
        real_site_allowed_origins=(),
    )
    return AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=True,
    )


def _headers(runtime: AppRuntime) -> dict[str, str]:
    return {"Authorization": f"Bearer {runtime.session_token}"}


def _create_task(client: TestClient, headers: dict[str, str], index: int) -> str:
    res = client.post(
        "/api/v1/tasks",
        headers=headers,
        json={
            "apply_url": f"http://127.0.0.1:9/apply/{index}",
            "company_name": f"备份测试企业{index}",
            "title": f"测试岗位{index}",
        },
    )
    assert res.status_code == 201, res.text
    return res.json()["task_id"]


def _wait_for(predicate, *, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def test_diagnostics_backup_and_restore_roundtrip(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    data_dir = runtime.config.app_data_dir
    headers = _headers(runtime)
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        first_task = _create_task(client, headers, 1)

        diag = client.get("/api/v1/maintenance/diagnostics", headers=headers)
        assert diag.status_code == 200, diag.text
        report = diag.json()
        assert report["app_version"]
        assert report["table_counts"]["tasks"] >= 1
        assert any(m.startswith("0001") for m in report["schema_migrations"])
        assert report["runtime"]["worker_running"] is True
        assert report["runtime"]["llm"]["ready"] is False
        assert "备份测试企业" not in json.dumps(report, ensure_ascii=False)
        assert "sk-" not in json.dumps(report, ensure_ascii=False)
        assert any(entry["name"] == "business.sqlite" for entry in report["app_data_entries"])

        created = client.post("/api/v1/maintenance/backups", headers=headers)
        assert created.status_code == 201, created.text
        backup = created.json()["backup"]
        backup_name = backup["backup_id"]
        assert BACKUP_FILENAME_RE.fullmatch(backup_name)
        assert backup["size_bytes"] > 0
        backup_path = data_dir / "backups" / backup_name
        assert backup_path.is_file()
        assert any(item["backup_id"] == backup_name for item in created.json()["items"])
        with zipfile.ZipFile(backup_path) as archive:
            names = set(archive.namelist())
            assert "manifest.json" in names
            assert "business.sqlite" in names

        # Create data after the backup so restore has a visible effect.
        _create_task(client, headers, 2)
        listed = client.get("/api/v1/tasks", headers=headers).json()["items"]
        assert len(listed) == 2

        incoming = data_dir / "incoming"
        incoming.mkdir(parents=True, exist_ok=True)
        staged_name = "restore-0123456789ab.zip"
        shutil.copy2(backup_path, incoming / staged_name)

        restored = client.post(
            "/api/v1/maintenance/restore",
            headers=headers,
            json={"staged_name": staged_name},
        )
        assert restored.status_code == 202, restored.text
        result = restored.json()
        assert result["restored"] is True
        assert result["needs_restart"] is True
        safety_name = result["safety_backup"]["backup_id"]
        assert BACKUP_FILENAME_RE.fullmatch(safety_name)
        assert (data_dir / "backups" / safety_name).is_file()

        # Simulate app restart on the restored data directory.
        restored_runtime = _make_runtime(tmp_path)
        try:
            tasks = restored_runtime.store.list_tasks(limit=10)
            assert [task.id for task in tasks] == [first_task]
            safety_backups = restored_runtime.list_backups()
            assert safety_backups[0]["backup_id"] == safety_name
        finally:
            restored_runtime.stop()


def test_restore_rejects_invalid_archives_and_path_traversal(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    data_dir = runtime.config.app_data_dir
    headers = _headers(runtime)
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        task_id = _create_task(client, headers, 1)

        incoming = data_dir / "incoming"
        incoming.mkdir(parents=True, exist_ok=True)
        staged_name = "restore-aaaaaaaaaaaa.zip"
        staged = incoming / staged_name
        with zipfile.ZipFile(staged, "w") as archive:
            archive.writestr("manifest.json", json.dumps({"format": "applyagent-backup", "version": 1, "files": []}))
            archive.writestr("../evil.txt", "x")

        bad = client.post(
            "/api/v1/maintenance/restore",
            headers=headers,
            json={"staged_name": staged_name},
        )
        assert bad.status_code == 400, bad.text
        assert bad.json()["error"]["code"] == "INVALID_BACKUP"
        assert not (data_dir / "evil.txt").exists()

        # Unsupported staged name and missing staged file are rejected.
        traversal = client.post(
            "/api/v1/maintenance/restore",
            headers=headers,
            json={"staged_name": "../business.sqlite"},
        )
        assert traversal.status_code in (400, 422)
        missing = client.post(
            "/api/v1/maintenance/restore",
            headers=headers,
            json={"staged_name": "restore-bbbbbbbbbbbb.zip"},
        )
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "RESOURCE_NOT_FOUND"

        listed = client.get("/api/v1/tasks", headers=headers).json()["items"]
        assert [task["task_id"] for task in listed] == [task_id]


def test_clear_all_browser_profiles_queues_deletion(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    profiles_dir = runtime.config.browser_profiles_dir
    for name in ("boss", "job-discovery", "real-pilot"):
        target = profiles_dir / name
        target.mkdir(parents=True, exist_ok=True)
        (target / "Cookies").write_text("session", encoding="utf-8")
    headers = _headers(runtime)
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        res = client.post("/api/v1/maintenance/clear-browser-profiles", headers=headers)
        assert res.status_code == 202, res.text
        body = res.json()
        assert body["count"] == 3
        assert set(body["queued"]) == {"boss", "job-discovery", "real-pilot"}
        removed = _wait_for(
            lambda: all(not (profiles_dir / name).exists() for name in body["queued"])
        )
        assert removed, "browser profile directories should be removed asynchronously"
