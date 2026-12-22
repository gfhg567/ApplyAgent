"""End-to-end tests for intelligent AI form mapping, safe semantic matching, and date/month pickers."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest

from backend.app.agent.graph import HybridLangGraphAgent
from backend.app.api.runtime import AppRuntime
from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.tools import BrowserTools, values_compatible
from backend.app.config import AppConfig
from backend.app.domain.exceptions import PolicyDeniedError
from backend.app.domain.models import (
    FillArgs,
    NavigateArgs,
    ObservedElement,
    OptionDescriptor,
    PageKind,
    PageObservation,
    SensitivityLevel,
    ToolResult,
    VerifyFieldArgs,
)
from backend.app.domain.state_machine import TaskState
from backend.app.memory.resolver import build_live_field_map
from backend.app.persistence.checkpoints import LangGraphCheckpointManager
from backend.app.policy.gateway import PolicyGateway
from backend.app.policy.redaction import RedactionGuard
from backend.app.providers.context_builder import ContextBuilder, FactRefSummary
from backend.app.providers.openai_compatible import OpenAICompatibleProvider
from backend.app.tasks.executor import match_semantic_field
from backend.app.tasks.review import ReviewManager
from backend.app.vault.keyring_store import InMemoryKeyringStore


def _make_pdf(lines: list[str]) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    y = 50
    for line in lines:
        page.insert_text((40, y), line, fontname="china-s", fontsize=11)
        y += 18
    data = doc.tobytes()
    doc.close()
    return data


def _el(
    element_id: str,
    label: str,
    *,
    name_attr: str | None = None,
    role: str = "textbox",
    tag: str = "input",
    input_type: str | None = "text",
    required: bool = True,
    filled: bool = False,
    section_hint: str | None = None,
    options: list[OptionDescriptor] | None = None,
) -> ObservedElement:
    return ObservedElement(
        element_id=element_id,
        label=label,
        name_attr=name_attr,
        role=role,
        tag=tag,
        input_type=input_type,
        required=required,
        filled=filled,
        section_hint=section_hint,
        options=options or [],
        dom_uid=f"aa_{element_id}",
    )


def test_safe_semantic_matching_guards_third_party_and_boolean_labels() -> None:
    """Third-party and boolean labels must NEVER falsely bind to the applicant's own profile."""
    field_map = build_live_field_map("vault:attachment:resume")

    # Third-party fields must NOT match applicant's full_name / phone / major
    assert match_semantic_field(_el("e1", "亲属姓名"), field_map) == ("亲属姓名", None)
    assert match_semantic_field(_el("e2", "导师姓名"), field_map) == ("导师姓名", None)
    assert match_semantic_field(_el("e3", "推荐人手机号"), field_map) == ("推荐人手机号", None)
    assert match_semantic_field(_el("e4", "家庭成员姓名"), field_map) == ("家庭成员姓名", None)
    # Emergency contact still binds to emergency_contact_name (longest key wins, NOT full_name!)
    assert match_semantic_field(_el("e5", "紧急联系人姓名"), field_map) == (
        "emergency_contact_name",
        "live:emergency_contact_name",
    )
    # Boolean questions and secondary qualifiers must NOT falsely bind
    assert match_semantic_field(_el("e6", "是否接受专业调剂"), field_map) == (
        "是否接受专业调剂",
        None,
    )
    assert match_semantic_field(_el("e7", "是否城市接受调剂"), field_map) == (
        "是否城市接受调剂",
        None,
    )
    assert match_semantic_field(_el("e8", "第二专业"), field_map) == ("第二专业", None)
    assert match_semantic_field(_el("e9", "英文姓名"), field_map) == ("英文姓名", None)
    from backend.app.memory.profile_entries import entry_field_for

    assert entry_field_for("education", "第二专业") is None
    assert entry_field_for("project", "是否有项目经历") is None
    assert entry_field_for("education", "专业名称") == "major"
    assert entry_field_for("project", "项目描述") == "project_experience"
    # Standard applicant fields with punctuation/wrapper phrasing still bind accurately
    assert match_semantic_field(_el("e10", "* 姓名："), field_map) == ("full_name", "live:full_name")
    assert match_semantic_field(_el("e11", "请输入姓名"), field_map) == ("full_name", "live:full_name")
    assert match_semantic_field(_el("e12", "电子邮箱（必填）"), field_map) == ("email", "live:email")
    assert match_semantic_field(_el("e13", "手机号码"), field_map) == ("phone", "live:phone")


MONTH_PICKER_AND_OVERLAY_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>月选择器</title></head>
<body>
<form onsubmit="return false;">
  <div class="form-item form-item--phoenix">
    <div class="form-item__title"><a class="form-item__required"></a><label class="form-item__text">开始时间</label></div>
    <div class="form-item__control">
      <div class="phoenix-select" id="start-month-select">
        <ul class="phoenix-select__content">
          <li class="phoenix-select__inputWrapper"><input class="phoenix-select__input" value="" readonly /></li>
        </ul>
      </div>
    </div>
  </div>

  <div class="form-item form-item--phoenix">
    <div class="form-item__title"><a class="form-item__required"></a><label class="form-item__text">户口所在地</label></div>
    <div class="form-item__control">
      <div class="phoenix-select" id="hukou-select">
        <ul class="phoenix-select__content">
          <li class="phoenix-select__inputWrapper"><input class="phoenix-select__input" value="" readonly /></li>
        </ul>
      </div>
    </div>
  </div>

  <div class="form-item form-item--phoenix">
    <div class="form-item__title"><a class="form-item__required"></a><label class="form-item__text">政治面貌</label></div>
    <div class="form-item__control">
      <div class="phoenix-select" id="political-select">
        <ul class="phoenix-select__content">
          <li class="phoenix-select__inputWrapper"><input class="phoenix-select__input" value="" readonly /></li>
        </ul>
      </div>
    </div>
  </div>

  <div class="phoenix-month-picker" id="month-picker"
       style="display:none;position:fixed;left:20px;top:160px;width:260px;background:#fff;z-index:20;">
    <div class="phoenix-calendar-month-panel">
      <div class="phoenix-calendar-month-panel-header">
        <a class="phoenix-calendar-month-panel-prev-year-btn">«</a>
        <span class="phoenix-calendar-month-panel-year-select">2026年</span>
        <a class="phoenix-calendar-month-panel-next-year-btn">»</a>
      </div>
      <table class="phoenix-calendar-month-panel-table"><tbody id="month-grid"></tbody></table>
    </div>
  </div>

  <div class="common-unmodeled-layer" id="region-overlay"
       style="display:none;position:fixed;inset:0;background:rgba(0,0,0,0.2);z-index:30;">
    <div class="area-selector-container">
      <div class="area-item-container">
        <div class="area-item-name"><span class="icon-container">o</span><span class="area-text-label">北京市</span></div>
      </div>
    </div>
  </div>

  <div class="phoenix-selectList" id="political-list"
       style="display:none;position:fixed;left:20px;top:240px;width:220px;background:#fff;z-index:25;">
    <li class="phoenix-selectList__listItem">中共党员</li>
    <li class="phoenix-selectList__listItem">共青团员</li>
    <li class="phoenix-selectList__listItem">群众</li>
  </div>
