"""In-process threaded Uvicorn runner for Mock ATS on an ephemeral loopback port."""

from __future__ import annotations

import socket
import threading
import time
from typing import Any

import httpx
import uvicorn

from eval.mock_ats.app import create_mock_ats_app
from eval.mock_ats.store import MockATSStore


def _find_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class MockATSServer:
    """Starts FastAPI Mock ATS in a daemon thread bound strictly to 127.0.0.1."""

    def __init__(
        self,
        *,
        store: MockATSStore | None = None,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        if host not in ("127.0.0.1", "localhost"):
            raise ValueError("MockATSServer must bind to loopback only")
        self.store = store or MockATSStore()
        self.host = host
        self.port = port if port > 0 else _find_free_loopback_port()
        self._app = create_mock_ats_app(self.store)
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self, timeout_s: float = 10.0) -> str:
        if self._thread and self._thread.is_alive():
            return self.base_url

        config = uvicorn.Config(
            app=self._app,
            host=self.host,
            port=self.port,
            log_level="warning",
            access_log=False,
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(
            target=self._server.run,
            name=f"mock-ats-{self.port}",
            daemon=True,
        )
        self._thread.start()

        deadline = time.monotonic() + timeout_s
        # trust_env=False ensures local health checks bypass system HTTP_PROXY
        with httpx.Client(trust_env=False, timeout=1.0) as client:
            while time.monotonic() < deadline:
                try:
                    resp = client.get(f"{self.base_url}/health")
                    if resp.status_code == 200:
                        return self.base_url
                except Exception:
                    pass
                time.sleep(0.05)

        self.stop()
        raise RuntimeError(f"MockATSServer failed to start on {self.base_url}")

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=5.0)
        self._server = None
        self._thread = None

    def __enter__(self) -> MockATSServer:
        self.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self.stop()
