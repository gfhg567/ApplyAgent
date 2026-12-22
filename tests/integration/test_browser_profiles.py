"""Tests for S05-01: headed/persistent isolated browser profiles and session clearing."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.app.browser.observer import PageObserver
from backend.app.browser.profiles import (
    clear_browser_profile,
    profile_dir_for,
    validate_profile_name,
)
from backend.app.browser.session import BrowserSession
from backend.app.config import AppConfig
from backend.app.domain.models import PageKind
from backend.app.policy.gateway import PolicyGateway
from backend.app.policy.redaction import RedactionGuard
from eval.fixtures.synthetic_data import build_synthetic_resolver
from eval.mock_ats.server import MockATSServer


def _build_cfg(tmp_path: Path, *, headless: bool, profile: str = "unit-profile") -> AppConfig:
    return AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=headless,
        persistent_browser_profile=profile,
        bypass_proxy_for_loopback=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
    )


def _build_policy(cfg: AppConfig, base_url: str, tmp_path: Path) -> PolicyGateway:
    resolver, _ = build_synthetic_resolver(
        base_url=base_url, files_dir=tmp_path / "fixtures_files"
    )
    return PolicyGateway(
        allowed_origins={base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )


def test_default_config_keeps_headless_ephemeral_behavior() -> None:
    cfg = AppConfig()
    assert cfg.headless is True
    assert cfg.persistent_browser_profile is None
    assert cfg.browser_profiles_dir == Path("app-data") / "browser-profiles"


def test_profile_name_validation_rejects_traversal_and_invalid_names(tmp_path: Path) -> None:
    cfg = AppConfig(app_data_dir=tmp_path / "app-data")
    for bad in ("../boss", "BOSS", "a/b", "a b", "", "x" * 33, "boss\\evil"):
        with pytest.raises(ValidationError):
            AppConfig(app_data_dir=tmp_path / "app-data", persistent_browser_profile=bad)
        with pytest.raises(ValueError):
            validate_profile_name(bad)
    with pytest.raises(ValueError):
        profile_dir_for(cfg, "../escape")
    assert profile_dir_for(cfg, "boss") == (tmp_path / "app-data" / "browser-profiles" / "boss").resolve()


def test_persistent_profile_reuses_login_cookie_and_clear_invalidates_it(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    cfg = _build_cfg(tmp_path, headless=True)
    base = mock_ats_server.base_url
    login_url = f"{base}/login?next=/forms/standard%3Frequire_login%3D1%26app_key%3Dprof-1"
    protected_url = f"{base}/forms/standard?require_login=1&app_key=prof-1"

    policy = _build_policy(cfg, base, tmp_path)
    with BrowserSession(policy=policy, config=cfg) as session:
        assert session.profile_name == "unit-profile"
        page = session.page
        page.goto(login_url, wait_until="domcontentloaded")
        # Simulate the user completing login in the visible page (click fixture button).
        page.click("#mock-login-complete")
        page.wait_for_url(lambda url: "/login" not in url, timeout=8_000)
        assert "/forms/standard" in page.url
        assert "/login" not in page.url

    profile_dir = profile_dir_for(cfg, "unit-profile")
    assert profile_dir.is_dir()
    assert profile_dir.is_relative_to(cfg.app_data_dir.resolve())

    # New browser session on the same profile must reuse the persisted session cookie.
    policy2 = _build_policy(cfg, base, tmp_path)
    with BrowserSession(policy=policy2, config=cfg) as session2:
        page2 = session2.page
        page2.goto(protected_url, wait_until="domcontentloaded")
        assert "/forms/standard" in page2.url
        assert "/login" not in page2.url

    # Clearing the isolated profile removes the stored session.
    assert clear_browser_profile(cfg, "unit-profile") is True
    assert not profile_dir.exists()
    assert clear_browser_profile(cfg, "unit-profile") is False

    policy3 = _build_policy(cfg, base, tmp_path)
    with BrowserSession(policy=policy3, config=cfg) as session3:
        page3 = session3.page
        page3.goto(protected_url, wait_until="domcontentloaded")
        assert "/login" in page3.url


def test_manual_login_smoke_is_opt_in_and_never_automates_or_reads_page() -> None:
    from backend.app.browser import manual_login_smoke as smoke

    source = Path(smoke.__file__).read_text(encoding="utf-8")
    for forbidden in (
        ".fill(",
        ".click(",
        ".evaluate(",
        ".inner_text(",
        "cookies(",
        "localStorage",
        "launch_persistent_context",
        "new_page",
        "page.goto",
        "--disable-blink-features=AutomationControlled",
        "--enable-automation",
        "navigator.webdriver",
    ):
        assert forbidden not in source
    assert "subprocess.Popen" in source
    assert smoke._resolve_chromium_executable().is_file()
    if os.name == "nt":
        assert smoke._resolve_edge_executable().is_file()
    args = smoke.build_parser().parse_args([])
    assert args.profile == "boss"
    assert args.url.startswith("https://www.zhipin.com")
    assert args.url == smoke.DEFAULT_SMOKE_URL
    assert "header-login" in smoke.DEFAULT_SMOKE_URL
    assert args.window_size == "1100,760"
    assert args.no_proxy is False
    assert args.app_data_dir is None
    assert args.browser == "edge"
    assert smoke.build_parser().parse_args(["--browser", "chromium"]).browser == "chromium"
    assert smoke.build_parser().parse_args(["--no-proxy"]).no_proxy is True
    assert smoke._default_app_data_dir().name == "ApplyAgent"
    assert smoke._default_app_data_dir().is_absolute()
    assert smoke._parse_window_size("1100,760") == (1100, 760)
    with pytest.raises(ValueError):
        smoke._parse_window_size("wide")
    with pytest.raises(ValueError):
        smoke._parse_window_size("100,100")


def test_browser_launch_hides_webdriver_marker(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    from backend.app.browser.shared import SharedBrowserHost

    cfg = _build_cfg(tmp_path, headless=True, profile="stealth-profile")
    policy = _build_policy(cfg, mock_ats_server.base_url, tmp_path)
    with BrowserSession(policy=policy, config=cfg) as session:
        page = session.page
        page.goto(f"{mock_ats_server.base_url}/login", wait_until="domcontentloaded")
        assert page.evaluate("() => navigator.webdriver") is False
    # Task tabs share the same stealth launch argument as the standalone BrowserSession.
    assert "--disable-blink-features=AutomationControlled" in SharedBrowserHost(
        config=cfg
    )._launch_args()


def test_headed_persistent_profile_observes_mock_login_page(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    cfg = _build_cfg(tmp_path, headless=False, profile="headed-profile")
    base = mock_ats_server.base_url
    policy = _build_policy(cfg, base, tmp_path)
    with BrowserSession(policy=policy, config=cfg) as session:
        session.page.goto(f"{base}/login?next=/forms/standard", wait_until="domcontentloaded")
        observer = PageObserver(session=session, redaction=RedactionGuard())
        obs = observer.observe()
        assert obs.page_kind == PageKind.LOGIN
        session.bring_to_front()
