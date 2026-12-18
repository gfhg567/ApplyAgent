"""Browser channel auto-detection: Playwright Chromium first, then system Edge/Chrome."""

from __future__ import annotations

from pathlib import Path

from backend.app.browser import channel
from backend.app.config import AppConfig


def test_env_and_config_channel_overrides(monkeypatch) -> None:
    monkeypatch.setenv("APPLYAGENT_BROWSER_CHANNEL", "msedge")
    assert channel.resolve_browser_channel(AppConfig()) == "msedge"
    assert channel.browser_channel_kwargs(AppConfig()) == {"channel": "msedge"}

    monkeypatch.delenv("APPLYAGENT_BROWSER_CHANNEL", raising=False)
    assert channel.resolve_browser_channel(AppConfig(browser_channel="chrome")) == "chrome"

    monkeypatch.setenv("APPLYAGENT_BROWSER_CHANNEL", "invalid")
    assert channel.resolve_browser_channel(AppConfig(browser_channel="chrome")) == "chrome"


def test_playwright_chromium_detected_before_system_channel(monkeypatch, tmp_path: Path) -> None:
    browsers = tmp_path / "ms-playwright"
    (browsers / "chromium-1259").mkdir(parents=True)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(browsers))
    monkeypatch.delenv("APPLYAGENT_BROWSER_CHANNEL", raising=False)
    assert channel.playwright_chromium_installed() is True
    # Chromium is present: no channel override is needed.
    assert channel.browser_channel_kwargs(AppConfig()) == {}


def test_system_edge_fallback_when_chromium_missing(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "empty"))
    monkeypatch.delenv("APPLYAGENT_BROWSER_CHANNEL", raising=False)
    monkeypatch.setattr(channel, "playwright_chromium_installed", lambda: False)
    monkeypatch.setattr(channel, "system_browser_channel", lambda: "msedge")
    assert channel.resolve_browser_channel(AppConfig()) == "msedge"
    assert channel.browser_launch_available(AppConfig()) is True

    monkeypatch.setattr(channel, "system_browser_channel", lambda: None)
    assert channel.resolve_browser_channel(AppConfig()) is None
    assert channel.browser_launch_available(AppConfig()) is False


def test_browser_channel_config_validation() -> None:
    assert AppConfig(browser_channel="msedge").browser_channel == "msedge"
    try:
        AppConfig(browser_channel="firefox")
    except ValueError:
        pass
    else:  # pragma: no cover - defensive assertion
        raise AssertionError("invalid browser_channel should be rejected")
