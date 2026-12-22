"""Real-site pilot guardrails: SPA hash URLs, default-deny allowlist, login takeover detection."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.config import AppConfig
from backend.app.domain.exceptions import PolicyDeniedError
from backend.app.domain.models import PageKind
from backend.app.policy.gateway import PolicyGateway
from backend.app.registry.service import normalize_apply_url
from backend.app.vault.keyring_store import InMemoryKeyringStore
from eval.fixtures.synthetic_data import build_synthetic_resolver

REAL_PILOT_URL = (
    "https://aihuanxin.cn/honghu/#/practiceApply?id=2130930977235935233"
)


def test_normalize_apply_url_preserves_spa_hash_route() -> None:
    origin, normalized = normalize_apply_url(
        "https://aihuanxin.cn/honghu/?utm_source=wechat#/practiceApply?id=2130930977235935233",
        allow_loopback=False,
    )
    assert origin == "https://aihuanxin.cn:443"
    assert normalized == "https://aihuanxin.cn:443/honghu/#/practiceApply?id=2130930977235935233"

    with pytest.raises(PolicyDeniedError) as exc:
        normalize_apply_url("https://aihuanxin.cn/honghu/#/practiceApply?id=1 bad")
    assert exc.value.code == "INVALID_URL"


def test_real_site_pilot_default_deny_and_exact_allowlist(tmp_path: Path) -> None:
    off_cfg = AppConfig(app_data_dir=tmp_path / "off")
    off_runtime = AppRuntime(
        config=off_cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    off_headers = {"Authorization": f"Bearer {off_runtime.session_token}"}
    with TestClient(create_app(off_runtime, allow_testserver_host=True)) as client:
        denied = client.post(
            "/api/v1/tasks",
            headers=off_headers,
            json={
                "apply_url": REAL_PILOT_URL,
                "company_name": "中国移动",
                "title": "焕新·鸿鹄 2027 研学冬令营",
            },
        )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "POLICY_DENIED"

    on_cfg = AppConfig(
        app_data_dir=tmp_path / "on",
        real_site_pilot=True,
        real_site_allowed_origins=("https://aihuanxin.cn",),
    )
    on_runtime = AppRuntime(
        config=on_cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    on_headers = {"Authorization": f"Bearer {on_runtime.session_token}"}
    with TestClient(create_app(on_runtime, allow_testserver_host=True)) as client:
        allowed = client.post(
            "/api/v1/tasks",
            headers=on_headers,
            json={
                "apply_url": REAL_PILOT_URL,
                "company_name": "中国移动",
                "title": "焕新·鸿鹄 2027 研学冬令营",
            },
        )
        other = client.post(
            "/api/v1/tasks",
            headers=on_headers,
            json={
                "apply_url": "https://example.com/apply/1",
                "company_name": "其他企业",
                "title": "测试岗位",
            },
        )
    assert allowed.status_code == 201
    assert other.status_code == 403
    assert other.json()["error"]["code"] == "POLICY_DENIED"
    job = on_runtime.registry.get_job(allowed.json()["job_id"])
    assert job.apply_url == "https://aihuanxin.cn:443/honghu/#/practiceApply?id=2130930977235935233"


def test_real_site_pilot_default_allowlist_covers_cmhk_and_resource_origins(tmp_path: Path) -> None:
    cfg = AppConfig(app_data_dir=tmp_path / "pilot", real_site_pilot=True)
    assert "https://aihuanxin.cn:443" in cfg.real_site_allowed_origins
    assert "https://cmhk.zhiye.com:443" in cfg.real_site_allowed_origins
    assert "https://acdn.bstatics.com:443" in cfg.real_site_worker_origins
    assert "https://acdn.bstatics.com:443" not in cfg.real_site_allowed_origins

    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        ok = client.post(
            "/api/v1/tasks",
            headers=headers,
            json={
                "apply_url": "https://cmhk.zhiye.com/form?fromPage=job&jobAdId=abc&userId=123",
                "company_name": "招商金控",
                "title": "AI算法实习生（J32187）",
            },
        )
        resource_as_job = client.post(
            "/api/v1/tasks",
            headers=headers,
            json={
                "apply_url": "https://acdn.bstatics.com/ux/app.js",
                "company_name": "测试",
                "title": "测试岗位",
            },
        )
    assert ok.status_code == 201
    assert resource_as_job.status_code == 403


class _PilotPageHandler(BaseHTTPRequestHandler):
    pages = {
        "/login": """<!doctype html><html><body>
<input class="el-select__input" style="display:none" />
<div class="login_btn" style="width:120px;height:32px">登录/注册</div>
<p>中国移动“焕新·鸿鹄”2027 研学冬令营</p>
</body></html>""",
        "/captcha": """<!doctype html><html><body>
<input placeholder="请输入验证码" />
</body></html>""",
        "/form": """<!doctype html><html><head><title>报名表</title></head><body>
<form><label for="name">姓名</label><input id="name" placeholder="请输入姓名" /></form>
</body></html>""",
        "/password": """<!doctype html><html><body>
<input type="password" name="password" value="Secret-123" />
</body></html>""",
    }

    def do_GET(self) -> None:  # noqa: N802
        html = self.pages.get(self.path.split("?", 1)[0])
        if html is None:
            self.send_response(404)
            self.end_headers()
            return
        data = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


def test_observer_recognizes_real_login_and_captcha_pages(tmp_path: Path) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _PilotPageHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        cfg = AppConfig(
            app_data_dir=tmp_path / "app-data",
            headless=True,
            bypass_proxy_for_loopback=True,
        )
        resolver, redaction = build_synthetic_resolver(
            base_url=base_url, files_dir=tmp_path / "fixture-files"
        )
        policy = PolicyGateway(
            allowed_origins={base_url},
            resolver=resolver,
            config=cfg,
            allow_explicit_loopback=True,
        )
        session = BrowserSession(policy=policy, config=cfg)
        session.start()
        try:
            page = session.page
            observer = PageObserver(session=session, redaction=redaction)
            expected = {
                "/login": PageKind.LOGIN,
                "/captcha": PageKind.CAPTCHA,
                "/form": PageKind.APPLICATION_FORM,
                "/password": PageKind.LOGIN,
            }
            for path, kind in expected.items():
                page.goto(f"{base_url}{path}")
                obs = observer.observe()
                assert obs.page_kind == kind, (path, obs.page_kind)
                if path == "/password":
                    password_el = obs.elements[0]
                    assert password_el.masked_preview is None
                    assert password_el.value_hash is None
        finally:
            session.close()
    finally:
        server.shutdown()
        server.server_close()
