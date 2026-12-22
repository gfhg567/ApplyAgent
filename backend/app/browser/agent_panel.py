"""Task-scoped AI agent side panel injected into every real-site browser tab.

Rendered inside a Shadow DOM so it never interferes with page CSS, page DOM extraction
or the form observer. All data comes from an explicit Playwright binding whose Python side
returns sanitized task activity and runs the configured AI chat model off the browser loop.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Callable

from playwright.sync_api import Error as PlaywrightError

from backend.app.domain.exceptions import ApplyAgentError

PANEL_BINDING_NAME = "__applyAgentPanelBridge"

_CODE_INPUT_RE = re.compile(
    r"(验证码|图形码|校验码|短信码|captcha|verification\s*code|verifycode|vcode|smscode|sms\s*code)",
    re.IGNORECASE,
)
_CONFIRM_BTN_RE = re.compile(
    r"^(登录|登录\s*/\s*注册|验证|验证码登录|确定|确认|继续|下一步|sign\s*in|verify|confirm|continue|next)$",
    re.IGNORECASE,
)
_SEND_CODE_BTN_RE = re.compile(
    r"(发送验证码|获取验证码|重新发送|重新获取|获取短信验证码|发送短信验证码|获取手机验证码|发送手机验证码|免费获取验证码|发送短信|发送动态码|获取动态码|获取校验码|发送校验码|获取邮箱验证码|发送邮箱验证码)",
    re.IGNORECASE,
)
_SEND_CODE_EXCLUDE_RE = re.compile(
    r"(登录|注册|提交|确认|确定|下一步|继续|login|sign\s*in|submit|confirm|register)",
    re.IGNORECASE,
)

# Shared JS helpers: only ever touch elements in the page's main document. Playwright's
# locators pierce open shadow roots, so without this filter the injected task panel's own
# "发送验证码"/"提交验证码" controls or verification-code input could be matched by mistake.
_PANEL_JS_HELPERS = r"""
  const inMainDocument = (el) => {
    if (!el || el.getRootNode() !== document) return false;
    if (el.closest && el.closest('#apply-agent-panel-root')) return false;
    return true;
  };
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const normText = (value) => String(value || '').replace(/\s+/g, ' ').trim();
"""

_FIND_CODE_INPUT_JS = (
    r"""
(codePattern) => {
  const RE = new RegExp(codePattern, 'i');
"""
    + _PANEL_JS_HELPERS
    + r"""
  const inputs = document.querySelectorAll(
    'input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=file])'
  );
  for (const el of Array.from(inputs)) {
    if (!inMainDocument(el) || !isVisible(el) || el.disabled) continue;
    const labels = el.labels && el.labels.length
      ? Array.from(el.labels).map(l => l.innerText || '').join(' ')
      : '';
    let parentText = '';
    const p = el.closest('.form-item, .form-item__content, .field, td, .ant-form-item');
    if (p) parentText = (p.innerText || '').slice(0, 120);
    const meta = [
      el.getAttribute('placeholder') || '',
      el.getAttribute('name') || '',
      el.getAttribute('id') || '',
      el.getAttribute('aria-label') || '',
      labels,
      parentText,
    ].join(' ');
    if (RE.test(meta)) {
      el.setAttribute('data-apply-agent-code-target', '1');
      return true;
    }
  }
  return false;
}
"""
)

_FIND_CONFIRM_BTN_JS = (
    r"""
() => {
  const CONFIRM_RE = /^(登录|登录\s*\/\s*注册|验证|验证码登录|确定|确认|继续|下一步|sign\s*in|verify|confirm|continue|next)$/i;
  const BAD_RE = /(发送|获取|重新|send|resend)/i;
"""
    + _PANEL_JS_HELPERS
    + r"""
  let best = null;
  const nodes = document.querySelectorAll(
    'button, input[type=submit], input[type=button], [role=button], a, span, div'
  );
  for (const el of Array.from(nodes)) {
    if (!inMainDocument(el)) continue;
    const tag = el.tagName.toLowerCase();
    const roleAttr = (el.getAttribute('role') || '').toLowerCase();
    let primary = (tag === 'button' || tag === 'input' || roleAttr === 'button')
      ? 0
      : (tag === 'a' ? 1 : 2);
    if (tag !== 'input') {
      const quickRaw = el.textContent || '';
      if (!quickRaw || quickRaw.length > 40) continue;
      const quick = quickRaw.replace(/\s+/g, ' ').trim();
      if (!quick || quick.length > 14) continue;
      if (BAD_RE.test(quick)) continue;
      if (!CONFIRM_RE.test(quick) && !(quick.length <= 8 && /(登录|验证|确定|确认)/.test(quick))) continue;
    }
    if (!isVisible(el)) continue;
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
    const style = window.getComputedStyle(el);
    if (style && style.pointerEvents === 'none') continue;
    const raw = tag === 'input'
      ? (el.value || el.getAttribute('value') || '')
      : (el.innerText || el.textContent || '');
    const text = normText(raw);
    if (!text || text.length > 14) continue;
    if (BAD_RE.test(text)) continue;
    if (!CONFIRM_RE.test(text) && !(text.length <= 8 && /(登录|验证|确定|确认)/.test(text))) continue;
    if (primary === 2) {
      const hasPointer = Boolean(style && style.cursor === 'pointer') || el.hasAttribute('onclick');
      if (!hasPointer) {
        // Mobile H5 login buttons (e.g. CMB / Vant) are styled <div>/<span> without cursor:pointer.
        if (!CONFIRM_RE.test(text)) continue;
        primary = 3;
      }
    }
    if (primary > 0) {
      const childSame = Array.from(el.children || []).some(
        child => normText(child.innerText || child.textContent || '') === text
      );
      if (childSame) continue;
    }
    if (!best || primary < best.primary || (primary === best.primary && text.length < best.len)) {
      best = { el, primary, len: text.length };
    }
  }
  if (!best) return false;
  best.el.setAttribute('data-apply-agent-confirm-target', '1');
  return true;
}
"""
)

_FIND_SEND_BTN_JS = (
    r"""
