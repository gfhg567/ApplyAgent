"""Integration tests for Real-Agent V2:
1. Multi-entry generic '+ 添加' button detection via section_hint (fills edu_1 + edu_2)
2. Real-site Chinese submission confirmation & validation-error detection in IsolatedSubmitter
3. In-place live webpage field editing (patch_live_form_field) & continue_fill_open_page
4. Deep AI resume-to-profile structuring (smart_parse_resume_to_profile + /api/v1/resumes/ai-reparse)
5. ChatToolKit live-editing / continue-fill / AI-reparse tools
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.agent.graph import HybridLangGraphAgent
from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.submitter import IsolatedSubmitter
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.domain.state_machine import TaskState
from backend.app.policy.gateway import PolicyGateway
from backend.app.tasks.review import ReviewManager
from backend.app.vault.keyring_store import InMemoryKeyringStore
from tests.integration.test_intelligent_form_filling import _make_pdf


MULTI_EDU_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>校招简历填写</title></head>
<body>
  <form id="apply-form">
    <section>
      <h3>基本信息</h3>
      <label for="full_name">姓名 *</label>
      <input id="full_name" name="full_name" required />
    </section>

    <section id="edu-section">
      <h3>教育经历</h3>
      <div id="edu-rows">
        <div class="edu-row">
          <div><label for="edu_school_0">学校名称 *</label><input id="edu_school_0" name="edu_school_0" required /></div>
          <div><label for="edu_major_0">专业名称 *</label><input id="edu_major_0" name="edu_major_0" required /></div>
          <div><label for="edu_degree_0">学历 *</label><input id="edu_degree_0" name="edu_degree_0" required /></div>
        </div>
      </div>
      <button type="button" id="add-edu-btn" onclick="addEduRow()">+ 添加</button>
    </section>

    <section>
      <h3>校园经历</h3>
      <label for="campus_duty">职位描述</label>
      <textarea id="campus_duty" name="campus_duty"></textarea>
    </section>

    <button type="submit" id="submit-btn">提交申请</button>
  </form>
  <script>
    let eduCount = 1;
    function addEduRow() {
      const idx = eduCount++;
      const div = document.createElement('div');
      div.className = 'edu-row';
      div.innerHTML =
        '<div><label for="edu_school_' + idx + '">学校名称 *</label><input id="edu_school_' + idx + '" name="edu_school_' + idx + '" required /></div>' +
        '<div><label for="edu_major_' + idx + '">专业名称 *</label><input id="edu_major_' + idx + '" name="edu_major_' + idx + '" required /></div>' +
        '<div><label for="edu_degree_' + idx + '">学历 *</label><input id="edu_degree_' + idx + '" name="edu_degree_' + idx + '" required /></div>';
      document.getElementById('edu-rows').appendChild(div);
    }
  </script>
</body>
</html>
"""

SUBMIT_OK_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>在线投递</title></head>
<body>
  <div id="root">
    <form id="f" onsubmit="event.preventDefault(); document.getElementById('root').innerHTML='<h1>投递成功</h1><p>我们已收到您的申请，请留意后续面试通知。</p>';">
      <label for="name">姓名</label><input id="name" name="name" value="测试候选人" />
      <button type="submit">提交申请</button>
    </form>
  </div>
</body>
</html>
"""

SUBMIT_VALIDATION_ERR_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>在线投递</title></head>
<body>
  <form id="f" onsubmit="event.preventDefault(); document.getElementById('err').style.display='block';">
    <label for="name">姓名</label><input id="name" name="name" value="测试候选人" />
    <div id="err" class="form-error" role="alert" style="display:none;color:red;">请填写必填项：毕业时间</div>
    <button type="submit">提交申请</button>
  </form>
</body>
</html>
"""


