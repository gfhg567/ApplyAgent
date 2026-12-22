"""Isolated persistent browser profile helpers (S05-01 / ADR-010)."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from backend.app.config import PROFILE_NAME_PATTERN, AppConfig

_PROFILE_NAME_RE = re.compile(PROFILE_NAME_PATTERN)


def validate_profile_name(name: str) -> str:
    """Validate a profile identifier; rejects traversal, separators and uppercase names."""
    if not isinstance(name, str) or not _PROFILE_NAME_RE.fullmatch(name):
        raise ValueError(
            "Invalid browser profile name: use lowercase letters, digits or '-' (max 32 chars)"
        )
    return name


def profile_dir_for(config: AppConfig, name: str) -> Path:
    """Return the absolute isolated profile directory under `app-data/browser-profiles/<name>`."""
    safe_name = validate_profile_name(name)
    base = config.browser_profiles_dir.resolve()
    target = (base / safe_name).resolve()
    if target.parent != base:
        raise ValueError("Browser profile path escapes browser-profiles directory")
    return target


def ensure_profile_dir(config: AppConfig, name: str) -> Path:
    target = profile_dir_for(config, name)
    target.mkdir(parents=True, exist_ok=True)
    return target


def clear_profile_crash_flag(profile_dir: Path) -> None:
    """Mark Chromium/Edge Preferences as cleanly exited so the 'Restore pages' bubble never covers the UI."""
    prefs_path = profile_dir / "Default" / "Preferences"
    if not prefs_path.is_file():
        return
    try:
        data = json.loads(prefs_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return
        profile = data.get("profile")
        if isinstance(profile, dict) and profile.get("exit_type") != "Normal":
            profile["exit_type"] = "Normal"
            profile["exited_cleanly"] = True
            prefs_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def clear_browser_profile(config: AppConfig, name: str) -> bool:
    """Delete an isolated browser profile (cookies/session state). Returns True if removed."""
    target = profile_dir_for(config, name)
    if not target.exists():
        return False
    shutil.rmtree(target, ignore_errors=False)
    return True
