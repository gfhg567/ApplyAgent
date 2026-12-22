"""Privacy-masked, in-memory-only live page screenshot capture for the task chat agent.

The screenshot never touches disk or the database. Form controls are temporarily blurred with
injected CSS (values are never read or exported) and restored immediately after capture.
Password/login pages are skipped entirely.
"""

from __future__ import annotations

import base64
from typing import Any

from playwright.sync_api import Error as PlaywrightError

MAX_SCREENSHOT_BYTES = 1_500_000

_MASK_STYLE_ID = "__aa_agent_shot_mask"
_PROBE_JS = r"""
() => {
  const visible = (el) => {
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 || rect.height > 0;
  };
  const password = Array.from(document.querySelectorAll('input[type="password"]')).some(visible);
  return {
    has_password: Boolean(password),
    visible_text: String((document.body && document.body.innerText) || '').slice(0, 20000),
  };
}
"""
_MASK_JS = r"""
(styleId) => {
  if (document.getElementById(styleId)) return true;
  const style = document.createElement('style');
  style.id = styleId;
  style.textContent = [
    'input, textarea, select, [contenteditable="true"] {',
    '  filter: blur(8px) !important;',
    '  -webkit-filter: blur(8px) !important;',
    '  background-color: #d4d4d8 !important;',
    '  color: transparent !important;',
    '}'
  ].join('\n');
  (document.head || document.documentElement).appendChild(style);
  return true;
}
"""
_UNMASK_JS = r"""
(styleId) => {
  const style = document.getElementById(styleId);
  if (style) style.remove();
}
"""


def capture_page_screenshot_in_browser(
    session: Any, *, redaction: Any | None = None
) -> dict[str, Any]:
    """Capture a viewport JPEG as base64 with form controls blurred; never persists bytes."""
    try:
        page = session.page
        probe = page.evaluate(_PROBE_JS)
        if isinstance(probe, dict) and probe.get("has_password"):
            return {"ok": False, "message": "登录/密码页面不提供截图，请在可见浏览器中查看"}
        if redaction is not None and isinstance(probe, dict):
            visible_text = str(probe.get("visible_text") or "")
            if redaction.find_leaks(visible_text):
                return {"ok": False, "message": "当前页面包含敏感信息，已跳过截图"}
        page.evaluate(_MASK_JS, _MASK_STYLE_ID)
        try:
            raw = page.screenshot(
                type="jpeg", quality=60, full_page=False, timeout=5000
            )
        finally:
            try:
                page.evaluate(_UNMASK_JS, _MASK_STYLE_ID)
            except Exception:
                pass
    except PlaywrightError:
        return {"ok": False, "message": "无法截取当前网页"}
    except Exception:
        return {"ok": False, "message": "无法截取当前网页"}
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        return {"ok": False, "message": "无法截取当前网页"}
    if len(raw) > MAX_SCREENSHOT_BYTES:
        return {"ok": False, "message": "当前网页截图过大，已跳过"}
    return {
        "ok": True,
        "mime": "image/jpeg",
        "bytes": len(raw),
        "base64": base64.b64encode(bytes(raw)).decode("ascii"),
    }
