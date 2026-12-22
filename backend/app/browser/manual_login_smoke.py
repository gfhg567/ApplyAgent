"""SMOKE-R01: opt-in manual visible-browser login smoke (Sprint 05, ADR-010).

Explicitly manual: opens Microsoft Edge (default; or bundled Chromium) as a plain visible
browser window (NO automation/CDP/Playwright control) with an isolated persistent profile
at the BOSS login page, solely for the user to scan the on-page QR code or manually type
an SMS code / password directly into the page. This module never reads page content,
never fills or clicks anything, never stores or logs credentials/cookies/codes, and never
submits any application. It is NOT part of automated CI or any agent run.

No stealth/anti-detection flags or verification bypasses are used.
"""

from __future__ import annotations

import argparse
import base64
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
            "SMOKE-R01 仅人工可见浏览器登录 smoke：以普通可见 Edge（默认）或 Chromium 窗口打开独立持久化 "
            "profile 的 BOSS 登录页，由用户本人扫码或手动输入验证码/密码，关闭浏览器窗口后自动退出。"
            "本工具不自动填写/点击/读取/存储/提交任何内容。"
        )
    )
    parser.add_argument("--url", default=DEFAULT_SMOKE_URL, help="Login page URL (user-supplied)")
    parser.add_argument("--profile", default="boss", help="Isolated profile name under browser-profiles")
    parser.add_argument(
        "--browser",
        choices=("edge", "chromium"),
        default="edge",
        help="Plain installed browser to launch (default: edge; chromium uses bundled Playwright Chromium)",
    )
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
        help="Visible browser window size as WIDTH,HEIGHT (default 1100,760)",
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


def _resolve_edge_executable() -> Path:
    """Locate installed Microsoft Edge without launching or controlling it."""
    candidates: list[Path] = []
    for env_key in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        base = os.environ.get(env_key)
        if base:
            candidates.append(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    candidates.extend(
        [
            Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
            Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("Microsoft Edge executable not found")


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


def _build_browser_command(
    *,
    browser: str,
    executable: Path,
    profile_dir: Path,
    width: int,
    height: int,
    no_proxy: bool,
    url: str,
) -> list[str]:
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
    if no_proxy:
        cmd.append("--no-proxy-server")
    cmd.append(url)
    return cmd


def _launch_edge_detached_wait(cmd: list[str]) -> int:
    """Launch Edge via Windows Start-Process (independent process) and wait for its exit."""
    exe, args = cmd[0], cmd[1:]

    def _ps_single(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    arg_literals = []
    for arg in args:
        safe_arg = f'"{arg}"' if any(ch.isspace() for ch in arg) else arg
        arg_literals.append(_ps_single(safe_arg))
    ps_script = (
        f"$p = Start-Process -FilePath {_ps_single(exe)} "
        f"-ArgumentList @({','.join(arg_literals)}) -PassThru; "
        "$p.WaitForExit(); exit $p.ExitCode"
    )
    encoded = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
    proc = subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-EncodedCommand",
            encoded,
        ]
    )
    try:
        return proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        return 130


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    width, height = _parse_window_size(args.window_size)
    app_data_dir = Path(args.app_data_dir) if args.app_data_dir else _default_app_data_dir()
    profiles_dirname = "edge-profiles" if args.browser == "edge" else "browser-profiles"
    cfg = AppConfig(
        app_data_dir=app_data_dir,
        headless=False,
        persistent_browser_profile=args.profile,
        browser_profiles_dirname=profiles_dirname,
    )
    profile_dir = ensure_profile_dir(cfg, args.profile)  # type: ignore[arg-type]
    try:
        if args.browser == "edge":
            executable = _resolve_edge_executable()
            browser_label = "Microsoft Edge"
        else:
            executable = _resolve_chromium_executable()
            browser_label = "Chromium"
    except FileNotFoundError as exc:
        print(f"[SMOKE-R01] 未找到可用浏览器：{exc}", flush=True)
        return 1
    cmd = _build_browser_command(
        browser=args.browser,
        executable=executable,
        profile_dir=profile_dir,
        width=width,
        height=height,
        no_proxy=args.no_proxy,
        url=args.url,
    )
    print("[SMOKE-R01] 仅人工登录 smoke（不会自动填写、点击、读取或提交任何内容）", flush=True)
    print(f"[SMOKE-R01] 正在打开可见的普通 {browser_label} 登录窗口，请用手机 App 扫码登录（也可手动输入短信验证码/密码）。", flush=True)
    print("[SMOKE-R01] 登录完成后直接关闭浏览器窗口即可自动退出。", flush=True)
    try:
        if args.browser == "edge" and os.name == "nt":
            exit_code = _launch_edge_detached_wait(cmd)
        else:
            proc = subprocess.Popen(cmd)
            try:
                exit_code = proc.wait()
            except KeyboardInterrupt:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                exit_code = 130
    except OSError as exc:
        print(f"[SMOKE-R01] 无法启动 {browser_label}：{type(exc).__name__}", flush=True)
        return 1
    if exit_code not in (0, 130):
        print(f"[SMOKE-R01] 浏览器退出码 {exit_code}；请检查窗口是否正常打开。", flush=True)
    print("[SMOKE-R01] 登录窗口已关闭；未读取或保存任何登录内容。", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