</form>
<script>
  let curYear = 2026;
  const monthPicker = document.getElementById('month-picker');
  const startInput = document.querySelector('#start-month-select .phoenix-select__input');
  const yearLabel = document.querySelector('.phoenix-calendar-month-panel-year-select');
  const monthGrid = document.getElementById('month-grid');
  function renderMonths() {
    yearLabel.textContent = curYear + '年';
    monthGrid.innerHTML = '';
    for (let r = 0; r < 4; r += 1) {
      const tr = document.createElement('tr');
      for (let c = 1; c <= 3; c += 1) {
        const m = r * 3 + c;
        const td = document.createElement('td');
        td.className = 'phoenix-calendar-month-panel-cell';
        td.textContent = m + '月';
        td.addEventListener('click', () => {
          startInput.value = curYear + '-' + String(m).padStart(2, '0');
          monthPicker.style.display = 'none';
        });
        tr.appendChild(td);
      }
      monthGrid.appendChild(tr);
    }
  }
  document.querySelector('.phoenix-calendar-month-panel-prev-year-btn').addEventListener('click', () => {
    curYear -= 1; renderMonths();
  });
  document.querySelector('.phoenix-calendar-month-panel-next-year-btn').addEventListener('click', () => {
    curYear += 1; renderMonths();
  });
  document.getElementById('start-month-select').addEventListener('click', () => {
    monthPicker.style.display = 'block';
    renderMonths();
  });

  const regionOverlay = document.getElementById('region-overlay');
  document.getElementById('hukou-select').addEventListener('click', () => {
    regionOverlay.style.display = 'block';
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      regionOverlay.style.display = 'none';
      monthPicker.style.display = 'none';
    }
  });

  const polList = document.getElementById('political-list');
  const polInput = document.querySelector('#political-select .phoenix-select__input');
  document.getElementById('political-select').addEventListener('click', () => {
    polList.style.display = 'block';
  });
  polList.addEventListener('click', (e) => {
    const li = e.target.closest('.phoenix-selectList__listItem');
    if (!li) return;
    polInput.value = li.innerText.trim();
    polList.style.display = 'none';
  });
</script>
</body></html>"""


def test_phoenix_month_picker_and_overlay_cleanup_end_to_end(tmp_path: Path) -> None:
    """YYYY-MM Phoenix month picker selects cleanly, and a failed region overlay never blocks next controls."""
    assert values_compatible("2025-09", "2025/9")
    assert values_compatible("2025-09", "2025年09月")
    assert values_compatible("2025-09", "2025-09-01")
    assert not values_compatible("2025-09", "2025-10")

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            data = MONTH_PICKER_AND_OVERLAY_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            return

    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    runtime.profile.upsert_confirmed_field(field_key="start_date", value="2025-09", entity_key="edu_1")
    runtime.profile.upsert_confirmed_field(field_key="native_place", value="福建漳州", entity_key="self")
    runtime.profile.upsert_confirmed_field(field_key="political_status", value="共青团员", entity_key="self")

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    cfg = AppConfig(app_data_dir=tmp_path / "browser", headless=True, bypass_proxy_for_loopback=True)
    runtime.resolver.register_url("url:month", f"{base_url}/form")
    policy = PolicyGateway(
        allowed_origins={base_url},
        resolver=runtime.resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    session = BrowserSession(policy=policy, config=cfg)
    session.start()
    observer = PageObserver(session=session, redaction=runtime.redaction)
    tools = BrowserTools(
        session=session,
        observer=observer,
        policy=policy,
        resolver=runtime.resolver,
        redaction=runtime.redaction,
    )
    try:
        assert tools.navigate(NavigateArgs(approved_url_ref="url:month")).status == "ok"
        obs = tools.observe()
        start_el = next(el for el in obs.elements if el.label == "开始时间")
        res = tools.fill(
            FillArgs(
                observation_id=obs.observation_id,
                element_id=start_el.element_id,
                value_ref="profile:edu_1:start_date",
            )
        )
        assert res.status == "ok", (res.code, res.safe_message)
        assert session.page.locator("#start-month-select .phoenix-select__input").input_value() == "2025-09"

        # Verify read-back succeeds for YYYY-MM value
        obs2 = tools.observe()
        start_el2 = next(el for el in obs2.elements if el.label == "开始时间")
        ver = tools.verify_field(
            VerifyFieldArgs(
                observation_id=obs2.observation_id,
                element_id=start_el2.element_id,
                value_ref="profile:edu_1:start_date",
            )
        )
        assert ver.status == "ok", ver.safe_message

        # Trigger a failing region picker; overlay must be dismissed cleanly so next control succeeds!
        hukou_el = next(el for el in obs2.elements if el.label == "户口所在地")
        failed_region = tools.fill(
            FillArgs(
                observation_id=obs2.observation_id,
                element_id=hukou_el.element_id,
                value_ref="live:native_place",
            )
        )
        assert failed_region.status == "error"
        assert not session.page.locator("#region-overlay").is_visible()

        obs3 = tools.observe()
        pol_el = next(el for el in obs3.elements if el.label == "政治面貌")
        pol_res = tools.fill(
            FillArgs(
                observation_id=obs3.observation_id,
                element_id=pol_el.element_id,
                value_ref="live:political_status",
            )
        )
        assert pol_res.status == "ok", (pol_res.code, pol_res.safe_message)
        assert session.page.locator("#political-select .phoenix-select__input").input_value() == "共青团员"
    finally:
        session.close()
        server.shutdown()
        server.server_close()
        runtime.checkpoints.close()


SMART_FORM_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>智能投递测试表</title></head>
<body>
<form onsubmit="return false;">
  <div class="card">
    <div class="card-header"><span class="block-title">基本信息</span></div>
    <div class="form-item">
      <div class="form-item__title"><a class="form-item__required"></a><span class="form-item__text">姓名</span></div>
      <input name="full_name" required />
    </div>
    <div class="form-item">
      <div class="form-item__title"><a class="form-item__required"></a><span class="form-item__text">联系手机</span></div>
      <input name="contact_mobile" required />
    </div>
    <div class="form-item">
      <div class="form-item__title"><span class="form-item__text">亲属姓名</span></div>
      <input name="relative_name" />
    </div>
    <div class="form-item">
      <div class="form-item__title"><a class="form-item__required"></a><span class="form-item__text">英语等级</span></div>
      <div class="phoenix-select" id="eng-select">
        <ul class="phoenix-select__content">
          <li class="phoenix-select__inputWrapper"><input class="phoenix-select__input" value="" readonly /></li>
        </ul>
      </div>
    </div>
  </div>
  <div class="card">
    <div class="card-header"><span class="block-title">项目经历</span></div>
    <div class="form-item">
      <div class="form-item__title"><a class="form-item__required"></a><span class="form-item__text">项目名称</span></div>
      <input name="proj_title" required />
    </div>
    <div class="form-item">
      <div class="form-item__title"><a class="form-item__required"></a><span class="form-item__text">开始时间</span></div>
      <input name="proj_start" required />
    </div>
  </div>
  <div class="phoenix-selectList" id="eng-list"
       style="display:none;position:fixed;left:20px;top:240px;width:220px;background:#fff;z-index:25;">
    <li class="phoenix-selectList__listItem">四级</li>
    <li class="phoenix-selectList__listItem">六级</li>
    <li class="phoenix-selectList__listItem">雅思</li>
  </div>
</form>
<script>
  const engSel = document.getElementById('eng-select');
  const engList = document.getElementById('eng-list');
  const engInput = engSel.querySelector('.phoenix-select__input');
  engSel.addEventListener('click', (e) => {
    e.stopPropagation();
    engList.style.display = engList.style.display === 'block' ? 'none' : 'block';
  });
  engList.addEventListener('click', (e) => {
    const li = e.target.closest('.phoenix-selectList__listItem');
    if (!li) return;
    engInput.value = li.innerText.trim();
    engList.style.display = 'none';
  });
  document.addEventListener('click', (e) => {
    if (!engSel.contains(e.target) && !engList.contains(e.target)) engList.style.display = 'none';
  });
</script>
</body></html>"""