def _start_static_server(routes: dict[str, str]) -> tuple[ThreadingHTTPServer, str]:
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = routes.get(self.path, "<h1>404</h1>").encode("utf-8")
            self.send_response(200 if self.path in routes else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


def test_generic_add_button_expands_and_fills_both_educations_plus_live_in_place_edit(
    tmp_path: Path,
) -> None:
    """Generic '+ 添加' button inside 教育经历 expands row 2, fills BOTH edu_1 & edu_2, and supports live in-place patching."""
    server, base_url = _start_static_server({"/apply": MULTI_EDU_HTML})
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        bypass_proxy_for_loopback=True,
        real_site_pilot=True,
    )
    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=True,
    )
    try:
        runtime.profile.upsert_confirmed_field(field_key="full_name", value="林知夏", entity_key="self")
        runtime.profile.upsert_confirmed_field(field_key="university", value="星海大学", entity_key="edu_1")
        runtime.profile.upsert_confirmed_field(field_key="major", value="人工智能", entity_key="edu_1")
        runtime.profile.upsert_confirmed_field(field_key="degree", value="硕士", entity_key="edu_1")
        runtime.profile.upsert_confirmed_field(field_key="university", value="南风理工大学", entity_key="edu_2")
        runtime.profile.upsert_confirmed_field(field_key="major", value="自动化", entity_key="edu_2")
        runtime.profile.upsert_confirmed_field(field_key="degree", value="本科", entity_key="edu_2")

        task = runtime.store.create_task(
            job_ref="job:multi-edu",
            profile_fixture_ref="live:default",
            apply_url_ref="url:multi-edu",
            allowed_origin=base_url,
            form_type="standard",
            application_key="multi-edu",
        )
        runtime.resolver.register_url("url:multi-edu", f"{base_url}/apply")
        policy = PolicyGateway(
            allowed_origins={base_url},
            resolver=runtime.resolver,
            config=cfg,
            allow_explicit_loopback=True,
        )
        with BrowserSession(policy=policy, config=cfg) as session:
            observer = PageObserver(session=session, redaction=runtime.redaction)
            tools = BrowserTools(
                session=session,
                observer=observer,
                policy=policy,
                resolver=runtime.resolver,
                redaction=runtime.redaction,
            )
            review_mgr = ReviewManager(
                store=runtime.store,
                session=session,
                resolver=runtime.resolver,
                redaction=runtime.redaction,
            )
            agent = HybridLangGraphAgent(
                store=runtime.store,
                tools=tools,
                resolver=runtime.resolver,
                review_manager=review_mgr,
                checkpoint_manager=runtime.checkpoints,
                redaction=runtime.redaction,
                config=cfg,
                provider=None,
                field_map=runtime._build_field_map_for_task(task),
                fill_context=runtime._build_profile_fill_context(task),
            )
            outcome = agent.run_until_review_or_wait(task.id)
            assert outcome.task.state == TaskState.REVIEW, (
                outcome.task.state,
                outcome.task.error_code,
                [(r.field_key, r.question_schema) for r in runtime.store.list_human_requests(task.id)],
            )
            assert runtime.store.list_human_requests(task.id) == []

            # Verify BOTH edu_1 AND edu_2 were automatically expanded and filled!
            assert session.page.locator('input[name="edu_school_0"]').input_value() == "星海大学"
            assert session.page.locator('input[name="edu_major_0"]').input_value() == "人工智能"
            assert session.page.locator('input[name="edu_degree_0"]').input_value() == "硕士"
            assert session.page.locator('input[name="edu_school_1"]').input_value() == "南风理工大学"
            assert session.page.locator('input[name="edu_major_1"]').input_value() == "自动化"
            assert session.page.locator('input[name="edu_degree_1"]').input_value() == "本科"

            # Now attach the live session to worker & verify IN-PLACE editing without page reload!
            from backend.app.tasks.worker import _LiveBrowserContext

            runtime.worker._sessions[task.id] = _LiveBrowserContext(
                session=session,  # type: ignore[arg-type]
                observer=observer,
                tools=tools,
                review_manager=review_mgr,
                submitter=IsolatedSubmitter(session=session, observer=observer, policy=policy),
                submission_controller=None,  # type: ignore[arg-type]
                used_attachment_refs=[],
                navigated=True,
            )
            polished = "1. 主导策划校级技术沙龙 3 场，累计覆盖 300+ 名师生；2. 统筹 8 人团队完成宣传与现场落地。"
            patch_res = runtime.worker.patch_live_form_field(
                task.id,
                field_label="职位描述",
                value=polished,
                section_hint="校园经历",
            )
            assert patch_res["ok"] is True, patch_res
            assert session.page.locator('textarea[name="campus_duty"]').input_value() == polished
            # Edu rows remained untouched (page was NOT reloaded)!
            assert session.page.locator('input[name="edu_school_1"]').input_value() == "南风理工大学"

            # Verify continue_fill_open_page transitions REVIEW -> QUEUED while preserving open page!
            cont_res = runtime.worker.continue_fill_open_page(task.id)
            assert cont_res["ok"] is True, cont_res
            assert cont_res["state"] == "queued"
            assert runtime.worker._sessions[task.id].navigated is True
            runtime.worker._sessions.pop(task.id, None)
    finally:
        server.shutdown()
        server.server_close()
        runtime.stop()


