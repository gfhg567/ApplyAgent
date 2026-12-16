"""E2E verification of the standalone Mock ATS entry used by desktop demo mode."""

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


def test_mock_ats_module_entry_serves_loopback_health() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    port = _free_loopback_port()
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "eval.mock_ats",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=str(repo_root),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        line = proc.stdout.readline() if proc.stdout is not None else ""
        assert f"http://127.0.0.1:{port}" in line, line
        base = f"http://127.0.0.1:{port}"
        response = None
        with httpx.Client(trust_env=False, timeout=2.0) as http:
            for _ in range(50):
                try:
                    response = http.get(f"{base}/health")
                    if response.status_code == 200:
                        break
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(0.1)
            assert response is not None and response.status_code == 200
            assert http.get(f"{base}/forms/standard").status_code == 200
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            proc.kill()