def test_holistic_ai_form_mapper_fills_from_resume_and_profile_without_asking_user(
    tmp_path: Path,
) -> None:
    """AI maps unmapped fields from profile refs + full resume text, self-heals dropdown options, and skips optional 亲属姓名."""

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            data = SMART_FORM_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            return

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
    pdf = _make_pdf(
        [
            "林知夏",
            "手机号: 13911112222  邮箱: lin@example.invalid",
            "教育背景",
            "中山大学 | 信息与通信工程 · 硕士  2025.09 —至今",
            "专业技能",
            "Python / FastAPI / 英语六级 (CET-6 580分)",
            "项目经历",
            "ShieldDesk 多Agent 客服系统",
            "2026.07 —2026.10",
            "负责多Agent任务编排。",
        ]
    )
    runtime.profile.import_resume_pdf(pdf_bytes=pdf, display_name="resume.pdf")
    runtime.profile.upsert_confirmed_field(field_key="full_name", value="林知夏", entity_key="self")
    runtime.profile.upsert_confirmed_field(
        field_key="phone",
        value="13911112222",
        entity_key="self",
        sensitivity=SensitivityLevel.PRIVATE,
    )
    runtime.profile.upsert_confirmed_field(
        field_key="skills",
        value="Python / FastAPI / 英语六级 (CET-6 580分)",
        entity_key="self",
    )

    map_calls: list[dict[str, object]] = []
    option_calls: list[dict[str, object]] = []

    class _IntelligentProvider:
        provider_name = "offline:intelligent_mapper"

        def plan_next_action(self, context):  # pragma: no cover - holistic mapper handles page
            raise AssertionError("Legacy plan_next_action should not be called when map_form_fields handles the page")

        def map_form_fields(self, **kwargs):
            map_calls.append(kwargs)
            # Zero phone canary leakage in fact_refs or resume_text!
            serialized = json.dumps(kwargs, ensure_ascii=False)
            assert "13911112222" not in serialized
            assert "ShieldDesk" in str(kwargs.get("resume_text") or "")
            assert "CET-6" in str(kwargs.get("resume_text") or "")

            decisions = []
            for el in kwargs["elements"]:
                if el.get("filled"):
                    continue
                lbl = el.get("label")
                eid = el["element_id"]
                if lbl == "联系手机":
                    decisions.append(
                        {"element_id": eid, "action": "use_ref", "value_ref": "live:phone", "reason": "匹配已确认手机号"}
                    )
                elif lbl == "亲属姓名":
                    decisions.append(
                        {"element_id": eid, "action": "skip", "reason": "选填他人姓名且资料未提供"}
                    )
                elif lbl == "英语等级":
                    # Deliberately return "CET-6" to prove self-healing option matching picks "六级" automatically!
                    decisions.append(
                        {
                            "element_id": eid,
                            "action": "fill_value",
                            "value": "CET-6",
                            "evidence": "简历技能：英语六级 (CET-6 580分)",
                            "reason": "从简历技能提取英语等级",
                        }
                    )
                elif lbl == "项目名称":
                    decisions.append(
                        {
                            "element_id": eid,
                            "action": "fill_value",
                            "value": "ShieldDesk 多Agent 客服系统",
                            "evidence": "简历项目经历：ShieldDesk 多Agent 客服系统",
                            "reason": "从简历提取项目名称",
                        }
                    )
                elif lbl == "开始时间":
                    decisions.append(
                        {
                            "element_id": eid,
                            "action": "fill_value",
                            "value": "2026-07",
                            "evidence": "简历项目经历：2026.07 —2026.10",
                            "reason": "从项目经历提取开始年月",
                        }
                    )
            return decisions

        def choose_option(self, **kwargs):
            option_calls.append(kwargs)
            if kwargs["field_label"] == "英语等级" and "六级" in kwargs["options"]:
                return {"action": "choose", "option": "六级", "reason": "CET-6即大学英语六级"}
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    task = runtime.store.create_task(
        job_ref="job:smart-fill",
        profile_fixture_ref="live:default",
        apply_url_ref="url:smart",
        allowed_origin=base_url,
        form_type="standard",
        application_key="smart-fill",
    )
    runtime.resolver.register_url("url:smart", f"{base_url}/form")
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
            provider=_IntelligentProvider(),  # type: ignore[arg-type]
            field_map=runtime._build_field_map_for_task(task),
            fill_context=runtime._build_profile_fill_context(task),
        )
        outcome = agent.run_until_review_or_wait(task.id)
        assert outcome.task.state == TaskState.REVIEW, (
            outcome.task.state,
            outcome.task.error_code,
            runtime.store.list_human_requests(task.id),
        )
        # ZERO human interruptions!
        assert runtime.store.list_human_requests(task.id) == []
        # Holistic mapper was called only ONCE for the whole page (cached across fills)!
        assert len(map_calls) == 1
        # AI option matching self-healed "CET-6" -> "六级" automatically!
        assert len(option_calls) == 1
        # Verify exact values in DOM
        assert session.page.locator('input[name="full_name"]').input_value() == "林知夏"
        assert session.page.locator('input[name="contact_mobile"]').input_value() == "13911112222"
        assert session.page.locator('input[name="relative_name"]').input_value() == ""
        assert session.page.locator('#eng-select .phoenix-select__input').input_value() == "六级"
        assert session.page.locator('input[name="proj_title"]').input_value() == "ShieldDesk 多Agent 客服系统"
        assert session.page.locator('input[name="proj_start"]').input_value() == "2026-07"
        # Verify ai_fill activity events were emitted
        events = runtime.store.list_events(task.id)
        assert any(e.payload.get("operation") == "ai_fill" for e in events)
        # Zero canary leaks in checkpoints!
        assert runtime.checkpoints.scan_for_canaries(runtime.redaction) == []

    server.shutdown()
    server.server_close()
    runtime.checkpoints.close()


def test_failed_custom_widget_with_known_value_triggers_manual_takeover_instead_of_loop(
    tmp_path: Path,
) -> None:
    """When a known value fails a custom widget (no dropdown options), request manual takeover instead of re-asking the value."""
    cfg = AppConfig(app_data_dir=tmp_path / "app-data", headless=True, real_site_pilot=True)
    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    runtime.profile.upsert_confirmed_field(field_key="start_date", value="2025-09", entity_key="edu_1")
    task = runtime.store.create_task(
        job_ref="job:widget-fail",
        profile_fixture_ref="live:default",
        apply_url_ref="url:widget-fail",
        allowed_origin="https://example.com:443",
        form_type="standard",
        application_key="widget-fail",
    )

    filled_flag = {"done": False}

    class _FailingWidgetTools:
        def observe_settled(self, timeout_ms: int = 0) -> PageObservation:
            return PageObservation(
                observation_id="obs_1" if not filled_flag["done"] else "obs_2",
                page_kind=PageKind.APPLICATION_FORM,
                origin="https://example.com:443",
                url_path="/apply",
                title="申请表",
                page_fingerprint="fp-w",
                elements=[
                    _el(
                        "e1",
                        "开始时间",
                        name_attr="edu_start",
                        role="combobox",
                        input_type="custom_select",
                        required=True,
                        filled=filled_flag["done"],
                        section_hint="教育经历",
                    )
                ],
            )

        def fill(self, args) -> ToolResult:
            return ToolResult(
                status="error",
                code="VALIDATION_FAILED",
                observation_id=args.observation_id,
                evidence_ref="local:err",
                safe_message="Date/month picker could not select '2025-09'",
            )

    class _StubReviewMgr:
        def create_snapshot(self, task_rec, obs, attachment_refs=()):
            return SimpleNamespace(id="rev-1", revision=1)

    agent = HybridLangGraphAgent(
        store=runtime.store,
        tools=_FailingWidgetTools(),  # type: ignore[arg-type]
        resolver=runtime.resolver,
        review_manager=_StubReviewMgr(),  # type: ignore[arg-type]
        checkpoint_manager=runtime.checkpoints,
        redaction=runtime.redaction,
        config=cfg,
        field_map=runtime._build_field_map_for_task(task),
        fill_context=runtime._build_profile_fill_context(task),
    )

    out1 = agent.run_until_review_or_wait(task.id, navigate_on_start=False)
    assert out1.task.state == TaskState.WAITING_HUMAN
    req = runtime.store.list_human_requests(task.id, status="pending")[0]
    assert req.kind == "unsupported_control"
    assert (req.question_schema or {}).get("interaction") == "manual"
    assert "2025-09" in str((req.question_schema or {}).get("question") or "")
    assert "浏览器" in str((req.question_schema or {}).get("question") or "")

    # User completes the widget in visible browser and clicks "我已完成"
    filled_flag["done"] = True
    runtime.store.resolve_human_request(
        task_id=task.id,
        request_id=req.id,
        answer_ref=f"takeover:{req.field_key}",
        remember_scope="task_only",
        expected_task_revision=out1.task.revision,
    )
    out2 = agent.run_until_review_or_wait(task.id, navigate_on_start=False)
    assert out2.task.state == TaskState.REVIEW
    runtime.checkpoints.close()


