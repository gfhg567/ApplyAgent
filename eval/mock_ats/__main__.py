"""Standalone local Mock ATS entry used by the desktop demo mode (loopback only)."""

from __future__ import annotations

import argparse
import socket

import uvicorn

from eval.mock_ats.app import create_mock_ats_app
from eval.mock_ats.store import MockATSStore


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def main() -> None:
    parser = argparse.ArgumentParser(description="ApplyAgent local Mock ATS (loopback only)")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (127.0.0.1 only)")
    parser.add_argument("--port", type=int, default=0, help="Port (0 picks a free loopback port)")
    args = parser.parse_args()
    if args.host not in ("127.0.0.1", "localhost"):
        raise SystemExit("SECURITY ERROR: Mock ATS may only bind to 127.0.0.1/localhost.")

    port = args.port if args.port > 0 else _free_loopback_port()
    app = create_mock_ats_app(MockATSStore())
    print(f"ApplyAgent Mock ATS listening on http://{args.host}:{port}", flush=True)
    uvicorn.run(app, host=args.host, port=port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
