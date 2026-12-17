"""SMOKE-R01: opt-in manual visible-browser login smoke (Sprint 05, ADR-010).

Explicitly manual: opens ONLY a visible isolated persistent Chromium profile at the
BOSS login page for the user to scan the on-page QR code or manually type an SMS code /
password directly into the page. This module never reads page content, never fills or
clicks anything, never stores or logs credentials/cookies/codes, and never submits any
application. It is NOT part of automated CI or any agent run.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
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
            "SMOKE-R01 仅人工可见浏览器登录 smoke：打开独立持久化 profile 的 BOSS 登录页，"
            "由用户本人扫码或手动输入验证码/密码，关闭浏览器窗口后自动退出。"
            "本工具不自动填写/点击/读取/存储/提交任何内容。"
        )
    )
    parser.add_argument("--url", default=DEFAULT_SMOKE_URL, help="Login page URL (user-supplied)")
    parser.add_argument("--profile", default="boss", help="Isolated profile name under app-data/browser-profiles")
    parser.add_argument("--app-data-dir", default="app-data", help="Local app-data directory")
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


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    width, height = _parse_window_size(args.window_size)
    cfg = AppConfig(
        app_data_dir=Path(args.app_data_dir),
        headless=False,
        persistent_browser_profile=args.profile,
    )
    profile_dir = ensure_profile_dir(cfg, args.profile)  # type: ignore[arg-type]
    print("[SMOKE-R01] 仅人工登录 smoke（不会自动填写、点击、读取或提交任何内容）", flush=True)
    print("[SMOKE-R01] 正在打开可见的 BOSS 登录窗口，请用手机 App 扫码登录（也可手动输入短信验证码/密码）。", flush=True)
    print("[SMOKE-R01] 登录完成后直接关闭浏览器窗口即可自动退出。", flush=True)
    launch_args = [f"--window-size={width},{height}"]
    if args.no_proxy:
        launch_args.append("--no-proxy-server")
    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=False,
            locale="zh-CN",
            viewport={"width": width, "height": height},
            args=launch_args,
            accept_downloads=False,
            ignore_https_errors=False,
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            try:
                response = page.goto(args.url, wait_until="domcontentloaded", timeout=30_000)
                if response is None or response.status >= 400:
                    status = "none" if response is None else str(response.status)
                    print(f"[SMOKE-R01] 页面响应异常（HTTP {status}），请检查网络/代理或 --url。", flush=True)
            except Exception:
                print("[SMOKE-R01] 页面加载未完成，请检查网络/代理（可尝试 --no-proxy）或在打开的窗口中手动刷新。", flush=True)
            try:
                # Only wait for the user to close the login window; never inspect page content.
                while not page.is_closed():
                    page.wait_for_timeout(250)
            except PlaywrightError:
                pass
            except KeyboardInterrupt:
                pass
        finally:
            try:
                context.close()
            except PlaywrightError:
                pass
    print("[SMOKE-R01] 登录窗口已关闭；未读取或保存任何登录内容。", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
