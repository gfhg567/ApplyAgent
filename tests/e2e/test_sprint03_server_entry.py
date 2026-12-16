"""E2E verification of the local FastAPI server entry (`python -m backend.app.api.server`)."""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx


def _free_loopback_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_local_api_server_entry_prints_token_and_enforces_auth(tmp_path: Path) -> None:
    """S03-08: real uvicorn process binds loopback, prints per-start token, serves /api/v1."""
    repo_root = Path(__file__).resolve().parents[2]
    port = _free_loopback_port()
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "backend.app.api.server",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--app-data-dir",
            str(tmp_path / "app-data"),
        ],
        cwd=str(repo_root),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        token = ""
        startup_lines: list[str] = []
        # main() prints the listening URL then the session token before uvicorn starts.
        for _ in range(2):
            line = proc.stdout.readline() if proc.stdout is not None else ""
            if not line:
                break
            startup_lines.append(line.strip())
            if "Session Token" in line:
                token = line.split(":", 1)[-1].strip()
        assert token, f"server did not print session token: {startup_lines}"

        base = f"http://127.0.0.1:{port}"
        headers = {"Authorization": f"Bearer {token}"}
        response = None
        last_exc: Exception | None = None
        # Bypass any system HTTP_PROXY for loopback calls (matches ADR-006 policy)
        with httpx.Client(trust_env=False, timeout=2.0) as http:
            for _ in range(80):
                try:
                    response = http.get(f"{base}/api/v1/health", headers=headers)
                    if response.status_code == 200:
                        break
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                time.sleep(0.2)
            assert response is not None and response.status_code == 200, (
                f"health endpoint unreachable: {last_exc}; startup={startup_lines}"
            )
            data = response.json()
            assert data["status"] == "ok"
            assert data["worker_running"] is True

            r_no_auth = http.get(f"{base}/api/v1/health")
            assert r_no_auth.status_code == 401
            assert r_no_auth.json()["error"]["code"] == "AUTH_REQUIRED"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            proc.kill()
