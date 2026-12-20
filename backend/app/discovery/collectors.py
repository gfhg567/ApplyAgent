"""Read-only collectors for public HTTP pages and login-gated visible-browser sources.

Safety boundaries:
- Public HTTP collector never sends cookies/credentials, caps response size, validates every
  redirect target and never touches loopback/private hosts unless explicitly allowed (tests/mock).
- Browser collector only performs GET navigation + DOM reads on a dedicated persistent profile
  (``job-discovery``). It never fills inputs, submits forms or bypasses login/captcha; the only
  optional click is a rule's whitelisted read-only "下一页" pagination control (never job, apply
  or login buttons). When a login/captcha gate is detected it returns a ``login_required`` /
  ``captcha_required`` outcome and keeps the window open for the user to handle personally.
"""

from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from backend.app.browser.channel import BROWSER_STEALTH_ARGS, browser_channel_kwargs
from backend.app.browser.profiles import ensure_profile_dir
from backend.app.config import AppConfig
from backend.app.discovery.browser_rules import (
    get_browser_rule,
    normalize_rule_cards,
)
from backend.app.discovery.catalog import DiscoverySource
from backend.app.discovery.extract import (
    RawJobCard,
    extract_cards,
    is_safe_public_url,
)

_HTTP_MAX_REDIRECTS = 4
_LOGIN_PATH_RE = re.compile(
    r"(^|[/.\-?&])(login|signin|sign-in|passport|sso|auth)([/.?_\-=&]|$)",
    re.IGNORECASE,
)
_CAPTCHA_PATH_RE = re.compile(
    r"(captcha|verify|slider|challenge|security-check)", re.IGNORECASE
)
_CAPTCHA_TEXT_HINTS = (
    "安全验证",
    "滑块验证",
    "拖动滑块",
    "人机验证",
    "请完成验证",
    "图形验证",
    "点选验证",
    "Security Verification",
    "Verifying the safety",
)
_LOGIN_TEXT_HINTS = (
    "扫码登录",
    "登录后查看",
    "登录后继续",
    "请先登录",
    "请登录后",
    "账号登录",
    "密码登录",
    "手机号登录",
    "验证码登录",
)
_PASSWORD_INPUT_RE = re.compile(
    r"<input[^>]+type\s*=\s*[\"']password[\"']", re.IGNORECASE
)


@dataclass(frozen=True)
class CollectOutcome:
    status: str  # ok | empty | login_required | captcha_required | manual | error
    message: str
    cards: tuple[RawJobCard, ...] = ()


def detect_login_gate(url: str, html: str) -> str:
    """Return ``'login' | 'captcha' | 'none'`` for a fetched page (conservative)."""
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        path_query = f"{parsed.path}?{parsed.query}"
    except ValueError:
        host, path_query = "", ""
    if _CAPTCHA_PATH_RE.search(path_query):
        return "captcha"
    if host.startswith(("passport.", "login.", "sso.")) or _LOGIN_PATH_RE.search(
        path_query
    ):
        return "login"
    head = (html or "")[:300_000]
    if any(hint in head for hint in _CAPTCHA_TEXT_HINTS):
        return "captcha"
    if _PASSWORD_INPUT_RE.search(head):
        return "login"
    if any(hint in head for hint in _LOGIN_TEXT_HINTS):
        return "login"
    return "none"