def test_openai_provider_map_form_fields_validates_decisions_and_blocks_canaries() -> None:
    redaction = RedactionGuard()
    redaction.register_sensitive("id_number", "CANARY-ID-9988776655")
    provider = OpenAICompatibleProvider(
        base_url="https://api.deepseek.com/v1",
        api_key="test-key",
        model="deepseek-chat",
        redaction=redaction,
    )
    provider.chat_completion = lambda **kwargs: json.dumps(  # type: ignore[method-assign]
        {
            "decisions": [
                {"element_id": "e1", "action": "use_ref", "value_ref": "live:phone", "reason": "匹配手机"},
                {"element_id": "e2", "action": "fill_value", "value": "六级", "evidence": "", "reason": "无依据应被拒"},
                {"element_id": "e3", "action": "fill_value", "value": "六级", "evidence": "简历写明六级", "reason": "有依据"},
                {"element_id": "e999", "action": "skip", "reason": "不存在的元素"},
            ]
        },
        ensure_ascii=False,
    )
    res = provider.map_form_fields(
        job_title="后端开发",
        page_path="/form",
        elements=[
            {"element_id": "e1", "label": "联系手机", "filled": False},
            {"element_id": "e2", "label": "英语等级", "filled": False},
            {"element_id": "e3", "label": "外语水平", "filled": False},
        ],
        fact_refs=[{"ref": "live:phone", "label": "手机号", "preview": "[SENSITIVE_MASKED]"}],
        resume_text="英语六级",
    )
    assert [d["element_id"] for d in res] == ["e1", "e3"]
    assert res[0]["action"] == "use_ref"
    assert res[1]["action"] == "fill_value" and res[1]["value"] == "六级"

    # Outbound canary leak in resume_text is strictly refused before HTTP!
    provider2 = OpenAICompatibleProvider(
        base_url="https://api.deepseek.com/v1",
        api_key="test-key",
        model="deepseek-chat",
        redaction=redaction,
    )
    with pytest.raises(PolicyDeniedError):
        provider2.map_form_fields(
            job_title="后端",
            page_path="/form",
            elements=[{"element_id": "e1", "label": "测试", "filled": False}],
            fact_refs=[],
            resume_text="leaked CANARY-ID-9988776655",
        )


def test_ephemeral_element_keys_stay_task_only_and_context_builder_preserves_facts(
    tmp_path: Path,
) -> None:
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    runtime.worker.request_start = lambda tid, *, expected_revision: runtime.store.get_task(tid)  # type: ignore[method-assign]
    imp = runtime.registry.import_job(
        company_name="测试公司",
        title="研发",
        apply_url="https://example.com/apply/eph",
    )
    task = runtime.store.create_task(
        job_ref=imp.job.id,
        profile_fixture_ref="live:default",
        apply_url_ref="url:eph",
        allowed_origin="https://example.com:443",
        form_type="standard",
        application_key="eph",
    )
    claimed = runtime.store.claim_task(task.id, lease_owner="w", expected_revision=task.revision)
    waiting = runtime.store.transition_state(
        task.id, expected_revision=claimed.revision, target_state=TaskState.WAITING_HUMAN, clear_lease=True
    )
    req = runtime.store.create_or_get_human_request(
        task_id=waiting.id,
        request_key="missing_field:开始时间#e25:obs_1",
        kind="missing_field",
        field_key="开始时间#e25",
        field_label="开始时间",
        required=True,
    )
    runtime.answer_human_from_panel(
        waiting.id, request_id=req.id, answer="2025-09", remember_scope="profile"
    )
    # Must be stored as task_only, NOT global profile memory!
    assert runtime.memory.retrieve_exact("开始时间#e25", task_id=None, job_id=None) is None
    assert runtime.memory.retrieve_exact("开始时间#e25", task_id=waiting.id, job_id=None) is not None
    assert all(k != "开始时间#e25" for _, k, _, _ in runtime.resolver.list_confirmed_memory_facts())

    # ContextBuilder with real_site_pilot budget preserves all fact_refs and unfilled fields
    redaction = RedactionGuard()
    redaction.register_sensitive("secret_id", "CANARY-SECRET-123456")
    builder = ContextBuilder(redaction=redaction, max_chars=36_000)
    big_obs = PageObservation(
        observation_id="obs_big",
        page_kind=PageKind.APPLICATION_FORM,
        origin="https://example.com:443",
        url_path="/apply",
        title="大表单",
        page_fingerprint="fp-big",
        elements=[
            _el(f"e{i}", f"已填字段{i}", filled=True) for i in range(1, 35)
        ] + [
            _el("e40", "英语等级", required=True, filled=False),
        ],
    )
    facts = [
        FactRefSummary(
            ref=f"live:field_{i}",
            field_key=f"field_{i}",
            label=f"资料项{i}",
            sensitivity="public",
            masked_preview=f"资料内容{i} " * 5,
        )
        for i in range(30)
    ]
    ctx = builder.build(
        task_id="t1",
        job_title="工程师",
        allowed_origin="https://example.com:443",
        observation=big_obs,
        fact_refs=facts,
        recent_results=[],
        resume_excerpt="简历内容：英语六级 (CET-6) CANARY-SECRET-123456",
    )
    assert "live:field_29" in ctx.user_payload
    assert "英语等级" in ctx.user_payload
    assert "英语六级" in ctx.user_payload
    assert "CANARY-SECRET-123456" not in ctx.user_payload
    runtime.checkpoints.close()


