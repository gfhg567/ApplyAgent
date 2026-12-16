"""Managed Playwright browser session with strict origin & proxy guardrails (S01-03)."""

from __future__ import annotations

from typing import Any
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

    @property
    def is_open(self) -> bool:
        return self._page is not None and not self._page.is_closed()

    @property
    def blocked_urls(self) -> list[str]:
        return list(self._blocked_urls)

    def clear_blocked_urls(self) -> None:
        self._blocked_urls.clear()

    @property
    def page(self) -> Page:
        if self._page is None or self._page.is_closed():
            raise BrowserSessionError("Browser session is not active")
        return self._page

    def _route_guard(self, route: Route) -> None:
        url = route.request.url
        # Allow internal blank page initialization only
        if url in ("about:blank",):
            route.continue_()
            return
        try:
            self._policy.authorize_url(url)
        except PolicyDeniedError:
            self._blocked_urls.append(url)
            route.abort("blockedbyclient")
            return

        # Intercept navigation responses with max_redirects=0 so Chromium cannot
        # silently follow a server-side 3xx redirect to an unauthorized origin.
        if route.request.is_navigation_request():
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
                        self._policy.authorize_url(target_url)
                    except PolicyDeniedError:
                        self._blocked_urls.append(target_url)
                        route.abort("blockedbyclient")
                        return
            route.fulfill(response=resp)
            return

        route.continue_()

    def start(self) -> Page:
        if self.is_open:
            return self.page

        launch_args: list[str] = []
        if self._config.bypass_proxy_for_loopback:
            # Prevent Windows HTTP_PROXY from hijacking localhost Mock ATS traffic
            launch_args.extend(["--no-proxy-server", "--proxy-bypass-list=<-loopback>"])

        try:
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(
                headless=self._config.headless,
                args=launch_args,
            )
            self._context = self._browser.new_context(
                accept_downloads=False,
                ignore_https_errors=False,
            )
            self._context.route("**/*", self._route_guard)
            self._page = self._context.new_page()
            self._page.set_default_timeout(self._config.browser_timeout_ms)
            self._page.set_default_navigation_timeout(self._config.navigation_timeout_ms)
            # Disallow unexpected popup windows
            self._page.on("popup", lambda popup: popup.close())
            return self._page
        except Exception as exc:
            self.close()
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