def test_real_site_submitter_detects_chinese_success_and_validation_errors(
    tmp_path: Path,
) -> None:
    """IsolatedSubmitter distinguishes real-site Chinese receipt text from inline form validation errors."""
    server, base_url = _start_static_server(
        {
            "/ok": SUBMIT_OK_HTML,
            "/err": SUBMIT_VALIDATION_ERR_HTML,
        }
    )
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        bypass_proxy_for_loopback=True,
        real_site_pilot=True,
    )
    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=True,
    )
    try:
        policy = PolicyGateway(
            allowed_origins={base_url},
            resolver=runtime.resolver,
            config=cfg,
            allow_explicit_loopback=True,
        )
        with BrowserSession(policy=policy, config=cfg) as session:
            observer = PageObserver(session=session, redaction=runtime.redaction)
            submitter = IsolatedSubmitter(
                session=session,
                observer=observer,
                policy=policy,
                submit_timeout_ms=600,
            )
            # Case 1: SPA-style Chinese success confirmation without /receipt/ URL change
            session.page.goto(f"{base_url}/ok")
            res_ok = submitter.execute_single_submit(
                expected_origin=base_url,
                expected_application_key="app-ok-1",
            )
            assert res_ok.outcome == "receipt_verified", res_ok
            assert res_ok.receipt_id and res_ok.receipt_id.startswith("rcpt-")

            # Case 2: Form stays on page with visible validation error
            session.page.goto(f"{base_url}/err")
            res_err = submitter.execute_single_submit(
                expected_origin=base_url,
                expected_application_key="app-err-1",
            )
            assert res_err.outcome == "explicit_failure", res_err
            assert "毕业时间" in res_err.safe_message
    finally:
        server.shutdown()
        server.server_close()
        runtime.stop()


