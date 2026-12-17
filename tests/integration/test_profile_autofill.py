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
from backend.app.browser.tools import pick_choice_label, values_compatible
from backend.app.config import AppConfig
from backend.app.domain.models import ObservedElement, SensitivityLevel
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
