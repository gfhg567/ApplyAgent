"""Read-only live page summary and scrolling helpers for the task chat agent.

These helpers only read visible page text/control metadata or scroll the viewport. They never
fill inputs, click buttons, read password values or access the injected side-panel Shadow DOM.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError

from backend.app.browser.shared import unwrap_sync_proxy
from backend.app.policy.gateway import canonical_origin

_READ_PAGE_JS = r"""
() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 || rect.height > 0;
  };
  const labelOf = (el) => {
    const aria = el.getAttribute('aria-label');
    if (aria && aria.trim()) return aria.trim();
    if (el.labels && el.labels.length) {
      const labelText = Array.from(el.labels).map((item) => item.innerText || '').join(' ');
      if (labelText.trim()) return labelText.trim();
    }
    const formItem = el.closest && el.closest('.form-item, .form-item__content, .ant-form-item, .field, tr, li');
    if (formItem) {
      const itemText = clean(formItem.innerText);
      if (itemText) return itemText.slice(0, 100);
    }
    if (el.tagName === 'BUTTON' || el.tagName === 'A') {
      return clean(el.innerText || el.textContent);
    }
    return clean(el.getAttribute('placeholder') || el.getAttribute('name') || el.id || '');
  };

  const controls = [];
  const seen = new Set();
  // Prioritise form fields, then buttons, then links so navigation links don't crowd out fields.
  const selectorGroups = [
    'input, textarea, select',
    'button, [role="button"], [role="combobox"]',
    'a[href]',
  ];
  for (const selector of selectorGroups) {
    for (const el of Array.from(document.querySelectorAll(selector))) {
      if (seen.has(el) || !isVisible(el)) continue;
      seen.add(el);
      const tag = el.tagName.toLowerCase();
      const type = (el.getAttribute('type') || '').toLowerCase();
      if (tag === 'input' && (type === 'hidden' || type === 'password')) continue;
      let options = [];
      if (tag === 'select') {
        options = Array.from(el.options || [])
          .slice(0, 12)
          .map((opt) => clean(opt.text || opt.value))
          .filter(Boolean);
      }
      const explicitRole = el.getAttribute('role') || '';
      const role = explicitRole
        || (tag === 'select' ? 'combobox' : null)
        || (tag === 'textarea' ? 'textbox' : null)
        || (tag === 'button' ? 'button' : null)
        || (tag === 'a' ? 'link' : 'textbox');
      const required = Boolean(
        el.required
        || el.getAttribute('aria-required') === 'true'
        || (el.closest && el.closest('.form-item__required, .form-item .form-item__required'))
      );
      controls.push({
        tag,
        type: type || null,
        role,
        label: clean(labelOf(el)).slice(0, 100),
        required,
        disabled: Boolean(el.disabled),
        filled: (tag === 'input' || tag === 'textarea') ? Boolean((el.value || '').trim()) : null,
        options,
      });
      if (controls.length >= 60) break;
    }
    if (controls.length >= 60) break;
  }

  const rawText = document.body ? (document.body.innerText || '') : '';
  let originPath = '';
  try {
    originPath = window.location.origin + window.location.pathname;
  } catch (err) {
    originPath = String(window.location.href || '').split('?')[0];
  }
  return {
    url_path: originPath,
    title: clean(document.title).slice(0, 120),
    visible_text: clean(rawText).slice(0, 3000),
    truncated: clean(rawText).length > 3000,
    controls,
    has_password_input: Boolean(document.querySelector('input[type="password"]')),
    scroll_y: Math.round(window.scrollY || 0),
    scroll_height: Math.max(
      document.documentElement ? document.documentElement.scrollHeight : 0,
      document.body ? document.body.scrollHeight : 0
    ),
    viewport_height: window.innerHeight || 0,
  };
}
"""

_SCROLL_PAGE_JS = r"""
(direction) => {
  const before = Math.round(window.scrollY || 0);
  const viewport = window.innerHeight || 600;
  const delta = Math.max(360, Math.round(viewport * 0.85)) * (direction === 'up' ? -1 : 1);
  window.scrollBy(0, delta);
  const after = Math.round(window.scrollY || 0);
  return {
    moved: after !== before,
    scroll_y: after,
    scroll_height: Math.max(
      document.documentElement ? document.documentElement.scrollHeight : 0,
      document.body ? document.body.scrollHeight : 0
    ),
    viewport_height: viewport,
  };
}
"""


def _normalize_summary(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    raw_controls = raw.get("controls") if isinstance(raw.get("controls"), list) else []
    controls: list[dict[str, Any]] = []
    for item in raw_controls[:60]:
        if not isinstance(item, dict):
            continue
        options = [
            str(option)[:60]
            for option in (item.get("options") if isinstance(item.get("options"), list) else [])[:12]
            if str(option).strip()
        ]
        controls.append(
            {
                "tag": str(item.get("tag") or "")[:16],
                "type": str(item.get("type") or "")[:24] or None,
                "role": str(item.get("role") or "")[:24],
                "label": str(item.get("label") or "")[:100],
                "required": bool(item.get("required")),
                "disabled": bool(item.get("disabled")),
                "filled": item.get("filled") if isinstance(item.get("filled"), bool) else None,
                "options": options,
            }
        )
    return {
        "available": True,
        "url_path": str(raw.get("url_path") or "")[:300],
        "title": str(raw.get("title") or "")[:120],
        "visible_text": str(raw.get("visible_text") or "")[:3000],
        "truncated": bool(raw.get("truncated")),
        "controls": controls,
        "has_password_input": bool(raw.get("has_password_input")),
        "scroll_y": int(raw.get("scroll_y") or 0),
        "scroll_height": int(raw.get("scroll_height") or 0),
        "viewport_height": int(raw.get("viewport_height") or 0),
    }


def read_page_summary_in_browser(session: Any) -> dict[str, Any]:
    """Return a sanitization-ready summary of the visible live page (incl. same-origin frames)."""
    try:
        page = session.page
        raw = page.evaluate(_READ_PAGE_JS)
    except PlaywrightError:
        return {"available": False, "message": "无法读取当前浏览器页面"}
    summary = _normalize_summary(raw)
    if summary is None:
        return {"available": False, "message": "无法读取当前浏览器页面"}

    # Merge same-origin iframe text/controls (cross-origin frames are never inspected).
    try:
        frames = list(getattr(page, "frames", []) or [])
    except Exception:
        frames = []
    main_frame = getattr(page, "main_frame", None)
    main_target = unwrap_sync_proxy(main_frame) if main_frame is not None else None
    try:
        top_origin = canonical_origin(str(summary.get("url_path") or ""))
    except Exception:
        top_origin = ""
    texts = [summary["visible_text"]] if summary["visible_text"] else []
    controls = list(summary["controls"])
    for frame in frames:
        if main_target is not None and unwrap_sync_proxy(frame) is main_target:
            continue
        try:
            frame_url = str(frame.url or "")
        except Exception:
            continue
        if frame_url and not frame_url.startswith("about:blank"):
            try:
                parsed = urlsplit(frame_url)
                if parsed.scheme not in ("http", "https"):
                    continue
                if not top_origin or canonical_origin(frame_url) != top_origin:
                    continue
            except Exception:
                continue
        try:
            frame_summary = _normalize_summary(frame.evaluate(_READ_PAGE_JS))
        except Exception:
            continue
        if frame_summary is None:
            continue
        if frame_summary["visible_text"]:
            texts.append(frame_summary["visible_text"])
        for item in frame_summary["controls"]:
            if len(controls) >= 60:
                break
            controls.append(item)
        summary["has_password_input"] = bool(
            summary["has_password_input"] or frame_summary["has_password_input"]
        )
        if not summary["title"] and frame_summary["title"]:
            summary["title"] = frame_summary["title"]
    merged_text = "\n".join(item for item in texts if item)
    summary["visible_text"] = merged_text[:3000]
    summary["truncated"] = bool(summary["truncated"] or len(merged_text) > 3000)
    summary["controls"] = controls[:60]
    return summary


def scroll_page_in_browser(session: Any, *, direction: str = "down") -> dict[str, Any]:
    """Scroll the visible viewport one step without clicking or filling anything."""
    normalized = "up" if direction == "up" else "down"
    try:
        raw = session.page.evaluate(_SCROLL_PAGE_JS, normalized)
    except PlaywrightError:
        return {"ok": False, "message": "滚动当前页面失败"}
    if not isinstance(raw, dict):
        return {"ok": False, "message": "滚动当前页面失败"}
    return {
        "ok": True,
        "direction": normalized,
        "moved": bool(raw.get("moved")),
        "scroll_y": int(raw.get("scroll_y") or 0),
        "scroll_height": int(raw.get("scroll_height") or 0),
        "viewport_height": int(raw.get("viewport_height") or 0),
    }
