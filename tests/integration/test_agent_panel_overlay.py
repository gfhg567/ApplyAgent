"""Injected browser agent side panel: mounts in Shadow DOM, polls activity, chats via binding."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from backend.app.browser.agent_panel import TaskPanelBridge, send_verification_code_in_page
from backend.app.browser.observer import PageObserver
from backend.app.browser.profiles import clear_profile_crash_flag
from backend.app.browser.shared import SharedBrowserSession
from backend.app.config import AppConfig
from backend.app.policy.gateway import PolicyGateway
from backend.app.policy.redaction import RedactionGuard
from eval.fixtures.synthetic_data import build_synthetic_resolver

PAGE_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>投递表单</title></head>
<body><form><label for="name">姓名</label><input id="name" name="full_name" /></form></body></html>"""


class _PanelPageHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        data = PAGE_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


def test_agent_panel_overlay_mounts_shows_agent_steps_and_chats(tmp_path: Path) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _PanelPageHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        cfg = AppConfig(
            app_data_dir=tmp_path / "app-data",
            headless=True,
            bypass_proxy_for_loopback=True,
        )
        resolver, _ = build_synthetic_resolver(
            base_url=base_url, files_dir=tmp_path / "files"
        )
        policy = PolicyGateway(
            allowed_origins={base_url},
            resolver=resolver,
            config=cfg,
            allow_explicit_loopback=True,
        )
        sent: list[tuple[str, str | None]] = []
        actions: list[tuple[str, dict[str, object]]] = []
        resolved = {"value": False}

        def poll_state(task_id: str) -> dict[str, object]:
            assert task_id == "task-demo"
            return {
                "task_id": task_id,
                "state": "waiting_human" if not resolved["value"] else "running",
                "state_label": "等待你处理" if not resolved["value"] else "正在自动填写",
                "revision": 3,
                "company": "星海科技",
                "title": "后端工程师",
                "pending_requests": (
                    []
                    if resolved["value"]
                    else [
                        {
                            "request_id": "req-sms-1",
                            "kind": "captcha",
                            "interaction": "sms_code",
                            "field_label": "短信验证码",
                            "question": "请输入手机收到的验证码",
                            "suggested_answer": "",
                            "required": True,
                        }
                    ]
                ),
                "steps": [
                    {
                        "id": "evt-1",
                        "at": "2026-12-17T10:00:00+00:00",
                        "tone": "ok",
                        "text": "已填写 姓名",
                    }
                ],
                "conversation_id": "conv-task-demo",
                "messages": [
                    {
                        "id": "msg-1",
                        "conversation_id": "conv-task-demo",
                        "role": "assistant",
                        "content": "我会继续处理表单。",
                        "created_at": "2026-12-17T10:00:01+00:00",
                    }
                ],
            }

        def handle_action(action: str, payload: dict[str, object]) -> dict[str, object]:
            actions.append((action, dict(payload)))
            if action == "submit_code":
                resolved["value"] = True
            return {"ok": True, "data": {"state": "queued"}}

        def send_chat(content: str, conversation_id: str | None) -> dict[str, object]:
            sent.append((content, conversation_id))
            return {
                "conversation": {"id": "conv-task-demo"},
                "user_message": {
                    "id": "msg-2",
                    "conversation_id": "conv-task-demo",
                    "role": "user",
                    "content": content,
                    "created_at": "2026-12-17T10:00:02+00:00",
                },
                "assistant_message": {
                    "id": "msg-3",
                    "conversation_id": "conv-task-demo",
                    "role": "assistant",
                    "content": "我正在填写申请表单。",
                    "created_at": "2026-12-17T10:00:03+00:00",
                },
                "provider_name": "fake:panel",
            }

        bridge = TaskPanelBridge(
            task_id="task-demo",
            poll_state=poll_state,
            send_chat=send_chat,
            handle_action=handle_action,
        )
        with SharedBrowserSession(policy=policy, config=cfg, panel_bridge=bridge) as session:
            page = session.page
            page.goto(base_url, wait_until="domcontentloaded")
            page.wait_for_function(
                "() => !!document.getElementById('apply-agent-panel-root')", timeout=6000
            )
            page.wait_for_function(
                "() => document.getElementById('apply-agent-panel-root').shadowRoot.textContent.includes('已填写 姓名')",
                timeout=6000,
            )
            shadow_text = page.evaluate(
                "() => document.getElementById('apply-agent-panel-root').shadowRoot.textContent"
            )
            assert "AI 投递助手" in shadow_text
            assert "星海科技 · 后端工程师" in shadow_text
            assert "我会继续处理表单。" in shadow_text
            page.wait_for_function(
                "() => document.getElementById('apply-agent-panel-root').shadowRoot.textContent.includes('需要短信验证码')",
                timeout=6000,
            )
            # Shadow DOM keeps overlay controls invisible to the page observer.
            assert page.evaluate("() => document.querySelectorAll('textarea').length") == 0
            assert page.evaluate("() => document.querySelectorAll('input').length") == 1

            # Answer the SMS verification request directly in the in-page chat panel.
            page.evaluate(
                """() => {
                  const sr = document.getElementById('apply-agent-panel-root').shadowRoot;
                  const card = sr.querySelector('.req-card');
                  const input = card.querySelector('.req-input');
                  input.value = '654321';
                  input.dispatchEvent(new Event('input', { bubbles: true }));
                  card.querySelector('.req-btn').click();
                }"""
            )
            page.wait_for_function(
                "() => !document.getElementById('apply-agent-panel-root').shadowRoot.textContent.includes('需要短信验证码')",
                timeout=6000,
            )
            assert actions == [
                ("submit_code", {"action": "submit_code", "request_id": "req-sms-1", "code": "654321"})
            ]

            page.evaluate(
                """() => {
                  const sr = document.getElementById('apply-agent-panel-root').shadowRoot;
                  const ta = sr.querySelector('textarea');
                  ta.value = '现在在干嘛';
                  sr.querySelector('.send').click();
                }"""
            )
            page.wait_for_function(
                "() => document.getElementById('apply-agent-panel-root').shadowRoot.textContent.includes('我正在填写申请表单。')",
                timeout=6000,
            )
            assert sent == [("现在在干嘛", "conv-task-demo")]
    finally:
        server.shutdown()
        server.server_close()