class PublicHttpCollector:
    """Static-HTML collector for public sources (no cookies, no credentials, capped size)."""

    def __init__(
        self,
        *,
        timeout_s: float = 8.0,
        max_bytes: int = 2_000_000,
        allow_loopback: bool = False,
    ) -> None:
        self._timeout_s = timeout_s
        self._max_bytes = max_bytes
        self._allow_loopback = allow_loopback

    def collect(self, source: DiscoverySource, url: str, *, limit: int) -> CollectOutcome:
        if not is_safe_public_url(url, allow_loopback=self._allow_loopback):
            return CollectOutcome("error", "检索地址不符合安全策略（仅允许 http/https 公开地址）")
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "ApplyAgent/0.4 (read-only job search)"
            ),
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.5",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
        }
        current = url
        final_url = url
        body_text = ""
        try:
            with httpx.Client(
                timeout=self._timeout_s,
                follow_redirects=False,
                headers=headers,
                trust_env=False,
            ) as client:
                for _hop in range(_HTTP_MAX_REDIRECTS + 1):
                    if not is_safe_public_url(current, allow_loopback=self._allow_loopback):
                        return CollectOutcome("error", "页面重定向到不允许访问的地址")
                    with client.stream("GET", current) as resp:
                        status_code = resp.status_code
                        location = resp.headers.get("location")
                        if status_code in (301, 302, 303, 307, 308) and location:
                            current = urljoin(current, location)
                            continue
                        final_url = str(resp.url)
                        if status_code >= 400:
                            return CollectOutcome("error", f"请求失败（HTTP {status_code}）")
                        content_type = (resp.headers.get("content-type") or "").lower()
                        if content_type and not any(
                            token in content_type
                            for token in ("html", "xml", "json", "text/plain")
                        ):
                            return CollectOutcome(
                                "error", "返回内容不是网页（可能被拦截或需要浏览器访问）"
                            )
                        chunks: list[bytes] = []
                        total = 0
                        for chunk in resp.iter_bytes():
                            chunks.append(chunk)
                            total += len(chunk)
                            if total >= self._max_bytes:
                                break
                        raw = b"".join(chunks)[: self._max_bytes]
                        encoding = getattr(resp, "charset_encoding", None) or "utf-8"
                        try:
                            body_text = raw.decode(encoding, errors="replace")
                        except LookupError:
                            body_text = raw.decode("utf-8", errors="replace")
                        break
                else:
                    return CollectOutcome("error", "页面重定向次数过多")
        except httpx.TimeoutException:
            return CollectOutcome("error", "请求超时（站点无响应或访问受限）")
        except httpx.HTTPError:
            return CollectOutcome("error", "网络请求失败（站点不可达或被拦截）")
        except Exception:
            return CollectOutcome("error", "检索失败（页面读取异常）")
        result = extract_cards(
            body_text,
            base_url=final_url,
            source=source,
            limit=limit,
            allow_loopback=self._allow_loopback,
        )
        if result.cards:
            message = f"找到 {len(result.cards)} 条岗位"
            if result.dropped_invalid_urls:
                message += f"（已忽略 {result.dropped_invalid_urls} 个不安全或无效链接）"
            return CollectOutcome("ok", message, result.cards)
        return CollectOutcome(
            "empty", "页面中没有解析到岗位链接（可能为动态渲染、站点改版或需要登录）"
        )


