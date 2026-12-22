"""Integration test reproducing Feishu Hire (ud__/atsx- & CSS-module) DOM widgets in real Playwright."""

from __future__ import annotations

import http.server
import socket
import threading
from pathlib import Path

from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.domain.models import FillArgs, NavigateArgs, SensitivityLevel, UploadArgs
from backend.app.policy.fixtures import FixtureValueResolver
from backend.app.policy.gateway import PolicyGateway
from backend.app.policy.redaction import RedactionGuard


_FEISHU_LIKE_HTML = """<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>蔚来校招 - 简历填写</title>
  <style>
    .atsx-select { position: relative; display: inline-block; width: 220px; border: 1px solid #ccc; padding: 6px; cursor: pointer; }
    .atsx-select-selection-placeholder { position: absolute; inset: 0; padding: 6px; background: rgba(255,255,255,0.85); }
    .atsx-select-dropdown { display: none; border: 1px solid #ccc; background: #fff; width: 220px; }
    .atsx-select-dropdown.open { display: block; }
    .atsx-select-dropdown-menu-item { padding: 6px 10px; cursor: pointer; }
    .ud__form-item-required::before { content: "*"; color: red; }
    .req-star { color: red; }
  </style>
</head>
<body>
  <form id="feishu-form">
    <!-- 1. CSS-module hashed wrapper (no standard form-item class) -->
    <div class="fieldItem__a9f3">
      <div class="title__k2m1"><span class="req-star">*</span>项目名称</div>
      <div class="control__q8z2"><input type="text" placeholder="请输入" id="proj-name" /></div>
    </div>

    <!-- 2. Feishu atsx-select where placeholder overlay covers inner input -->
    <div class="atsx-form-item">
      <div class="atsx-form-item-label"><label class="ud__form-item-required">学历</label></div>
      <div class="atsx-form-item-control">
        <div class="atsx-select" id="degree-select">
          <input role="combobox" readonly value="" />
          <span class="atsx-select-selection-placeholder" id="degree-ph">请选择</span>
          <span class="atsx-select-selection-item" id="degree-val" style="display:none"></span>
        </div>
        <div class="atsx-select-dropdown" id="degree-dd">
          <ul>
            <li class="atsx-select-dropdown-menu-item" data-val="本科">本科</li>
            <li class="atsx-select-dropdown-menu-item" data-val="硕士">硕士</li>
            <li class="atsx-select-dropdown-menu-item" data-val="博士">博士</li>
          </ul>
        </div>
      </div>
    </div>

    <!-- 3. React-style hidden file input that clears input.value='' immediately on change -->
    <div class="ud__form-item" id="resume-box">
      <div class="ud__form-item-label">简历附件</div>
      <div class="upload-zone">
        <input type="file" id="resume-file" style="display:none" />
        <div id="upload-status">点击或拖拽上传简历</div>
      </div>
    </div>
  </form>

  <script>
    const sel = document.getElementById('degree-select');
    const dd = document.getElementById('degree-dd');
    const ph = document.getElementById('degree-ph');
    const valSpan = document.getElementById('degree-val');
    sel.addEventListener('click', () => { dd.classList.toggle('open'); });
    dd.querySelectorAll('.atsx-select-dropdown-menu-item').forEach((item) => {
      item.addEventListener('click', (e) => {
        e.stopPropagation();
        const v = item.getAttribute('data-val');
        valSpan.textContent = v;
        valSpan.style.display = 'inline';
        ph.style.display = 'none';
        dd.classList.remove('open');
      });
    });

    const fileInput = document.getElementById('resume-file');
    const statusBox = document.getElementById('upload-status');
    fileInput.addEventListener('change', () => {
      const name = (fileInput.files && fileInput.files[0]) ? fileInput.files[0].name : '';
      if (name) {
        statusBox.textContent = name + ' · 重新上传';
        // Simulate React uploader clearing input.value immediately after starting async upload
        fileInput.value = '';
      }
    });
  </script>
</body>
</html>"""


class _FeishuMockHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = _FEISHU_LIKE_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


def test_feishu_hashed_labels_overlaid_select_and_react_upload(tmp_path: Path) -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), _FeishuMockHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{port}"
    page_url = f"{origin}/campus/apply"

    pdf_path = tmp_path / "candidate_resume.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n1 0 obj <<>> endobj\ntrailer <<>>\n%%EOF\n")

    cfg = AppConfig(app_data_dir=tmp_path, headless=True, bypass_proxy_for_loopback=True)
    redaction = RedactionGuard()
    resolver = FixtureValueResolver(allowed_attachment_root=tmp_path, redaction=redaction)
    resolver.register_url("url:feishu_mock", page_url)
    resolver.register_field("val:proj", "AcmeDemoPlatform", sensitivity=SensitivityLevel.PUBLIC, label="项目名称")
    resolver.register_field("val:degree", "硕士", sensitivity=SensitivityLevel.PUBLIC, label="学历")
    resolver.register_attachment("att:resume", pdf_path, mime="application/pdf", display_name="candidate_resume.pdf")

    policy = PolicyGateway(
        allowed_origins={origin},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    session = BrowserSession(policy=policy, config=cfg)
    try:
        session.start()
        observer = PageObserver(session=session, redaction=redaction)
        tools = BrowserTools(
            session=session,
            observer=observer,
            policy=policy,
            resolver=resolver,
            redaction=redaction,
        )
        nav = tools.navigate(NavigateArgs(approved_url_ref="url:feishu_mock"))
        assert nav.status == "ok"

        obs = tools.observe()
        proj_el = next((el for el in obs.elements if el.label == "项目名称"), None)
        assert proj_el is not None, f"Hashed CSS-module label not extracted: {[e.label for e in obs.elements]}"
        assert proj_el.required is True

        degree_el = next((el for el in obs.elements if el.label == "学历"), None)
        assert degree_el is not None, f"Feishu atsx-select label not extracted: {[e.label for e in obs.elements]}"
        assert degree_el.required is True
        assert degree_el.input_type == "custom_select"

        file_el = next((el for el in obs.elements if el.role == "file_input"), None)
        assert file_el is not None
        assert file_el.label == "简历附件"

        # 1. Peek options on overlaid atsx-select (must NOT timeout!)
        opts = tools.peek_custom_select_options(obs.observation_id, degree_el.element_id)
        assert "硕士" in opts and "本科" in opts

        # 2. Fill overlaid atsx-select and verify read-back
        obs = tools.observe()
        degree_el = next(el for el in obs.elements if el.label == "学历")
        fill_deg = tools.fill(
            FillArgs(
                observation_id=obs.observation_id,
                element_id=degree_el.element_id,
                value_ref="val:degree",
            )
        )
        assert fill_deg.status == "ok", fill_deg

        # 3. Fill CSS-module text input
        obs = tools.observe()
        proj_el = next(el for el in obs.elements if el.label == "项目名称")
        fill_proj = tools.fill(
            FillArgs(
                observation_id=obs.observation_id,
                element_id=proj_el.element_id,
                value_ref="val:proj",
            )
        )
        assert fill_proj.status == "ok", fill_proj

        # 4. Upload PDF into React dropzone that clears input.value='' on change
        obs = tools.observe()
        file_el = next(el for el in obs.elements if el.role == "file_input")
        up_res = tools.upload(
            UploadArgs(
                observation_id=obs.observation_id,
                element_id=file_el.element_id,
                attachment_ref="att:resume",
            )
        )
        assert up_res.status == "ok", up_res
    finally:
        session.close()
        srv.shutdown()
