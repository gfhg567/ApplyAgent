"""Arbitrary HTTPS site authorization, public subresource guard, and real-site AI planning."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.agent.graph import HybridLangGraphAgent
from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.domain.exceptions import PolicyDeniedError
from backend.app.domain.models import SensitivityLevel
from backend.app.domain.state_machine import TaskState
from backend.app.memory.profile_entries import EntryBinding, ProfileFillContext
from backend.app.persistence.checkpoints import LangGraphCheckpointManager
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.gateway import PolicyGateway
from backend.app.policy.redaction import RedactionGuard
from backend.app.providers.schemas import parse_action_plan
from backend.app.tasks.review import ReviewManager
from backend.app.vault.keyring_store import InMemoryKeyringStore
from eval.fixtures.synthetic_data import build_synthetic_resolver

PAGE1_HTML = """<!doctype html><html><head><title>校园招聘申请</title></head><body>
<form>
  <label for="name">姓名</label><input id="name" name="full_name" required />
  <label for="city">期望工作城市</label>
  <select id="city" name="city" required>
    <option value="">请选择</option>
    <option value="bj">北京</option>
    <option value="sz">深圳</option>
    <option value="gz">广州</option>
  </select>
  <label for="why">为什么申请这个岗位</label>
  <textarea id="why" name="why_company" required></textarea>
</form>
</body></html>"""

PAGE2_HTML = """<!doctype html><html><head><title>校园招聘申请</title></head><body>
<form>
  <label for="name">姓名</label><input id="name" name="full_name" required />
  <label for="why">为什么申请这个岗位</label>
  <textarea id="why" name="why_company" required></textarea>
