"""Integration tests for Internal Agent Intelligence Upgrades (Phases 1 & 2).

Covers:
1. Per-session unique observation IDs preventing cross-run human_request collisions (no running hang).
2. Automatic latest-resume attachment resolution on ``live:default`` tasks & auditor file_input guard.
3. Context anti-poisoning: stale ``consumed``/``invalid`` review snapshots excluded; live blocks first.
4. Unified LivePageToolBridge: block-grouped observe, precise Row #1 vs Row #2 edit + DOM read-back,
   in-place PDF upload, safe empty-block removal, and hard submit-button blocking.
5. Education-stage entity cross-linking (Master's vs Bachelor's awards) & automatic empty-internship
   block deletion during auto-filling.
6. Structured SiteExperienceService option mapping lookup + failure reflection format adaptation.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from backend.app.agent.form_blocks import (
    cross_link_stage_facts,
    format_stage_linked_hints,
    group_observation_blocks,
)
from backend.app.agent.graph import HybridLangGraphAgent
from backend.app.agent.tool_core import LivePageToolBridge
from backend.app.api.runtime import AppRuntime
from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.tools import BrowserTools
from backend.app.chat.context import build_chat_context_summary, summarize_task_review
from backend.app.config import AppConfig
from backend.app.policy.gateway import PolicyGateway
from backend.app.tasks.review import ReviewManager
from backend.app.tasks.worker import _LiveBrowserContext

_MULTI_BLOCK_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>智能网申测试页</title></head>
<body data-page-kind="application_form">
  <form id="app-form">
    <section class="card">
      <h3>教育经历</h3>
      <div class="edu-block" data-idx="1">
        <div class="form-item">
          <div class="form-item__title"><span class="form-item__text">* 学校名称</span></div>
          <input name="edu_school_1" value="星海大学" required />
        </div>
        <div class="form-item">
          <div class="form-item__title"><span class="form-item__text">* 学历</span></div>
          <input name="edu_deg_1" value="硕士研究生" required />
        </div>
        <div class="form-item">
          <div class="form-item__title"><span class="form-item__text">奖项名称</span></div>
          <input name="edu_award_1" value="" />
        </div>
      </div>
      <div class="edu-block" data-idx="2">
        <div class="form-item">
          <div class="form-item__title"><span class="form-item__text">* 学校名称</span></div>
          <input name="edu_school_2" value="南风理工大学" required />
        </div>
        <div class="form-item">
          <div class="form-item__title"><span class="form-item__text">* 学历</span></div>
          <input name="edu_deg_2" value="本科" required />
        </div>
        <div class="form-item">
          <div class="form-item__title"><span class="form-item__text">奖项名称</span></div>
          <input name="edu_award_2" value="" />
        </div>
      </div>
    </section>

    <section class="card" id="intern-sec">
      <h3>实习经历</h3>
      <div id="intern-block-1">
        <span class="btn-del" style="cursor:pointer" onclick="document.getElementById('intern-block-1').remove()">删除</span>
        <div class="form-item">
          <div class="form-item__title"><span class="form-item__text">* 公司名称</span></div>
          <input name="intern_company" value="" required />
        </div>
        <div class="form-item">
          <div class="form-item__title"><span class="form-item__text">* 开始时间</span></div>
          <input name="intern_start" value="" required />
        </div>
      </div>
    </section>

    <section class="card">
      <h3>附件上传</h3>
      <div class="form-item">
        <div class="form-item__title"><span class="form-item__text">* 简历附件</span></div>
        <input type="file" name="resume_file" required />
      </div>
    </section>

    <button type="submit" id="final-submit">提交申请</button>
  </form>
</body>
</html>
"""


def _serve_html(html: str) -> tuple[ThreadingHTTPServer, str, str]:
    raw = html.encode("utf-8")

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{port}"
    return server, origin, f"{origin}/apply"


def _minimal_pdf_bytes() -> bytes:
    return (
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Count 1/Kids[3 0 R]>>endobj\n"
        b"3 0 obj<</Type/Page/MediaBox[0 0 200 200]/Parent 2 0 R>>endobj\n"
        b"xref\n0 4\n0000000000 65535 f \n0000000009 00000 n \n"
        b"0000000058 00000 n \n0000000115 00000 n \n"
        b"trailer<</Size 4/Root 1 0 R>>\nstartxref\n182\n%%EOF\n"
    )


def _make_runtime(tmp_path: Path) -> tuple[AppConfig, AppRuntime]:
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        real_site_pilot=True,
        headless=True,
    )
    return cfg, AppRuntime(config=cfg, allow_explicit_loopback=True)


