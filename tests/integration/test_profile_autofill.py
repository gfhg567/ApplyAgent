"""Autofill bindings for multi-entry profile sections and supporting attachments."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from backend.app.agent.graph import HybridLangGraphAgent
from backend.app.api.runtime import AppRuntime
from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.tools import BrowserTools, pick_choice_label, values_compatible
from backend.app.config import AppConfig
from backend.app.domain.models import (
    FillArgs,
    NavigateArgs,
    ObservedElement,
    PageKind,
    PageObservation,
    SensitivityLevel,
)
from backend.app.memory.profile_entries import (
    attachment_category_for,
    build_profile_fill_context,
    entry_field_for,
    section_kind,
)
from backend.app.policy.gateway import PolicyGateway
from backend.app.providers.schemas import FillToolCall, UploadToolCall
from backend.app.vault.keyring_store import InMemoryKeyringStore

FORM_HTML = """<!doctype html><html><head><title>报名表</title></head><body>
<form>
<section>
  <h3>教育经历</h3>
  <div class="form-item"><div class="form-item__title"><span class="form-item__text">学校名称</span></div><input name="edu1_school" /></div>
  <div class="form-item"><div class="form-item__title"><span class="form-item__text">专业名称</span></div><input name="edu1_major" /></div>
  <div class="form-item"><div class="form-item__title"><span class="form-item__text">学校名称</span></div><input name="edu2_school" /></div>
  <div class="form-item"><div class="form-item__title"><span class="form-item__text">专业名称</span></div><input name="edu2_major" /></div>
</section>
<section>
  <h3>家庭成员</h3>
  <table><tbody>
    <tr>
      <td><div class="form-item"><span class="form-item__text">关系</span><input name="f1_relation" /></div></td>
      <td><div class="form-item"><span class="form-item__text">姓名</span><input name="f1_name" /></div></td>
      <td><div class="form-item"><span class="form-item__text">工作单位</span><input name="f1_employer" /></div></td>
      <td><div class="form-item"><span class="form-item__text">联系电话</span><input name="f1_phone" /></div></td>
    </tr>
    <tr>
      <td><div class="form-item"><span class="form-item__text">关系</span><input name="f2_relation" /></div></td>
      <td><div class="form-item"><span class="form-item__text">姓名</span><input name="f2_name" /></div></td>
      <td><div class="form-item"><span class="form-item__text">工作单位</span><input name="f2_employer" /></div></td>
      <td><div class="form-item"><span class="form-item__text">联系电话</span><input name="f2_phone" /></div></td>
    </tr>
  </tbody></table>
</section>
<section>
  <h3>项目经历</h3>
  <div class="form-item"><div class="form-item__title"><span class="form-item__text">项目经历</span></div><textarea name="proj1"></textarea></div>
</section>
<section>
  <h3>附件上传</h3>
  <div class="form-item"><div class="form-item__title"><span class="form-item__text">成绩单</span></div><input type="file" name="transcript" /></div>