</form>
</body></html>"""


class _ApplicationPageHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        html = PAGE1_HTML if self.path.startswith("/form1") else PAGE2_HTML
        data = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


def _create_task(client: TestClient, headers: dict[str, str], url: str, **extra: object):
    payload: dict[str, object] = {
        "apply_url": url,
        "company_name": "示例企业",
        "title": "后端工程师",
    }
    payload.update(extra)
    return client.post("/api/v1/tasks", headers=headers, json=payload)


def test_arbitrary_https_site_requires_explicit_authorization_and_is_revocable(
    tmp_path: Path,
) -> None:
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        real_site_pilot=True,
        real_site_allowed_origins=(),
    )
    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    url = "https://careers.example.com/apply/123"

    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        # First visit to an arbitrary https origin without consent is denied.
        denied = _create_task(client, headers, url)
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "POLICY_DENIED"

        # Non-https remote links are rejected even with consent.
        insecure = _create_task(
            client, headers, "http://careers.example.com/apply/123", site_authorized=True
        )
        assert insecure.status_code == 403
        assert insecure.json()["error"]["code"] == "POLICY_DENIED"

        # Explicit authorization creates the task and persists the origin.
        created = _create_task(client, headers, url, site_authorized=True)
        assert created.status_code == 201, created.text
        sites = client.get("/api/v1/sites/authorized", headers=headers)
        assert sites.status_code == 200
        items = sites.json()["items"]
        assert [item["origin"] for item in items] == ["https://careers.example.com:443"]
        assert items[0]["host"] == "careers.example.com"

        # Subsequent tasks on the persisted authorized origin need no re-confirmation.
        again = _create_task(client, headers, url, confirm_duplicate=True)
        assert again.status_code == 201, again.text
        refreshed = client.get("/api/v1/sites/authorized", headers=headers).json()["items"]
        assert refreshed[0]["last_used_at"] >= items[0]["last_used_at"]

        # Revocation removes the persisted consent; new tasks are denied again.
        revoked = client.post(
            "/api/v1/sites/authorized/revoke",
            headers=headers,
            json={"origin": "https://careers.example.com:443"},
        )
        assert revoked.status_code == 200
        assert revoked.json() == {"origin": "https://careers.example.com:443", "revoked": True}
        assert client.get("/api/v1/sites/authorized", headers=headers).json()["items"] == []
        after_revoke = _create_task(client, headers, url, confirm_duplicate=True)
        assert after_revoke.status_code == 403
        assert after_revoke.json()["error"]["code"] == "POLICY_DENIED"

        # Invalid revoke payload is a clean validation error.
        bad = client.post(
            "/api/v1/sites/authorized/revoke",
            headers=headers,
            json={"origin": "http://careers.example.com:80"},
        )
        assert bad.status_code == 400
        assert bad.json()["error"]["code"] == "INVALID_INPUT"


def test_real_site_mode_off_still_denies_remote_even_with_authorization(tmp_path: Path) -> None:
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data", real_site_pilot=False),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        denied = _create_task(
            client,
            headers,
            "https://careers.example.com/apply/123",
            site_authorized=True,
        )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "POLICY_DENIED"


def test_gateway_public_subresources_only_when_enabled_and_never_private(tmp_path: Path) -> None:
    cfg = AppConfig(app_data_dir=tmp_path / "app-data")
    resolver, _ = build_synthetic_resolver(
        base_url="http://127.0.0.1:9", files_dir=tmp_path / "files"
    )
    exact = PolicyGateway(
        allowed_origins={"https://careers.example.com:443"},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=False,
    )
    with pytest.raises(PolicyDeniedError):
        exact.authorize_subresource_url("https://cdn.other.example/app.js")

    real = PolicyGateway(
        allowed_origins={"https://careers.example.com:443"},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=False,
        allow_public_network=True,
    )
    assert real.authorize_subresource_url("https://cdn.other.example/app.js") == (
        "https://cdn.other.example:443"
    )
    # Programmatic navigation still requires the exact task origin.
    with pytest.raises(PolicyDeniedError):
        real.authorize_url("https://cdn.other.example/app.js")
    # Private/loopback hosts remain blocked even when public subresources are allowed.
    for private_url in (
        "http://127.0.0.1:8080/x",
        "http://localhost:9000/x",
        "http://10.0.0.5/x",
    ):
        with pytest.raises(PolicyDeniedError):
            real.authorize_subresource_url(private_url)


class _RealSiteAiReplayProvider:
    provider_name = "fake:cloud-real-site"

    def __init__(self) -> None:
        self.calls: list[object] = []

    def plan_next_action(self, context):
        self.calls.append(context)
        assert "CANARY-ID-9988776655" not in context.user_payload
        assert "13900001234" not in context.user_payload
        assert "[FACT_REFS]" in context.user_payload
        assert "edu_1.university" in context.user_payload
        assert "星海理工大学" in context.user_payload
        start_marker = "[UNTRUSTED_PAGE_DATA_START]\n"
        end_marker = "\n[UNTRUSTED_PAGE_DATA_END]"
        raw_obs = context.user_payload.split(start_marker, 1)[1].split(end_marker, 1)[0]
        obs_dict = json.loads(raw_obs)
        obs_id = obs_dict["observation_id"]
        for el in obs_dict["elements"]:
            if el.get("filled"):
                continue
            if el.get("label") == "期望工作城市" and el.get("role") == "combobox":
                option = next(o for o in el["options"] if o["label"] == "深圳")
                return parse_action_plan(
                    {
                        "kind": "tool_call",
                        "tool": "select",
                        "arguments": {
                            "observation_id": obs_id,
                            "element_id": el["element_id"],
                            "option_id": option["option_id"],
                        },
                        "rationale": "匹配期望城市选项",
                    }
                )
            if el.get("label") == "为什么申请这个岗位":
                return parse_action_plan(
                    {
                        "kind": "ask_human",
                        "request_kind": "missing_field",
                        "field_key": "why_company",
                        "reason_code": "OPEN_QUESTION",
                        "question": "请确认申请理由",
                        "field_label": "为什么申请这个岗位",
                        "suggested_answer": "我对贵公司的技术方向很感兴趣，希望贡献自己的后端开发能力。",
                    }
                )
        return parse_action_plan(
            {"kind": "ready_for_review", "summary": "所有字段已填写完成"}
        )


def _build_agent(
    *,
    cfg: AppConfig,
    session: BrowserSession,
    resolver,
    redaction: RedactionGuard,
    store: TaskStore,
    cp_mgr: LangGraphCheckpointManager,
    provider,
    field_map: dict[str, tuple[str, str]],
    fill_context: ProfileFillContext | None = None,
) -> HybridLangGraphAgent:
    policy = session._policy  # reuse the exact same gateway instance
    observer = PageObserver(session=session, redaction=redaction)
    tools = BrowserTools(
        session=session,
        observer=observer,
        policy=policy,
        resolver=resolver,
        redaction=redaction,
    )
    review_mgr = ReviewManager(store=store, session=session, resolver=resolver, redaction=redaction)
    return HybridLangGraphAgent(
        store=store,
        tools=tools,
        resolver=resolver,
        review_manager=review_mgr,
        checkpoint_manager=cp_mgr,
        redaction=redaction,
        config=cfg,
        provider=provider,
        field_map=field_map,
        fill_context=fill_context,
    )


def test_real_site_ai_drafts_open_question_selects_option_and_reuses_memory(
    tmp_path: Path,
) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ApplicationPageHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        cfg = AppConfig(
            app_data_dir=tmp_path / "app-data",
            real_site_pilot=True,
            headless=True,
            bypass_proxy_for_loopback=True,
            browser_timeout_ms=8_000,
            navigation_timeout_ms=10_000,
        )
        db = SQLiteDatabase(cfg.db_path)
        run_migrations(db)
        resolver, redaction = build_synthetic_resolver(
            base_url=base_url, files_dir=tmp_path / "files"
        )
        resolver.register_field("fixture:profile:full_name", "林知夏")
        resolver.register_field("fixture:profile:preferred_city", "火星")
        resolver.register_field(
            "fixture:profile:id_number",
            "CANARY-ID-9988776655",
            sensitivity=SensitivityLevel.SECRET,
        )
        resolver.register_field(
            "fixture:profile:phone", "13900001234", sensitivity=SensitivityLevel.PRIVATE
        )
        resolver.register_field("profile:edu_1:university", "星海理工大学")
        fill_context = ProfileFillContext(
            entries={
                "university": [
                    EntryBinding(
                        unique_key="edu_1.university",
                        field_key="university",
                        entity_key="edu_1",
                        ref="profile:edu_1:university",
                    )
                ]
            }
        )
        resolver.register_url("url:ai1", f"{base_url}/form1")
        resolver.register_url("url:ai2", f"{base_url}/form2")
        policy = PolicyGateway(
            allowed_origins={base_url},
            resolver=resolver,
            config=cfg,
            allow_explicit_loopback=True,
        )
        store = TaskStore(db, redaction=redaction)
        field_map = {
            "full_name": ("full_name", "fixture:profile:full_name"),
            "姓名": ("full_name", "fixture:profile:full_name"),
            "preferred_city": ("preferred_city", "fixture:profile:preferred_city"),
            "期望工作城市": ("preferred_city", "fixture:profile:preferred_city"),
        }
        provider = _RealSiteAiReplayProvider()

        with LangGraphCheckpointManager(cfg.checkpoints_db_path) as cp_mgr:
            with BrowserSession(policy=policy, config=cfg) as session:
                task = store.create_task(
                    job_ref="eval:AO1",
                    profile_fixture_ref="fixture:default",
                    apply_url_ref="url:ai1",
                    allowed_origin=base_url,
                    form_type="standard",
                    application_key="ai-open-1",
                )
                agent = _build_agent(
                    cfg=cfg,
                    session=session,
                    resolver=resolver,
                    redaction=redaction,
                    store=store,
                    cp_mgr=cp_mgr,
                    provider=provider,
                    field_map=field_map,
                    fill_context=fill_context,
                )
                out1 = agent.run_until_review_or_wait(task.id)
                assert out1.task.state == TaskState.WAITING_HUMAN
                assert len(provider.calls) >= 2  # select match + open-question draft
                assert session.page.locator("#city").input_value() == "sz"
                assert session.page.locator("#name").input_value() == "林知夏"

                reqs = store.list_human_requests(task.id, status="pending")
                assert len(reqs) == 1
                req = reqs[0]
                assert req.field_key == "why_company"
                assert req.field_label == "为什么申请这个岗位"
                assert req.question_schema.get("question") == "请确认申请理由"
                suggestion = str(req.question_schema.get("suggested_answer") or "")
                assert "技术方向" in suggestion

                # Simulate the user confirming/editing the AI draft in the inbox.
                answer_text = "我认同贵公司技术方向，希望在实际项目中提升后端能力。"
                resolver.register_field("live:why_company", answer_text)
                store.resolve_human_request(
                    task_id=task.id,
                    request_id=req.id,
                    answer_ref="live:why_company",
                    remember_scope="profile",
                    expected_task_revision=out1.task.revision,
                )
                out2 = agent.run_until_review_or_wait(task.id, navigate_on_start=False)
                assert out2.task.state == TaskState.REVIEW
                assert session.page.locator("#why").input_value() == answer_text
                assert provider.calls[-1]  # no extra human request needed

                # Second task on a new page reuses the confirmed "live:why_company" fact
                # deterministically even when no model provider is configured.
                task2 = store.create_task(
                    job_ref="eval:AO2",
                    profile_fixture_ref="fixture:default",
                    apply_url_ref="url:ai2",
                    allowed_origin=base_url,
                    form_type="standard",
                    application_key="ai-open-2",
                )
                agent2 = _build_agent(
                    cfg=cfg,
                    session=session,
                    resolver=resolver,
                    redaction=redaction,
                    store=store,
                    cp_mgr=cp_mgr,
                    provider=None,
                    field_map=field_map,
                )
                # Fresh agent/cp uses the same thread checkpoint store keyed by task thread_id.
                out3 = agent2.run_until_review_or_wait(task2.id)
                assert out3.task.state == TaskState.REVIEW
                assert session.page.locator("#why").input_value() == answer_text
                assert session.page.locator("#name").input_value() == "林知夏"
                assert cp_mgr.scan_for_canaries(redaction) == []
    finally:
        server.shutdown()
        server.server_close()


def test_human_request_api_exposes_ai_suggested_answer(tmp_path: Path) -> None:
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        real_site_pilot=True,
        real_site_allowed_origins=("https://careers.example.com",),
    )
    runtime = AppRuntime(
        config=cfg, keyring_store=InMemoryKeyringStore(), allow_explicit_loopback=False
    )
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        created = _create_task(client, headers, "https://careers.example.com/apply/9")
        assert created.status_code == 201
        task_id = created.json()["task_id"]
        runtime.store.create_or_get_human_request(
            task_id=task_id,
            request_key="missing_field:why_company",
            kind="missing_field",
            field_key="why_company",
            field_label="为什么申请这个岗位",
            required=True,
            question_schema={
                "question": "请确认申请理由",
                "suggested_answer": "AI 草拟的申请理由",
            },
        )
        listed = client.get(f"/api/v1/tasks/{task_id}/requests", headers=headers)
        assert listed.status_code == 200
        item = listed.json()["items"][0]
        assert item["field_label"] == "为什么申请这个岗位"
        assert item["question"] == "请确认申请理由"
        assert item["suggested_answer"] == "AI 草拟的申请理由"