def test_stage_cross_linking_and_structured_site_experience(tmp_path: Path) -> None:
    _, runtime = _make_runtime(tmp_path)
    try:
        edu_rows = [
            ("edu_1", "university", "星海大学"),
            ("edu_1", "degree", "硕士"),
            ("edu_1", "major", "信息与通信工程"),
            ("edu_1", "start_date", "2025-09"),
            ("edu_1", "graduation_date", "2028-06"),
            ("edu_2", "university", "南风理工大学"),
            ("edu_2", "degree", "本科"),
            ("edu_2", "major", "通信工程"),
            ("edu_2", "start_date", "2021-09"),
            ("edu_2", "graduation_date", "2025-06"),
            ("award_1", "award_name", "国家奖学金"),
            ("award_1", "date", "2024-10"),
            ("award_2", "award_name", "2025研究生学业奖学金一等奖"),
            ("award_2", "date", "2025-11"),
            ("award_3", "award_name", "本科校一等奖学金"),
            ("award_3", "date", "2023-10"),
        ]
        for ent, fk, val in edu_rows:
            runtime.profile.upsert_confirmed_field(
                field_key=fk, entity_key=ent, value=val
            )

        stages = cross_link_stage_facts(runtime.profile)
        assert "edu_1" in stages and "edu_2" in stages
        edu1_awards = [a["name"] for a in stages["edu_1"]["awards"]]
        edu2_awards = [a["name"] for a in stages["edu_2"]["awards"]]
        assert "2025研究生学业奖学金一等奖" in edu1_awards
        assert "国家奖学金" in edu2_awards
        assert "本科校一等奖学金" in edu2_awards
        assert "2025研究生学业奖学金一等奖" not in edu2_awards

        hints = format_stage_linked_hints(runtime.profile, redaction=runtime.redaction)
        assert any("硕士" in h and "研究生学业奖学金一等奖" in h for h in hints)
        assert any("本科" in h and "本科校一等奖学金" in h for h in hints)

        origin = "https://example.zhiye.com:443"
        runtime.site_experience.remember_option_mapping(
            origin=origin,
            field_label="成绩排名",
            source_value="前5%",
            option_label="排名10%之前",
            section_hint="教育经历",
        )
        hit = runtime.site_experience.lookup_option_mapping(
            origin=origin,
            field_label="成绩排名",
            source_value="前5%",
        )
        assert hit == "排名10%之前"
    finally:
        runtime.stop()


def test_live_default_resolves_latest_resume_and_filters_consumed_reviews(tmp_path: Path) -> None:
    _, runtime = _make_runtime(tmp_path)
    try:
        att = runtime.vault.store_attachment(
            display_name="resume_demo.pdf",
            mime="application/pdf",
            data=_minimal_pdf_bytes(),
            purpose="resume",
        )
        task = runtime.store.create_task(
            job_ref="job:demo-resume",
            profile_fixture_ref="live:default",
            apply_url_ref="url:demo-resume",
            allowed_origin="https://demo.zhiye.com:443",
            form_type="standard",
            application_key="demo-resume",
        )
        # Bug B fix: live:default MUST auto-resolve newest active resume PDF
        fmap = runtime._build_field_map_for_task(task)
        assert fmap is not None
        assert fmap["简历附件"] == ("resume_file", att.vault_ref)
        assert fmap["resume_file"] == ("resume_file", att.vault_ref)
        assert runtime.resolver.resolve_default_attachment_ref("resume") == att.vault_ref

        # Anti-poisoning: consumed snapshot MUST NOT appear in active review summary or chat context
        snap = runtime.store.create_review_snapshot(
            task_id=task.id,
            target_origin="https://demo.zhiye.com:443",
            manifest={
                "url_path": "/apply/1",
                "fields": [
                    {
                        "name": "e50",
                        "label": "简历附件",
                        "role": "file_input",
                        "required": True,
                        "filled": False,
                    }
                ],
                "attachments": [],
            },
            digest="d" * 64,
        )
        assert summarize_task_review(runtime.store, task.id, active_only=True) is not None
        with runtime.db.transaction(immediate=True) as con:
            con.execute(
                "UPDATE review_snapshots SET status = 'consumed' WHERE id = ?;", (snap.id,)
            )
        assert summarize_task_review(runtime.store, task.id, active_only=True) is None
        ctx_text = build_chat_context_summary(
            profile=runtime.profile,
            memory=runtime.memory,
            store=runtime.store,
            registry=runtime.registry,
            redaction=runtime.redaction,
            vault=runtime.vault,
            task_id=task.id,
            worker=runtime.worker,
        )
        assert "consumed" not in ctx_text
    finally:
        runtime.stop()