</section>
</form>
</body></html>"""


class _FormPageHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        data = FORM_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


def test_binding_aliases_and_attachment_categories() -> None:
    assert section_kind("家庭成员信息") == "family"
    assert section_kind("教育背景") == "education"
    assert section_kind("项目经验") == "project"
    assert entry_field_for("family", "与本人关系") == "family_relation"
    assert entry_field_for("family", "工作单位及职务") == "family_employer"
    assert entry_field_for("education", "学校名称") == "university"
    assert entry_field_for("project", "项目经历") == "project_experience"
    assert attachment_category_for("成绩单") == "transcript"
    assert attachment_category_for("获奖证书") == "certificate"
    assert attachment_category_for("简历附件") is None
    assert attachment_category_for("证件照") is None
    assert pick_choice_label("深圳，广州", ["北京", "深圳", "广州"]) == "深圳"
    assert pick_choice_label("广东省 深圳市", ["北京", "广东省-深圳市"]) == "广东省-深圳市"
    assert pick_choice_label("硕士", ["本科", "硕士研究生"]) == "硕士研究生"
    assert pick_choice_label("福建漳州", ["福建省", "福建省漳州市"]) == "福建省漳州市"
    assert pick_choice_label("福建漳州", ["北京市", "福建省"]) == "福建省"
    assert pick_choice_label("未知值", ["本科", "硕士研究生"]) is None
    assert values_compatible("福建漳州", "福建省/漳州市/平和县")
    assert values_compatible("深圳，广州", "深圳")
    assert values_compatible("广东省 深圳市", "广东省/深圳市")
    assert not values_compatible("男", "女")
    assert not values_compatible("福建漳州", "广东汕头")


def test_profile_entries_and_attachments_bind_to_form_elements(tmp_path: Path) -> None:
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    profile = runtime.profile

    def put(
        field_key: str,
        value: str,
        entity_key: str,
        sensitivity: SensitivityLevel = SensitivityLevel.PUBLIC,
    ) -> None:
        profile.upsert_confirmed_field(
            field_key=field_key,
            value=value,
            entity_key=entity_key,
            sensitivity=sensitivity,
        )

    put("university", "星海理工大学", "edu_1")
    put("major", "计算机科学与技术", "edu_1")
    put("university", "南湾科技大学", "edu_2")
    put("major", "软件工程", "edu_2")
    put("family_relation", "父亲", "family_1")
    put("family_name", "张建国", "family_1", SensitivityLevel.PRIVATE)
    put("family_employer", "某机械厂", "family_1")
    put("family_phone", "13800001234", "family_1", SensitivityLevel.PRIVATE)
    put("family_relation", "母亲", "family_2")
    put("family_name", "李秀英", "family_2", SensitivityLevel.PRIVATE)
    put("family_employer", "某中学", "family_2")
    put("family_phone", "13900005678", "family_2", SensitivityLevel.PRIVATE)
    put("project_experience", "智能问答系统", "proj_1")
    attachment = runtime.vault.store_attachment(
        data=b"%PDF-1.4 test",
        display_name="成绩单.pdf",
        mime="application/pdf",
        purpose="profile_attachment:transcript",
    )

    context = build_profile_fill_context(profile, runtime.vault)
    assert [b.ref for b in context.entries["university"]] == [
        "profile:edu_1:university",
        "profile:edu_2:university",
    ]
    assert [b.ref for b in context.entries["family_name"]] == [
        "profile:family_1:family_name",
        "profile:family_2:family_name",
    ]
    assert context.attachments["transcript"][0][1] == attachment.vault_ref

    server = ThreadingHTTPServer(("127.0.0.1", 0), _FormPageHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    cfg = AppConfig(
        app_data_dir=tmp_path / "browser",
        headless=True,
        bypass_proxy_for_loopback=True,
    )
    session = BrowserSession(
        policy=PolicyGateway(
            allowed_origins={base_url},
            resolver=runtime.resolver,
            config=cfg,
            allow_explicit_loopback=True,
        ),
        config=cfg,
    )
    session.start()
    try:
        session.page.goto(f"{base_url}/form")
        obs = PageObserver(session=session, redaction=runtime.redaction).observe()
    finally:
        session.close()
        server.shutdown()
        server.server_close()

    task = runtime.store.create_task(
        job_ref="job:autofill",
        profile_fixture_ref="live:default",
        apply_url_ref="url:test",
        allowed_origin="https://example.invalid:443",
        form_type="standard",
        application_key="autofill",
    )
    agent = HybridLangGraphAgent(
        store=runtime.store,
        tools=SimpleNamespace(),  # type: ignore[arg-type]
        resolver=runtime.resolver,
        review_manager=SimpleNamespace(),  # type: ignore[arg-type]
        checkpoint_manager=runtime.checkpoints,
        redaction=runtime.redaction,
        config=runtime.config,
        field_map=runtime._build_field_map_for_task(task),
        fill_context=runtime._build_profile_fill_context(task),
    )

    elements = {el.name_attr: el for el in obs.elements if el.name_attr}
    assert elements["edu1_school"].section_hint == "教育经历"
    assert elements["f1_name"].section_hint == "家庭成员"
    expected = {
        "edu1_school": ("edu_1.university", "profile:edu_1:university", "星海理工大学"),
        "edu1_major": ("edu_1.major", "profile:edu_1:major", "计算机科学与技术"),
        "edu2_school": ("edu_2.university", "profile:edu_2:university", "南湾科技大学"),
        "edu2_major": ("edu_2.major", "profile:edu_2:major", "软件工程"),
        "f1_relation": ("family_1.family_relation", "profile:family_1:family_relation", "父亲"),
        "f1_name": ("family_1.family_name", "profile:family_1:family_name", "张建国"),
        "f1_employer": ("family_1.family_employer", "profile:family_1:family_employer", "某机械厂"),
        "f1_phone": ("family_1.family_phone", "profile:family_1:family_phone", "13800001234"),
        "f2_relation": ("family_2.family_relation", "profile:family_2:family_relation", "母亲"),
        "f2_name": ("family_2.family_name", "profile:family_2:family_name", "李秀英"),
        "f2_phone": ("family_2.family_phone", "profile:family_2:family_phone", "13900005678"),
        "proj1": ("proj_1.project_experience", "profile:proj_1:project_experience", "智能问答系统"),
    }
    for name, (unique_key, ref, value) in expected.items():
        assert agent._semantic_field_key(obs, elements[name]) == (unique_key, ref), name
        assert runtime.resolver.resolve_field(ref).value == value

    file_element = elements["transcript"]
    file_key, file_ref = agent._semantic_field_key(obs, file_element)
    assert file_key.startswith("attachment:transcript:")
    assert file_ref == attachment.vault_ref

    first_plan, _, _ = agent._deterministic_plan(task.id, obs)
    assert isinstance(first_plan, FillToolCall)
    assert first_plan.arguments.element_id == elements["edu1_school"].element_id
    assert first_plan.arguments.value_ref == "profile:edu_1:university"

    upload_obs = obs.model_copy(update={"elements": [file_element]})
    upload_plan, _, _ = agent._deterministic_plan(task.id, upload_obs)
    assert isinstance(upload_plan, UploadToolCall)
    assert upload_plan.arguments.attachment_ref == attachment.vault_ref

    # Repeated labels without an explicit section heading still map by DOM occurrence order.
    duplicate_obs = obs.model_copy(
        update={
            "observation_id": "obs_duplicate",
            "elements": [
                ObservedElement(
                    element_id="e1",
                    label="学校名称",
                    role="textbox",
                    tag="input",
                    name_attr="school_1",
                    dom_uid="aa_1",
                ),
                ObservedElement(
                    element_id="e2",
                    label="学校名称",
                    role="textbox",
                    tag="input",
                    name_attr="school_2",
                    dom_uid="aa_2",
                ),
            ],
        }
    )
    assert agent._semantic_field_key(duplicate_obs, duplicate_obs.elements[0]) == (
        "edu_1.university",
        "profile:edu_1:university",
    )
    assert agent._semantic_field_key(duplicate_obs, duplicate_obs.elements[1]) == (
        "edu_2.university",
        "profile:edu_2:university",
    )

    # Repeated tool-level failures on a required field must fall back to a human request.
    native_el = ObservedElement(
        element_id="e3",
        label="籍贯",
        role="combobox",
        tag="input",
        input_type="custom_select",
        required=True,
        filled=False,
        dom_uid="aa_3",
    )
    native_obs = obs.model_copy(update={"observation_id": "obs_native", "elements": [native_el]})
    retry_plan, _, missing = agent._deterministic_plan(
        task.id,
        native_obs,
        failure_counts={"fill:native_place:VALIDATION_FAILED": 1},
    )
    assert retry_plan is None
    assert missing == ("native_place", "籍贯")


REGION_FORM_HTML = """<!doctype html><html><head><title>地区选择</title></head><body>
<form>
  <div class="form-item">
    <div class="form-item__title"><span class="form-item__text">籍贯</span></div>
    <div class="phoenix-select">
      <ul class="phoenix-select__content">
        <li class="phoenix-select__inputWrapper"><input class="phoenix-select__input" name="native_place" /></li>
      </ul>
    </div>
    <div class="common-unmodeled-layer" id="region-layer" style="display:none;position:absolute;left:20px;top:80px;width:560px;height:240px;">
      <div class="area-selector-container"></div>
    </div>
  </div>