MOBILE_LOGIN_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>手机验证码登录</title>
<style>
  html, body { margin: 0; padding: 0; width: 100%; }
  .login-box { width: 100%; padding: 24px; box-sizing: border-box; }
  .code-row { display: flex; align-items: center; justify-content: space-between; width: 100%; border: 1px solid #ddd; padding: 10px 14px; box-sizing: border-box; }
  .code-row input { flex: 1; border: none; outline: none; }
  /* Deliberately NO cursor:pointer and NO onclick attr, matching mobile H5 / Vant login pages */
  .send-code-link { color: #c00; white-space: nowrap; }
  .login-btn { width: 100%; margin-top: 16px; padding: 12px; background: #c00; color: #fff; text-align: center; }
</style></head>
<body>
  <div class="login-box">
    <h2>欢迎登录</h2>
    <div class="code-row">
      <input id="sms-code" placeholder="6位验证码" />
      <span id="send-code-btn" class="send-code-link">获取验证码</span>
    </div>
    <div id="login-btn" class="login-btn">登录 / 注册</div>
  </div>
  <script>
    const btn = document.getElementById('send-code-btn');
    btn.addEventListener('click', () => { btn.textContent = '重新获取(60s)'; });
  </script>
</body></html>"""


class _MobileLoginHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        data = MOBILE_LOGIN_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


def test_panel_pushes_page_avoids_covering_mobile_send_code_and_dock_collapse(tmp_path: Path) -> None:
    # Verify Chromium crash-restore Preferences flag cleaner
    fake_profile = tmp_path / "profile-demo"
    prefs_file = fake_profile / "Default" / "Preferences"
    prefs_file.parent.mkdir(parents=True, exist_ok=True)
    prefs_file.write_text(json.dumps({"profile": {"exit_type": "Crashed", "exited_cleanly": False}}), encoding="utf-8")
    clear_profile_crash_flag(fake_profile)
    cleaned = json.loads(prefs_file.read_text(encoding="utf-8"))
    assert cleaned["profile"]["exit_type"] == "Normal"
    assert cleaned["profile"]["exited_cleanly"] is True

    server = ThreadingHTTPServer(("127.0.0.1", 0), _MobileLoginHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        cfg = AppConfig(
            app_data_dir=tmp_path / "app-data",
            headless=True,
            bypass_proxy_for_loopback=True,
        )
        resolver, _ = build_synthetic_resolver(base_url=base_url, files_dir=tmp_path / "files")
        policy = PolicyGateway(
            allowed_origins={base_url},
            resolver=resolver,
            config=cfg,
            allow_explicit_loopback=True,
        )
        bridge = TaskPanelBridge(
            task_id="task-mobile",
            poll_state=lambda _tid: {
                "task_id": "task-mobile",
                "state": "waiting_human",
                "state_label": "等待你处理",
                "revision": 1,
                "company": "示例银行",
                "title": "实习生",
                "pending_requests": [],
                "steps": [],
                "messages": [],
            },
            send_chat=lambda _c, _cid: {},
        )
        with SharedBrowserSession(policy=policy, config=cfg, panel_bridge=bridge) as session:
            page = session.page
            page.goto(base_url, wait_until="domcontentloaded")
            page.wait_for_function("() => !!document.getElementById('apply-agent-panel-root')", timeout=6000)

            # 1. With panel expanded on the right, the right-aligned send-code button MUST NOT be covered.
            rects_right = page.evaluate(
                """() => ({
                  panel: document.getElementById('apply-agent-panel-root').getBoundingClientRect().toJSON(),
                  sendBtn: document.getElementById('send-code-btn').getBoundingClientRect().toJSON(),
                })"""
            )
            assert rects_right["sendBtn"]["right"] <= rects_right["panel"]["left"] + 1, rects_right

            # 2. Clicking dock button moves panel to the left and pushes page to the right without overlap.
            page.evaluate("() => document.getElementById('apply-agent-panel-root').shadowRoot.querySelector('.dock-btn').click()")
            rects_left = page.evaluate(
                """() => ({
                  panel: document.getElementById('apply-agent-panel-root').getBoundingClientRect().toJSON(),
                  sendBtn: document.getElementById('send-code-btn').getBoundingClientRect().toJSON(),
                })"""
            )
            assert rects_left["panel"]["left"] <= 1, rects_left
            assert rects_left["sendBtn"]["left"] >= rects_left["panel"]["right"] - 1, rects_left

            # 3. Bottom collapse button collapses the panel and removes page padding completely.
            page.evaluate(
                """() => {
                  const sr = document.getElementById('apply-agent-panel-root').shadowRoot;
                  const btns = sr.querySelectorAll('.composer .collapse-btn');
                  btns[0].click();
                }"""
            )
            pad_after = page.evaluate(
                """() => ({
                  padLeft: getComputedStyle(document.documentElement).paddingLeft,
                  padRight: getComputedStyle(document.documentElement).paddingRight,
                  collapsed: document.getElementById('apply-agent-panel-root').shadowRoot.querySelector('.wrap').classList.contains('collapsed'),
                })"""
            )
            assert pad_after["collapsed"] is True
            assert pad_after["padLeft"] == "0px" and pad_after["padRight"] == "0px"

            # 4. PageObserver & send_verification_code_in_page MUST detect & click mobile H5 span without cursor:pointer.
            observer = PageObserver(session=session, redaction=RedactionGuard())
            obs = observer.observe()
            assert any(el.role == "button" and "获取验证码" in el.label for el in obs.elements), [
                (e.role, e.label) for e in obs.elements
            ]
            send_res = send_verification_code_in_page(session)
            assert send_res["ok"] is True and send_res["sent"] is True, send_res
    finally:
        server.shutdown()
        server.server_close()