def test_ai_deep_resume_reparse_api_and_new_chat_tools(tmp_path: Path) -> None:
    """POST /api/v1/resumes/ai-reparse cleans & structures profile + ChatToolKit exposes all 3 new tools."""
    cfg = AppConfig(app_data_dir=tmp_path / "app-data", headless=True, real_site_pilot=True)
    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=True,
    )
    try:
        pdf = _make_pdf(
            [
                "林知夏",
                "教育背景",
                "星海大学 | 人工智能 · 硕士  2025.09 - 2028.06",
                "南风理工大学 | 自动化 · 本科  2021.09 - 2025.06",
                "项目经历",
                "多智能体网申助手  2026.03 - 2026.07",
                "英语六级 CET-6 549分",
            ]
        )
        runtime.profile.import_resume_pdf(pdf_bytes=pdf, display_name="resume.pdf")
        # Pre-seed stale broken regex blob proj_3 without project_name
        runtime.profile.upsert_confirmed_field(
            field_key="project_experience",
            entity_key="proj_3",
            value="stale raw regex dump",
        )

        class _StructuredProvider:
            provider_name = "mock:structured"

            def extract_resume_structured(self, *, resume_text: str):
                assert "星海大学" in resume_text
                return {
                    "education": [
                        {
                            "school": "星海大学",
                            "major": "人工智能",
                            "degree": "硕士",
                            "academic_degree": "硕士",
                            "study_form": "推免",
                            "start_date": "2025-09",
                            "end_date": "2028-06",
                            "rank": "前5%",
                        },
                        {
                            "school": "南风理工大学",
                            "major": "自动化",
                            "degree": "本科",
                            "academic_degree": "学士",
                            "study_form": "全日制",
                            "start_date": "2021-09",
                            "end_date": "2025-06",
                            "gpa": "4.0/5.0",
                        },
                    ],
                    "projects": [
                        {
                            "name": "多智能体网申助手",
                            "role": "核心开发",
                            "start_date": "2026-03",
                            "end_date": "2026-07",
                            "summary": "实现混合规则与LLM自动填表。",
                        }
                    ],
                    "awards": [
                        {"name": "国家奖学金", "type": "奖学金", "level": "国家级", "date": "2024-10"},
                        {"name": "数学建模一等奖", "competition": "全国数模", "type": "学科竞赛", "level": "国家级", "rank": "一等奖", "date": "2023-11"},
                    ],
                    "languages": [
                        {"language": "英语", "certificate": "CET-6", "score": "549", "proficiency": "熟练"}
                    ],
                    "skills": ["Python", "PyTorch"],
                    "summary": "聚焦大模型应用与 Agent 工程。",
                }

        runtime.get_planner_provider = lambda: _StructuredProvider()  # type: ignore[method-assign]

        app = create_app(runtime)
        client = TestClient(app, base_url="http://127.0.0.1:8000")
        headers = {"Authorization": f"Bearer {runtime.session_token}"}
        resp = client.post("/api/v1/resumes/ai-reparse", headers=headers)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["ok"] is True
        assert data["updated_count"] >= 20
        assert data["sections"]["education"] == 2
        assert data["sections"]["awards"] == 2

        # Verify normalized study_form ("推免" -> "全日制"), accurate edu_2 date, lang_1, and stale proj_3 pruned!
        assert runtime.profile.get_confirmed_value("study_form", entity_key="edu_1")[0] == "全日制"  # type: ignore[index]
        assert runtime.profile.get_confirmed_value("graduation_date", entity_key="edu_2")[0] == "2025-06"  # type: ignore[index]
        assert runtime.profile.get_confirmed_value("certificate", entity_key="lang_1")[0] == "CET-6"  # type: ignore[index]
        assert runtime.profile.get_confirmed_value("project_experience", entity_key="proj_3") is None

        # Verify ChatToolKit exposes and executes the 3 new tools
        from backend.app.chat.agent import ChatToolKit

        toolkit = ChatToolKit(
            store=runtime.store,
            registry=runtime.registry,
            profile=runtime.profile,
            memory=runtime.memory,
            redaction=runtime.redaction,
            worker=runtime.worker,
            task_id="task-demo",
            patch_live_field_fn=runtime.worker.patch_live_form_field,
            continue_fill_page_fn=runtime.worker.continue_fill_open_page,
            reparse_resume_fn=runtime.smart_parse_resume_to_profile,
        )
        tool_names = set(toolkit._handlers.keys())
        assert "update_live_form_field" in tool_names
        assert "continue_fill_current_page" in tool_names
        assert "reparse_resume_with_ai" in tool_names

        reparse_tool_res = toolkit.run("reparse_resume_with_ai", {})
        assert reparse_tool_res["ok"] is True
    finally:
        runtime.stop()