</form>
<script>
  const provinces = [
    { label: '福建省', children: [
      { label: '福州市' },
      { label: '漳州市', children: [{ label: '芗城区' }, { label: '平和县' }] },
    ] },
    { label: '广东省', children: [{ label: '深圳市' }] },
  ];
  let stack = [];
  const input = document.querySelector('input[name="native_place"]');
  const layer = document.getElementById('region-layer');
  const container = layer.querySelector('.area-selector-container');
  function currentItems() {
    let list = provinces;
    for (const entry of stack) list = (entry.children || []);
    return list;
  }
  function selectItem(item) {
    input.value = [...stack.map(x => x.label), item.label].join('/');
    layer.style.display = 'none';
  }
  function render() {
    container.innerHTML = '';
    for (const item of currentItems()) {
      const div = document.createElement('div');
      div.className = 'area-item-container';
      div.innerHTML = `<div class="area-item-name"><span class="icon-container"><svg class="area-icon-RadioUnchecked"></svg></span><span class="area-text-label">${item.label}</span>${item.children ? '<svg class="area-icon-right"></svg>' : ''}</div>`;
      div.querySelector('.area-item-name').addEventListener('click', (event) => {
        event.stopPropagation();
        if (event.target.closest('.icon-container')) {
          selectItem(item);
          return;
        }
        if (item.children) {
          stack.push(item);
          render();
        } else {
          selectItem(item);
        }
      });
      container.appendChild(div);
    }
  }
  document.querySelector('.phoenix-select').addEventListener('click', () => {
    stack = [];
    render();
    layer.style.display = 'block';
  });