({ pattern, excludePattern }) => {
  const RE = new RegExp(pattern, 'i');
  const EX = new RegExp(excludePattern, 'i');
"""
    + _PANEL_JS_HELPERS
    + r"""
  const scored = [];
  const nodes = document.querySelectorAll(
    'button, a, [role=button], input[type=button], span, div, label, strong'
  );
  for (const el of Array.from(nodes)) {
    if (!inMainDocument(el)) continue;
    const tag = el.tagName.toLowerCase();
    const roleAttr = (el.getAttribute('role') || '').toLowerCase();
    const nativeClickable = tag === 'button' || tag === 'input' || tag === 'a' || roleAttr === 'button';
    if (tag !== 'input') {
      const quickRaw = el.textContent || '';
      if (!quickRaw || quickRaw.length > 120) continue;
      const quick = quickRaw.replace(/\s+/g, ' ').trim();
      if (!quick || quick.length > 40) continue;
      if (!RE.test(quick) || EX.test(quick)) continue;
    }
    if (!isVisible(el)) continue;
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
    const style = window.getComputedStyle(el);
    if (style && style.pointerEvents === 'none') continue;
    const raw = tag === 'input'
      ? (el.value || el.getAttribute('value') || '')
      : (el.innerText || el.textContent || '');
    const text = normText(raw);
    if (!text || text.length > 40) continue;
    if (!RE.test(text) || EX.test(text)) continue;
    let score = (tag === 'button' || tag === 'input' || roleAttr === 'button') ? 0 : (tag === 'a' ? 1 : 2);
    if (!nativeClickable) {
      const childSame = Array.from(el.children || []).some(
        child => normText(child.innerText || child.textContent || '') === text
      );
      if (childSame) continue;
      const hasPointer = Boolean(style && style.cursor === 'pointer') || el.hasAttribute('onclick');
      if (!hasPointer) {
        // Mobile H5 login pages (e.g. Vant/Vue) omit cursor:pointer on touch send-code spans/divs.
        score = 3;
      }
    }
    scored.push({ el, score, len: text.length });
  }
  scored.sort((a, b) => a.score - b.score || a.len - b.len);
  if (!scored.length) return false;
  scored[0].el.setAttribute('data-apply-agent-send-target', '1');
  return true;
}
"""
)

_PAGE_FEEDBACK_JS = (
    r"""
