"""SMOKE-R01: opt-in manual visible-browser login smoke (Sprint 05, ADR-010).

Explicitly manual: opens the bundled Chromium as a plain visible browser window (NO
automation/CDP/Playwright control) with an isolated persistent profile at the BOSS login
page, solely for the user to scan the on-page QR code or manually type an SMS code /
password directly into the page. This module never reads page content, never fills or
clicks anything, never stores or logs credentials/cookies/codes, and never submits any
application. It is NOT part of automated CI or any agent run.

Why a plain Chromium process instead of Playwright launch: the site blanks the page when
it detects an automated/controlled browser; SMOKE-R01 performs zero automation, so a
normal browser launch is the faithful manual-only implementation. No stealth/anti-
detection flags or verification bypasses are used.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
from pathlib import Path

from playwright.sync_api import sync_playwright

from backend.app.browser.profiles import ensure_profile_dir
from backend.app.config import AppConfig

# Direct BOSS login entry that shows the official QR / SMS login dialog.
DEFAULT_SMOKE_URL = "https://www.zhipin.com/web/user/?ka=header-login"
DEFAULT_WINDOW_SIZE = "1100,760"
_WINDOW_SIZE_RE = re.compile(r"^(\d{3,4}),(\d{3,4})$")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "SMOKE-R01 仅人工可见浏览器登录 smoke：以普通可见 Chromium 窗口打开独立持久化 profile "
            "的 BOSS 登录页，由用户本人扫码或手动输入验证码/密码，关闭浏览器窗口后自动退出。"
            "本工具不自动填写/点击/读取/存储/提交任何内容。"
        )
    )
    parser.add_argument("--url", default=DEFAULT_SMOKE_URL, help="Login page URL (user-supplied)")
    parser.add_argument("--profile", default="boss", help="Isolated profile name under browser-profiles")
    parser.add_argument(
        "--app-data-dir",
        default=None,
        help=(
            "Local app-data directory (default: %%LOCALAPPDATA%%\\ApplyAgent; "
            "kept on an ASCII path, outside the repository)"
        ),
    )
    parser.add_argument(
        "--window-size",
        default=DEFAULT_WINDOW_SIZE,
        help="Visible Chromium window size as WIDTH,HEIGHT (default 1100,760)",
    )
    parser.add_argument(
        "--no-proxy",
        action="store_true",
        help="Ignore HTTP(S)_PROXY environment variables and connect directly (use if the login window stays blank)",
    )
    return parser


def _parse_window_size(raw: str) -> tuple[int, int]:
    match = _WINDOW_SIZE_RE.fullmatch(raw.strip())
    if not match:
        raise ValueError("window size must look like WIDTH,HEIGHT (e.g. 1100,760)")
    width, height = int(match.group(1)), int(match.group(2))
    if not (320 <= width <= 2560 and 480 <= height <= 1600):
        raise ValueError("window size out of supported range")
    return width, height


def _resolve_chromium_executable() -> Path:
    """Locate the installed full Chromium binary without launching or controlling it."""
    pw = sync_playwright().start()
    try:
        executable = Path(pw.chromium.executable_path)
    finally:
        pw.stop()
    if not executable.is_file():
        raise FileNotFoundError("Bundled Chromium executable not found")
    return executable


def _default_app_data_dir() -> Path:
    """ASCII-safe local profile root outside the repository (Chromium breaks on non-ASCII user-data-dir)."""
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return base / "ApplyAgent"


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    width, height = _parse_window_size(args.window_size)
    app_data_dir = Path(args.app_data_dir) if args.app_data_dir else _default_app_data_dir()
    cfg = AppConfig(
        app_data_dir=app_data_dir,
        headless=False,
        persistent_browser_profile=args.profile,
    )
    profile_dir = ensure_profile_dir(cfg, args.profile)  # type: ignore[arg-type]
    executable = _resolve_chromium_executable()
    cmd = [
        str(executable),
        f"--user-data-dir={profile_dir}",
        f"--window-size={width},{height}",
        "--lang=zh-CN",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-mode",
        "--new-window",
    ]
    if args.no_proxy:
        cmd.append("--no-proxy-server")
    cmd.append(args.url)
    print("[SMOKE-R01] 仅人工登录 smoke（不会自动填写、点击、读取或提交任何内容）", flush=True)
    print("[SMOKE-R01] 正在打开可见的普通 Chromium 登录窗口，请用手机 App 扫码登录（也可手动输入短信验证码/密码）。", flush=True)
    print("[SMOKE-R01] 登录完成后直接关闭浏览器窗口即可自动退出。", flush=True)
    try:
        proc = subprocess.Popen(cmd)
    except OSError as exc:
        print(f"[SMOKE-R01] 无法启动 Chromium：{type(exc).__name__}", flush=True)
        return 1
    try:
        proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    print("[SMOKE-R01] 登录窗口已关闭；未读取或保存任何登录内容。", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