def test_observer_masks_label_only_sensitive_inputs_and_ignores_sibling_input_section_hints(
    tmp_path: Path,
) -> None:
    """Inputs without name_attr (e.g. Phoenix/Beisen 手机号/证件号码) must still redact masked_preview,
    and sibling form-items like 亲属联系方式 must not pollute section_hint of adjacent fields."""
    html = """<!doctype html><html><head><meta charset="utf-8"><title>隐私与分组测试</title></head>
    <body>
    <form onsubmit="return false;">
      <div class="section">
        <div class="section-title">基本信息</div>
        <div class="form-item">
          <div class="form-item__title"><span class="form-item__text">手机号</span></div>
          <input value="13800138000" />
        </div>
        <div class="form-item">
          <div class="form-item__title"><span class="form-item__text">证件号码</span></div>
          <input value="350602200001011234" />
        </div>
        <div class="form-item">
          <div class="form-item__title"><span class="form-item__text">亲属联系方式</span></div>
          <input value="" />
        </div>
        <div class="form-item">
          <div class="form-item__title"><span class="form-item__text">内推码</span></div>
          <input value="" />
        </div>
        <div class="form-item">
          <div class="form-item__title"><span class="form-item__text">英语等级</span></div>
          <input value="" />
        </div>
      </div>
    </form>
    </body></html>"""

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            data = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    cfg = AppConfig(app_data_dir=tmp_path / "app-data", headless=True, bypass_proxy_for_loopback=True)
    runtime = AppRuntime(config=cfg, keyring_store=InMemoryKeyringStore(), allow_explicit_loopback=True)
    runtime.resolver.register_url("url:priv", f"{base_url}/form")
    policy = PolicyGateway(
        allowed_origins={base_url},
        resolver=runtime.resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    try:
        with BrowserSession(policy=policy, config=cfg) as session:
            observer = PageObserver(session=session, redaction=runtime.redaction)
            tools = BrowserTools(
                session=session,
                observer=observer,
                policy=policy,
                resolver=runtime.resolver,
                redaction=runtime.redaction,
            )
            assert tools.navigate(NavigateArgs(approved_url_ref="url:priv")).status == "ok"
            obs = tools.observe()
            by_label = {el.label: el for el in obs.elements}
            assert "13800138000" not in (by_label["手机号"].masked_preview or "")
            assert "REDACTED:PRIVATE" in (by_label["手机号"].masked_preview or "")
            assert "350602200001011234" not in (by_label["证件号码"].masked_preview or "")
            assert "REDACTED:SECRET" in (by_label["证件号码"].masked_preview or "")
            assert by_label["内推码"].section_hint == "基本信息"
            assert by_label["英语等级"].section_hint == "基本信息"
    finally:
        server.shutdown()
        server.server_close()
        runtime.checkpoints.close()


def test_navigate_falls_back_from_blank_beisen_custom_xq_to_same_origin_form(
    tmp_path: Path,
) -> None:
    """When a Beisen/Zhiye /custom/xq?jobAdId=... page renders blank, navigate() falls back to same-origin /form."""

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/custom/xq"):
                body = "<!doctype html><html><head><title>空壳页</title></head><body></body></html>"
            elif self.path.startswith("/form?fromPage=job&jobAdId=abc-123"):
                body = (
                    "<!doctype html><html><head><meta charset='utf-8'><title>申请表</title></head>"
                    "<body><form><label>姓名</label><input name='full_name' required /></form></body></html>"
                )
            else:
                self.send_response(404)
                self.end_headers()
                return
            data = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    cfg = AppConfig(app_data_dir=tmp_path / "app-data", headless=True, bypass_proxy_for_loopback=True)
    runtime = AppRuntime(config=cfg, keyring_store=InMemoryKeyringStore(), allow_explicit_loopback=True)
    runtime.resolver.register_url("url:beisen-xq", f"{base_url}/custom/xq?hideAll=true&jc=3&jobAdId=abc-123")
    policy = PolicyGateway(
        allowed_origins={base_url},
        resolver=runtime.resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    try:
        with BrowserSession(policy=policy, config=cfg) as session:
            observer = PageObserver(session=session, redaction=runtime.redaction)
            tools = BrowserTools(
                session=session,
                observer=observer,
                policy=policy,
                resolver=runtime.resolver,
                redaction=runtime.redaction,
            )
            res = tools.navigate(NavigateArgs(approved_url_ref="url:beisen-xq"))
            assert res.status == "ok", res.safe_message
            obs = tools.observe()
            assert obs.url_path == "/form"
            assert obs.page_kind == PageKind.APPLICATION_FORM
            assert any(el.name_attr == "full_name" for el in obs.elements)
    finally:
        server.shutdown()
        server.server_close()
        runtime.checkpoints.close()


def test_whole_section_batch_question_splits_single_natural_language_reply_across_all_fields(
    tmp_path: Path,
) -> None:
    """Multiple missing required fields in the same section (e.g. 校园经历) trigger ONE consolidated
    prompt; a single natural-language user reply is automatically parsed into all fields in one pass."""
    html = """<!doctype html><html><head><meta charset="utf-8"><title>校园经历整块问答测试</title></head>
    <body>
    <form onsubmit="return false;">
      <div class="block">
        <div class="block-title">校园经历</div>
        <div class="form-item">
          <div class="form-item__title"><a class="form-item__required"></a><span class="form-item__text">组织层级</span></div>
          <input name="org_level" required />
        </div>
        <div class="form-item">
          <div class="form-item__title"><a class="form-item__required"></a><span class="form-item__text">担任职务</span></div>
          <input name="campus_role" required />
        </div>
        <div class="form-item">
          <div class="form-item__title"><a class="form-item__required"></a><span class="form-item__text">工作职责与主要成果</span></div>
          <textarea name="campus_duty" required></textarea>
        </div>
      </div>
      <div class="block">
        <div class="form-item">
          <div class="form-item__title"><span class="form-item__text">是否有获奖经历</span></div>
          <div class="phoenix-radio-group"><span class="phoenix-radio">是</span><span class="phoenix-radio">否</span></div>
        </div>
        <div class="form-item">
          <div class="form-item__title"><span class="form-item__text">获奖时间</span></div>
          <input name="award_time" />
        </div>
      </div>
    </form>
    </body></html>"""

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            data = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            return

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
    runtime.worker.request_start = lambda tid, *, expected_revision: runtime.store.get_task(tid)  # type: ignore[method-assign]

    received_answers: list[list[dict[str, object]]] = []

    class _BatchAwareProvider:
        provider_name = "offline:batch_section"

        def plan_next_action(self, context):  # pragma: no cover
            raise AssertionError("map_form_fields should handle this page")

        def map_form_fields(self, **kwargs):
            user_answers = kwargs.get("user_answers") or []
            received_answers.append(list(user_answers))
            if not user_answers:
                # First pass: none of the campus experience fields exist in resume
                return [
                    {
                        "element_id": el["element_id"],
                        "action": "ask_human",
                        "question": f"请填写{el['label']}",
                        "reason": "简历未提及校园经历",
                    }
                    for el in kwargs["elements"]
                    if el.get("required") and not el.get("filled")
                ]
            # Second pass: split the user's single natural-language sentence into ALL 3 fields!
            combined = " ".join(str(a.get("answer") or "") for a in user_answers)
            assert "宣传部长" in combined
            decisions = []
            for el in kwargs["elements"]:
                if el.get("filled"):
                    continue
                lbl = el.get("label")
                eid = el["element_id"]
                if lbl == "组织层级":
                    decisions.append(
                        {"element_id": eid, "action": "fill_value", "value": "院级", "evidence": "用户补充说明：院学生会", "reason": "拆分组织层级"}
                    )
                elif lbl == "担任职务":
                    decisions.append(
                        {"element_id": eid, "action": "fill_value", "value": "宣传部长", "evidence": "用户补充说明：宣传部长", "reason": "拆分担任职务"}
                    )
                elif lbl == "工作职责与主要成果":
                    decisions.append(
                        {"element_id": eid, "action": "fill_value", "value": "负责活动策划与公众号运营", "evidence": "用户补充说明", "reason": "拆分职责成果"}
                    )
            return decisions

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    imp = runtime.registry.import_job(
        company_name="测试公司", title="算法", apply_url=f"{base_url}/form", allow_loopback=True
    )
    task = runtime.store.create_task(
        job_ref=imp.job.id,
        profile_fixture_ref="live:default",
        apply_url_ref="url:batch",
        allowed_origin=base_url,
        form_type="standard",
        application_key="batch-sec",
    )
    runtime.resolver.register_url("url:batch", f"{base_url}/form")
    policy = PolicyGateway(
        allowed_origins={base_url},
        resolver=runtime.resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    try:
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
                provider=_BatchAwareProvider(),  # type: ignore[arg-type]
                field_map=runtime._build_field_map_for_task(task),
                fill_context=runtime._build_profile_fill_context(task),
            )
            # Round 1: must ask ONE consolidated question for the entire 校园经历 section!
            out1 = agent.run_until_review_or_wait(task.id)
            assert out1.task.state == TaskState.WAITING_HUMAN
            # Verify sibling radio '是否有获奖经历' did NOT leak into '获奖时间' section_hint!
            obs1 = observer.current_observation
            assert obs1 is not None
            award_time_el = next(el for el in obs1.elements if el.label == "获奖时间")
            assert not (award_time_el.section_hint or "").startswith("是否有获奖经历")

            pending = runtime.store.list_human_requests(task.id, status="pending")
            assert len(pending) == 1
            req = pending[0]
            assert req.field_key == "section_batch:校园经历"
            q = str((req.question_schema or {}).get("question") or "")
            assert "组织层级" in q and "担任职务" in q and "工作职责与主要成果" in q

            # User replies ONCE with natural language
            runtime.answer_human_from_panel(
                task.id,
                request_id=req.id,
                answer="本科在院学生会担任宣传部长，负责活动策划与公众号运营",
                remember_scope="profile",
            )
            # Batch answer must remain task_only (never pollute global profile memory)
            assert runtime.memory.retrieve_exact(req.field_key, task_id=None, job_id=None) is None

            # Round 2: AI parses the single reply, fills ALL 3 fields, and reaches REVIEW!
            out2 = agent.run_until_review_or_wait(task.id, navigate_on_start=False)
            assert out2.task.state == TaskState.REVIEW, (
                out2.task.state,
                out2.task.error_code,
                runtime.store.list_human_requests(task.id),
            )
            assert len(received_answers) >= 2 and received_answers[-1]
            assert session.page.locator('input[name="org_level"]').input_value() == "院级"
            assert session.page.locator('input[name="campus_role"]').input_value() == "宣传部长"
            assert session.page.locator('textarea[name="campus_duty"]').input_value() == "负责活动策划与公众号运营"
    finally:
        server.shutdown()
        server.server_close()
        runtime.checkpoints.close()


def test_fast_batch_fill_option_peek_and_whole_page_multi_section_summary(
    tmp_path: Path,
) -> None:
    """Proves:
    1. Multiple plain textboxes batch-fill cleanly via fill_batch() with individual journal verification.
    2. Unopened custom_select dropdowns are peeked so AI auto-selects resume-matchable ones (奖项级别 -> 国家级)
       and shows real options inline for genuinely missing ones (组织层级 -> 校级/院级/社团).
    3. Remaining missing required fields across MULTIPLE sections consolidate into ONE whole-page prompt
       (`page_batch:...`), and ONE natural-language user reply completes everything to REVIEW.
    """
    html = """<!doctype html><html><head><meta charset="utf-8"><title>全面智能升级测试</title></head>
    <body>
    <form onsubmit="return false;">
      <div class="block">
        <div class="block-title">基本信息</div>
        <div class="form-item">
          <div class="form-item__title"><a class="form-item__required"></a><span class="form-item__text">姓名</span></div>
          <input name="full_name" required />
        </div>
        <div class="form-item">
          <div class="form-item__title"><a class="form-item__required"></a><span class="form-item__text">邮箱</span></div>
          <input name="email" required />
        </div>
      </div>
      <div class="block">
        <div class="block-title">求职意向</div>
        <div class="form-item">
          <div class="form-item__title"><a class="form-item__required"></a><span class="form-item__text">是否接受岗位调剂</span></div>
          <input name="role_adjust" required />
        </div>
      </div>
      <div class="block">
        <div class="block-title">获奖经历</div>
        <div class="form-item">
          <div class="form-item__title"><a class="form-item__required"></a><span class="form-item__text">奖项级别</span></div>
          <div class="phoenix-select" id="award-level-select">
            <ul class="phoenix-select__content">
              <li class="phoenix-select__inputWrapper"><input class="phoenix-select__input" value="" readonly /></li>
            </ul>
          </div>
        </div>
      </div>
      <div class="block">
        <div class="block-title">校园经历</div>
        <div class="form-item">
          <div class="form-item__title"><a class="form-item__required"></a><span class="form-item__text">组织层级</span></div>
          <div class="phoenix-select" id="org-level-select">
            <ul class="phoenix-select__content">
              <li class="phoenix-select__inputWrapper"><input class="phoenix-select__input" value="" readonly /></li>
            </ul>
          </div>
        </div>
        <div class="form-item">
          <div class="form-item__title"><a class="form-item__required"></a><span class="form-item__text">担任职务</span></div>
          <input name="campus_role" required />
        </div>
      </div>
      <div class="phoenix-selectList" id="award-list"
           style="display:none;position:fixed;left:20px;top:180px;width:200px;background:#fff;z-index:25;">
        <li class="phoenix-selectList__listItem">国家级</li>
        <li class="phoenix-selectList__listItem">省级</li>
        <li class="phoenix-selectList__listItem">校级</li>
      </div>
      <div class="phoenix-selectList" id="org-list"
           style="display:none;position:fixed;left:20px;top:240px;width:200px;background:#fff;z-index:25;">
        <li class="phoenix-selectList__listItem">校级</li>
        <li class="phoenix-selectList__listItem">院级</li>
        <li class="phoenix-selectList__listItem">社团</li>
      </div>
    </form>
    <script>
      function bindSelect(selId, listId) {
        const sel = document.getElementById(selId);
        const list = document.getElementById(listId);
        const inp = sel.querySelector('.phoenix-select__input');
        sel.addEventListener('click', (e) => {
          e.stopPropagation();
          document.querySelectorAll('.phoenix-selectList').forEach(x => { if (x !== list) x.style.display = 'none'; });
          list.style.display = list.style.display === 'block' ? 'none' : 'block';
        });
        list.addEventListener('click', (e) => {
          const li = e.target.closest('.phoenix-selectList__listItem');
          if (!li) return;
          inp.value = li.innerText.trim();
          list.style.display = 'none';
        });
      }
      bindSelect('award-level-select', 'award-list');
      bindSelect('org-level-select', 'org-list');
      document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') document.querySelectorAll('.phoenix-selectList').forEach(x => x.style.display = 'none');
      });
    </script>
    </body></html>"""

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            data = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            return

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
    runtime.worker.request_start = lambda tid, *, expected_revision: runtime.store.get_task(tid)  # type: ignore[method-assign]
    pdf = _make_pdf(["林知夏", "手机号: 13911112222", "获奖经历", "2025 国家奖学金"])
    runtime.profile.import_resume_pdf(pdf_bytes=pdf, display_name="resume.pdf")
    runtime.profile.upsert_confirmed_field(field_key="full_name", value="林知夏", entity_key="self")
    runtime.profile.upsert_confirmed_field(field_key="email", value="lin@example.invalid", entity_key="self")

    structured_calls = {"count": 0}

    class _FullSmartProvider:
        provider_name = "offline:full_smart"

        def plan_next_action(self, context):  # pragma: no cover
            raise AssertionError("map_form_fields handles the page")

        def extract_resume_structured(self, *, resume_text: str):
            structured_calls["count"] += 1
            assert "13911112222" not in resume_text
            return {
                "awards": [{"name": "国家奖学金", "level": "国家级", "date": "2025-10"}],
                "campus_activities": [],
            }

        def map_form_fields(self, **kwargs):
            user_answers = kwargs.get("user_answers") or []
            structured = kwargs.get("structured_resume") or {}
            assert structured.get("awards")
            decisions = []
            for el in kwargs["elements"]:
                if el.get("filled"):
                    continue
                lbl = el.get("label")
                eid = el["element_id"]
                opts = el.get("options") or []
                # Auto-fill 奖项级别 as soon as peek reveals its real options!
                if lbl == "奖项级别" and "国家级" in opts:
                    decisions.append(
                        {"element_id": eid, "action": "use_option", "option": "国家级", "evidence": "国家奖学金", "reason": "匹配peek选项"}
                    )
                elif user_answers:
                    if lbl == "是否接受岗位调剂":
                        decisions.append(
                            {"element_id": eid, "action": "fill_value", "value": "是", "evidence": "用户打包回复", "reason": "解析调剂"}
                        )
                    elif lbl == "组织层级" and "院级" in opts:
                        decisions.append(
                            {"element_id": eid, "action": "use_option", "option": "院级", "evidence": "用户打包回复", "reason": "解析组织层级"}
                        )
                    elif lbl == "担任职务":
                        decisions.append(
                            {"element_id": eid, "action": "fill_value", "value": "部长", "evidence": "用户打包回复", "reason": "解析职务"}
                        )
            return decisions

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    imp = runtime.registry.import_job(
        company_name="星海科技", title="Agent工程师", apply_url=f"{base_url}/form", allow_loopback=True
    )
    task = runtime.store.create_task(
        job_ref=imp.job.id,
        profile_fixture_ref="live:default",
        apply_url_ref="url:fullsmart",
        allowed_origin=base_url,
        form_type="standard",
        application_key="full-smart",
    )
    runtime.resolver.register_url("url:fullsmart", f"{base_url}/form")
    policy = PolicyGateway(
        allowed_origins={base_url},
        resolver=runtime.resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    try:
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
                provider=_FullSmartProvider(),  # type: ignore[arg-type]
                field_map=runtime._build_field_map_for_task(task),
                fill_context=runtime._build_profile_fill_context(task),
                job_context=runtime._build_job_context_for_task(task),
            )
            out1 = agent.run_until_review_or_wait(task.id)
            assert out1.task.state == TaskState.WAITING_HUMAN
            # Basic fields batch-filled + 奖项级别 auto-filled via peek!
            assert session.page.locator('input[name="full_name"]').input_value() == "林知夏"
            assert session.page.locator('input[name="email"]').input_value() == "lin@example.invalid"
            assert session.page.locator('#award-level-select .phoenix-select__input').input_value() == "国家级"
            # Structured resume extracted ONCE and cached on disk!
            assert structured_calls["count"] == 1

            # ONE consolidated whole-page summary covers BOTH 求职意向 AND 校园经历 + peeked options!
            pending = runtime.store.list_human_requests(task.id, status="pending")
            assert len(pending) == 1
            req = pending[0]
            assert req.field_key.startswith("page_batch:")
            q = str((req.question_schema or {}).get("question") or "")
            assert "是否接受岗位调剂" in q
            assert "组织层级" in q and "校级/院级/社团" in q
            assert "担任职务" in q

            # User replies ONCE -> AI fills all remaining fields across both sections -> REVIEW!
            runtime.answer_human_from_panel(
                task.id,
                request_id=req.id,
                answer="接受岗位调剂；校园经历在院级学生会担任部长",
                remember_scope="profile",
            )
            assert runtime.memory.retrieve_exact(req.field_key, task_id=None, job_id=None) is None
            out2 = agent.run_until_review_or_wait(task.id, navigate_on_start=False)
            assert out2.task.state == TaskState.REVIEW, (
                out2.task.state,
                out2.task.error_code,
                runtime.store.list_human_requests(task.id),
            )
            assert session.page.locator('input[name="role_adjust"]').input_value() == "是"
            assert session.page.locator('#org-level-select .phoenix-select__input').input_value() == "院级"
            assert session.page.locator('input[name="campus_role"]').input_value() == "部长"
            # Disk cache prevented a second extract_resume_structured LLM call!
            assert structured_calls["count"] == 1

        # Verify Beisen /custom/xq URL normalization in registry
        from backend.app.registry.service import normalize_apply_url

        origin, norm = normalize_apply_url(
            "https://sany.zhiye.com/custom/xq?hideAll=true&jc=3&jobAdId=1d877a9b-a1ab-4043-9803-7032ec731857"
        )
        assert origin == "https://sany.zhiye.com:443"
        assert norm == "https://sany.zhiye.com:443/form?fromPage=job&jobAdId=1d877a9b-a1ab-4043-9803-7032ec731857"
    finally:
        server.shutdown()
        server.server_close()
        runtime.checkpoints.close()



def test_narrative_campus_memory_fills_second_company_purely_by_rules_and_ai_auditor_fixes_unit(
    tmp_path: Path,
) -> None:
    """Milestone 1 E2E:
    1) User describes campus experience in one natural-language paragraph -> extracted & saved
       permanently to profile entities (campus_1.*) + self preferences.
    2) Company #2 with a 校园经历 form fills ALL 5 campus fields purely via deterministic rules
       (ZERO map_form_fields calls, ZERO human interruptions!).
    3) Post-fill AI Form Auditor inspects the filled form once, fixes a rule-filled unit mistake
       (`体重(kg): 45kg` -> `45`), emits `ai_audit_fix`, and read-back never reverts the fix!
    """
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        real_site_pilot=True,
        bypass_proxy_for_loopback=True,
    )
    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=True,
    )
    runtime.profile.upsert_confirmed_field(field_key="full_name", value="林知夏", entity_key="self")
    runtime.profile.upsert_confirmed_field(field_key="weight", value="45kg", entity_key="self")
    runtime.profile.upsert_confirmed_field(field_key="university", value="星海大学", entity_key="edu_1")

    # Configure a lightweight fake planner provider supporting extract_facts_from_narrative + audit_filled_form
    audit_calls = {"count": 0}

    class _M1Provider:
        provider_name = "fake-m1"

        def extract_facts_from_narrative(self, *, text: str, question: str = "", existing_summary: str = ""):
            assert "AI创新协会" in text
            return {
                "self_facts": {"accept_role_adjust": "是", "has_campus_experience": "是"},
                "entities": [
                    {
                        "kind": "campus",
                        "fields": {
                            "organization": "AI创新协会",
                            "org_level": "校级",
                            "role": "技术部长",
                            "start_date": "2023-09",
                            "end_date": "2024-06",
                            "duty": "组织技术讲座与算法竞赛培训",
                        },
                    }
                ],
                "summary": "校级 AI创新协会 技术部长（2023-09至2024-06）",
            }

        def audit_filled_form(self, *, elements, **kwargs):
            audit_calls["count"] += 1
            fixes = []
            for el in elements:
                if "体重" in str(el.get("label") or "") and str(el.get("preview") or "").endswith("kg"):
                    fixes.append(
                        {
                            "element_id": el["element_id"],
                            "action": "fix_value",
                            "value": "45",
                            "reason": "标签已带(kg)单位，去掉多余kg",
                        }
                    )
            return fixes

    runtime._planner_provider = _M1Provider()  # type: ignore[assignment]

    # Step 1: Natural-language narration ingested permanently into structured local profile!
    ingested = runtime.ingest_narrative_facts(
        text="我2023年9月到2024年6月在学校AI创新协会当技术部长，负责组织技术讲座与算法竞赛培训，岗位调剂我接受。",
        source_ref="chat:user",
    )
    assert ingested["saved_count"] >= 7
    assert runtime.profile.get_confirmed_value("organization", entity_key="campus_1")[0] == "AI创新协会"
    assert runtime.profile.get_confirmed_value("role", entity_key="campus_1")[0] == "技术部长"
    assert runtime.profile.get_confirmed_value("accept_role_adjust", entity_key="self")[0] == "是"

    # Step 2: Company #2 form with 校园经历 + 体重(kg)
    html = """<!doctype html><html><head><title>星海科技网申</title></head><body><form>
      <section><h3>基本信息</h3>
        <div class="form-item"><span class="form-item__text">姓名</span><input name="full_name" required /></div>
        <div class="form-item"><span class="form-item__text">体重(kg)</span><input name="weight" required /></div>
        <div class="form-item"><span class="form-item__text">是否接受岗位调剂</span><input name="role_adjust" required /></div>
      </section>
      <section><h3>校园经历</h3>
        <div class="form-item"><span class="form-item__text">组织名称</span><input name="org_name" required /></div>
        <div class="form-item"><span class="form-item__text">组织层级</span><input name="org_level" required /></div>
        <div class="form-item"><span class="form-item__text">担任职务</span><input name="campus_role" required /></div>
        <div class="form-item"><span class="form-item__text">开始时间</span><input name="campus_start" required /></div>
        <div class="form-item"><span class="form-item__text">结束时间</span><input name="campus_end" required /></div>
        <div class="form-item"><span class="form-item__text">工作职责与主要成果</span><textarea name="campus_duty" required></textarea></div>
      </section>
    </form></body></html>"""

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            data = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    imp = runtime.registry.import_job(
        company_name="未来动力", title="AI工程实习生", apply_url=f"{base_url}/form", allow_loopback=True
    )
    task = runtime.store.create_task(
        job_ref=imp.job.id,
        profile_fixture_ref="live:default",
        apply_url_ref="url:m1-company2",
        allowed_origin=base_url,
        form_type="standard",
        application_key="m1-company2",
    )
    runtime.resolver.register_url("url:m1-company2", f"{base_url}/form")
    policy = PolicyGateway(
        allowed_origins={base_url},
        resolver=runtime.resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    try:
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
                provider=runtime.get_planner_provider(),
                field_map=runtime._build_field_map_for_task(task),
                fill_context=runtime._build_profile_fill_context(task),
                job_context=runtime._build_job_context_for_task(task),
                fill_context_refresher=runtime._build_profile_fill_context,
            )
            outcome = agent.run_until_review_or_wait(task.id)
            assert outcome.task.state == TaskState.REVIEW, (
                outcome.task.state,
                outcome.task.error_code,
                runtime.store.list_human_requests(task.id),
            )
            assert runtime.store.list_human_requests(task.id) == []
            # All 6 campus fields + preference filled PURELY by deterministic rules (provider had no map_form_fields!)
            assert session.page.locator('input[name="org_name"]').input_value() == "AI创新协会"
            assert session.page.locator('input[name="org_level"]').input_value() == "校级"
            assert session.page.locator('input[name="campus_role"]').input_value() == "技术部长"
            assert session.page.locator('input[name="campus_start"]').input_value() == "2023-09"
            assert session.page.locator('input[name="campus_end"]').input_value() == "2024-06"
            assert session.page.locator('textarea[name="campus_duty"]').input_value() == "组织技术讲座与算法竞赛培训"
            assert session.page.locator('input[name="role_adjust"]').input_value() == "是"
            # Post-fill AI auditor ran ONCE, fixed "45kg" -> "45", and read-back did NOT revert it!
            assert audit_calls["count"] == 1
            assert session.page.locator('input[name="weight"]').input_value() == "45"
            events = runtime.store.list_events(task.id)
            assert any(e.payload.get("operation") == "ai_audit_fix" for e in events)
    finally:
        server.shutdown()
        server.server_close()
        runtime.checkpoints.close()



