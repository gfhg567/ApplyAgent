"""Resolve which Chromium build Playwright should launch.

Order of preference:
1. ``APPLYAGENT_BROWSER_CHANNEL`` env override (``msedge`` / ``chrome``)
2. Explicit ``config.browser_channel`` (CLI ``--browser-channel``)
3. Playwright-managed Chromium (bundled in resources or installed in user cache)
4. Installed system Microsoft Edge / Google Chrome (so packaged builds work without
   shipping a ~700MB browser payload)
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any

VALID_BROWSER_CHANNELS = ("msedge", "chrome")

# Hide Chromium's WebDriver marker so risk-control SDKs (e.g. GeeTest) treat the visible
# browser like a normal user browser instead of forcing stricter interactive challenges.
# CAPTCHAs are still completed manually by the user; this is not a captcha bypass.
BROWSER_STEALTH_ARGS: tuple[str, ...] = ("--disable-blink-features=AutomationControlled",)


def _playwright_local_browsers_dir() -> Path | None:
    """Return Playwright's bundled `.local-browsers` directory used when PLAYWRIGHT_BROWSERS_PATH=0."""
    try:
        import inspect
        import playwright

        candidate = Path(inspect.getfile(playwright)).parent / "driver" / "package" / ".local-browsers"
        return candidate if candidate.is_dir() else None
    except Exception:
        return None


def playwright_browser_roots() -> list[Path]:
    env_path = (os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
    if env_path and env_path != "0":
        # Playwright treats this env var as the sole browser directory.
        return [Path(env_path)]
    # PyInstaller / Nuitka builds: Playwright's PipeTransport automatically sets
    # PLAYWRIGHT_BROWSERS_PATH="0" unless an explicit path was provided, so the driver
    # ignores the user-level ms-playwright cache and only inspects `.local-browsers`.
    if env_path == "0" or getattr(sys, "frozen", False):
        bundled = _playwright_local_browsers_dir()
        return [bundled] if bundled is not None else []
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        return [Path(local) / "ms-playwright"] if local else []
    if sys.platform == "darwin":
        return [Path.home() / "Library" / "Caches" / "ms-playwright"]
    return [Path.home() / ".cache" / "ms-playwright"]


def playwright_chromium_installed() -> bool:
    for root in playwright_browser_roots():
        try:
            if not root.is_dir():
                continue
            if any(
                child.is_dir() and child.name.startswith("chromium-")
                for child in root.iterdir()
            ):
                return True
        except OSError:
            continue
    return False


def system_browser_channel() -> str | None:
    if sys.platform == "win32":
        roots = [
            os.environ.get("PROGRAMFILES(X86)"),
            os.environ.get("PROGRAMFILES"),
            os.environ.get("LOCALAPPDATA"),
        ]
        for channel, rel in (
            ("msedge", ("Microsoft", "Edge", "Application", "msedge.exe")),
            ("chrome", ("Google", "Chrome", "Application", "chrome.exe")),
        ):
            for root in roots:
                if root and (Path(root) / Path(*rel)).is_file():
                    return channel
        return None
    if sys.platform == "darwin":
        for channel, path in (
            ("chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            ("msedge", "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
        ):
            if Path(path).is_file():
                return channel
        return None
    for binary, channel in (
        ("google-chrome", "chrome"),
        ("chromium", "chrome"),
        ("chromium-browser", "chrome"),
        ("microsoft-edge", "msedge"),
    ):
        if shutil.which(binary):
            return channel
    return None


def resolve_browser_channel(config: Any | None = None) -> str | None:
    env_value = (os.environ.get("APPLYAGENT_BROWSER_CHANNEL") or "").strip().lower()
    if env_value in VALID_BROWSER_CHANNELS:
        return env_value
    configured = getattr(config, "browser_channel", None) if config is not None else None
    if configured in VALID_BROWSER_CHANNELS:
        return configured
    if playwright_chromium_installed():
        return None
    return system_browser_channel()


def browser_channel_kwargs(config: Any | None = None) -> dict[str, str]:
    channel = resolve_browser_channel(config)
    return {"channel": channel} if channel else {}


def browser_launch_available(config: Any | None = None) -> bool:
    return resolve_browser_channel(config) is not None or playwright_chromium_installed()
