"""Verification-code send controls: metadata detection, page click, runtime API and overlay."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.agent.graph import detect_takeover_interaction, detect_verification_controls
from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.browser.agent_panel import (
    TaskPanelBridge,
    apply_verification_code_in_page,
    send_verification_code_in_page,
)
from backend.app.browser.observer import PageObserver
from backend.app.browser.shared import SharedBrowserSession
from backend.app.config import AppConfig
from backend.app.domain.exceptions import (
    ApplyAgentError,
    InvalidStateTransitionError,
    RevisionConflictError,
)
from backend.app.domain.models import ObservedElement, PageKind, PageObservation
from backend.app.domain.state_machine import TaskState
from backend.app.policy.gateway import PolicyGateway
from backend.app.policy.redaction import RedactionGuard
from backend.app.vault.keyring_store import InMemoryKeyringStore
from eval.fixtures.synthetic_data import build_synthetic_resolver

SMS_SEND_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>短信验证</title></head>
<body data-page-kind="captcha">
<form onsubmit="return false;">
  <label for="phone">手机号</label><input id="phone" name="phone" type="text" autocomplete="off" />
  <label for="code">短信验证码</label><input id="code" name="sms_code" type="text" autocomplete="off" />
  <button id="send" type="button" onclick="fetch('/sent')">发送验证码</button>
  <button id="verify" type="button" onclick="fetch('/verified')">验证</button>
  <button id="login" type="button" onclick="fetch('/login')">登录</button>
</form>
</body></html>"""

PLAIN_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>普通页面</title></head>
<body>
  <button id="verify" type="button" onclick="fetch('/verified')">验证</button>
  <button id="login" type="button" onclick="fetch('/login')">登录</button>
</body></html>"""

# Beisen-style bindMobile page: the send control is a clickable <span>, not a <button>.
SPAN_SEND_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>绑定手机号</title></head>
<body data-page-kind="captcha">
<form onsubmit="return false;">
  <input id="phone" type="text" placeholder="请输入手机号" autocomplete="off" />
  <input id="code" type="text" placeholder="请输入验证码" autocomplete="off" />
  <span id="send" style="cursor:pointer"
    onclick="fetch('/sent'); this.textContent='获取验证码(60s)'; this.style.cursor='not-allowed';">获取验证码</span>
  <button id="login" type="button" onclick="fetch('/login')">登录</button>
</form>
</body></html>"""

SPAN_SEND_CAPTCHA_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>绑定手机号</title></head>
<body data-page-kind="captcha">
<form onsubmit="return false;">
  <input id="phone" type="text" placeholder="请输入手机号" autocomplete="off" />
  <input id="code" type="text" placeholder="请输入验证码" autocomplete="off" />
  <span id="send" style="cursor:pointer"
    onclick="document.getElementById('geetest-box').style.display='block';">获取验证码</span>
</form>
<div id="geetest-box" style="display:none;width:320px;height:120px;">请拖动滑块完成拼图</div>
</body></html>"""

SPAN_SEND_ERROR_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>绑定手机号</title></head>
<body data-page-kind="captcha">
<form onsubmit="return false;">
  <input id="phone" type="text" placeholder="请输入手机号" autocomplete="off" />
  <span id="send" style="cursor:pointer"
    onclick="document.getElementById('toast').style.display='block';">获取验证码</span>
</form>
<div id="toast" style="display:none;width:260px;height:40px;">网络开小差了，请尝试刷新页面后重试</div>
</body></html>"""

PLAIN_NO_CODE_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>普通表单</title></head>
<body>
  <form onsubmit="return false;">
    <input id="name" type="text" placeholder="姓名" autocomplete="off" />
  </form>
