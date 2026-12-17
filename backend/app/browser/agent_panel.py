"""Task-scoped AI agent side panel injected into every real-site browser tab.

Rendered inside a Shadow DOM so it never interferes with page CSS, page DOM extraction
or the form observer. All data comes from an explicit Playwright binding whose Python side
returns sanitized task activity and runs the configured AI chat model off the browser loop.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from backend.app.domain.exceptions import ApplyAgentError

PANEL_BINDING_NAME = "__applyAgentPanelBridge"


class TaskPanelBridge:
    """Async Playwright binding callback for one task tab (poll state + send chat)."""

    def __init__(
        self,
        *,
        task_id: str,
        poll_state: Callable[[str], dict[str, Any]],
        send_chat: Callable[[str, str | None], dict[str, Any]],
    ) -> None:
        self._task_id = task_id
        self._poll_state = poll_state
        self._send_chat = send_chat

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
    .composer { border-top: 1px solid #e4e4e7; padding: 8px 10px 9px; background: #fafafa; display: flex; flex-direction: column; gap: 6px; }
    .composer textarea { width: 100%; box-sizing: border-box; resize: none; border: 1px solid #d4d4d8; border-radius: 8px; padding: 7px 8px; font: inherit; font-size: 12px; outline: none; min-height: 42px; max-height: 92px; background: #fff; color: #18181b; }
    .composer textarea:focus { border-color: #2563eb; }
    .composer-row { display: flex; align-items: center; gap: 8px; }
    .hint { flex: 1; color: #8e8e93; font-size: 10.5px; line-height: 1.4; }
    .send { border: none; border-radius: 7px; background: #2563eb; color: #fff; font-size: 12px; padding: 5px 12px; cursor: pointer; flex: none; }
    .send:disabled { background: #bfdbfe; cursor: default; }
    .err { color: #b91c1c; font-size: 11px; }
    .toggle { display: none; position: absolute; inset: 0; align-items: center; justify-content: center; cursor: pointer; background: #18181b; color: #fff; border: none; font: inherit; font-size: 11px; writing-mode: vertical-rl; letter-spacing: 2px; border-radius: 10px 0 0 10px; }
    .wrap.collapsed .head, .wrap.collapsed .feed, .wrap.collapsed .composer, .wrap.collapsed .pending { display: none; }
    .wrap.collapsed .toggle { display: flex; }
  `;

  function mount() {
    if (!bridge()) return;
    if (!document.documentElement) { setTimeout(mount, 60); return; }
    if (document.getElementById('apply-agent-panel-root')) return;
    const host = document.createElement('div');
    host.id = 'apply-agent-panel-root';
    host.setAttribute('data-apply-agent-panel', '1');
    const expandedStyle = 'all: initial; position: fixed; top: 0; right: 0; width: 360px; height: 100vh; z-index: 2147483647; display: block;';
    const collapsedStyle = 'all: initial; position: fixed; top: 140px; right: 0; width: 34px; height: 92px; z-index: 2147483647; display: block;';
    host.style.cssText = expandedStyle;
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
    toggle.textContent = 'AI 助手';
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
    title.textContent = 'AI 投递助手';
    const status = document.createElement('span');
    status.className = 'status';
    status.textContent = '连接中';
    const collapseBtn = document.createElement('button');
    collapseBtn.className = 'collapse-btn';
    collapseBtn.type = 'button';
    collapseBtn.textContent = '收起';
    headRow.append(brand, title, status, collapseBtn);
    const sub = document.createElement('div');
    sub.className = 'sub';
    sub.textContent = '正在读取任务状态…';
    head.append(headRow, sub);

    const pending = document.createElement('div');
    pending.className = 'pending';

    const feed = document.createElement('div');
    feed.className = 'feed';
    const empty = document.createElement('div');
    empty.className = 'empty';
    empty.textContent = 'AI 正在准备执行投递，你可以在这里随时问它当前进度。';
    feed.appendChild(empty);

    const composer = document.createElement('div');
    composer.className = 'composer';
    const textarea = document.createElement('textarea');
    textarea.placeholder = '问问 AI 现在在做什么，或输入你的要求…';
    textarea.maxLength = 4000;
    const row = document.createElement('div');
    row.className = 'composer-row';
    const hint = document.createElement('span');
    hint.className = 'hint';
    hint.textContent = '登录/验证码/提交需你本人确认';
    const sendBtn = document.createElement('button');
    sendBtn.className = 'send';
    sendBtn.type = 'button';
    sendBtn.textContent = '发送';
    row.append(hint, sendBtn);
    const errLine = document.createElement('div');
    errLine.className = 'err';
    composer.append(textarea, row, errLine);

    wrap.append(head, pending, feed, composer);
    shadow.appendChild(wrap);
    document.documentElement.appendChild(host);

    let collapsed = false;
    try { collapsed = window.sessionStorage.getItem('applyAgentPanelCollapsed') === '1'; } catch (e) {}
    const applyCollapsed = () => {
      wrap.classList.toggle('collapsed', collapsed);
      host.style.cssText = collapsed ? collapsedStyle : expandedStyle;
    };
    applyCollapsed();
    collapseBtn.addEventListener('click', () => {
      collapsed = true;
      try { window.sessionStorage.setItem('applyAgentPanelCollapsed', '1'); } catch (e) {}
      applyCollapsed();
    });
    toggle.addEventListener('click', () => {
      collapsed = false;
      try { window.sessionStorage.removeItem('applyAgentPanelCollapsed'); } catch (e) {}
      applyCollapsed();
      poll();
    });

    let state = { conversation_id: null, pending_requests: [], steps: [], messages: [], state_label: '', company: '', title: '', state: '' };
    let pendingLocal = null;
    let lastSignature = '';
    let polling = false;
    let sending = false;

    function setStatus() {
      const st = state.state || '';
      status.textContent = state.state_label || '处理中';
      status.className = 'status' + (st === 'waiting_human' || st === 'review' || st === 'verifying' ? ' warn'
        : st === 'succeeded' ? ' ok' : st === 'failed' ? ' err' : '');
      const parts = [state.company, state.title].filter(Boolean).join(' · ');
      sub.textContent = parts || 'ApplyAgent 自动投递中';
    }

    function renderPending() {
      const reqs = Array.isArray(state.pending_requests) ? state.pending_requests : [];
      if (!reqs.length) { pending.style.display = 'none'; pending.textContent = ''; return; }
      pending.style.display = 'block';
      const labels = reqs.map((r) => {
        if (r.kind === 'login') return '请本人在网页中完成登录';
        if (r.kind === 'captcha') return '请本人在网页中完成验证码';
        return r.field_label || r.field_key || '补充信息';
      });
      pending.textContent = '需要你处理：' + labels.join('；') + '（请在 ApplyAgent 中处理）';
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
          bubble.textContent = item.text;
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
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mount, { once: true });
  } else {
    mount();
  }
})();
"""