</script>
</body></html>"""


def test_region_cascader_selects_province_and_city(tmp_path: Path) -> None:
    """Empty region cascader fills province/city from a compact profile value like '福建漳州'."""
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    runtime.profile.upsert_confirmed_field(
        field_key="native_place", value="福建漳州", entity_key="self"
    )

    class _RegionHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            data = REGION_FORM_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _RegionHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    cfg = AppConfig(
        app_data_dir=tmp_path / "browser",
        headless=True,
        bypass_proxy_for_loopback=True,
    )
    runtime.resolver.register_url("url:region", f"{base_url}/form")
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
        assert tools.navigate(NavigateArgs(approved_url_ref="url:region")).status == "ok"
        obs = tools.observe()
        element = next(el for el in obs.elements if el.label == "籍贯")
        result = tools.fill(
            FillArgs(
                observation_id=obs.observation_id,
                element_id=element.element_id,
                value_ref="live:native_place",
            )
        )
        assert result.status == "ok", result.safe_message
        assert session.page.locator('input[name="native_place"]').input_value() == "福建省/漳州市"
    finally:
        session.close()
        server.shutdown()
        server.server_close()
        try:
            runtime.checkpoints.close()
        except Exception:
            pass


def _resume_pdf_bytes(lines: list[str]) -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    y = 60
    for line in lines:
        page.insert_text((50, y), line, fontname="china-s", fontsize=11)
        y += 20
    data = doc.tobytes()
    doc.close()
    return data


def test_education_start_end_times_come_from_lazy_resume_parse_for_repeated_labels(
    tmp_path: Path,
) -> None:
    """Resume-only education periods bind to repeated 开始时间/结束时间 rows and feed the model."""
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    pdf = _resume_pdf_bytes(
        [
            "姓名: 林知夏",
            "教育背景",
            "中山大学（985/211）　| 　信息与通信工程·硕士（推免）",
            "2025.09 —至今",
            "东北大学（985/211）　| 　通信工程·本科（经济学双学位）",
            "2021.09 —2025.06",
            "项目经历",
            "ShieldDesk 多Agent 客服系统",
            "2026.07 —2026.10",
            "基于 Python 与 FastAPI 构建。",
        ]
    )
    runtime.profile.import_resume_pdf(pdf_bytes=pdf, display_name="resume.pdf")
    # Simulate a profile where only one education field was confirmed by the user; start/end
    # months exist only in the resume and must still be usable without re-uploading the PDF.
    runtime.profile.upsert_confirmed_field(
        field_key="university",
        entity_key="edu_1",
        value="中山大学",
        sensitivity=SensitivityLevel.PUBLIC,
    )
    runtime.memory.write_memory(
        mem_key="开始时间#e25",
        kind="preference",
        value="简历上有，你自己看",
        scope_type="profile",
        scope_id="global",
        source_ref="test:deferral",
        sensitivity=SensitivityLevel.PUBLIC,
        confirm=True,
        allow_overwrite=True,
    )

    task = runtime.store.create_task(
        job_ref="job:resume-dates",
        profile_fixture_ref="live:default",
        apply_url_ref="url:resume-dates",
        allowed_origin="https://example.invalid:443",
        form_type="standard",
        application_key="resume-dates",
    )
    context = runtime._build_profile_fill_context(task)
    assert context is not None
    assert {b.unique_key: b.ref for b in context.entries["start_date"]} == {
        "edu_1.start_date": "resume:edu_1:start_date",
        "edu_2.start_date": "resume:edu_2:start_date",
    }
    assert {b.unique_key: b.ref for b in context.entries["graduation_date"]} == {
        "edu_2.graduation_date": "resume:edu_2:graduation_date",
    }
    assert runtime.resolver.resolve_field("resume:edu_1:start_date").value == "2025-09"
    assert runtime.resolver.resolve_field("resume:edu_2:start_date").value == "2021-09"
    assert runtime.resolver.resolve_field("resume:edu_2:graduation_date").value == "2025-06"
    # The polluted meta answer "简历上有，你自己看" must never be treated as a fact value.
    assert runtime.resolver.has_field("live:开始时间#e25") is False
    facts = runtime.resolver.resume_context_facts()
    assert any("中山大学" in line and "2025-09" in line for line in facts)
    assert any(
        "东北大学" in line and "2021-09" in line and "2025-06" in line for line in facts
    )

    agent = HybridLangGraphAgent(
        store=runtime.store,
        tools=SimpleNamespace(),  # type: ignore[arg-type]
        resolver=runtime.resolver,
        review_manager=SimpleNamespace(),  # type: ignore[arg-type]
        checkpoint_manager=runtime.checkpoints,
        redaction=runtime.redaction,
        config=runtime.config,
        field_map=runtime._build_field_map_for_task(task),
        fill_context=context,
    )

    def _elements(section: str | None) -> list[ObservedElement]:
        return [
            ObservedElement(
                element_id="e1",
                label="开始时间",
                role="textbox",
                tag="input",
                name_attr="edu1_start",
                dom_uid="aa_1",
                section_hint=section,
            ),
            ObservedElement(
                element_id="e2",
                label="开始时间",
                role="textbox",
                tag="input",
                name_attr="edu2_start",
                dom_uid="aa_2",
                section_hint=section,
            ),
            ObservedElement(
                element_id="e3",
                label="结束时间",
                role="textbox",
                tag="input",
                name_attr="edu1_end",
                dom_uid="aa_3",
                section_hint=section,
            ),
            ObservedElement(
                element_id="e4",
                label="结束时间",
                role="textbox",
                tag="input",
                name_attr="edu2_end",
                dom_uid="aa_4",
                section_hint=section,
            ),
        ]

    for section in ("教育经历", None):
        obs = PageObservation(
            observation_id="obs_edu",
            page_kind=PageKind.APPLICATION_FORM,
            origin="https://example.invalid",
            url_path="/apply",
            title="报名表",
            page_fingerprint="fp-edu",
            elements=_elements(section),
        )
        elements = {el.element_id: el for el in obs.elements}
        assert agent._semantic_field_key(obs, elements["e1"]) == (
            "edu_1.start_date",
            "resume:edu_1:start_date",
        )
        assert agent._semantic_field_key(obs, elements["e2"]) == (
            "edu_2.start_date",
            "resume:edu_2:start_date",
        )
        # An in-progress master's row has no resume end date; it must NOT borrow the
        # undergraduate row's end date.
        assert agent._semantic_field_key(obs, elements["e3"])[1] is None
        assert agent._semantic_field_key(obs, elements["e4"]) == (
            "edu_2.graduation_date",
            "resume:edu_2:graduation_date",
        )
        plan, _, _ = agent._deterministic_plan(task.id, obs)
        assert isinstance(plan, FillToolCall)
        assert plan.arguments.element_id == "e1"
        assert plan.arguments.value_ref == "resume:edu_1:start_date"
    try:
        runtime.checkpoints.close()
    except Exception:
        pass
