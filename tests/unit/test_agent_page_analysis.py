"""Regression tests for non-form page detection, anti-fake-review guard, LLM eligibility
analysis, regional 24365 source tagging, and login page classification.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

from backend.app.agent.graph import HybridLangGraphAgent
from backend.app.browser.observer import _infer_page_kind
from backend.app.browser.page_signals import detect_regional_portal_hint, is_non_form_page
from backend.app.config import AppConfig
from backend.app.discovery.adapters import run_source_adapter
from backend.app.discovery.catalog import BUILTIN_SOURCES
from backend.app.domain.models import (
    ObservedElement,
    PageKind,
    PageObservation,
    ToolResult,
)
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.checkpoints import LangGraphCheckpointManager
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.redaction import RedactionGuard
from backend.app.providers.openai_compatible import OpenAICompatibleProvider
from backend.app.providers.schemas import verify_ready_for_review
from backend.app.tasks.agent_activity import describe_task_event
from eval.fixtures.synthetic_data import build_synthetic_resolver


def _el(
    element_id: str,
    *,
    role: str = "textbox",
    tag: str = "input",
    label: str = "",
    name_attr: str | None = None,
    required: bool = False,
    filled: bool = False,
    visible: bool = True,
    input_type: str | None = "text",
) -> ObservedElement:
    return ObservedElement(
        element_id=element_id,
        label=label,
        role=role,
        tag=tag,
        input_type=input_type,
        name_attr=name_attr,
        required=required,
        filled=filled,
        disabled=False,
        visible=visible,
        dom_uid=f"uid-{element_id}",
    )


def _detail_page_obs() -> PageObservation:
    """Reproduces job.ncss.cn/student/jobs/.../detail.html with hidden feedback inputs."""
    return PageObservation(
        observation_id="obs_detail_1",
        page_kind=PageKind.UNKNOWN,
        origin="https://job.ncss.cn:443",
        url_path="/student/jobs/6ap7WZcKiXYZcQT1s5UpAR/detail.html",
        title="平台后端工程师 - 国家24365大学生就业服务平台",
        page_fingerprint="fp-ncss-detail-1",
        elements=[
            # Hidden complaint/feedback modal inputs (visible=False)
            _el("e1", label="问题描述", name_attr="context", required=True, visible=False),
            _el("e2", label="标题", name_attr="description", required=True, visible=False),
            # Visible buttons on the JD page
            _el("e21", role="button", tag="button", label="展开更多", visible=True, input_type=None),
            _el("e22", role="button", tag="button", label="投递简历", visible=True, input_type=None),
        ],
        page_text_excerpt="平台后端工程师 | 清昴智能科技（北京）有限公司 | 来源：安徽省24365大学生就业服务平台 | 投递简历",
    )


def _anhui_login_obs() -> PageObservation:
    """Reproduces graduate.ahbys24365.cn/pages/binduser/index login wall."""
    return PageObservation(
        observation_id="obs_anhui_login_1",
        page_kind=PageKind.LOGIN,
        origin="https://www.graduate.ahbys24365.cn:443",
        url_path="/pages/binduser/index",
        title="登录 - 安徽省24365大学生就业服务平台",
        page_fingerprint="fp-anhui-login-1",
        elements=[
            _el("e1", label="院校", name_attr="school", visible=True),
            _el("e2", label="姓名", name_attr="name", visible=True),
            _el("e3", label="学号", name_attr="student_no", visible=True),
            _el("e4", label="密码", name_attr="password", visible=True, input_type="password"),
            _el("e5", role="button", tag="button", label="登录", visible=True, input_type=None),
        ],
        page_text_excerpt="安徽省24365大学生就业服务平台 | 毕业生登录 | 院校 | 姓名 | 学号 | 密码 | 登录",
    )


def test_verify_ready_for_review_rejects_non_form_and_login_pages() -> None:
    detail_obs = _detail_page_obs()
    assert is_non_form_page(detail_obs) is True
    ok_detail, reasons_detail = verify_ready_for_review(detail_obs)
    assert ok_detail is False
    assert reasons_detail

    login_obs = _anhui_login_obs()
    ok_login, reasons_login = verify_ready_for_review(login_obs)
    assert ok_login is False
    assert any("login" in r.lower() for r in reasons_login)

    # Genuine REVIEW_PAGE (summary screen without inputs) remains valid.
    review_obs = PageObservation(
        observation_id="obs_rev",
        page_kind=PageKind.REVIEW_PAGE,
        origin="http://127.0.0.1:18080",
        url_path="/review",
        title="确认申请信息",
        page_fingerprint="fp-rev",
        elements=[
            _el("e1", role="button", tag="button", label="提交申请", visible=True, input_type=None)
        ],
    )
    ok_rev, reasons_rev = verify_ready_for_review(review_obs)
    assert ok_rev is True and reasons_rev == []


def test_infer_page_kind_detects_binduser_and_regional_portal_hint() -> None:
    assert (
        _infer_page_kind("", "/pages/binduser/index", has_form_inputs=True, password_hint=False)
        == PageKind.LOGIN
    )
    assert (
        _infer_page_kind("", "/pages/custom", has_form_inputs=True, password_hint=True)
        == PageKind.LOGIN
    )
    hint = detect_regional_portal_hint(_anhui_login_obs())
    assert hint is not None
    assert "安徽" in hint or "ahbys24365" in hint or "毕业生登录" in hint


def test_openai_compatible_analyze_page_situation_contract() -> None:
    captured_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_payloads.append(body)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "situation": "eligibility_mismatch",
                                    "eligibility_ok": False,
                                    "headline": "安徽省高校专用平台限制",
                                    "analysis": "当前跳转至安徽省24365大学生就业服务平台，需要安徽省高校学号登录，与你的院校背景不符。",
                                    "suggested_action": "建议取消该任务，改去企业官网直投。",
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            },
        )

    redaction = RedactionGuard()
    provider = OpenAICompatibleProvider(
        base_url="http://127.0.0.1:11434/v1",
        model="deepseek-chat",
        redaction=redaction,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    res = provider.analyze_page_situation(
        origin="https://www.graduate.ahbys24365.cn:443",
        url_path="/pages/binduser/index",
        title="登录 - 安徽省24365大学生就业服务平台",
        page_kind="login",
        page_text_excerpt="安徽省24365大学生就业服务平台 毕业生登录 院校 学号 密码",
        visible_actions=["登录"],
        visible_field_labels=["院校", "姓名", "学号", "密码"],
        target_job={"company": "清昴智能科技（北京）有限公司", "title": "平台后端工程师"},
        candidate_background=["学校：测试理工大学", "学历：本科"],
    )
    assert res is not None
    assert res["situation"] == "eligibility_mismatch"
    assert res["eligibility_ok"] is False
    assert "安徽" in str(res["analysis"])
    assert len(captured_payloads) == 1


class _FakeTools:
    def __init__(self, obs: PageObservation) -> None:
        self._obs = obs
        self.clicks: list[str] = []

    def current_observation(self) -> PageObservation:
        return self._obs

    def observe(self) -> PageObservation:
        return self._obs

    def observe_settled(self, timeout_ms: int = 1000) -> PageObservation:
        _ = timeout_ms
        return self._obs

    def navigate(self, args: Any) -> ToolResult:
        _ = args
        return ToolResult(
            status="ok",
            code="NAVIGATED",
            safe_message="Navigated",
            observation_id=self._obs.observation_id,
            evidence_ref="ev:nav",
        )

    def click(self, args: Any) -> ToolResult:
        self.clicks.append(args.element_id)
        return ToolResult(
            status="ok",
            code="CLICKED",
            safe_message="Clicked",
            observation_id=self._obs.observation_id,
            evidence_ref="ev:click",
        )


class _StubAnalyzerProvider:
    provider_name = "stub:deepseek"

    def __init__(self, reply: dict[str, object]) -> None:
        self._reply = reply
        self.calls: list[dict[str, Any]] = []

    def analyze_page_situation(self, **kwargs: Any) -> dict[str, object]:
        self.calls.append(kwargs)
        return dict(self._reply)


def _make_agent(tmp_path: Path, obs: PageObservation, provider: Any | None = None):
    cfg = AppConfig(app_data_dir=tmp_path, real_site_pilot=True, headless=True)
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    store = TaskStore(db)
    task = store.create_task(
        job_ref="job-ncss-test",
        profile_fixture_ref="live:default",
        apply_url_ref="url:task:test",
        allowed_origin=obs.origin,
        form_type="standard",
        application_key="app-ncss-test",
    )
    task = store.claim_task(task.id, expected_revision=task.revision, lease_owner="w1")
    resolver, redaction = build_synthetic_resolver(base_url=obs.origin)
    tools = _FakeTools(obs)
    cp_mgr = LangGraphCheckpointManager(cfg.checkpoints_db_path)
    review_mgr = SimpleNamespace(create_snapshot=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Must not enter review!")))
    agent = HybridLangGraphAgent(
        store=store,
        tools=tools,  # type: ignore[arg-type]
        resolver=resolver,
        review_manager=review_mgr,  # type: ignore[arg-type]
        checkpoint_manager=cp_mgr,
        redaction=redaction,
        config=cfg,
        provider=provider,
        job_context={"company": "清昴智能科技（北京）有限公司", "title": "平台后端工程师"},
    )
    return store, task, tools, agent, cp_mgr


def test_agent_never_marks_ncss_detail_page_as_completed_and_runs_ai_analysis(tmp_path: Path) -> None:
    obs = _detail_page_obs()
    provider = _StubAnalyzerProvider(
        {
            "situation": "wrong_portal",
            "eligibility_ok": False,
            "headline": "职位详情页且来源为安徽地方平台",
            "analysis": "当前仍是 24365 职位详情页，页面上没有可填写的简历表单；且该岗位来源标注为安徽省24365大学生就业服务平台，跳转后通常仅限安徽省高校学号登录。",
            "suggested_action": "若非安徽高校学生建议直接取消任务，改去清昴智能官网直投。",
        }
    )
    store, task, tools, agent, cp_mgr = _make_agent(tmp_path, obs, provider=provider)
    try:
        outcome = agent.run_until_review_or_wait(task.id, lease_owner="w1", navigate_on_start=False)
        assert outcome.task.state == TaskState.WAITING_HUMAN
        assert tools.clicks == []  # Never blindly clicks "展开更多" on a non-form page
        assert len(provider.calls) == 1
        assert "安徽省24365" in provider.calls[0]["page_text_excerpt"]

        reqs = store.list_human_requests(task.id, status="pending")
        assert len(reqs) == 1
        assert reqs[0].field_key == "portal_open_form"
        assert "⚠️" in str((reqs[0].question_schema or {}).get("question") or "")
        assert "安徽" in str((reqs[0].question_schema or {}).get("question") or "")

        events = store.list_events(task.id)
        analysis_events = [
            ev for ev in events if (ev.payload or {}).get("operation") == "ai_page_analysis"
        ]
        assert len(analysis_events) >= 1
        step = describe_task_event(analysis_events[0])
        assert "AI 页面分析" in step["text"]
    finally:
        cp_mgr.close()


def test_agent_flags_regional_login_portal_even_without_llm(tmp_path: Path) -> None:
    obs = _anhui_login_obs()
    store, task, tools, agent, cp_mgr = _make_agent(tmp_path, obs, provider=None)
    try:
        outcome = agent.run_until_review_or_wait(task.id, lease_owner="w1", navigate_on_start=False)
        assert outcome.task.state == TaskState.WAITING_HUMAN
        reqs = store.list_human_requests(task.id, status="pending")
        assert len(reqs) == 1
        assert reqs[0].kind == "login"
        q = str((reqs[0].question_schema or {}).get("question") or "")
        assert "地方" in q or "学号" in q
        assert "⚠️" in q
    finally:
        cp_mgr.close()


def test_ncss_adapter_tags_regional_sources_name() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "flag": True,
                "data": {
                    "list": [
                        {
                            "jobId": "6ap7WZcKiXYZcQT1s5UpAR",
                            "jobName": "平台后端工程师",
                            "recName": "清昴智能科技（北京）有限公司",
                            "areaCodeName": "北京市",
                            "sourcesName": "安徽省24365大学生就业服务平台",
                        },
                        {
                            "jobId": "NATIONALJOB0001",
                            "jobName": "Java开发工程师",
                            "recName": "某科技公司",
                            "areaCodeName": "上海市",
                            "sourcesName": "国家24365大学生就业服务平台",
                        },
                    ]
                },
            },
        )

    source = next(s for s in BUILTIN_SOURCES if s.id == "ncss")
    outcome = run_source_adapter(
        source,
        keyword="后端",
        city="",
        limit=10,
        timeout_s=5.0,
        transport=httpx.MockTransport(handler),
    )
    assert outcome.status == "ok"
    assert len(outcome.cards) == 2
    assert "可能限本省/本校" in outcome.cards[0].batch_name
    assert "安徽省24365" in outcome.cards[0].batch_name
    assert "可能限本省/本校" not in outcome.cards[1].batch_name
    assert "国家24365" in outcome.cards[1].batch_name