def test_live_page_tool_bridge_and_empty_internship_auto_removal(tmp_path: Path) -> None:
    server, origin, url = _serve_html(_MULTI_BLOCK_HTML)
    cfg, runtime = _make_runtime(tmp_path)
    try:
        att = runtime.vault.store_attachment(
            display_name="my_resume.pdf",
            mime="application/pdf",
            data=_minimal_pdf_bytes(),
            purpose="resume",
        )
        runtime.profile.upsert_confirmed_field(
            field_key="has_internship", entity_key="self", value="否"
        )
        task = runtime.store.create_task(
            job_ref="job:live-bridge",
            profile_fixture_ref="live:default",
            apply_url_ref="url:live-bridge",
            allowed_origin=origin,
            form_type="standard",
            application_key="live-bridge",
        )
        runtime.resolver.register_url("url:live-bridge", url)
        policy = PolicyGateway(
            allowed_origins={origin},
            resolver=runtime.resolver,
            config=cfg,
            allow_explicit_loopback=True,
        )
        with BrowserSession(policy=policy, config=cfg) as session:
            observer1 = PageObserver(session=session, redaction=runtime.redaction)
            observer2 = PageObserver(session=session, redaction=runtime.redaction)
            tools = BrowserTools(
                session=session,
                observer=observer1,
                policy=policy,
                resolver=runtime.resolver,
                redaction=runtime.redaction,
            )
            session.page.goto(url, wait_until="domcontentloaded")
            obs1 = observer1.observe()
            obs2 = observer2.observe()
            # Bug A fix: distinct observer sessions produce non-colliding observation IDs
            assert obs1.observation_id != obs2.observation_id
            assert obs1.observation_id.startswith("obs_")

            blocks = group_observation_blocks(obs1)
            edu_blocks = [b for b in blocks if b.section_kind == "education"]
            assert len(edu_blocks) == 2
            assert edu_blocks[0].entry_index == 1 and "星海大学" in edu_blocks[0].summary_hint()
            assert edu_blocks[1].entry_index == 2 and "南风理工大学" in edu_blocks[1].summary_hint()

            review_mgr = ReviewManager(
                store=runtime.store,
                session=session,
                resolver=runtime.resolver,
                redaction=runtime.redaction,
            )
            ctx = _LiveBrowserContext(
                session=session,
                observer=observer1,
                tools=tools,
                review_manager=review_mgr,
                submitter=None,  # type: ignore[arg-type]
                submission_controller=None,  # type: ignore[arg-type]
                used_attachment_refs=[],
                navigated=True,
            )
            runtime.worker._sessions[task.id] = ctx

            bridge = LivePageToolBridge(
                worker=runtime.worker,
                store=runtime.store,
                resolver=runtime.resolver,
                vault=runtime.vault,
                profile=runtime.profile,
                redaction=runtime.redaction,
                site_experience=runtime.site_experience,
            )

            # 1. Block-grouped live observe
            obs_res = bridge.page_observe(task.id)
            assert obs_res["ok"] is True
            assert "教育经历 #1" in obs_res["summary_text"]
            assert "教育经历 #2" in obs_res["summary_text"]
            assert "简历附件" in obs_res["summary_text"]

            # 2. Precise Row #1 edit (Master's award) must NOT touch Row #2 (Bachelor's award)
            edit_res = bridge.page_fill_field(
                task.id,
                field_label="奖项名称",
                section_hint="教育经历",
                entry_index=1,
                value="2025研究生学业奖学金一等奖",
            )
            assert edit_res["ok"] is True
            assert edit_res["verified"] is True
            assert "研究生学业奖学金一等奖" in edit_res["observed_preview"]
            assert (
                session.page.locator("input[name='edu_award_1']").input_value()
                == "2025研究生学业奖学金一等奖"
            )
            assert session.page.locator("input[name='edu_award_2']").input_value() == ""

            # 3. In-place resume PDF upload
            up_res = bridge.page_upload_attachment(task.id, kind="resume")
            assert up_res["ok"] is True
            assert up_res["verified"] is True
            assert att.vault_ref in ctx.used_attachment_refs

            # 4. Hard submit block: page_click_safe MUST refuse final submit button
            submit_res = bridge.page_click_safe(task.id, intent="next_step", label="提交申请")
            assert submit_res["ok"] is False

            # 5. Automatic empty-internship block removal in HybridLangGraphAgent
            agent = HybridLangGraphAgent(
                store=runtime.store,
                tools=tools,
                resolver=runtime.resolver,
                review_manager=review_mgr,
                checkpoint_manager=runtime.checkpoints,
                redaction=runtime.redaction,
                config=cfg,
                field_map=runtime._build_field_map_for_task(task),
                site_experience=runtime.site_experience,
            )
            fresh_obs = tools.observe()
            rem_plan = agent._maybe_remove_empty_section_plan(task, fresh_obs)
            assert rem_plan is not None
            assert rem_plan.tool == "click"
            assert rem_plan.arguments.intent.value == "remove_entry"
            click_res = tools.click(rem_plan.arguments)
            assert click_res.status == "ok"
            assert session.page.locator("#intern-block-1").count() == 0
    finally:
        runtime.stop()
        server.shutdown()