def test_real_site_guards_block_photo_as_resume_date_wu_auditor_overwrites_and_stale_cascade(
    tmp_path: Path,
) -> None:
    """Regression suite for all 5 production bugs observed on sany.zhiye.com:
    1) AI attempting to upload 证件照.jpg into 简历附件 is blocked!
    2) AI attempting to fill '无' into date pickers (开始时间/结束时间) is skipped cleanly!
    3) AI Form Auditor attempting to overwrite valid '2028-06' with '至今' OR retry an unfilled
       failed dropdown ('意向工作地点') is strictly ignored!
    4) Multiple transient STALE_OBSERVATION across different fields in real_site_pilot recover
       cleanly instead of aborting the whole task, and STALE_OBSERVATION does not mark a field
       permanently failed!
    """
    cfg = AppConfig(app_data_dir=tmp_path / "app-data", headless=True, real_site_pilot=True)
    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    photo_att = runtime.vault.store_attachment(
        data=b"\xff\xd8\xff\xe0fake-jpeg",
        display_name="证件照.jpg",
        mime="image/jpeg",
        purpose="photo",
    )
    resume_att = runtime.vault.store_attachment(
        data=b"%PDF-1.4 fake-resume",
        display_name="简历.pdf",
        mime="application/pdf",
        purpose="resume",
    )
    task = runtime.store.create_task(
        job_ref="job:guards",
        profile_fixture_ref="live:default",
        apply_url_ref="url:guards",
        allowed_origin="https://sany.zhiye.com:443",
        form_type="standard",
        application_key="guards-1",
    )

    # Guard 1: Attachment MIME/purpose check
    resume_el = _el("e1", "简历附件", role="file_input", input_type="file")
    photo_el = _el("e2", "证件照", role="file_input", input_type="file")
    assert HybridLangGraphAgent._attachment_compatible_with_element(resume_el, photo_att) is False
    assert HybridLangGraphAgent._attachment_compatible_with_element(resume_el, resume_att) is True
    assert HybridLangGraphAgent._attachment_compatible_with_element(photo_el, resume_att) is False
    assert HybridLangGraphAgent._attachment_compatible_with_element(photo_el, photo_att) is True

    # Guard 2: Date picker '无'/'暂无' guard
    start_el = _el("e3", "开始时间", role="combobox", input_type="custom_select")
    duty_el = _el("e4", "工作职责", role="textbox", input_type="text")
    assert HybridLangGraphAgent._is_invalid_date_fill(start_el, "无") is True
    assert HybridLangGraphAgent._is_invalid_date_fill(start_el, "暂无") is True
    assert HybridLangGraphAgent._is_invalid_date_fill(start_el, "2025-09") is False
    assert HybridLangGraphAgent._is_invalid_date_fill(duty_el, "无") is False

    # Guard 3: STALE_OBSERVATION does NOT mark field permanently failed & recovers across distinct fields
    assert HybridLangGraphAgent._field_automation_failed({"fill:e1:STALE_OBSERVATION": 1}, "e1") is False
    assert HybridLangGraphAgent._field_automation_failed({"fill:e1:VALIDATION_FAILED": 1}, "e1") is True

    class _OverzealousAuditorProvider:
        provider_name = "fake-overzealous-auditor"

        def audit_filled_form(self, *, elements, **kwargs):
            # Try BOTH bad fixes seen in production:
            # - change valid '2028-06' to '至今'
            # - try to fix an UNFILLED failed field ('意向工作地点')
            return [
                {"element_id": "e_end", "action": "fix_value", "value": "至今", "reason": "在读硕士"},
                {"element_id": "e_city", "action": "fix_option", "value": "深圳", "reason": "必填未填"},
            ]

    agent = HybridLangGraphAgent(
        store=runtime.store,
        tools=SimpleNamespace(),  # type: ignore[arg-type]
        resolver=runtime.resolver,
        review_manager=SimpleNamespace(),  # type: ignore[arg-type]
        checkpoint_manager=runtime.checkpoints,
        redaction=runtime.redaction,
        config=cfg,
        provider=_OverzealousAuditorProvider(),  # type: ignore[arg-type]
    )

    # Guard 4: _node_recover allows 3 distinct fields hitting 1 STALE_OBSERVATION each in real_site_pilot!
    rec = agent._node_recover(
        {
            "last_tool_status": "error",
            "last_tool_code": "STALE_OBSERVATION",
            "last_error_code": "STALE_OBSERVATION",
            "failure_counts": {
                "fill:a:STALE_OBSERVATION": 1,
                "fill:b:STALE_OBSERVATION": 1,
                "fill:c:STALE_OBSERVATION": 1,
            },
            "no_progress_count": 0,
        }  # type: ignore[arg-type]
    )
    assert rec["next_route"] == "observe"

    # Guard 5: AI Form Auditor ignores BOTH '2028-06' -> '至今' AND unfilled '意向工作地点'!
    obs = PageObservation(
        observation_id="obs_audit",
        page_kind=PageKind.APPLICATION_FORM,
        origin="https://sany.zhiye.com:443",
        url_path="/form",
        title="申请表",
        page_fingerprint="fp-audit",
        elements=[
            _el("e_name", "姓名", filled=True).model_copy(update={"masked_preview": "林知夏"}),
            _el("e_end", "结束时间", filled=True, input_type="custom_select").model_copy(
                update={"masked_preview": "2028-06"}
            ),
            _el("e_city", "意向工作地点", required=True, filled=False, input_type="custom_select"),
        ],
    )
    audit_plan = agent._ai_audit_filled_form_plan(
        task,
        obs,
        {"failure_counts": {"fill:preferred_city:VALIDATION_FAILED": 1}},  # type: ignore[arg-type]
    )
    assert audit_plan is None
    runtime.checkpoints.close()