() => {
  const CAPTCHA_PHRASES = [
    '请在下图依次点击', '请拖动滑块', '拖动滑块完成拼图',
    '点击按钮开始验证', '请完成安全验证', '请完成上方验证', '请依次点击'
  ];
"""
    + _PANEL_JS_HELPERS
    + r"""
  let captcha = false;
  const phraseNodes = document.querySelectorAll('div, section, p, span, label, h1, h2, h3');
  for (const el of Array.from(phraseNodes)) {
    if (!inMainDocument(el)) continue;
    const rawText = el.textContent || '';
    if (!rawText || rawText.length > 80) continue;
    const text = rawText.replace(/\s+/g, ' ').trim();
    if (!text || text.length > 60) continue;
    if (!CAPTCHA_PHRASES.some((phrase) => text.includes(phrase))) continue;
    if (!isVisible(el)) continue;
    captcha = true;
    break;
  }
  let countdown = false;
  const sendNodes = document.querySelectorAll('button, a, span, [role=button], input[type=button]');
  for (const el of Array.from(sendNodes)) {
    if (!inMainDocument(el)) continue;
    const tag = el.tagName.toLowerCase();
    const rawText = tag === 'input' ? (el.value || '') : (el.textContent || '');
    if (!rawText || rawText.length > 80) continue;
    const text = rawText.replace(/\s+/g, ' ').trim();
    if (!text || text.length > 40) continue;
    const isSend = /(获取验证码|发送验证码|重新发送|重新获取|发送短信|获取动态码|获取邮箱验证码)/.test(text);
    const hasCountdown = /([（(]\s*\d+\s*[sS秒]?\s*[)）]|\d+\s*秒)/.test(text);
    if (!isSend || !hasCountdown) continue;
    if (!isVisible(el)) continue;
    countdown = true;
    break;
  }
  let pageError = '';
  const toastNodes = document.querySelectorAll('div, span, p, [role=alert]');
  for (const el of Array.from(toastNodes)) {
    if (!inMainDocument(el)) continue;
    const rawText = el.textContent || '';
    if (!rawText || rawText.length > 80) continue;
    const text = rawText.replace(/\s+/g, ' ').trim();
    if (!text || text.length > 60) continue;
    if (!text.includes('网络开小差了')) continue;
    if (!isVisible(el)) continue;
    pageError = text;
    break;
  }
  return { captcha, countdown, pageError };
}
"""
)


def _remove_marker(page: Any, attribute: str) -> None:
    try:
        page.evaluate(
            """(attr) => {
              document.querySelectorAll('[' + attr + ']').forEach(
                (node) => node.removeAttribute(attr)
              );
            }""",
            attribute,
        )
    except PlaywrightError:
        pass


def _click_marked(page: Any, attribute: str) -> bool:
    """Click a marked main-document element; falls back to DOM click if the panel overlays it."""
    marker = f'[{attribute}="1"]'
    clicked = False
    try:
        page.locator(marker).first.click(timeout=4000)
        clicked = True
    except PlaywrightError:
        try:
            clicked = bool(
                page.evaluate(
                    """(attr) => {
                      const el = document.querySelector('[' + attr + '="1"]');
                      if (!el) return false;
                      el.click();
                      return true;
                    }""",
                    attribute,
                )
            )
        except PlaywrightError:
            clicked = False
    finally:
        _remove_marker(page, attribute)
    return clicked


def apply_verification_code_in_page(session: Any, code: str) -> dict[str, Any]:
    """Fill a user-provided one-time verification code into the visible page and try to confirm.

    The code is transient: it is never stored, logged or sent to the AI model. Image/slider
    captchas still require manual completion in the visible browser.
    """
    cleaned = (code or "").strip()
    try:
        page = session.page
        found = bool(page.evaluate(_FIND_CODE_INPUT_JS, _CODE_INPUT_RE.pattern))
    except PlaywrightError:
        return {
            "ok": False,
            "submitted": False,
            "message": "无法读取页面输入框，请在可见网页中手动完成验证",
        }
    if not found:
        return {
            "ok": False,
            "submitted": False,
            "message": "未找到验证码输入框，请在可见网页中手动完成验证",
        }
    try:
        page.locator('[data-apply-agent-code-target="1"]').first.fill(cleaned, timeout=5000)
    except PlaywrightError:
        return {
            "ok": False,
            "submitted": False,
            "message": "验证码填入失败，请在可见网页中手动完成验证",
        }
    finally:
        _remove_marker(page, "data-apply-agent-code-target")

    clicked = False
    try:
        has_confirm = bool(page.evaluate(_FIND_CONFIRM_BTN_JS))
    except PlaywrightError:
        has_confirm = False
    if has_confirm:
        clicked = _click_marked(page, "data-apply-agent-confirm-target")
        if clicked:
            try:
                page.wait_for_timeout(1200)
                page.wait_for_load_state("networkidle", timeout=3000)
            except PlaywrightError:
                pass

    if clicked:
        return {"ok": True, "submitted": True, "message": "验证码已填写并提交验证"}
    return {
        "ok": True,
        "submitted": False,
        "message": "验证码已填入页面，请在网页中点击验证/登录按钮后点击「我已完成」",
    }


def send_verification_code_in_page(session: Any) -> dict[str, Any]:
    """Click the page's visible "send verification code" button for the user.

    Never reads SMS messages, phone numbers or codes, never stores anything, and never
    clicks login/verify/submit buttons. Image/slider captchas remain manual in the browser.
    """
    failure = {
        "ok": False,
        "sent": False,
        "message": "未找到发送验证码按钮，请在可见网页中点击发送验证码",
    }
    try:
        page = session.page
        found = bool(
            page.evaluate(
                _FIND_SEND_BTN_JS,
                {
                    "pattern": _SEND_CODE_BTN_RE.pattern,
                    "excludePattern": _SEND_CODE_EXCLUDE_RE.pattern,
                },
            )
        )
    except PlaywrightError:
        return {
            "ok": False,
            "sent": False,
            "message": "无法读取页面按钮，请在可见网页中手动点击发送验证码",
        }
    if not found:
        return failure
    if not _click_marked(page, "data-apply-agent-send-target"):
        return failure

    try:
        page.wait_for_timeout(900)
        page.wait_for_load_state("networkidle", timeout=2800)
        page.wait_for_timeout(500)
    except PlaywrightError:
        pass
    try:
        feedback = page.evaluate(_PAGE_FEEDBACK_JS) or {}
    except PlaywrightError:
        feedback = {}

    if bool(feedback.get("countdown")):
        return {
            "ok": True,
            "sent": True,
            "message": "验证码已发送，请查看手机短信或邮箱后输入",
        }
    if bool(feedback.get("captcha")):
        return {
            "ok": True,
            "sent": False,
            "captcha_required": True,
            "message": (
                "已点击发送验证码，页面弹出了安全验证（图形/滑块验证码）。"
                "请先在网页中由你本人完成验证，然后再点一次「发送验证码」"
            ),
        }
    page_error = str(feedback.get("pageError") or "").strip()[:40]
    if page_error:
        return {
            "ok": False,
            "sent": False,
            "message": (
                f"页面提示「{page_error}」：通常是安全验证未通过或验证码服务异常，"
                "请刷新页面后重试"
            ),
        }
    return {
        "ok": True,
        "sent": True,
        "message": "验证码已发送，请查看手机短信或邮箱后输入",
    }


class TaskPanelBridge:
    """Async Playwright binding callback for one task tab (poll state + chat + HITL actions)."""

    def __init__(
        self,
        *,
        task_id: str,
        poll_state: Callable[[str], dict[str, Any]],
        send_chat: Callable[[str, str | None], dict[str, Any]],
        handle_action: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self._task_id = task_id
        self._poll_state = poll_state
        self._send_chat = send_chat
        self._handle_action = handle_action

    async def __call__(self, source: Any, payload: Any) -> dict[str, Any]:
        _ = source
        action = payload.get("action") if isinstance(payload, dict) else None
        if action == "poll":
            try:
                state = await asyncio.to_thread(self._poll_state, self._task_id)
                return {"ok": True, "data": state}
            except Exception:
                return {"ok": False, "error": "读取任务状态失败"}
        if action == "chat":
            content = str(payload.get("content") or "").strip()[:4000]
            if not content:
                return {"ok": False, "error": "请输入要发送给 AI 的内容"}
            raw_conv = payload.get("conversation_id")
            conversation_id = raw_conv if isinstance(raw_conv, str) and raw_conv else None
            try:
                result = await asyncio.to_thread(self._send_chat, content, conversation_id)
                return {"ok": True, "data": result}
            except ApplyAgentError as exc:
                return {"ok": False, "error": exc.safe_message}
            except Exception:
                return {"ok": False, "error": "AI 暂时不可用，请稍后重试"}
        if action in ("continue_takeover", "answer", "submit_code", "send_code", "pause", "resume", "retry"):
            if self._handle_action is None:
                return {"ok": False, "error": "当前任务不支持该操作"}
            try:
                payload_dict = payload if isinstance(payload, dict) else {}
                result = await asyncio.to_thread(
                    self._handle_action, str(action), payload_dict
                )
                if isinstance(result, dict) and "ok" in result:
                    return result
                return {"ok": True, "data": result}
            except ApplyAgentError as exc:
                return {"ok": False, "error": exc.safe_message}
            except Exception:
                return {"ok": False, "error": "操作失败，请稍后重试"}
        return {"ok": False, "error": "不支持的操作"}


AGENT_PANEL_INIT_SCRIPT = r"""
(() => {
  if (!/^https?:$/i.test(window.location.protocol)) return;
  if (window.top !== window) return;
  if (document.getElementById('apply-agent-panel-root')) return;

  const bridge = () => (typeof window.__applyAgentPanelBridge === 'function'
    ? window.__applyAgentPanelBridge
    : null);

  const CSS = `
    :host { all: initial; }
    .wrap {
      font-family: 'Inter', 'Segoe UI', 'PingFang SC', 'Microsoft YaHei', system-ui, sans-serif;
      font-size: 12.5px; color: #18181b; line-height: 1.5;
      height: 100%; display: flex; flex-direction: column; background: #ffffff;
      border-left: 1px solid #e4e4e7; box-shadow: -6px 0 22px rgba(0,0,0,0.08);
    }
    .wrap.dock-left {
      border-left: none; border-right: 1px solid #e4e4e7; box-shadow: 6px 0 22px rgba(0,0,0,0.08);
    }
    .head { padding: 10px 12px 8px; border-bottom: 1px solid #e4e4e7; display: flex; flex-direction: column; gap: 4px; background: #fafafa; }
    .head-row { display: flex; align-items: center; gap: 8px; }
    .brand { width: 20px; height: 20px; border-radius: 6px; background: #18181b; color: #fff; display: grid; place-items: center; font-weight: 700; font-size: 11px; flex: none; }
    .title { font-weight: 650; font-size: 13px; flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .status { border-radius: 999px; padding: 1px 8px; font-size: 11px; background: #eff6ff; color: #2563eb; white-space: nowrap; }
    .status.warn { background: #fef3c7; color: #b45309; }
    .status.ok { background: #dcfce7; color: #15803d; }
    .status.err { background: #fee2e2; color: #b91c1c; }
    .sub { color: #71717a; font-size: 11.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .collapse-btn { border: 1px solid #e4e4e7; background: #fff; color: #52525b; border-radius: 6px; font-size: 11px; padding: 2px 7px; cursor: pointer; flex: none; }
    .collapse-btn:hover { border-color: #2563eb; color: #2563eb; }
    .pending { display: none; margin: 8px 10px 0; padding: 7px 9px; border-radius: 8px; background: #fffbeb; border: 1px solid #fde68a; color: #92400e; font-size: 11.5px; }
    .feed { flex: 1; min-height: 0; overflow-y: auto; padding: 10px 10px 12px; display: flex; flex-direction: column; gap: 7px; background: #fff; }
    .empty { color: #8e8e93; font-size: 12px; text-align: center; padding: 18px 8px; line-height: 1.7; }
    .step { display: flex; gap: 7px; align-items: flex-start; padding: 2px 1px; color: #52525b; font-size: 11.5px; }
    .dot { width: 6px; height: 6px; border-radius: 50%; background: #a1a1aa; margin-top: 6px; flex: none; }
    .dot.ok { background: #16a34a; }
    .dot.warn { background: #d97706; }
    .dot.err { background: #dc2626; }
    .dot.key { background: #2563eb; }
    .msg { display: flex; }
    .msg.user { justify-content: flex-end; }
    .bubble { max-width: 88%; padding: 7px 10px; border-radius: 10px; font-size: 12px; line-height: 1.6; white-space: pre-wrap; word-break: break-word; }
    .msg.assistant .bubble { background: #f4f4f5; color: #18181b; }
    .msg.user .bubble { background: #2563eb; color: #fff; }
    .md-code { font-family: ui-monospace, Consolas, monospace; font-size: 11px; background: rgba(24,24,27,0.08); padding: 0 4px; border-radius: 4px; word-break: break-all; }
    .md-quote { margin: 3px 0; padding: 3px 7px; border-left: 2.5px solid #2563eb; background: rgba(37,99,235,0.06); border-radius: 0 5px 5px 0; color: #3f3f46; }
    .md-h { font-weight: 650; margin: 2px 0; }
    .md-li { padding-left: 10px; position: relative; }
    .md-li::before { content: '•'; position: absolute; left: 1px; color: #71717a; }
    .composer { border-top: 1px solid #e4e4e7; padding: 8px 10px 9px; background: #fafafa; display: flex; flex-direction: column; gap: 6px; }
    .composer textarea { width: 100%; box-sizing: border-box; resize: none; border: 1px solid #d4d4d8; border-radius: 8px; padding: 7px 8px; font: inherit; font-size: 12px; outline: none; min-height: 42px; max-height: 92px; background: #fff; color: #18181b; }
    .composer textarea:focus { border-color: #2563eb; }
    .composer-row { display: flex; align-items: center; gap: 8px; }
    .hint { flex: 1; color: #8e8e93; font-size: 10.5px; line-height: 1.4; }
    .send { border: none; border-radius: 7px; background: #2563eb; color: #fff; font-size: 12px; padding: 5px 12px; cursor: pointer; flex: none; }
    .send:disabled { background: #bfdbfe; cursor: default; }
    .err { color: #b91c1c; font-size: 11px; }
    .toggle { display: none; position: absolute; inset: 0; align-items: center; justify-content: center; gap: 4px; cursor: pointer; background: #18181b; color: #fff; border: none; font: inherit; font-size: 11.5px; font-weight: 600; writing-mode: vertical-rl; letter-spacing: 2px; border-radius: 10px 0 0 10px; box-shadow: -3px 2px 12px rgba(0,0,0,0.18); }
    .wrap.dock-left .toggle { border-radius: 0 10px 10px 0; box-shadow: 3px 2px 12px rgba(0,0,0,0.18); }
    .toggle.alert { background: #d97706; }
    .toggle.ok { background: #15803d; }
    .toggle.err { background: #dc2626; }
    .meta-row { display: flex; align-items: center; gap: 6px; margin-top: 2px; }
    .pool-pill { font-size: 10.5px; color: #52525b; background: #f4f4f5; border-radius: 999px; padding: 1px 7px; white-space: nowrap; }
    .ctrl-btn { border: 1px solid #d4d4d8; background: #fff; color: #27272a; border-radius: 6px; font-size: 11px; padding: 1px 8px; cursor: pointer; }
    .ctrl-btn:hover { border-color: #2563eb; color: #2563eb; }
    .ctrl-btn:disabled { opacity: 0.5; cursor: default; }
    .banner { display: none; margin: 8px 10px 0; padding: 9px 10px; border-radius: 9px; font-size: 12px; line-height: 1.55; flex-direction: column; gap: 6px; flex: none; }
    .banner.review { display: flex; background: #f0fdf4; border: 1px solid #86efac; color: #166534; }
    .banner.failed { display: flex; background: #fef2f2; border: 1px solid #fca5a5; color: #991b1b; }
    .reqs { max-height: 46%; overflow-y: auto; padding: 8px 10px 2px; background: #fffbeb; border-top: 1px solid #fde68a; display: flex; flex-direction: column; gap: 8px; flex: none; }
    .reqs:empty { display: none; }
    .req-card { background: #fff; border: 1px solid #fcd34d; border-radius: 9px; padding: 9px 10px; display: flex; flex-direction: column; gap: 6px; box-shadow: 0 1px 3px rgba(0,0,0,0.04); }
    .req-title { font-weight: 650; font-size: 12px; color: #92400e; }
    .req-text { font-size: 12px; color: #3f3f46; line-height: 1.55; white-space: pre-wrap; word-break: break-word; }
    .req-input { width: 100%; box-sizing: border-box; border: 1px solid #d4d4d8; border-radius: 7px; padding: 6px 8px; font: inherit; font-size: 12px; background: #fff; color: #18181b; outline: none; resize: vertical; }
    .req-input:focus { border-color: #d97706; }
    .req-row { display: flex; align-items: center; gap: 6px; }
    .req-btn { border: none; border-radius: 7px; background: #d97706; color: #fff; font-size: 11.5px; padding: 5px 10px; cursor: pointer; flex: none; }
    .req-btn.secondary { background: #fff; color: #52525b; border: 1px solid #d4d4d8; }
    .req-btn:disabled { opacity: 0.6; cursor: default; }
    .req-check { display: inline-flex; align-items: center; gap: 4px; font-size: 11px; color: #71717a; flex: 1; cursor: pointer; }
    .req-hint { font-size: 10.5px; color: #a1a1aa; line-height: 1.4; }
    .req-err { color: #b91c1c; font-size: 11px; line-height: 1.4; }
    .req-err:empty { display: none; }
    .wrap.collapsed .head, .wrap.collapsed .banner, .wrap.collapsed .feed, .wrap.collapsed .composer, .wrap.collapsed .pending, .wrap.collapsed .reqs { display: none; }
    .wrap.collapsed .toggle { display: flex; }
  `;

  function ensureLayoutStyle() {
    let el = document.getElementById('apply-agent-page-layout-style');
    if (!el) {
      el = document.createElement('style');
      el.id = 'apply-agent-page-layout-style';
      (document.head || document.documentElement).appendChild(el);
    }
    return el;
  }

  function mount() {
    if (!bridge()) return;
    if (!document.documentElement) { setTimeout(mount, 60); return; }
    if (document.getElementById('apply-agent-panel-root')) return;
    const host = document.createElement('div');
    host.id = 'apply-agent-panel-root';
    host.setAttribute('data-apply-agent-panel', '1');
    const shadow = host.attachShadow({ mode: 'open' });
    try {
      const sheet = new CSSStyleSheet();
      sheet.replaceSync(CSS);
      shadow.adoptedStyleSheets = [sheet];
    } catch (e) {
      const style = document.createElement('style');
      style.textContent = CSS;
      shadow.appendChild(style);
    }

    const wrap = document.createElement('div');
    wrap.className = 'wrap';
    const toggle = document.createElement('button');
    toggle.className = 'toggle';
    toggle.type = 'button';
    toggle.textContent = '网申助手';
    wrap.appendChild(toggle);

    const head = document.createElement('div');
    head.className = 'head';
    const headRow = document.createElement('div');
    headRow.className = 'head-row';
    const brand = document.createElement('span');
    brand.className = 'brand';
    brand.textContent = 'A';
    const title = document.createElement('span');
    title.className = 'title';
    title.textContent = '网申助手 · AI 投递助手';
    const status = document.createElement('span');
    status.className = 'status';
    status.textContent = '连接中';
    const dockBtn = document.createElement('button');
    dockBtn.className = 'collapse-btn dock-btn';
    dockBtn.type = 'button';
    dockBtn.title = '切换侧边栏到左侧或右侧，避免遮挡页面按钮';
    dockBtn.textContent = '←靠左';
    const collapseBtn = document.createElement('button');
    collapseBtn.className = 'collapse-btn';
    collapseBtn.type = 'button';
    collapseBtn.textContent = '收起';
    headRow.append(brand, title, status, dockBtn, collapseBtn);
    const sub = document.createElement('div');
    sub.className = 'sub';
    sub.textContent = '正在读取任务状态…';
    const metaRow = document.createElement('div');
    metaRow.className = 'meta-row';
    const poolPill = document.createElement('span');
    poolPill.className = 'pool-pill';
    poolPill.textContent = '就绪';
    const ctrlBtn = document.createElement('button');
    ctrlBtn.className = 'ctrl-btn';
    ctrlBtn.type = 'button';
    ctrlBtn.style.display = 'none';
    metaRow.append(poolPill, ctrlBtn);
    head.append(headRow, sub, metaRow);

    const banner = document.createElement('div');
    banner.className = 'banner';

    const pending = document.createElement('div');
    pending.className = 'pending';

    const feed = document.createElement('div');
    feed.className = 'feed';
    const empty = document.createElement('div');
    empty.className = 'empty';
    empty.textContent = 'AI 正在准备执行投递，你可以在这里随时问它当前进度。';
    feed.appendChild(empty);

    const reqsBox = document.createElement('div');
    reqsBox.className = 'reqs';

    const composer = document.createElement('div');
    composer.className = 'composer';
    const textarea = document.createElement('textarea');
    textarea.placeholder = '直接和 AI 聊想法、口述经历或纠错（闲聊自动过滤，有效信息自动记住并填表）…';
    textarea.maxLength = 4000;
    const row = document.createElement('div');
    row.className = 'composer-row';
    const hint = document.createElement('span');
    hint.className = 'hint';
    hint.textContent = '登录/验证码/提交需你本人确认';
    const collapseBtnBottom = document.createElement('button');
    collapseBtnBottom.className = 'collapse-btn';
    collapseBtnBottom.type = 'button';
    collapseBtnBottom.title = '收起侧边栏以完整查看网页';
    collapseBtnBottom.textContent = '收起';
    const sendBtn = document.createElement('button');
    sendBtn.className = 'send';
    sendBtn.type = 'button';
    sendBtn.textContent = '发送';
    row.append(hint, collapseBtnBottom, sendBtn);
    const errLine = document.createElement('div');
    errLine.className = 'err';
    composer.append(textarea, row, errLine);

    wrap.append(head, banner, pending, feed, reqsBox, composer);
    shadow.appendChild(wrap);
    document.documentElement.appendChild(host);

    let collapsed = false;
    let side = 'right';
    try {
      collapsed = window.sessionStorage.getItem('applyAgentPanelCollapsed') === '1';
      if (window.sessionStorage.getItem('applyAgentPanelSide') === 'left') side = 'left';
    } catch (e) {}

    const computePanelWidth = () => {
      const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
      return Math.min(340, Math.max(280, Math.floor(vw * 0.34)));
    };

    const applyCollapsed = () => {
      const w = computePanelWidth();
      const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
      wrap.classList.toggle('collapsed', collapsed);
      wrap.classList.toggle('dock-left', side === 'left');
      dockBtn.textContent = side === 'left' ? '靠右→' : '←靠左';
      const edgeCss = side === 'left' ? 'left: 0; right: auto;' : 'right: 0; left: auto;';
      host.style.cssText = collapsed
        ? ('all: initial; position: fixed; top: 42%; ' + edgeCss + ' width: 34px; height: 104px; z-index: 2147483647; display: block;')
        : ('all: initial; position: fixed; top: 0; ' + edgeCss + ' width: ' + w + 'px; height: 100vh; z-index: 2147483647; display: block;');
      const layoutStyle = ensureLayoutStyle();
      if (!collapsed && vw >= 720) {
        const padProp = side === 'left' ? 'padding-left' : 'padding-right';
        layoutStyle.textContent =
          'html { box-sizing: border-box !important; ' + padProp + ': ' + w + 'px !important; }\n' +
          'body { max-width: 100% !important; box-sizing: border-box !important; }';
      } else {
        layoutStyle.textContent = '';
      }
    };
    applyCollapsed();
    window.addEventListener('resize', applyCollapsed);
    const collapseNow = () => {
      collapsed = true;
      try { window.sessionStorage.setItem('applyAgentPanelCollapsed', '1'); } catch (e) {}
      applyCollapsed();
    };
    collapseBtn.addEventListener('click', collapseNow);
    collapseBtnBottom.addEventListener('click', collapseNow);
    dockBtn.addEventListener('click', () => {
      side = side === 'left' ? 'right' : 'left';
      try { window.sessionStorage.setItem('applyAgentPanelSide', side); } catch (e) {}
      applyCollapsed();
    });
    toggle.addEventListener('click', () => {
      collapsed = false;
      try { window.sessionStorage.removeItem('applyAgentPanelCollapsed'); } catch (e) {}
      applyCollapsed();
      poll();
    });

    let state = { conversation_id: null, pending_requests: [], steps: [], messages: [], state_label: '', company: '', title: '', state: '', revision: 0, active_task_count: 0, max_concurrent_tasks: 0, pending_task_count: 0 };
    let pendingLocal = null;
    let lastSignature = '';
    let requestSig = '';
    let lastAttentionSig = '';
    let polling = false;
    let sending = false;
    const drafts = new Map();
    const reqErrors = new Map();
    const sendStates = new Map();
    const sendEls = new Map();

    function runQuickControl(action) {
      const fn = bridge();
      if (!fn) return;
      ctrlBtn.disabled = true;
      (async () => {
        try {
          await fn({ action });
          await poll();
        } finally {
          ctrlBtn.disabled = false;
        }
      })();
    }

    function setStatus() {
      const st = state.state || '';
      const reqs = Array.isArray(state.pending_requests) ? state.pending_requests : [];
      status.textContent = state.state_label || '处理中';
      status.className = 'status' + (st === 'waiting_human' || st === 'review' || st === 'verifying' ? ' warn'
        : st === 'succeeded' ? ' ok' : st === 'failed' ? ' err' : '');
      const parts = [state.company, state.title].filter(Boolean).join(' · ');
      sub.textContent = parts || '网申助手自动投递中';

      const maxC = Number(state.max_concurrent_tasks || 0);
      const actC = Number(state.active_task_count || 0);
      const pendC = Number(state.pending_task_count || 0);
      if (maxC > 0) {
        poolPill.textContent = pendC > 0 ? ('并行 ' + actC + '/' + maxC + ' · 排队 ' + pendC) : ('并行 ' + actC + '/' + maxC);
      }

      if (st === 'running' || st === 'queued') {
        ctrlBtn.style.display = 'inline-block';
        ctrlBtn.textContent = '暂停';
        ctrlBtn.onclick = () => runQuickControl('pause');
      } else if (st === 'paused') {
        ctrlBtn.style.display = 'inline-block';
        ctrlBtn.textContent = '继续';
        ctrlBtn.onclick = () => runQuickControl('resume');
      } else if (st === 'failed') {
        ctrlBtn.style.display = 'inline-block';
        ctrlBtn.textContent = '重试';
        ctrlBtn.onclick = () => runQuickControl('retry');
      } else {
        ctrlBtn.style.display = 'none';
      }

      toggle.className = 'toggle' + (reqs.length > 0 ? ' alert' : st === 'review' ? ' ok' : st === 'failed' ? ' err' : '');
      toggle.textContent = reqs.length > 0 ? '需你处理' : st === 'review' ? '待你提交' : st === 'failed' ? '投递异常' : '网申助手';

      banner.className = 'banner';
      banner.textContent = '';
      if (st === 'review') {
        const hasVisiblePassword = Array.from(document.querySelectorAll('input[type="password"]')).some((el) => {
          if (el.closest && el.closest('#apply-agent-panel-root')) return false;
          const st2 = window.getComputedStyle(el);
          const rc = el.getBoundingClientRect();
          return st2 && st2.display !== 'none' && st2.visibility !== 'hidden' && rc.width > 0 && rc.height > 0;
        });
        const onLoginRoute = /\/(login|signin|binduser|passport|sso|oauth)/i.test(window.location.href || '');
        if (hasVisiblePassword || onLoginRoute) {
          banner.className = 'banner failed';
          const txt = document.createElement('div');
          txt.textContent = '⚠️ 当前页面是登录/身份绑定页，表单尚未填写！请先确认该平台是否适用（如非本省/本校平台建议取消）；若需继续，请登录后在下方发消息让 AI 帮你填表。';
          banner.appendChild(txt);
        } else {
          banner.className = 'banner review';
          const txt = document.createElement('div');
          txt.textContent = '表单已自动填写完成！请在左侧页面核对内容无误后，由你本人手动点击页面上的「提交」按钮。';
          banner.appendChild(txt);
        }
      } else if (st === 'failed') {
        banner.className = 'banner failed';
        const txt = document.createElement('div');
        txt.textContent = '当前投递遇到问题' + (state.error_code ? '（' + state.error_code + '）' : '') + '，可以点击重试或在下方询问 AI。';
        const retryB = document.createElement('button');
        retryB.type = 'button';
        retryB.className = 'req-btn';
        retryB.textContent = '重新尝试';
        retryB.style.alignSelf = 'flex-start';
        retryB.onclick = () => runQuickControl('retry');
        banner.append(txt, retryB);
      }

      const attnSig = (reqs.length > 0 ? 'req:' + reqs.map((r) => r.request_id).join(',') : '')
        || (st === 'review' || st === 'failed' ? 'st:' + st + ':' + (state.error_code || '') : '');
      if (attnSig && attnSig !== lastAttentionSig) {
        lastAttentionSig = attnSig;
        if (collapsed) {
          collapsed = false;
          try { window.sessionStorage.removeItem('applyAgentPanelCollapsed'); } catch (e) {}
          applyCollapsed();
        }
      }
    }

    function submitRequest(action, payload, card) {
      const fn = bridge();
      if (!fn) return;
      const buttons = card.querySelectorAll('button');
      buttons.forEach((b) => { b.disabled = true; });
      const err = card.querySelector('.req-err');
      if (err) err.textContent = '';
      (async () => {
        try {
          const res = await fn(Object.assign({ action: action }, payload || {}));
          if (res && res.ok) {
            if (payload && payload.request_id) {
              drafts.delete(payload.request_id);
              reqErrors.delete(payload.request_id);
            }
            requestSig = '';
            await poll();
          } else {
            const msg = (res && res.error) || '操作失败，请稍后重试';
            if (payload && payload.request_id) reqErrors.set(payload.request_id, msg);
            if (err) err.textContent = msg;
            buttons.forEach((b) => { b.disabled = false; });
          }
        } catch (e) {
          const msg = '操作失败，请稍后重试';
          if (payload && payload.request_id) reqErrors.set(payload.request_id, msg);
          if (err) err.textContent = msg;
          buttons.forEach((b) => { b.disabled = false; });
        }
      })();
    }

    function applySendState(rid) {
      const entry = sendEls.get(rid);
      if (!entry) return;
      const st = sendStates.get(rid);
      if (!st || st.sending) {
        entry.btn.disabled = Boolean(st && st.sending);
        entry.btn.textContent = (st && st.sending) ? '发送中…' : '发送验证码';
        entry.hint.textContent = '';
        return;
      }
      if (!st.sent) {
        entry.btn.disabled = false;
        entry.btn.textContent = '发送验证码';
        entry.hint.textContent = '';
        return;
      }
      const remain = Math.ceil((st.deadline - Date.now()) / 1000);
      if (remain > 0) {
        entry.btn.disabled = true;
        entry.btn.textContent = '重新发送 (' + remain + 's)';
      } else {
        entry.btn.disabled = false;
        entry.btn.textContent = '重新发送';
      }
      entry.hint.textContent = '验证码已发送，请查看手机短信或邮箱';
    }

    async function sendCode(rid, card, btn) {
      const fn = bridge();
      if (!fn) return;
      const st = sendStates.get(rid) || { sent: false, deadline: 0 };
      if (st.sending) return;
      st.sending = true;
      sendStates.set(rid, st);
      applySendState(rid);
      const err = card.querySelector('.req-err');
      if (err) err.textContent = '';
      try {
        const res = await fn({ action: 'send_code', request_id: rid, expected_revision: state.revision });
        st.sending = false;
        if (res && res.ok) {
          st.sent = true;
          st.deadline = Date.now() + 60000;
          sendStates.set(rid, st);
          reqErrors.delete(rid);
          if (err) err.textContent = '';
          applySendState(rid);
        } else {
          const msg = (res && res.error) || '发送验证码失败，请稍后在网页中手动点击发送验证码';
          reqErrors.set(rid, msg);
          if (err) err.textContent = msg;
          applySendState(rid);
        }
      } catch (e) {
        st.sending = false;
        const msg = '发送验证码失败，请稍后在网页中手动点击发送验证码';
        reqErrors.set(rid, msg);
        if (err) err.textContent = msg;
        applySendState(rid);
      }
    }

    function renderPending() {
      pending.style.display = 'none';
      pending.textContent = '';
      const reqs = Array.isArray(state.pending_requests) ? state.pending_requests : [];
      const sig = JSON.stringify(reqs.map((r) => [r.request_id, r.kind, r.interaction, r.field_label, r.question, r.suggested_answer, r.sms_controls || null]));
      const ids = new Set(reqs.map((r) => r.request_id));
      Array.from(drafts.keys()).forEach((k) => { if (!ids.has(k)) drafts.delete(k); });
      Array.from(reqErrors.keys()).forEach((k) => { if (!ids.has(k)) reqErrors.delete(k); });
      Array.from(sendStates.keys()).forEach((k) => { if (!ids.has(k)) sendStates.delete(k); });
      if (sig === requestSig) return;
      requestSig = sig;
      sendEls.clear();
      reqsBox.textContent = '';
      reqs.forEach((req) => {
        const rid = req.request_id;
        const card = document.createElement('div');
        card.className = 'req-card';
        card.dataset.requestId = rid;
        const title = document.createElement('div');
        title.className = 'req-title';
        const interaction = req.interaction || ((req.kind === 'login' || req.kind === 'captcha') ? 'manual' : 'text');
        const isTakeover = req.kind === 'login' || req.kind === 'captcha' || interaction === 'manual';
        const isBatch = typeof req.field_key === 'string' && (req.field_key.startsWith('page_batch:') || req.field_key.startsWith('section_batch:'));
        if (req.kind === 'login') title.textContent = '需要你完成登录';
        else if (req.kind === 'captcha') title.textContent = interaction === 'sms_code' ? '需要短信验证码' : '需要完成安全验证';
        else if (isTakeover) title.textContent = req.field_label ? ('需手动处理：' + req.field_label) : '请在网页中手动处理';
        else if (isBatch) title.textContent = '需要你补充信息（支持一段话打包回复）';
        else title.textContent = '需要你补充信息';
        const text = document.createElement('div');
        text.className = 'req-text';
        text.textContent = req.question || req.field_label || req.field_key || '';
        card.append(title, text);

        if (isTakeover) {
          if (interaction === 'sms_code') {
            const input = document.createElement('input');
            input.className = 'req-input';
            input.type = 'text';
            input.inputMode = 'numeric';
            input.maxLength = 8;
            input.placeholder = '输入手机收到的短信验证码';
            const saved = drafts.get(rid);
            input.value = saved && saved.value ? saved.value : '';
            input.addEventListener('input', () => {
              drafts.set(rid, Object.assign({}, drafts.get(rid) || {}, { value: input.value }));
            });
            const row = document.createElement('div');
            row.className = 'req-row';
            const btnCode = document.createElement('button');
            btnCode.type = 'button';
            btnCode.className = 'req-btn';
            btnCode.textContent = '提交验证码';
            btnCode.addEventListener('click', () => {
              const value = input.value.trim();
              if (!value) {
                const errEl = card.querySelector('.req-err');
                if (errEl) errEl.textContent = '请输入验证码';
                return;
              }
              submitRequest('submit_code', { request_id: rid, code: value }, card);
            });
            const btnDone = document.createElement('button');
            btnDone.type = 'button';
            btnDone.className = 'req-btn secondary';
            btnDone.textContent = '我已完成';
            btnDone.addEventListener('click', () => {
              submitRequest('continue_takeover', {}, card);
            });
            row.append(btnCode, btnDone);
            const hint = document.createElement('div');
            hint.className = 'req-hint';
            hint.textContent = '验证码仅用于本次页面填写，不会保存到记忆或日志；若点击后弹出图形/滑块验证，可点右上角「收起」暂时收起面板以完整操作，完成后再输入短信验证码';
            card.append(input, row, hint);
            if (req.sms_controls && req.sms_controls.can_send) {
              const sendRow = document.createElement('div');
              sendRow.className = 'req-row';
              const btnSend = document.createElement('button');
              btnSend.type = 'button';
              btnSend.className = 'req-btn secondary req-send-btn';
              btnSend.textContent = '发送验证码';
              const sendHint = document.createElement('div');
              sendHint.className = 'req-hint req-send-hint';
              sendEls.set(rid, { btn: btnSend, hint: sendHint });
              btnSend.addEventListener('click', () => { sendCode(rid, card, btnSend); });
              sendRow.append(btnSend);
              card.append(sendRow, sendHint);
              applySendState(rid);
            }
          } else {
            const row = document.createElement('div');
            row.className = 'req-row';
            const btnDone = document.createElement('button');
            btnDone.type = 'button';
            btnDone.className = 'req-btn';
            btnDone.textContent = '我已完成';
            btnDone.addEventListener('click', () => {
              submitRequest('continue_takeover', {}, card);
            });
            row.append(btnDone);
            const hint = document.createElement('div');
            hint.className = 'req-hint';
            hint.textContent = (req.kind === 'login' || req.kind === 'captcha')
              ? '请在可见网页中完成登录或安全验证后点击'
              : '请在可见网页中按提示完成后点击';
            card.append(row, hint);
          }
        } else {
          const input = document.createElement('textarea');
          input.className = 'req-input';
          input.rows = isBatch ? 4 : 2;
          input.maxLength = 4000;
          input.placeholder = isBatch ? '用一段话打包回复上面几项即可，没有某段经历写「无」，Ctrl+Enter 提交' : '输入你的回答（Ctrl+Enter 快速提交）';
          const saved = drafts.get(rid);
          input.value = saved && typeof saved.value === 'string' ? saved.value : (req.suggested_answer || '');
          if (!saved && input.value) drafts.set(rid, { value: input.value, only: false });
          input.addEventListener('input', () => {
            drafts.set(rid, Object.assign({}, drafts.get(rid) || {}, { value: input.value }));
          });
          const row = document.createElement('div');
          row.className = 'req-row';
          const checkLabel = document.createElement('label');
          checkLabel.className = 'req-check';
          const cb = document.createElement('input');
          cb.type = 'checkbox';
          cb.checked = Boolean(drafts.get(rid) && drafts.get(rid).only);
          cb.addEventListener('change', () => {
            drafts.set(rid, Object.assign({}, drafts.get(rid) || {}, { value: input.value, only: cb.checked }));
          });
          const span = document.createElement('span');
          span.textContent = '仅本次不记住';
          checkLabel.append(cb, span);
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'req-btn';
          btn.textContent = '提交回答';
          btn.addEventListener('click', () => {
            const value = input.value.trim();
            if (!value) {
              const errEl = card.querySelector('.req-err');
              if (errEl) errEl.textContent = '请输入回答内容';
              return;
            }
            submitRequest('answer', {
              request_id: rid,
              answer: value,
              remember_scope: cb.checked ? 'task_only' : 'profile',
            }, card);
          });
          if (isBatch) {
            checkLabel.style.display = 'none';
          }
          input.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) {
              ev.preventDefault();
              btn.click();
            }
          });
          row.append(checkLabel, btn);
          card.append(input, row);
        }
        const err = document.createElement('div');
        err.className = 'req-err';
        err.textContent = reqErrors.get(rid) || '';
        card.append(err);
        reqsBox.appendChild(card);
      });
    }

    function appendInlineMd(parent, str) {
      const re = /(\*\*[^*\n]+?\*\*|`[^`\n]+?`)/g;
      let last = 0;
      let m;
      while ((m = re.exec(str)) !== null) {
        if (m.index > last) parent.appendChild(document.createTextNode(str.slice(last, m.index)));
        const tok = m[0];
        if (tok.startsWith('**')) {
          const b = document.createElement('strong');
          b.textContent = tok.slice(2, -2);
          parent.appendChild(b);
        } else {
          const c = document.createElement('code');
          c.className = 'md-code';
          c.textContent = tok.slice(1, -1);
          parent.appendChild(c);
        }
        last = m.index + tok.length;
      }
      if (last < str.length) parent.appendChild(document.createTextNode(str.slice(last)));
    }

    function renderAssistantMd(bubble, text) {
      bubble.style.whiteSpace = 'normal';
      const lines = String(text || '').replace(/\r\n/g, '\n').split('\n');
      lines.forEach((rawLine, idx) => {
        const t = rawLine.trim();
        if (!t) {
          if (idx > 0 && idx < lines.length - 1) {
            const sp = document.createElement('div');
            sp.style.height = '4px';
            bubble.appendChild(sp);
          }
          return;
        }
        const row = document.createElement('div');
        if (/^#{1,4}\s+/.test(t)) {
          row.className = 'md-h';
          appendInlineMd(row, t.replace(/^#{1,4}\s+/, ''));
        } else if (t.startsWith('>')) {
          row.className = 'md-quote';
          appendInlineMd(row, t.replace(/^>\s?/, ''));
        } else if (/^[-*•]\s+/.test(t)) {
          row.className = 'md-li';
          appendInlineMd(row, t.replace(/^[-*•]\s+/, ''));
        } else {
          appendInlineMd(row, t);
        }
        bubble.appendChild(row);
      });
    }

    function renderFeed(forceScroll) {
      const items = [];
      (state.steps || []).forEach((s) => items.push({ key: 's:' + s.id, at: s.at || '', kind: 'step', tone: s.tone || '', text: s.text || '' }));
      (state.messages || []).forEach((m) => items.push({ key: 'm:' + m.id, at: m.created_at || '', kind: m.role, text: m.content || '' }));
      if (pendingLocal) items.push({ key: 'local', at: pendingLocal.at, kind: 'user', text: pendingLocal.text });
      items.sort((a, b) => String(a.at).localeCompare(String(b.at)));
      const slice = items.slice(-100);
      const sig = JSON.stringify(slice.map((i) => [i.key, i.kind, i.tone, i.text]));
      if (!forceScroll && sig === lastSignature) return;
      lastSignature = sig;
      const nearBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 80;
      feed.textContent = '';
      if (!slice.length) {
        const e = document.createElement('div');
        e.className = 'empty';
        e.textContent = 'AI 正在准备执行投递，你可以在这里随时问它当前进度。';
        feed.appendChild(e);
        return;
      }
      slice.forEach((item) => {
        if (item.kind === 'step') {
          const rowEl = document.createElement('div');
          rowEl.className = 'step';
          const dot = document.createElement('span');
          dot.className = 'dot' + (item.tone ? ' ' + item.tone : '');
          const txt = document.createElement('span');
          txt.textContent = item.text;
          rowEl.append(dot, txt);
          feed.appendChild(rowEl);
        } else {
          const msg = document.createElement('div');
          msg.className = 'msg ' + (item.kind === 'user' ? 'user' : 'assistant');
          const bubble = document.createElement('div');
          bubble.className = 'bubble';
          if (item.kind === 'user') {
            bubble.textContent = item.text;
          } else {
            renderAssistantMd(bubble, item.text);
          }
          msg.appendChild(bubble);
          feed.appendChild(msg);
        }
      });
      if (nearBottom || forceScroll) feed.scrollTop = feed.scrollHeight;
    }

    async function poll() {
      const fn = bridge();
      if (!fn || polling || sending) return;
      polling = true;
      try {
        const res = await fn({ action: 'poll' });
        if (res && res.ok && res.data) {
          state = res.data;
          setStatus();
          renderPending();
          renderFeed(false);
        } else {
          status.textContent = '连接中断';
        }
      } catch (e) {
        status.textContent = '连接中断';
      } finally {
        polling = false;
      }
    }

    async function send() {
      const text = textarea.value.trim();
      const fn = bridge();
      if (!text || sending || !fn) return;
      sending = true;
      errLine.textContent = '';
      pendingLocal = { at: new Date().toISOString(), text };
      textarea.value = '';
      sendBtn.disabled = true;
      sendBtn.textContent = '发送中…';
      renderFeed(true);
      try {
        const res = await fn({ action: 'chat', content: text, conversation_id: state.conversation_id || null });
        if (res && res.ok && res.data) {
          const data = res.data || {};
          if (data.conversation && data.conversation.id) state.conversation_id = data.conversation.id;
          if (data.user_message) state.messages = (state.messages || []).concat([data.user_message]);
          if (data.assistant_message) state.messages = (state.messages || []).concat([data.assistant_message]);
          pendingLocal = null;
          renderFeed(true);
          poll();
        } else {
          pendingLocal = null;
          errLine.textContent = (res && res.error) || 'AI 暂时不可用，请稍后重试';
          if (!textarea.value) textarea.value = text;
          renderFeed(true);
        }
      } catch (e) {
        pendingLocal = null;
        errLine.textContent = 'AI 暂时不可用，请稍后重试';
        if (!textarea.value) textarea.value = text;
        renderFeed(true);
      } finally {
        sending = false;
        sendBtn.disabled = false;
        sendBtn.textContent = '发送';
      }
    }

    sendBtn.addEventListener('click', () => { send(); });
    textarea.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        send();
      }
    });

    poll();
    window.setInterval(poll, 1500);
    window.setInterval(() => {
      Array.from(sendStates.keys()).forEach((rid) => applySendState(rid));
    }, 500);
  }

  // Self-heal if an SPA framework replaces documentElement children during route transitions.
  window.setInterval(() => {
    if (!document.getElementById('apply-agent-panel-root') && document.documentElement) {
      mount();
    }
  }, 2000);

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mount, { once: true });
  } else {
    mount();
  }
})();
"""
