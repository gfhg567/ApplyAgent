"""Right-dock / in-page human request loop: SMS code, manual takeover and text answers."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from backend.app.agent.graph import detect_takeover_interaction
from backend.app.api.runtime import AppRuntime
from backend.app.browser.agent_panel import apply_verification_code_in_page
from backend.app.browser.shared import SharedBrowserSession
from backend.app.config import AppConfig
from backend.app.domain.exceptions import ApplyAgentError, InvalidStateTransitionError
from backend.app.domain.models import (
    ObservedElement,
    PageKind,
    PageObservation,
    SensitivityLevel,
)
from backend.app.domain.state_machine import TaskState
from backend.app.policy.gateway import PolicyGateway
from backend.app.vault.keyring_store import InMemoryKeyringStore
from eval.fixtures.synthetic_data import build_synthetic_resolver

SMS_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>验证</title></head><body>
<form>
  <label for="phone">手机号</label><input id="phone" name="phone" />
  <label for="code">短信验证码</label><input id="code" name="sms_code" />
  <button id="send" type="button">发送验证码</button>
  <button id="verify" type="button" onclick="document.body.dataset.verified = document.getElementById('code').value">验证</button>
</form>
</body></html>"""


def _el(
    *,
    element_id: str,
    label: str,
    role: str = "textbox",
    tag: str = "input",
    name_attr: str | None = None,
) -> ObservedElement:
    return ObservedElement(
        element_id=element_id,
        label=label,
        role=role,
        tag=tag,
        name_attr=name_attr,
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


def test_detect_takeover_interaction_classifies_sms_and_manual() -> None:
    sms_obs = _obs(
        [
            _el(element_id="e1", label="短信验证码", name_attr="sms_code"),
            _el(element_id="e2", label="发送验证码", role="button", tag="button"),
        ]
    )
    interaction, label, question = detect_takeover_interaction(sms_obs, "captcha")
    assert interaction == "sms_code"
    assert label == "短信验证码"
    assert "不会保存" in question

    image_obs = _obs([_el(element_id="e1", label="验证码", name_attr="captcha")])
    interaction2, label2, _ = detect_takeover_interaction(image_obs, "captcha")
    assert interaction2 == "manual"
    assert label2 == "验证码/安全校验"

    login_interaction, login_label, login_question = detect_takeover_interaction(
        image_obs, "login"
    )
    assert login_interaction == "manual"
    assert login_label == "网站登录"
    assert "登录" in login_question


class _SmsPageHandler(BaseHTTPRequestHandler):
    pages = {
        "/sms": SMS_HTML,
        "/plain": "<!doctype html><html><body><form><input id='name' name='full_name'></form></body></html>",
    }

    def do_GET(self) -> None:  # noqa: N802
        html = self.pages.get(self.path, SMS_HTML)
        data = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


def test_apply_verification_code_in_page_fills_and_clicks_confirm(tmp_path: Path) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SmsPageHandler)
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
        with SharedBrowserSession(policy=policy, config=cfg) as session:
            session.page.goto(f"{base_url}/sms", wait_until="domcontentloaded")
            result = apply_verification_code_in_page(session, "123456")
            assert result["ok"] is True
            assert result["submitted"] is True
            assert session.page.locator("#code").input_value() == "123456"
            assert session.page.evaluate("() => document.body.dataset.verified") == "123456"
            # The resend button must never be clicked as the confirmation button.
            assert session.page.evaluate("() => !document.body.dataset.sent") is True

            session.page.goto(f"{base_url}/plain", wait_until="domcontentloaded")
            missing = apply_verification_code_in_page(session, "123456")
            assert missing["ok"] is False
    finally:
        server.shutdown()
        server.server_close()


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