</body></html>"""

INJECT_PANEL_SHADOW_JS = """() => {
  const host = document.createElement('div');
  host.id = 'apply-agent-panel-root';
  host.setAttribute('data-apply-agent-panel', '1');
  host.style.cssText = 'all: initial; position: fixed; top: 0; right: 0; width: 360px; height: 100vh; z-index: 2147483647; display: block;';
  const shadow = host.attachShadow({ mode: 'open' });
  shadow.innerHTML =
    '<input class="req-input" placeholder="输入手机收到的短信验证码" />' +
    '<button id="panel-send" type="button">发送验证码</button>' +
    '<button id="panel-submit" type="button">提交验证码</button>';
  document.documentElement.appendChild(host);
}"""


def _el(
    *,
    element_id: str,
    label: str,
    role: str = "textbox",
    tag: str = "input",
    name_attr: str | None = None,
    visible: bool = True,
    disabled: bool = False,
) -> ObservedElement:
    return ObservedElement(
        element_id=element_id,
        label=label,
        role=role,
        tag=tag,
        name_attr=name_attr,
        visible=visible,
        disabled=disabled,
        dom_uid=element_id,
    )


def _obs(elements: list[ObservedElement], kind: PageKind = PageKind.CAPTCHA) -> PageObservation:
    return PageObservation(
        observation_id="obs_1",
        page_kind=kind,
        origin="https://example.com:443",
        url_path="/verify",
        title="verify",
        page_fingerprint="fp",
        elements=elements,
    )


class _VerificationPageHandler(BaseHTTPRequestHandler):
    pages = {
        "/sms": SMS_SEND_HTML,
        "/plain": PLAIN_HTML,
        "/sms-span": SPAN_SEND_HTML,
        "/sms-span-captcha": SPAN_SEND_CAPTCHA_HTML,
        "/sms-span-error": SPAN_SEND_ERROR_HTML,
        "/plain-no-code": PLAIN_NO_CODE_HTML,
    }
    hits: list[str] = []

    def do_GET(self) -> None:  # noqa: N802
        if self.path in ("/sent", "/verified", "/login"):
            type(self).hits.append(self.path)
            self.send_response(204)
            self.end_headers()
            return
        html = self.pages.get(self.path, SMS_SEND_HTML)
        data = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


def _start_server() -> tuple[ThreadingHTTPServer, str]:
    _VerificationPageHandler.hits = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _VerificationPageHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}"


def test_detect_verification_controls_metadata_scenarios() -> None:
    sms_obs = _obs(
        [
            _el(element_id="e1", label="手机号", name_attr="phone"),
            _el(element_id="e2", label="短信验证码", name_attr="sms_code"),
            _el(element_id="e3", label="发送验证码", role="button", tag="button"),
        ]
    )
    controls = detect_verification_controls(sms_obs)
    assert controls == {
        "can_send": True,
        "send_label": "发送验证码",
        "has_phone_input": True,
    }
    # Existing 3-tuple behavior remains intact.
    assert detect_takeover_interaction(sms_obs, "captcha")[0] == "sms_code"

    no_send_obs = _obs(
        [
            _el(element_id="e1", label="手机号", name_attr="mobile"),
            _el(element_id="e2", label="短信验证码", name_attr="sms_code"),
        ]
    )
    controls2 = detect_verification_controls(no_send_obs)
    assert controls2["can_send"] is False
    assert controls2["send_label"] is None
    assert controls2["has_phone_input"] is True

    image_obs = _obs(
        [
            _el(element_id="e1", label="验证码", name_attr="captcha"),
            _el(element_id="e2", label="验证", role="button", tag="button"),
            _el(element_id="e3", label="登录", role="button", tag="button"),
        ]
    )
    controls3 = detect_verification_controls(image_obs)
    assert controls3 == {"can_send": False, "send_label": None, "has_phone_input": False}
    assert detect_takeover_interaction(image_obs, "captcha")[0] == "manual"
    assert detect_takeover_interaction(image_obs, "login")[0] == "manual"

    hidden_send_obs = _obs(
        [
            _el(
                element_id="e1",
                label="重新发送",
                role="button",
                tag="button",
                visible=False,
            ),
        ]
    )
    assert detect_verification_controls(hidden_send_obs)["can_send"] is False


def test_send_verification_code_in_page_clicks_only_send_button(tmp_path: Path) -> None:
    server, base_url = _start_server()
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
        with SharedBrowserSession(policy=policy, config=cfg) as session:
            session.page.goto(f"{base_url}/sms", wait_until="domcontentloaded")
            result = send_verification_code_in_page(session)
            assert result["ok"] is True
            assert result["sent"] is True
            assert "验证码已发送" in str(result["message"])
            assert _VerificationPageHandler.hits == ["/sent"]
            # Phone and code inputs stay untouched; page values are never read/stored.
            assert session.page.locator("#phone").input_value() == ""
            assert session.page.locator("#code").input_value() == ""

            session.page.goto(f"{base_url}/plain", wait_until="domcontentloaded")
            missing = send_verification_code_in_page(session)
            assert missing["ok"] is False
            assert missing["sent"] is False
            assert "发送验证码" in str(missing["message"])
            assert _VerificationPageHandler.hits == ["/sent"]
    finally:
        server.shutdown()
        server.server_close()


def test_span_send_code_button_is_observed_and_clicked_with_panel_isolated(
    tmp_path: Path,
) -> None:
    server, base_url = _start_server()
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
        with SharedBrowserSession(policy=policy, config=cfg) as session:
            page = session.page
            page.goto(f"{base_url}/sms-span", wait_until="domcontentloaded")
            page.evaluate(INJECT_PANEL_SHADOW_JS)
            # Same stealth flag as 面灵: navigator.webdriver must stay hidden.
            assert page.evaluate("() => navigator.webdriver") is False

            observer = PageObserver(session=session, redaction=RedactionGuard())
            obs = observer.observe()
            controls = detect_verification_controls(obs)
            assert controls["can_send"] is True
            assert controls["send_label"] == "获取验证码"
            assert detect_takeover_interaction(obs, "captcha")[0] == "sms_code"

            # Fill the page input and click the page confirm button, never the panel's shadow DOM controls.
            applied = apply_verification_code_in_page(session, "123456")
            assert applied["ok"] is True
            assert applied["submitted"] is True
            assert page.locator("#code").input_value() == "123456"
            panel_value = page.evaluate(
                """() => document.getElementById('apply-agent-panel-root')
                    .shadowRoot.querySelector('input.req-input').value"""
            )
            assert panel_value == ""
            assert _VerificationPageHandler.hits == ["/login"]

            page.goto(f"{base_url}/sms-span", wait_until="domcontentloaded")
            page.evaluate(INJECT_PANEL_SHADOW_JS)
            sent = send_verification_code_in_page(session)
            assert sent["ok"] is True
            assert sent["sent"] is True
            assert "验证码已发送" in str(sent["message"])
            assert _VerificationPageHandler.hits == ["/login", "/sent"]
    finally:
        server.shutdown()
        server.server_close()


def test_panel_shadow_controls_are_never_filled(tmp_path: Path) -> None:
    server, base_url = _start_server()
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
        with SharedBrowserSession(policy=policy, config=cfg) as session:
            page = session.page
            page.goto(f"{base_url}/plain-no-code", wait_until="domcontentloaded")
            page.evaluate(INJECT_PANEL_SHADOW_JS)
            result = apply_verification_code_in_page(session, "123456")
            assert result["ok"] is False
            panel_value = page.evaluate(
                """() => document.getElementById('apply-agent-panel-root')
                    .shadowRoot.querySelector('input.req-input').value"""
            )
            assert panel_value == ""
    finally:
        server.shutdown()
        server.server_close()


def test_send_code_reports_captcha_challenge_and_page_error(tmp_path: Path) -> None:
    server, base_url = _start_server()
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
        with SharedBrowserSession(policy=policy, config=cfg) as session:
            page = session.page
            page.goto(f"{base_url}/sms-span-captcha", wait_until="domcontentloaded")
            page.evaluate(INJECT_PANEL_SHADOW_JS)
            result = send_verification_code_in_page(session)
            assert result["ok"] is True
            assert result["sent"] is False
            assert result.get("captcha_required") is True
            assert "验证" in str(result["message"])
            assert _VerificationPageHandler.hits == []

            page.goto(f"{base_url}/sms-span-error", wait_until="domcontentloaded")
            page.evaluate(INJECT_PANEL_SHADOW_JS)
            errored = send_verification_code_in_page(session)
            assert errored["ok"] is False
            assert errored["sent"] is False
            assert "网络开小差" in str(errored["message"])
    finally:
        server.shutdown()
        server.server_close()


def _headers(runtime: AppRuntime) -> dict[str, str]:
    return {"Authorization": f"Bearer {runtime.session_token}"}


def _make_waiting_human_task(runtime: AppRuntime, key: str):
    imp = runtime.registry.import_job(
        company_name="星海科技",
        title="后端工程师",
        apply_url=f"https://careers.example.com/apply/{key}",
    )
    task = runtime.store.create_task(
        job_ref=imp.job.id,
        profile_fixture_ref="live:default",
        apply_url_ref=f"url:{key}",
        allowed_origin="https://careers.example.com:443",
        form_type="standard",
        application_key=key,
    )
    claimed = runtime.store.claim_task(
        task.id, lease_owner="test-worker", expected_revision=task.revision
    )
    return runtime.store.transition_state(
        task.id,
        expected_revision=claimed.revision,
        target_state=TaskState.WAITING_HUMAN,
        clear_lease=True,
    )


def test_sms_controls_metadata_flows_through_graph_api_and_panel(tmp_path: Path) -> None:
    server, base_url = _start_server()
    try:
        cfg = AppConfig(
            app_data_dir=tmp_path / "app-data",
            headless=True,
            bypass_proxy_for_loopback=True,
            browser_timeout_ms=8_000,
            navigation_timeout_ms=10_000,
        )
        runtime = AppRuntime(
            config=cfg,
            keyring_store=InMemoryKeyringStore(),
            allow_explicit_loopback=True,
        )
        app = create_app(runtime, allow_testserver_host=True)
        headers = _headers(runtime)
        with TestClient(app) as client:
            imp = runtime.registry.import_job(
                company_name="星海科技",
                title="后端工程师",
                apply_url=f"{base_url}/sms",
                allow_loopback=True,
            )
            task_id = "task-sms-meta"
            task = runtime.store.create_task(
                task_id=task_id,
                job_ref=imp.job.id,
                profile_fixture_ref="live:default",
                apply_url_ref=f"url:task:{task_id}",
                allowed_origin=base_url,
                form_type="standard",
                application_key="sms-meta",
            )
            runtime.register_task_urls(task.id, f"{base_url}/sms")
            r_start = client.post(
                f"/api/v1/tasks/{task.id}/start",
                headers=headers,
                json={"expected_revision": task.revision},
            )
            assert r_start.status_code == 202, r_start.text
            assert runtime.worker.wait_until_idle(timeout_s=30.0) is True

            t_wait = client.get(f"/api/v1/tasks/{task.id}", headers=headers).json()
            assert t_wait["state"] == "waiting_human", t_wait
            revision = t_wait["revision"]

            stored_reqs = runtime.store.list_human_requests(task.id, status="pending")
            assert len(stored_reqs) == 1
            schema = stored_reqs[0].question_schema or {}
            assert schema["interaction"] == "sms_code"
            assert schema["sms_controls"] == {
                "can_send": True,
                "send_label": "发送验证码",
                "has_phone_input": True,
            }
            request_id = stored_reqs[0].id

            api_reqs = client.get(
                f"/api/v1/tasks/{task.id}/requests", headers=headers
            ).json()["items"]
            assert api_reqs[0]["sms_controls"] == schema["sms_controls"]

            inbox = client.get("/api/v1/human-inbox", headers=headers).json()["items"]
            inbox_item = next(item for item in inbox if item["task_id"] == task.id)
            assert inbox_item["pending_requests"][0]["sms_controls"] == schema["sms_controls"]

            panel = runtime.build_task_agent_panel(task.id)
            assert panel["pending_requests"][0]["sms_controls"] == schema["sms_controls"]

            # Trigger the visible page's send button through the API (no state change).
            r_send = client.post(
                f"/api/v1/tasks/{task.id}/verification-code/send",
                headers=headers,
                json={"request_id": request_id, "expected_revision": revision},
            )
            assert r_send.status_code == 202, r_send.text
            body = r_send.json()
            assert body["sent"] is True
            assert body["request_id"] == request_id
            assert "验证码已发送" in body["message"]
            assert _VerificationPageHandler.hits == ["/sent"]

            still = runtime.store.get_task(task.id)
            assert still.state == TaskState.WAITING_HUMAN
            assert still.revision == revision
            pending_after = runtime.store.list_human_requests(task.id, status="pending")
            assert len(pending_after) == 1 and pending_after[0].id == request_id

            # No phone/code plaintext is persisted anywhere.
            db_text = cfg.db_path.read_bytes().decode("utf-8", errors="ignore")
            assert "13900001234" not in db_text
            assert "654321" not in db_text
            event_blob = json.dumps(
                [event.payload for event in runtime.store.list_events(task.id)],
                ensure_ascii=False,
            )
            assert "13900001234" not in event_blob
            assert "654321" not in event_blob
            assert "13900001234" not in r_send.text
    finally:
        server.shutdown()
        server.server_close()


def test_send_verification_code_runtime_validation_and_panel_action(tmp_path: Path) -> None:
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    sent_calls: list[str] = []

    def fake_send(task_id: str) -> dict[str, object]:
        sent_calls.append(task_id)
        return {"ok": True, "sent": True, "message": "验证码已发送，请查看手机短信后输入"}

    runtime.worker.send_verification_code = fake_send  # type: ignore[method-assign]

    # 1) waiting_human sms_code request can be sent; request/task stay pending & unchanged.
    task_sms = _make_waiting_human_task(runtime, "send-sms")
    req_sms = runtime.store.create_or_get_human_request(
        task_id=task_sms.id,
        request_key="captcha:portal_captcha:obs_1",
        kind="captcha",
        field_key="portal_captcha",
        field_label="短信验证码",
        required=True,
        question_schema={
            "question": "请输入短信验证码",
            "interaction": "sms_code",
            "sms_controls": {
                "can_send": True,
                "send_label": "发送验证码",
                "has_phone_input": True,
            },
        },
    )
    result = runtime.send_verification_code_from_panel(
        task_sms.id, request_id=req_sms.id, expected_revision=task_sms.revision
    )
    assert result["sent"] is True
    assert result["request_id"] == req_sms.id
    assert sent_calls == [task_sms.id]
    assert runtime.store.get_task(task_sms.id).state == TaskState.WAITING_HUMAN
    assert runtime.store.get_task(task_sms.id).revision == task_sms.revision
    after = runtime.store.list_human_requests(task_sms.id, status="pending")
    assert len(after) == 1 and after[0].id == req_sms.id

    panel = runtime.build_task_agent_panel(task_sms.id)
    assert panel["pending_requests"][0]["sms_controls"]["can_send"] is True

    # Panel action forwards send_code and keeps the request pending.
    action_res = runtime.handle_task_panel_action(
        task_sms.id,
        "send_code",
        {"request_id": req_sms.id, "expected_revision": task_sms.revision},
    )
    assert action_res["ok"] is True
    assert action_res["data"]["sent"] is True
    assert sent_calls == [task_sms.id, task_sms.id]
    assert (
        len(runtime.store.list_human_requests(task_sms.id, status="pending")) == 1
    )

    # 2) Manual image captcha request is rejected.
    task_manual = _make_waiting_human_task(runtime, "send-manual")
    req_manual = runtime.store.create_or_get_human_request(
        task_id=task_manual.id,
        request_key="captcha:portal_captcha:obs_2",
        kind="captcha",
        field_key="portal_captcha",
        field_label="验证码/安全校验",
        required=True,
        question_schema={
            "question": "请完成图形验证码",
            "interaction": "manual",
            "sms_controls": {"can_send": False, "send_label": None, "has_phone_input": False},
        },
    )
    with pytest.raises(InvalidStateTransitionError):
        runtime.send_verification_code_from_panel(
            task_manual.id, request_id=req_manual.id
        )
    with pytest.raises(InvalidStateTransitionError):
        runtime.send_verification_code_from_panel(task_manual.id)
    assert sent_calls == [task_sms.id, task_sms.id]

    # 3) Non waiting_human task is rejected.
    task_running = _make_waiting_human_task(runtime, "send-running")
    runtime.store.transition_state(
        task_running.id,
        expected_revision=task_running.revision,
        target_state=TaskState.QUEUED,
        clear_lease=True,
    )
    with pytest.raises(InvalidStateTransitionError):
        runtime.send_verification_code_from_panel(task_running.id)

    # 4) Revision conflict is rejected.
    with pytest.raises(RevisionConflictError):
        runtime.send_verification_code_from_panel(
            task_sms.id, request_id=req_sms.id, expected_revision=task_sms.revision + 5
        )

    # 5) Worker failure surfaces as VERIFICATION_SEND_FAILED.
    runtime.worker.send_verification_code = lambda task_id: {  # type: ignore[method-assign]
        "ok": False,
        "sent": False,
        "message": "未找到发送验证码按钮，请在可见网页中点击发送验证码",
    }
    with pytest.raises(ApplyAgentError) as exc_info:
        runtime.send_verification_code_from_panel(task_sms.id, request_id=req_sms.id)
    assert exc_info.value.code == "VERIFICATION_SEND_FAILED"
    assert "发送验证码" in exc_info.value.safe_message

    # Nothing sensitive was written to events/chat/memory by send actions.
    events_blob = json.dumps(
        [e.payload for e in runtime.store.list_events(task_sms.id)], ensure_ascii=False
    )
    assert "send_code" not in events_blob
    assert runtime.memory.retrieve_exact("portal_captcha") is None


def test_agent_panel_overlay_sends_code_with_countdown_and_keeps_draft(tmp_path: Path) -> None:
    server, base_url = _start_server()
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
        actions: list[tuple[str, dict[str, object]]] = []
        resolved = {"value": False}

        def poll_state(task_id: str) -> dict[str, object]:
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
                            "sms_controls": {
                                "can_send": True,
                                "send_label": "发送验证码",
                                "has_phone_input": True,
                            },
                        }
                    ]
                ),
                "steps": [],
                "conversation_id": None,
                "messages": [],
            }

        def handle_action(action: str, payload: dict[str, object]) -> dict[str, object]:
            actions.append((action, dict(payload)))
            if action == "send_code":
                return {
                    "ok": True,
                    "data": {"sent": True, "message": "验证码已发送，请查看手机短信后输入"},
                }
            if action == "submit_code":
                resolved["value"] = True
            return {"ok": True, "data": {"state": "queued"}}

        bridge = TaskPanelBridge(
            task_id="task-demo",
            poll_state=poll_state,
            send_chat=lambda content, conversation_id: {},
            handle_action=handle_action,
        )
        with SharedBrowserSession(policy=policy, config=cfg, panel_bridge=bridge) as session:
            page = session.page
            page.goto(f"{base_url}/sms", wait_until="domcontentloaded")
            page.wait_for_function(
                "() => !!document.getElementById('apply-agent-panel-root')", timeout=6000
            )
            page.wait_for_function(
                """() => {
                  const sr = document.getElementById('apply-agent-panel-root').shadowRoot;
                  return sr.textContent.includes('需要短信验证码')
                    && !!sr.querySelector('.req-send-btn');
                }""",
                timeout=6000,
            )
            # User drafts a code before clicking send; draft must survive send_code.
            page.evaluate(
                """() => {
                  const sr = document.getElementById('apply-agent-panel-root').shadowRoot;
                  const input = sr.querySelector('.req-card .req-input');
                  input.value = '654321';
                  input.dispatchEvent(new Event('input', { bubbles: true }));
                  sr.querySelector('.req-send-btn').click();
                }"""
            )
            page.wait_for_function(
                """() => {
                  const sr = document.getElementById('apply-agent-panel-root').shadowRoot;
                  return sr.textContent.includes('验证码已发送，请查看手机短信')
                    && !!sr.querySelector('.req-send-btn')
                    && sr.querySelector('.req-send-btn').textContent.includes('重新发送');
                }""",
                timeout=6000,
            )
            assert actions == [
                (
                    "send_code",
                    {"action": "send_code", "request_id": "req-sms-1", "expected_revision": 3},
                )
            ]
            card_state = page.evaluate(
                """() => {
                  const sr = document.getElementById('apply-agent-panel-root').shadowRoot;
                  const card = sr.querySelector('.req-card');
                  const btn = card.querySelector('.req-send-btn');
                  const input = card.querySelector('.req-input');
                  return { draft: input.value, disabled: btn.disabled, label: btn.textContent };
                }"""
            )
            assert card_state["draft"] == "654321"
            assert card_state["disabled"] is True
            assert "重新发送" in card_state["label"]

            # Existing submit-code flow still resolves the request card.
            page.evaluate(
                """() => {
                  const sr = document.getElementById('apply-agent-panel-root').shadowRoot;
                  const card = sr.querySelector('.req-card');
                  card.querySelector('.req-btn').click();
                }"""
            )
            page.wait_for_function(
                "() => !document.getElementById('apply-agent-panel-root').shadowRoot.textContent.includes('需要短信验证码')",
                timeout=6000,
            )
            assert [a[0] for a in actions] == ["send_code", "submit_code"]
    finally:
        server.shutdown()
        server.server_close()
