"""Managed Playwright browser session with strict origin & proxy guardrails (S01-03)."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator
from urllib.parse import urljoin

from playwright.sync_api import (
    Browser,
    BrowserContext,
    Error as PlaywrightError,
    Page,
    Playwright,
    Route,
    sync_playwright,
)

from backend.app.browser.channel import (
    BROWSER_STEALTH_ARGS,
    browser_channel_kwargs,
    browser_launch_available,
    system_browser_channel,
)
from backend.app.browser.guards import SUBMIT_GUARD_INIT_SCRIPT, strip_url_query
from backend.app.browser.profiles import clear_profile_crash_flag, ensure_profile_dir
from backend.app.config import AppConfig
from backend.app.domain.exceptions import BrowserSessionError, PolicyDeniedError
from backend.app.policy.gateway import PolicyGateway


class BrowserSession:
    """Lifecycle-managed Chromium session restricted to policy-authorized origins."""

    def __init__(
        self,
        *,
        policy: PolicyGateway,
        config: AppConfig | None = None,
    ) -> None:
        self._policy = policy
        self._config = config or AppConfig()
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._blocked_urls: list[str] = []
        self._last_document_status: int | None = None

    @property
    def is_open(self) -> bool:
        return self._page is not None and not self._page.is_closed()

    @property
    def profile_name(self) -> str | None:
        """Configured isolated profile name, or None for an ephemeral context."""
        return self._config.persistent_browser_profile

    @property
    def blocked_urls(self) -> list[str]:
        return list(self._blocked_urls)

    @property
    def last_document_status(self) -> int | None:
        return self._last_document_status

    def clear_blocked_urls(self) -> None:
        self._blocked_urls.clear()
        self._last_document_status = None

    def _on_response_guard(self, response: Any) -> None:
        """Inspect responses for 5xx status and unauthorized 3xx Location headers (including multipart POSTs)."""
        try:
            req = response.request
            if req.is_navigation_request():
                self._last_document_status = int(response.status)
            if response.status in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                if location:
                    target_url = urljoin(response.url, location)
                    try:
                        self._policy.authorize_subresource_url(target_url)
                    except PolicyDeniedError:
                        stripped = strip_url_query(target_url)
                        if stripped not in self._blocked_urls:
                            self._blocked_urls.append(stripped)
        except Exception:
            pass

    @property
    def page(self) -> Page:
        if self._page is None or self._page.is_closed():
            raise BrowserSessionError("Browser session is not active")
        return self._page

    def _route_guard(self, route: Route) -> None:
        url = route.request.url
        # Allow internal blank page initialization only
        if url in ("about:blank",) or url.startswith(("data:", "blob:")):
            route.continue_()
            return
        try:
            self._policy.authorize_subresource_url(url)
        except PolicyDeniedError:
            self._blocked_urls.append(strip_url_query(url))
            route.abort("blockedbyclient")
            return

        if self._policy.allow_public_network:
            route.continue_()
            return

        # Chromium CDP route.fetch() cannot serialize file-backed multipart FormData bodies;
        # for already-authorized multipart POSTs, use route.continue_() to preserve binary uploads.
        content_type = (route.request.headers.get("content-type") or "").lower()
        if route.request.method == "POST" and "multipart/form-data" in content_type:
            route.continue_()
            return

        # Intercept navigation AND fetch/xhr responses with max_redirects=0 so Chromium
        # cannot silently follow a server-side 3xx redirect to an unauthorized origin.
        if route.request.is_navigation_request() or route.request.resource_type in (
            "document",
            "fetch",
            "xhr",
        ):
            try:
                resp = route.fetch(max_redirects=0)
            except PlaywrightError:
                try:
                    route.abort("timedout")
                except PlaywrightError:
                    pass
                return

            if resp.status in (301, 302, 303, 307, 308):
                location = resp.headers.get("location")
                if location:
                    target_url = urljoin(url, location)
                    try:
                        self._policy.authorize_subresource_url(target_url)
                    except PolicyDeniedError:
                        self._blocked_urls.append(strip_url_query(target_url))
                        route.abort("blockedbyclient")
                        return
                    # For fetch/xhr, Chromium does not always follow fulfilled 3xx;
                    # resolve authorized GET redirect hops safely inside the guard.
                    if route.request.resource_type in ("fetch", "xhr"):
                        current_url = target_url
                        for _ in range(5):
                            try:
                                resp = self._context.request.get(  # type: ignore[union-attr]
                                    current_url, max_redirects=0
                                )
                            except PlaywrightError:
                                route.abort("timedout")
                                return
                            if resp.status in (301, 302, 303, 307, 308):
                                next_loc = resp.headers.get("location")
                                if not next_loc:
                                    break
                                current_url = urljoin(current_url, next_loc)
                                try:
                                    self._policy.authorize_subresource_url(current_url)
                                except PolicyDeniedError:
                                    self._blocked_urls.append(strip_url_query(current_url))
                                    route.abort("blockedbyclient")
                                    return
                            else:
                                break
            route.fulfill(response=resp)
            return

        route.continue_()

    def set_human_input_armed(self, armed: bool) -> None:
        """Allow/disallow native page submission while a human completes login/captcha takeover.

        Only armed while the task is parked in waiting_human(login/captcha); automation never
        runs in that state and disarms before resuming.
        """
        if self._page is None or self._page.is_closed():
            return
        try:
            self._page.evaluate(
                "(armed) => { window.__applyAgentHumanInput = Boolean(armed); }", armed
            )
        except PlaywrightError:
            pass

    def bring_to_front(self) -> None:
        """Ask the OS window to focus the visible browser page (headless is a no-op)."""
        if self._page is None or self._page.is_closed():
            return
        try:
            self._page.bring_to_front()
        except PlaywrightError:
            pass

    def pump_events(self, timeout_ms: int = 1) -> None:
        """Pump Playwright sync events so pending route-guard callbacks run while the user interacts.

        Playwright's sync API only dispatches network/route events during API calls; without this
        idle pump a human takeover page would stall on fetch/navigation while the worker waits.
        """
        if self._page is None or self._page.is_closed():
            return
        try:
            self._page.wait_for_timeout(max(1, timeout_ms))
        except PlaywrightError:
            pass

    @contextmanager
    def arm_submission(self) -> Iterator[None]:
        """Explicitly arm browser-level form submission; ONLY used by SubmitController."""
        page = self.page
        page.evaluate("() => { window.__applyAgentSubmitArmed = true; }")
        try:
            yield
        finally:
            try:
                if not page.is_closed():
                    page.evaluate("() => { window.__applyAgentSubmitArmed = false; }")
            except PlaywrightError:
                pass

    def start(self) -> Page:
        if self.is_open:
            return self.page

        launch_args: list[str] = list(BROWSER_STEALTH_ARGS)
        if not self._config.headless:
            launch_args.extend(
                [
                    "--window-size=1440,920",
                    "--hide-crash-restore-bubble",
                    "--disable-session-crashed-bubble",
                    "--no-first-run",
                    "--no-default-browser-check",
                ]
            )
        if self._config.bypass_proxy_for_loopback:
            if self._config.real_site_pilot:
                launch_args.append("--proxy-bypass-list=<-loopback>")
            else:
                # Prevent Windows HTTP_PROXY from hijacking localhost Mock ATS traffic
                launch_args.extend(["--no-proxy-server", "--proxy-bypass-list=<-loopback>"])

        try:
            self._pw = sync_playwright().start()
            channel_kwargs = browser_channel_kwargs(self._config)
            profile_name = self._config.persistent_browser_profile
            viewport_kwargs: dict[str, Any] = {"no_viewport": True} if not self._config.headless else {}

            def _launch_with(ch_kwargs: dict[str, str]) -> None:
                assert self._pw is not None
                if profile_name is not None:
                    profile_dir = ensure_profile_dir(self._config, profile_name)
                    clear_profile_crash_flag(profile_dir)
                    self._context = self._pw.chromium.launch_persistent_context(
                        user_data_dir=str(profile_dir),
                        headless=self._config.headless,
                        slow_mo=self._config.slow_mo_ms,
                        args=launch_args,
                        accept_downloads=False,
                        ignore_https_errors=False,
                        **viewport_kwargs,
                        **ch_kwargs,
                    )
                    self._browser = None
                else:
                    self._browser = self._pw.chromium.launch(
                        headless=self._config.headless,
                        slow_mo=self._config.slow_mo_ms,
                        args=launch_args,
                        **ch_kwargs,
                    )
                    self._context = self._browser.new_context(
                        accept_downloads=False,
                        ignore_https_errors=False,
                        **viewport_kwargs,
                    )

            try:
                _launch_with(channel_kwargs)
            except Exception:
                fallback = system_browser_channel() if not channel_kwargs else None
                if not fallback:
                    raise
                _launch_with({"channel": fallback})
            assert self._context is not None
            self._context.add_init_script(SUBMIT_GUARD_INIT_SCRIPT)
            self._context.route("**/*", self._route_guard)
            self._page = (
                self._context.pages[0]
                if profile_name is not None and self._context.pages
                else self._context.new_page()
            )
            self._page.on("response", self._on_response_guard)
            self._page.set_default_timeout(self._config.browser_timeout_ms)
            self._page.set_default_navigation_timeout(self._config.navigation_timeout_ms)
            # Disallow unexpected popup windows
            self._page.on("popup", lambda popup: popup.close())
            return self._page
        except Exception as exc:
            self.close()
            if not browser_launch_available(self._config):
                raise BrowserSessionError(
                    "未找到可用的本地浏览器：请先安装 Microsoft Edge 或 Google Chrome 后重试"
                ) from exc
            raise BrowserSessionError(
                f"Failed to start browser session: {type(exc).__name__}"
            ) from exc

    def close(self) -> None:
        """Idempotently clean up page, context, browser, and Playwright driver."""
        errors: list[Exception] = []
        for obj, method in (
            (self._page, "close"),
            (self._context, "close"),
            (self._browser, "close"),
            (self._pw, "stop"),
        ):
            if obj is not None:
                try:
                    getattr(obj, method)()
                except Exception as exc:
                    errors.append(exc)
        self._page = None
        self._context = None
        self._browser = None
        self._pw = None
        _ = errors

    def __enter__(self) -> BrowserSession:
        self.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()
