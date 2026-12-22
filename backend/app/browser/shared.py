"""Shared visible browser host + thread-safe sync page facade (Step 2 Plan B).

One headed/ephemeral Chromium instance is owned by a dedicated asyncio event-loop
thread. Each task gets its own tab (Playwright ``Page``) in the shared context, so
a persistent browser profile is opened by exactly one Chromium process while
multiple tasks run concurrently. Task runners stay synchronous and talk to their
page through :class:`PlaywrightSyncProxy`, which marshals every Playwright call
onto the loop thread and blocks the caller until it completes.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import threading
from contextlib import contextmanager
from typing import Any, Iterator
from urllib.parse import urljoin

from playwright.async_api import (
    Error as PlaywrightError,
    Page as AsyncPage,
    Route as AsyncRoute,
    Response as AsyncResponse,
    async_playwright,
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


def _is_playwright_object(value: Any) -> bool:
    module = type(value).__module__ or ""
    return module.startswith("playwright.")


class _BrowserLoopBridge:
    """Runs coroutines on the browser loop and wraps returned Playwright objects."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._pending_lock = threading.Lock()
        self._pending: set[concurrent.futures.Future[Any]] = set()

    def run(self, awaitable: Any) -> Any:
        try:
            future = asyncio.run_coroutine_threadsafe(awaitable, self._loop)
        except RuntimeError as exc:
            close = getattr(awaitable, "close", None)
            if callable(close):
                close()
            raise BrowserSessionError("Shared browser event loop is not running") from exc
        with self._pending_lock:
            self._pending.add(future)
        try:
            result = future.result()
        except concurrent.futures.CancelledError as exc:
            raise BrowserSessionError("Browser operation was cancelled") from exc
        finally:
            with self._pending_lock:
                self._pending.discard(future)
        return self.wrap(result)

    def cancel_pending(self, reason: str) -> None:
        with self._pending_lock:
            pending = list(self._pending)
            self._pending.clear()
        for future in pending:
            if not future.done():
                try:
                    future.cancel()
                except Exception:
                    pass
            if not future.done():
                try:
                    future.set_exception(BrowserSessionError(reason))
                except Exception:
                    pass

    def wrap(self, value: Any) -> Any:
        if _is_playwright_object(value):
            return PlaywrightSyncProxy(value, self)
        if isinstance(value, list):
            return [self.wrap(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.wrap(item) for item in value)
        return value


def unwrap_sync_proxy(value: Any) -> Any:
    """Return the underlying async Playwright object for identity comparisons."""
    if isinstance(value, PlaywrightSyncProxy):
        return object.__getattribute__(value, "_target")
    return value


class PlaywrightSyncProxy:
    """Synchronous proxy forwarding attribute access/calls to an async Playwright object."""

    __slots__ = ("_target", "_bridge")

    def __init__(self, target: Any, bridge: _BrowserLoopBridge) -> None:
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_bridge", bridge)

    def __getattr__(self, name: str) -> Any:
        target = object.__getattribute__(self, "_target")
        bridge = object.__getattribute__(self, "_bridge")
        attr = getattr(target, name)
        if callable(attr):
            if inspect.iscoroutinefunction(attr):
                def _call(*args: Any, **kwargs: Any) -> Any:
                    return bridge.run(attr(*args, **kwargs))

                _call.__name__ = name
                return _call

            def _sync_call(*args: Any, **kwargs: Any) -> Any:
                return bridge.wrap(attr(*args, **kwargs))

            _sync_call.__name__ = name
            return _sync_call
        return bridge.wrap(attr)

    def __repr__(self) -> str:
        target = object.__getattribute__(self, "_target")
        return f"<PlaywrightSyncProxy {type(target).__name__}>"


def _unwrap_page(page: Any) -> AsyncPage:
    if isinstance(page, PlaywrightSyncProxy):
        return object.__getattribute__(page, "_target")
    return page


class SharedBrowserHost:
    """Owns the single Chromium browser/context shared by all task tabs."""

    def __init__(self, *, config: AppConfig | None = None) -> None:
        self._config = config or AppConfig()
        self._lock = threading.RLock()
        self._ready = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._bridge: _BrowserLoopBridge | None = None

        # Strictly accessed only on the browser event-loop thread.
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._initial_pages: list[Any] = []
        self._lifecycle_lock: asyncio.Lock | None = None

    # --- Loop thread lifecycle ---

    def _loop_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._lifecycle_lock = asyncio.Lock()
        self._bridge = _BrowserLoopBridge(loop)
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            try:
                pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()

    def _ensure_loop(self) -> _BrowserLoopBridge:
        with self._lock:
            if self._loop is not None and self._thread is not None and self._thread.is_alive():
                assert self._bridge is not None
                return self._bridge
            self._ready.clear()
            self._bridge = None
            self._thread = threading.Thread(
                target=self._loop_main,
                name="applyagent-browser-loop",
                daemon=True,
            )
            self._thread.start()
        if not self._ready.wait(timeout=10.0) or self._bridge is None:
            raise BrowserSessionError("Failed to start shared browser event loop")
        return self._bridge

    def _launch_args(self) -> list[str]:
        args: list[str] = list(BROWSER_STEALTH_ARGS)
        if not self._config.headless:
            args.extend(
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
                # Keep loopback direct while preserving system proxy/network for real sites & captchas.
                args.append("--proxy-bypass-list=<-loopback>")
            else:
                args.extend(["--no-proxy-server", "--proxy-bypass-list=<-loopback>"])
        return args

    def _on_context_closed(self, *_args: Any) -> None:
        self._context = None
        self._browser = None
        self._initial_pages = []

    async def _launch_context_async(self, channel_kwargs: dict[str, str]) -> None:
        assert self._pw is not None
        profile_name = self._config.persistent_browser_profile
        viewport_kwargs: dict[str, Any] = {"no_viewport": True} if not self._config.headless else {}
        if profile_name is not None:
            profile_dir = ensure_profile_dir(self._config, profile_name)
            clear_profile_crash_flag(profile_dir)
            self._context = await self._pw.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                headless=self._config.headless,
                slow_mo=self._config.slow_mo_ms,
                args=self._launch_args(),
                accept_downloads=False,
                ignore_https_errors=False,
                **viewport_kwargs,
                **channel_kwargs,
            )
            self._browser = None
            # Reuse Chromium's initial blank tab for the first task instead of closing it
            # (closing the last page of a persistent context would tear down the browser).
            self._initial_pages = list(self._context.pages)
        else:
            self._browser = await self._pw.chromium.launch(
                headless=self._config.headless,
                slow_mo=self._config.slow_mo_ms,
                args=self._launch_args(),
                **channel_kwargs,
            )
            self._context = await self._browser.new_context(
                accept_downloads=False,
                ignore_https_errors=False,
                **viewport_kwargs,
            )
            self._initial_pages = []
        self._context.on("close", self._on_context_closed)
        await self._context.add_init_script(SUBMIT_GUARD_INIT_SCRIPT)

    async def _ensure_context_async(self) -> None:
        if self._context is not None:
            try:
                _ = self._context.pages
                return
            except Exception:
                await self._shutdown_context_async()
        if self._pw is None:
            self._pw = await async_playwright().start()
        channel_kwargs = browser_channel_kwargs(self._config)
        try:
            await self._launch_context_async(channel_kwargs)
        except Exception:
            await self._shutdown_context_async()
            fallback = system_browser_channel() if not channel_kwargs else None
            if fallback:
                await self._launch_context_async({"channel": fallback})
            else:
                raise

    async def _create_page_async(self, session: SharedBrowserSession) -> AsyncPage:
        await self._ensure_context_async()
        assert self._context is not None
        page: AsyncPage | None = None
        while self._initial_pages and page is None:
            candidate = self._initial_pages.pop(0)
            try:
                if not candidate.is_closed():
                    page = candidate
            except Exception:
                page = None
        if page is None:
            try:
                page = await self._context.new_page()
            except PlaywrightError:
                # User may have closed the shared browser window manually; relaunch once.
                await self._shutdown_context_async()
                await self._ensure_context_async()
                assert self._context is not None
                if self._initial_pages:
                    candidate = self._initial_pages.pop(0)
                    if not candidate.is_closed():
                        page = candidate
                if page is None:
                    page = await self._context.new_page()
        await session._attach_page_async(page)
        return page

    async def _shutdown_context_async(self) -> None:
        context = self._context
        browser = self._browser
        self._context = None
        self._browser = None
        self._initial_pages = []
        if context is not None:
            try:
                await context.close()
            except Exception:
                pass
        if browser is not None:
            try:
                await browser.close()
            except Exception:
                pass

    async def _shutdown_all_async(self) -> None:
        lock = self._lifecycle_lock
        if lock is None:
            await self._shutdown_context_async()
        else:
            async with lock:
                if self._context is not None:
                    try:
                        pages = list(self._context.pages)
                    except Exception:
                        pages = []
                    for page in pages:
                        try:
                            if not page.is_closed():
                                await page.close()
                        except Exception:
                            pass
                await self._shutdown_context_async()
        if self._pw is not None:
            pw = self._pw
            self._pw = None
            try:
                await pw.stop()
            except Exception:
                pass

    async def _close_page_async(self, page: AsyncPage) -> None:
        lock = self._lifecycle_lock
        if lock is None:
            return
        async with lock:
            try:
                if not page.is_closed():
                    await page.close()
            except Exception:
                pass
            if self._context is not None:
                try:
                    remaining = [p for p in self._context.pages if not p.is_closed()]
                except Exception:
                    remaining = []
                if not remaining:
                    await self._shutdown_context_async()

    # --- Thread-safe public API ---

    def open_page(self, session: SharedBrowserSession) -> PlaywrightSyncProxy:
        bridge = self._ensure_loop()
        try:
            return bridge.run(self._open_page_serialized(session))
        except BrowserSessionError:
            raise
        except Exception as exc:
            if not browser_launch_available(self._config):
                raise BrowserSessionError(
                    "未找到可用的本地浏览器：请先安装 Microsoft Edge 或 Google Chrome 后重试"
                ) from exc
            first_line = str(exc).splitlines()[0].strip()[:180] if str(exc) else ""
            detail = f"{type(exc).__name__}: {first_line}" if first_line else type(exc).__name__
            raise BrowserSessionError(
                f"Failed to start shared browser page: {detail}"
            ) from exc

    async def _open_page_serialized(self, session: SharedBrowserSession) -> AsyncPage:
        lock = self._lifecycle_lock
        if lock is None:
            return await self._create_page_async(session)
        async with lock:
            return await self._create_page_async(session)

    async def _close_page_serialized(self, page: AsyncPage) -> None:
        await self._close_page_async(page)

    def close_page(self, page_or_proxy: Any) -> None:
        with self._lock:
            loop = self._loop
            thread = self._thread
            bridge = self._bridge
        if loop is None or thread is None or not thread.is_alive() or bridge is None:
            return
        try:
            bridge.run(self._close_page_serialized(_unwrap_page(page_or_proxy)))
        except Exception:
            pass

    async def api_request_get(self, url: str, *, max_redirects: int = 0) -> Any:
        """Resolve an authorized redirect hop with the shared context's request API."""
        if self._context is None:
            raise PlaywrightError("Shared browser context is not active")
        return await self._context.request.get(url, max_redirects=max_redirects)

    def close(self) -> None:
        with self._lock:
            loop = self._loop
            thread = self._thread
            bridge = self._bridge
        if loop is not None and thread is not None and thread.is_alive():
            try:
                future = asyncio.run_coroutine_threadsafe(self._shutdown_all_async(), loop)
                future.result(timeout=10.0)
            except Exception:
                pass
            try:
                loop.call_soon_threadsafe(loop.stop)
            except Exception:
                pass
            thread.join(timeout=5.0)
            if bridge is not None:
                bridge.cancel_pending("Shared browser has been closed")
        with self._lock:
            self._loop = None
            self._thread = None
            self._bridge = None
            self._pw = None
            self._browser = None
            self._context = None
            self._initial_pages = []
            self._lifecycle_lock = None


class SharedBrowserSession:
    """Per-task page facade with the same surface as ``BrowserSession``."""

    def __init__(
        self,
        *,
        policy: PolicyGateway,
        config: AppConfig | None = None,
        host: SharedBrowserHost | None = None,
        panel_bridge: Any | None = None,
    ) -> None:
        self._policy = policy
        self._config = config or AppConfig()
        self._owns_host = host is None
        self._host = host or SharedBrowserHost(config=self._config)
        self._panel_bridge = panel_bridge
        self._page_proxy: PlaywrightSyncProxy | None = None
        self._blocked_urls: list[str] = []
        self._last_document_status: int | None = None
        self._human_input_armed: bool = False

    @property
    def is_open(self) -> bool:
        page = self._page_proxy
        if page is None:
            return False
        try:
            return not page.is_closed()
        except Exception:
            return False

    @property
    def profile_name(self) -> str | None:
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

    @property
    def page(self) -> Any:
        if not self.is_open or self._page_proxy is None:
            raise BrowserSessionError("Browser session is not active")
        return self._page_proxy

    def start(self) -> Any:
        if self.is_open:
            return self.page
        self._page_proxy = self._host.open_page(self)
        return self._page_proxy

    def close(self) -> None:
        page = self._page_proxy
        self._page_proxy = None
        if page is not None:
            self._host.close_page(page)
        if self._owns_host:
            self._host.close()

    def set_human_input_armed(self, armed: bool) -> None:
        self._human_input_armed = bool(armed)
        page = self._page_proxy
        if page is None or not self.is_open:
            return
        try:
            page.evaluate(
                "(armed) => { window.__applyAgentHumanInput = Boolean(armed); }", armed
            )
        except PlaywrightError:
            pass

    def bring_to_front(self) -> None:
        page = self._page_proxy
        if page is None or not self.is_open:
            return
        try:
            page.bring_to_front()
        except PlaywrightError:
            pass

    def pump_events(self, timeout_ms: int = 1) -> None:
        """No-op: the shared browser loop services route/response events continuously."""
        _ = timeout_ms

    @contextmanager
    def arm_submission(self) -> Iterator[None]:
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

    # --- Async handlers executed on the shared browser loop thread ---

    async def _attach_page_async(self, page: AsyncPage) -> None:
        await page.route("**/*", self._route_guard_async)
        page.on("response", self._on_response_guard)
        page.on("popup", self._on_popup_async)
        page.set_default_timeout(self._config.browser_timeout_ms)
        page.set_default_navigation_timeout(self._config.navigation_timeout_ms)
        if self._panel_bridge is not None:
            from backend.app.browser.agent_panel import AGENT_PANEL_INIT_SCRIPT, PANEL_BINDING_NAME

            await page.expose_binding(PANEL_BINDING_NAME, self._panel_bridge)
            await page.add_init_script(AGENT_PANEL_INIT_SCRIPT)

    async def _on_popup_async(self, popup: AsyncPage) -> None:
        if self._human_input_armed:
            # Allow user-triggered OAuth/third-party login popups while parked in human takeover.
            return
        try:
            await popup.close()
        except PlaywrightError:
            pass

    def _on_response_guard(self, response: AsyncResponse) -> None:
        """Inspect responses for 5xx status and unauthorized 3xx Location headers."""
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

    async def _route_guard_async(self, route: AsyncRoute) -> None:
        url = route.request.url
        if url in ("about:blank",) or url.startswith(("data:", "blob:")):
            await route.continue_()
            return
        try:
            self._policy.authorize_subresource_url(url)
        except PolicyDeniedError:
            self._blocked_urls.append(strip_url_query(url))
            await route.abort("blockedbyclient")
            return

        # In user-authorized real-site mode, public HTTPS origins are already permitted (only
        # private/loopback hosts are blocked above). Let Chromium's native network stack handle
        # public document/iframe/fetch/xhr traffic directly so cross-origin captcha SDKs
        # (ByteDance/Feishu/GeeTest/Tencent), CORS preflights, and SameSite cookies never stall.
        if self._policy.allow_public_network:
            await route.continue_()
            return

        request = route.request
        content_type = (request.headers.get("content-type") or "").lower()
        if request.method == "POST" and "multipart/form-data" in content_type:
            await route.continue_()
            return

        if request.is_navigation_request() or request.resource_type in (
            "document",
            "fetch",
            "xhr",
        ):
            try:
                resp = await route.fetch(max_redirects=0)
            except PlaywrightError:
                try:
                    await route.abort("timedout")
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
                        await route.abort("blockedbyclient")
                        return
                    if request.resource_type in ("fetch", "xhr"):
                        current_url = target_url
                        for _ in range(5):
                            try:
                                resp = await self._host.api_request_get(
                                    current_url, max_redirects=0
                                )
                            except PlaywrightError:
                                await route.abort("timedout")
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
                                    await route.abort("blockedbyclient")
                                    return
                            else:
                                break
            await route.fulfill(response=resp)
            return

        await route.continue_()

    def __enter__(self) -> SharedBrowserSession:
        self.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()
