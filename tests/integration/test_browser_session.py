"""Integration tests for S01-03: BrowserSession lifecycle and origin enforcement."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import Error as PlaywrightError

from backend.app.browser.session import BrowserSession
from backend.app.config import AppConfig
from backend.app.domain.exceptions import BrowserSessionError
from backend.app.policy.gateway import PolicyGateway
from eval.fixtures.synthetic_data import build_synthetic_resolver
from eval.mock_ats.server import MockATSServer


def test_browser_session_lifecycle_and_origin_blocking(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    cfg = AppConfig(
        app_data_dir=tmp_path / "data",
        headless=True,
        browser_timeout_ms=5_000,
        navigation_timeout_ms=5_000,
        bypass_proxy_for_loopback=True,
    )
    resolver, _ = build_synthetic_resolver(
        base_url=mock_ats_server.base_url,
        files_dir=tmp_path / "files",
    )
    policy = PolicyGateway(
        allowed_origins={mock_ats_server.base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )

    session = BrowserSession(policy=policy, config=cfg)
    assert session.is_open is False
    with pytest.raises(BrowserSessionError):
        _ = session.page

    with session:
        assert session.is_open is True
        # Authorized local origin loads cleanly despite system HTTP_PROXY
        resp = session.page.goto(f"{mock_ats_server.base_url}/forms/standard")
        assert resp is not None and resp.status == 200

        # Unauthorized cross-origin navigation must be aborted by route guard
        session.clear_blocked_urls()
        with pytest.raises(PlaywrightError):
            session.page.goto("https://untrusted.example.invalid/phish")
        assert any("untrusted.example.invalid" in u for u in session.blocked_urls)

        # Server-side 302 redirect to unauthorized origin must also be blocked
        session.clear_blocked_urls()
        with pytest.raises(PlaywrightError):
            session.page.goto(f"{mock_ats_server.base_url}/redirect/external")
        assert any("untrusted.example.invalid" in u for u in session.blocked_urls)

    # Cleaned up idempotently after context exit
    assert session.is_open is False
    session.close()
    assert session.is_open is False