class LoginBrowserCollector:
    """Read-only visible Chromium collector for browser-based (login) sources.

    Playwright's sync API is bound to the thread that created it, so all browser work runs
    on a dedicated single-worker thread. The persistent profile keeps the user's manual
    login session between searches; when closed by the user the context is relaunched.
    Only GET navigation, DOM reads and whitelisted pagination controls are used.
    """

    def __init__(
        self,
        *,
        config: AppConfig,
        headless: bool = False,
        wait_ms: int = 1500,
        timeout_ms: int = 12000,
        allow_loopback: bool = False,
        profile_name: str | None = None,
    ) -> None:
        self._config = config
        self._headless = headless
        self._wait_ms = wait_ms
        self._timeout_ms = timeout_ms
        self._allow_loopback = allow_loopback
        self._profile_name = profile_name or config.discovery_profile_name
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="discovery-browser"
        )
        self._closed = False
        self._lock = threading.Lock()
        # Only touched on the executor thread:
        self._pw: Any = None
        self._context: Any = None
        self._page: Any = None
        self._popup_bound_page: Any = None

    def collect(
        self,
        source: DiscoverySource,
        url: str,
        *,
        limit: int,
        note: str = "",
    ) -> CollectOutcome:
        if self._closed:
            return CollectOutcome("error", "招聘浏览器已关闭")
        if not is_safe_public_url(url, allow_loopback=self._allow_loopback):
            return CollectOutcome("error", "检索地址不符合安全策略（仅允许 https/http 公开地址）")
        timeout_s = (self._timeout_ms / 1000.0) * 3 + self._wait_ms / 1000.0 + 20
        with self._lock:
            if self._closed:
                return CollectOutcome("error", "招聘浏览器已关闭")
            try:
                future = self._executor.submit(
                    self._collect_sync, source, url, limit, note
                )
                return future.result(timeout=timeout_s)
            except Exception:
                return CollectOutcome(
                    "error", "只读浏览器检索失败（窗口可能已关闭或站点访问受限）"
                )

    # --- executor-thread internals ---

    def _reset_context(self) -> None:
        if self._context is not None:
            try:
                self._context.close()
            except Exception:
                pass
        self._context = None
        self._page = None
        self._popup_bound_page = None

    def _bind_page(self, page: Any) -> Any:
        if self._popup_bound_page is not page:
            try:
                page.set_default_timeout(self._timeout_ms)
                page.set_default_navigation_timeout(self._timeout_ms)
                page.on("popup", lambda popup: popup.close())
            except PlaywrightError:
                pass
            self._popup_bound_page = page
        return page

    def _ensure_page(self) -> Any:
        if self._pw is None:
            self._pw = sync_playwright().start()
        alive = False
        if self._context is not None:
            try:
                _ = self._context.pages
                alive = True
            except Exception:
                alive = False
        if not alive:
            self._reset_context()
            profile_dir = ensure_profile_dir(self._config, self._profile_name)
            args: list[str] = list(BROWSER_STEALTH_ARGS)
            if self._allow_loopback and self._config.bypass_proxy_for_loopback:
                args.extend(["--no-proxy-server", "--proxy-bypass-list=<-loopback>"])
            self._context = self._pw.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                headless=self._headless,
                accept_downloads=False,
                ignore_https_errors=False,
                args=args,
                **browser_channel_kwargs(self._config),
            )
        pages = [p for p in self._context.pages if not p.is_closed()]
        page = pages[0] if pages else self._context.new_page()
        self._page = self._bind_page(page)
        return self._page

    def _collect_sync(
        self, source: DiscoverySource, url: str, limit: int, note: str = ""
    ) -> CollectOutcome:
        page = self._ensure_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=self._timeout_ms)
        except PlaywrightError:
            # The user may have closed the window/profile; relaunch once and retry.
            self._reset_context()
            page = self._ensure_page()
            page.goto(url, wait_until="domcontentloaded", timeout=self._timeout_ms)
        if self._wait_ms > 0:
            page.wait_for_timeout(self._wait_ms)
        final_url = page.url
        html = page.content()
        gate = detect_login_gate(final_url, html)
        if gate == "captcha":
            return CollectOutcome(
                "captcha_required",
                "请在已打开的浏览器窗口中由你本人完成安全验证（滑块/图形验证码），然后点击「已完成登录，继续搜索」",
            )
        if gate == "login":
            return CollectOutcome(
                "login_required",
                "请在已打开的浏览器窗口中由你本人完成登录（扫码/密码/短信验证码），然后点击「已完成登录，继续搜索」",
            )
        rule = get_browser_rule(source.browser_rule)
        if rule is not None:
            collected: list[RawJobCard] = []
            seen_urls: set[str] = set()
            extra_note = ""
            can_paginate = bool(rule.next_page_selector) and limit > 1
            max_pages = max(1, rule.max_pages) if can_paginate else 1
            for page_no in range(1, max_pages + 1):
                items: object = None
                if page_no > 1:
                    # Whitelisted read-only pagination control only; never job/apply/login buttons.
                    try:
                        next_btn = page.query_selector(rule.next_page_selector)
                        if (
                            next_btn is None
                            or next_btn.is_disabled()
                            or not next_btn.is_visible()
                        ):
                            break
                        previous_urls = set(seen_urls)
                        next_btn.click()
                    except PlaywrightError:
                        break
                    deadline = time.monotonic() + min(self._timeout_ms, 8000) / 1000.0
                    while time.monotonic() < deadline:
                        page.wait_for_timeout(300)
                        try:
                            candidate = page.evaluate(rule.extract_js)
                        except PlaywrightError:
                            continue
                        probe = normalize_rule_cards(
                            candidate,
                            base_url=page.url,
                            limit=limit,
                            allow_loopback=self._allow_loopback,
                        )
                        if probe and any(
                            card.apply_url not in previous_urls for card in probe
                        ):
                            items = candidate
                            break
                    if items is None:
                        break
                    final_url = page.url
                else:
                    if rule.wait_selectors:
                        try:
                            page.wait_for_selector(
                                ", ".join(rule.wait_selectors),
                                state="attached",
                                timeout=min(self._timeout_ms, 6000),
                            )
                        except PlaywrightError:
                            pass
                    try:
                        items = page.evaluate(rule.extract_js)
                    except PlaywrightError:
                        items = None
                remaining = limit - len(collected)
                if remaining <= 0:
                    break
                page_cards = normalize_rule_cards(
                    items,
                    base_url=final_url,
                    limit=remaining,
                    allow_loopback=self._allow_loopback,
                )
                added = 0
                for card in page_cards:
                    if card.apply_url in seen_urls:
                        continue
                    seen_urls.add(card.apply_url)
                    collected.append(card)
                    added += 1
                if added == 0 or len(collected) >= limit or not can_paginate:
                    break
            if collected:
                if rule.partial_gate_selector and rule.partial_gate_note:
                    try:
                        if page.query_selector(rule.partial_gate_selector) is not None:
                            extra_note = rule.partial_gate_note
                    except PlaywrightError:
                        pass
                return CollectOutcome(
                    "ok",
                    f"找到 {len(collected)} 条岗位{note}{extra_note}",
                    tuple(collected),
                )
            final_url = page.url
            html = page.content()
        result = extract_cards(
            html,
            base_url=final_url,
            source=source,
            limit=limit,
            allow_loopback=self._allow_loopback,
        )
        if result.cards:
            message = f"找到 {len(result.cards)} 条岗位"
            if result.dropped_invalid_urls:
                message += f"（已忽略 {result.dropped_invalid_urls} 个不安全或无效链接）"
            return CollectOutcome("ok", message + note, result.cards)
        return CollectOutcome(
            "empty",
            "页面中没有解析到岗位链接（可能需要手动搜索、登录或站点改版）" + note,
        )

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True

            def _shutdown() -> None:
                self._reset_context()
                if self._pw is not None:
                    try:
                        self._pw.stop()
                    except Exception:
                        pass
                    self._pw = None

            try:
                self._executor.submit(_shutdown).result(timeout=10)
            except Exception:
                pass
            self._executor.shutdown(wait=False)