def test_panel_human_actions_answer_takeover_and_sms_code(tmp_path: Path) -> None:
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    started: list[str] = []

    def fake_request_start(task_id: str, *, expected_revision: int):
        started.append(task_id)
        return runtime.store.get_task(task_id)

    runtime.worker.request_start = fake_request_start  # type: ignore[method-assign]

    # 1) Text answer from right dock: writes memory, resolves request, requeues task.
    task1 = _make_waiting_human_task(runtime, "panel-answer")
    req1 = runtime.store.create_or_get_human_request(
        task_id=task1.id,
        request_key="missing_field:available_date",
        kind="missing_field",
        field_key="available_date",
        field_label="可到岗时间",
        required=True,
        question_schema={"question": "请补充可到岗时间", "interaction": "text"},
    )
    panel_before = runtime.build_task_agent_panel(task1.id)
    assert panel_before["revision"] == task1.revision
    assert panel_before["pending_requests"][0]["interaction"] == "text"
    result1 = runtime.answer_human_from_panel(
        task1.id,
        request_id=req1.id,
        answer="2027-03-01",
        remember_scope="profile",
    )
    assert result1["state"] == "queued"
    assert result1["request_status"] == "resolved"
    resolved1 = runtime.store.list_human_requests(task1.id)[0]
    assert resolved1.status == "resolved"
    assert resolved1.answer_ref == "live:available_date"
    stored = runtime.memory.retrieve_exact("available_date")
    assert stored is not None and stored[0] == "2027-03-01"
    assert started[-1] == task1.id

    # 2) Manual login/captcha confirmation from right dock.
    task2 = _make_waiting_human_task(runtime, "panel-takeover")
    req2 = runtime.store.create_or_get_human_request(
        task_id=task2.id,
        request_key="login:portal_login:obs_1",
        kind="login",
        field_key="portal_login",
        field_label="网站登录",
        required=True,
        question_schema={"question": "请在网页完成登录", "interaction": "manual"},
    )
    result2 = runtime.continue_takeover_from_panel(task2.id)
    assert result2["state"] == "queued"
    resolved2 = runtime.store.list_human_requests(task2.id)[0]
    assert resolved2.id == req2.id
    assert resolved2.status == "resolved"
    assert resolved2.answer_ref == "takeover:portal_login"

    # 3) SMS verification code: transient fill, never stored in memory/events/chat.
    task3 = _make_waiting_human_task(runtime, "panel-sms")
    req3 = runtime.store.create_or_get_human_request(
        task_id=task3.id,
        request_key="captcha:portal_captcha:obs_2",
        kind="captcha",
        field_key="portal_captcha",
        field_label="短信验证码",
        required=True,
        question_schema={"question": "请输入短信验证码", "interaction": "sms_code"},
    )
    filled: list[tuple[str, str]] = []

    def fake_apply(task_id: str, code: str):
        filled.append((task_id, code))
        return {"ok": True, "submitted": True, "message": "验证码已填写并提交验证"}

    runtime.worker.apply_verification_code = fake_apply  # type: ignore[method-assign]
    result3 = runtime.submit_verification_code_from_panel(
        task3.id,
        code="654321",
        request_id=req3.id,
        expected_revision=task3.revision,
    )
    assert result3["state"] == "queued"
    assert filled == [(task3.id, "654321")]
    resolved3 = runtime.store.list_human_requests(task3.id)[0]
    assert resolved3.status == "resolved"
    assert resolved3.answer_ref == "takeover:portal_captcha"
    # One-time code must not land in memories, events, or chat messages.
    assert all("654321" not in json.dumps(event.payload) for event in runtime.store.list_events(task3.id))
    assert all("654321" not in json.dumps(item) for item in runtime.chat.list_conversations())
    assert runtime.memory.retrieve_exact("portal_captcha") is None

    # Invalid/unsupported paths return clean domain errors.
    task4 = _make_waiting_human_task(runtime, "panel-manual-captcha")
    req4 = runtime.store.create_or_get_human_request(
        task_id=task4.id,
        request_key="captcha:portal_captcha:obs_3",
        kind="captcha",
        field_key="portal_captcha",
        field_label="验证码/安全校验",
        required=True,
        question_schema={"question": "请完成图形验证码", "interaction": "manual"},
    )
    with pytest.raises(InvalidStateTransitionError):
        runtime.submit_verification_code_from_panel(
            task4.id, code="123456", request_id=req4.id
        )
    with pytest.raises(ApplyAgentError):
        runtime.submit_verification_code_from_panel(
            task3.id, code="12", request_id=req3.id
        )


def test_profile_answer_refreshes_existing_field_and_overrides_stale_task_value(
    tmp_path: Path,
) -> None:
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    runtime.profile.upsert_confirmed_field(
        field_key="preferred_city",
        value="深圳，广州",
        sensitivity=SensitivityLevel.PUBLIC,
        source_type="user_confirmed",
        source_ref="test:seed",
    )
    task = _make_waiting_human_task(runtime, "profile-city")
    req = runtime.store.create_or_get_human_request(
        task_id=task.id,
        request_key="missing_field:preferred_city:obs_1",
        kind="missing_field",
        field_key="preferred_city",
        field_label="意向工作地点",
        required=True,
        question_schema={"question": "意向工作地点", "interaction": "text"},
    )
    started: list[str] = []

    def fake_request_start(task_id: str, *, expected_revision: int):
        started.append(task_id)
        return runtime.store.get_task(task_id)

    runtime.worker.request_start = fake_request_start  # type: ignore[method-assign]

    result = runtime.answer_human_from_panel(
        task.id,
        request_id=req.id,
        answer="深圳",
        remember_scope="profile",
    )
    assert result["state"] == "queued"
    assert started == [task.id]
    stored = runtime.profile.get_confirmed_value("preferred_city")
    assert stored is not None and stored[0] == "深圳"
    runtime.resolver.bind_context(task_id=task.id, job_id="job-any")
    assert runtime.resolver.resolve_field("live:preferred_city").value == "深圳"

    # Even if the structured profile becomes stale again, this task's human answer wins.
    runtime.profile.upsert_confirmed_field(
        field_key="preferred_city",
        value="北京",
        sensitivity=SensitivityLevel.PUBLIC,
        source_type="user_confirmed",
        source_ref="test:stale",
    )
    runtime.resolver.bind_context(task_id=task.id, job_id="job-any")
    assert runtime.resolver.resolve_field("live:preferred_city").value == "深圳"
    runtime.resolver.bind_context(task_id="task-other", job_id="job-any")
    assert runtime.resolver.resolve_field("live:preferred_city").value == "北京"
