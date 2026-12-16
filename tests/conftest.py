"""Shared pytest fixtures for ApplyAgent Sprint 01 tests."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import pytest

from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.policy.fixtures import FixtureValueResolver
from backend.app.policy.gateway import PolicyGateway
from backend.app.policy.redaction import RedactionGuard
from eval.fixtures.synthetic_data import build_synthetic_resolver
from eval.mock_ats.server import MockATSServer
from eval.mock_ats.store import MockATSStore
from eval.oracles.sprint01_oracle import Sprint01Oracle


@dataclass
class GateBBundle:
    server: MockATSServer
    store: MockATSStore
    resolver: FixtureValueResolver
    redaction: RedactionGuard
    policy: PolicyGateway
    oracle: Sprint01Oracle
    session: BrowserSession
    observer: PageObserver
    tools: BrowserTools
    config: AppConfig


@pytest.fixture(scope="session")
def _shared_mock_ats_server() -> Iterator[MockATSServer]:
    server = MockATSServer(host="127.0.0.1", port=0)
    server.start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture()
def mock_ats_server(_shared_mock_ats_server: MockATSServer) -> MockATSServer:
    _shared_mock_ats_server.store.reset()
    return _shared_mock_ats_server


@pytest.fixture()
def gate_b_bundle(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> Iterator[GateBBundle]:
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
    )
    resolver, redaction = build_synthetic_resolver(
        base_url=mock_ats_server.base_url,
        files_dir=tmp_path / "fixtures_files",
    )
    policy = PolicyGateway(
        allowed_origins={mock_ats_server.base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    oracle = Sprint01Oracle(store=mock_ats_server.store, redaction=redaction)
    session = BrowserSession(policy=policy, config=cfg)
    session.start()
    observer = PageObserver(session=session, redaction=redaction)
    tools = BrowserTools(
        session=session,
        observer=observer,
        policy=policy,
        resolver=resolver,
        redaction=redaction,
    )
    try:
        yield GateBBundle(
            server=mock_ats_server,
            store=mock_ats_server.store,
            resolver=resolver,
            redaction=redaction,
            policy=policy,
            oracle=oracle,
            session=session,
            observer=observer,
            tools=tools,
            config=cfg,
        )
    finally:
        session.close()