def test_real_site_verification_opens_apply_url_and_supports_manual_resolution(
    tmp_path: Path,
) -> None:
    """Real-site verification restores verifying URLs, opens real apply_url (never about:blank), and supports manual resolve."""
    already_applied_html = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>三一岗位详情</title></head>
<body><div class="notice">您已投递过该职位，请前往应聘记录查看进度。</div></body>
</html>"""
    server, base_url = _start_static_server({"/campus/job/123": already_applied_html})
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        bypass_proxy_for_loopback=True,
        real_site_pilot=True,
    )
    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=True,
    )
    try:
        job = runtime.registry.import_job(
            company_name="重能公司",
            title="AI应用（实习）",
            apply_url=f"{base_url}/campus/job/123",
            allow_loopback=True,
        )
        t1 = runtime.store.create_task(
            job_ref=job.job.id,
            profile_fixture_ref="live:default",
            apply_url_ref="url:task:t1",
            allowed_origin=base_url,
            form_type="standard",
            application_key="app-verify-1",
        )
        # Transition t1 into VERIFYING via valid state transitions
        t1 = runtime.store.transition_state(t1.id, expected_revision=t1.revision, target_state=TaskState.RUNNING)
        t1 = runtime.store.transition_state(t1.id, expected_revision=t1.revision, target_state=TaskState.REVIEW)
        t1 = runtime.store.transition_state(t1.id, expected_revision=t1.revision, target_state=TaskState.SUBMITTING)
        t1 = runtime.store.transition_state(t1.id, expected_revision=t1.revision, target_state=TaskState.VERIFYING)

        # Simulate process restart: resolver has NO URLs until _restore_task_urls() runs!
        assert not runtime.resolver.has_url(t1.apply_url_ref)
        runtime._restore_task_urls()
        assert runtime.resolver.has_url(f"url:task:{t1.id}")

        # Verify check_applications_page in real_site_mode navigates to the REAL apply_url and detects "您已投递过该职位"
        policy = PolicyGateway(
            allowed_origins={base_url},
            resolver=runtime.resolver,
            config=cfg,
            allow_explicit_loopback=True,
        )
        with BrowserSession(policy=policy, config=cfg) as session:
            observer = PageObserver(session=session, redaction=runtime.redaction)
            submitter = IsolatedSubmitter(session=session, observer=observer, policy=policy)
            found, rcpt_id = submitter.check_applications_page(
                applications_url_ref="url:applications",
                expected_application_key=t1.application_key,
                fallback_apply_url_ref=f"url:task:{t1.id}",
                real_site_mode=True,
            )
            assert found is True
            assert rcpt_id and rcpt_id.startswith("rcpt-")
            assert "/campus/job/123" in session.page.url

        # Verify manual resolution API (verifying -> failed so user can retry, and verifying -> succeeded)
        app = create_app(runtime)
        client = TestClient(app, base_url="http://127.0.0.1:8000")
        headers = {"Authorization": f"Bearer {runtime.session_token}"}
        resp_fail = client.post(
            f"/api/v1/tasks/{t1.id}/verify",
            headers=headers,
            json={"expected_revision": t1.revision, "manual_outcome": "failed"},
        )
        assert resp_fail.status_code == 202, resp_fail.text
        assert resp_fail.json()["state"] == "failed"

        t2 = runtime.store.create_task(
            job_ref=job.job.id,
            profile_fixture_ref="live:default",
            apply_url_ref="url:task:t2",
            allowed_origin=base_url,
            form_type="standard",
            application_key="app-verify-2",
        )
        t2 = runtime.store.transition_state(t2.id, expected_revision=t2.revision, target_state=TaskState.RUNNING)
        t2 = runtime.store.transition_state(t2.id, expected_revision=t2.revision, target_state=TaskState.REVIEW)
        t2 = runtime.store.transition_state(t2.id, expected_revision=t2.revision, target_state=TaskState.SUBMITTING)
        t2 = runtime.store.transition_state(t2.id, expected_revision=t2.revision, target_state=TaskState.VERIFYING)
        resp_ok = client.post(
            f"/api/v1/tasks/{t2.id}/verify",
            headers=headers,
            json={"expected_revision": t2.revision, "manual_outcome": "succeeded"},
        )
        assert resp_ok.status_code == 202, resp_ok.text
        assert resp_ok.json()["state"] == "succeeded"
    finally:
        server.shutdown()
        server.server_close()
        runtime.stop()


def test_universal_observer_beisen_deep_nesting_and_div_span_add_button_fills_both_educations(
    tmp_path: Path,
) -> None:
    """Real Beisen/Phoenix pattern: 20-div-deep controls + clickable <div/span>+ 添加</span> + sidebar TOC -> expands & fills BOTH edu_1 & edu_2."""
    def _wrap_deep(inner: str, depth: int = 18) -> str:
        return ("<div>" * depth) + inner + ("</div>" * depth)

    row0_html = (
        _wrap_deep('<div class="form-item"><div class="form-item__title"><span class="form-item__text">学校名称</span></div><input name="edu_school_0" required /></div>', 18)
        + _wrap_deep('<div class="form-item"><div class="form-item__title"><span class="form-item__text">专业名称</span></div><input name="edu_major_0" required /></div>', 18)
        + _wrap_deep('<div class="form-item"><div class="form-item__title"><span class="form-item__text">学历</span></div><input name="edu_degree_0" required /></div>', 18)
        + _wrap_deep('<div class="form-item"><div class="form-item__title"><span class="form-item__text">成绩排名</span></div><input name="edu_rank_0" required /></div>', 18)
    )
    beisen_html = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"><title>北森风格多段嵌套表单</title>
<style>
  .anchor-sidebar {{ position: fixed; left: 0; top: 80px; width: 140px; }}
  .tabs {{ display: flex; gap: 16px; }}
  .add-wrap {{ cursor: pointer; color: #1677ff; display: inline-block; padding: 6px 12px; }}
</style>
</head>
<body>
  <nav class="anchor-sidebar">
    <div>基本信息</div><div>教育经历</div><div>实习经历</div>
  </nav>
  <div class="tabs"><span>基本信息</span><span>教育经历</span><span>实习经历</span></div>

  <main style="margin-left:180px;">
    <form id="beisen-form">
      <div class="block-head">基本信息</div>
      <div class="form-item"><div class="form-item__title"><span class="form-item__text">姓名</span></div><input name="full_name" required /></div>

      <div class="block-head" style="margin-top:40px;">教育经历</div>
      <div id="edu-container">{row0_html}</div>
      <div class="add-wrap" id="beisen-add-edu" onclick="addBeisenEdu()"><i>+</i><span>添加</span></div>

      <div class="block-head" style="margin-top:40px;">实习经历</div>
      <div class="form-item"><div class="form-item__title"><span class="form-item__text">单位名称</span></div><input name="work_company" value="无" /></div>

      <button type="submit">提交申请</button>
    </form>
  </main>
  <script>
    let n = 1;
    function wrapDeep(html) {{
      let out = html;
      for (let i = 0; i < 18; i++) out = '<div>' + out + '</div>';
      return out;
    }}
    function addBeisenEdu() {{
      const idx = n++;
      const block = document.createElement('div');
      block.innerHTML =
        wrapDeep('<div class="form-item"><div class="form-item__title"><span class="form-item__text">学校名称</span></div><input name="edu_school_' + idx + '" required /></div>') +
        wrapDeep('<div class="form-item"><div class="form-item__title"><span class="form-item__text">专业名称</span></div><input name="edu_major_' + idx + '" required /></div>') +
        wrapDeep('<div class="form-item"><div class="form-item__title"><span class="form-item__text">学历</span></div><input name="edu_degree_' + idx + '" required /></div>') +
        wrapDeep('<div class="form-item"><div class="form-item__title"><span class="form-item__text">成绩排名</span></div><input name="edu_rank_' + idx + '" required /></div>');
      document.getElementById('edu-container').appendChild(block);
    }}
  </script>
</body>
</html>"""

    server, base_url = _start_static_server({"/beisen": beisen_html})
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        bypass_proxy_for_loopback=True,
        real_site_pilot=True,
    )
    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=True,
    )
    try:
        runtime.profile.upsert_confirmed_field(field_key="full_name", value="林知夏", entity_key="self")
        runtime.profile.upsert_confirmed_field(field_key="university", value="星海大学", entity_key="edu_1")
        runtime.profile.upsert_confirmed_field(field_key="major", value="信息与通信工程", entity_key="edu_1")
        runtime.profile.upsert_confirmed_field(field_key="degree", value="硕士", entity_key="edu_1")
        runtime.profile.upsert_confirmed_field(field_key="rank", value="前5%", entity_key="edu_1")
        runtime.profile.upsert_confirmed_field(field_key="university", value="南风大学", entity_key="edu_2")
        runtime.profile.upsert_confirmed_field(field_key="major", value="自动化", entity_key="edu_2")
        runtime.profile.upsert_confirmed_field(field_key="degree", value="本科", entity_key="edu_2")
        runtime.profile.upsert_confirmed_field(field_key="rank", value="5/116", entity_key="edu_2")

        task = runtime.store.create_task(
            job_ref="job:beisen-deep",
            profile_fixture_ref="live:default",
            apply_url_ref="url:beisen-deep",
            allowed_origin=base_url,
            form_type="standard",
            application_key="beisen-deep",
        )
        runtime.resolver.register_url("url:beisen-deep", f"{base_url}/beisen")
        policy = PolicyGateway(
            allowed_origins={base_url},
            resolver=runtime.resolver,
            config=cfg,
            allow_explicit_loopback=True,
        )
        with BrowserSession(policy=policy, config=cfg) as session:
            observer = PageObserver(session=session, redaction=runtime.redaction)
            tools = BrowserTools(
                session=session,
                observer=observer,
                policy=policy,
                resolver=runtime.resolver,
                redaction=runtime.redaction,
            )
            review_mgr = ReviewManager(
                store=runtime.store,
                session=session,
                resolver=runtime.resolver,
                redaction=runtime.redaction,
            )
            agent = HybridLangGraphAgent(
                store=runtime.store,
                tools=tools,
                resolver=runtime.resolver,
                review_manager=review_mgr,
                checkpoint_manager=runtime.checkpoints,
                redaction=runtime.redaction,
                config=cfg,
                provider=None,
                field_map=runtime._build_field_map_for_task(task),
                fill_context=runtime._build_profile_fill_context(task),
            )
            outcome = agent.run_until_review_or_wait(task.id)
            assert outcome.task.state == TaskState.REVIEW, (
                outcome.task.state,
                outcome.task.error_code,
                [(r.field_key, r.question_schema) for r in runtime.store.list_human_requests(task.id)],
            )
            # BOTH 20-div-deep education entries must be expanded via <div/span> and completely filled!
            assert session.page.locator('input[name="edu_school_0"]').input_value() == "星海大学"
            assert session.page.locator('input[name="edu_major_0"]').input_value() == "信息与通信工程"
            assert session.page.locator('input[name="edu_rank_0"]').input_value() == "前5%"
            assert session.page.locator('input[name="edu_school_1"]').input_value() == "南风大学"
            assert session.page.locator('input[name="edu_major_1"]').input_value() == "自动化"
            assert session.page.locator('input[name="edu_degree_1"]').input_value() == "本科"
            assert session.page.locator('input[name="edu_rank_1"]').input_value() == "5/116"
    finally:
        server.shutdown()
        server.server_close()
        runtime.stop()
