"""SMOKE-R01: opt-in manual visible-browser login smoke (Sprint 05, ADR-010).

Explicitly manual: opens ONLY a visible isolated persistent Chromium profile at the
configured login page for the user to log in themselves (QR scan or manual SMS code /
password typed directly into the page). This module never reads page content, never
fills or clicks anything, never stores or logs credentials/cookies/codes, and never
submits any application. It is NOT part of automated CI or any agent run.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from playwright.sync_api import sync_playwright

from backend.app.browser.profiles import ensure_profile_dir
from backend.app.config import AppConfig

DEFAULT_SMOKE_URL = "https://www.zhipin.com/web/user/"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "SMOKE-R01 仅人工可见浏览器登录 smoke：打开独立持久化 profile 的登录页，"
            "由用户本人完成登录后关闭窗口。本工具不自动填写/点击/读取/存储/提交任何内容。"
        )
    )
    parser.add_argument("--url", default=DEFAULT_SMOKE_URL, help="Login page URL (user-supplied)")
    parser.add_argument("--profile", default="boss", help="Isolated profile name under app-data/browser-profiles")
    parser.add_argument("--app-data-dir", default="app-data", help="Local app-data directory")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = AppConfig(
        app_data_dir=Path(args.app_data_dir),
        headless=False,
        persistent_browser_profile=args.profile,
    )
    profile_dir = ensure_profile_dir(cfg, args.profile)  # type: ignore[arg-type]
    print("[SMOKE-R01] 仅人工登录 smoke（不会自动填写、点击、读取或提交任何内容）", flush=True)
    print("[SMOKE-R01] 即将打开可见的独立 Chromium 登录窗口，请由你本人扫码或手动输入验证码/密码。", flush=True)
    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=False,
            accept_downloads=False,
            ignore_https_errors=False,
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            try:
                page.goto(args.url, wait_until="domcontentloaded", timeout=30_000)
            except Exception:
                print("[SMOKE-R01] 页面加载未完成，请在打开的窗口中视需要手动刷新。", flush=True)
            try:
                input("[SMOKE-R01] 登录完成后关闭浏览器窗口，并在此按回车结束…")
            except EOFError:
                pass
        finally:
            context.close()
    print("[SMOKE-R01] 已关闭登录窗口；未读取或保存任何登录内容。", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
