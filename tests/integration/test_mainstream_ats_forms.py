"""Mainstream ATS UI patterns (Ant Design / Element UI): labels, custom select/radio & validation."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from backend.app.api.runtime import AppRuntime
from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.domain.models import FillArgs, NavigateArgs, VerifyFieldArgs
from backend.app.policy.gateway import PolicyGateway
from backend.app.vault.keyring_store import InMemoryKeyringStore

ATS_FORM_HTML = """<!doctype html><html><head><title>网申表单</title>
<style>
  .ant-select-dropdown, .el-select-dropdown { display: none; position: absolute; z-index: 10; background: #fff; }
  .ant-form-item, .el-form-item { margin-bottom: 14px; }
</style>
</head><body>
<form>
  <div class="ant-form-item">
    <div class="ant-form-item-label"><label class="ant-form-item-required">姓名</label></div>
    <div class="ant-form-item-control">
      <input class="ant-input" name="full_name" placeholder="请输入姓名" />
    </div>
  </div>

  <div class="ant-form-item">
    <div class="ant-form-item-label"><label class="ant-form-item-required">性别</label></div>
    <div class="ant-form-item-control">
      <div class="ant-radio-group">
        <label class="ant-radio-wrapper"><span class="ant-radio"><input type="radio" name="gender" value="男" /></span><span>男</span></label>
        <label class="ant-radio-wrapper"><span class="ant-radio"><input type="radio" name="gender" value="女" /></span><span>女</span></label>
      </div>
    </div>
  </div>

  <div class="ant-form-item">
    <div class="ant-form-item-label"><label class="ant-form-item-required">学历</label></div>
    <div class="ant-form-item-control">
      <div class="ant-select" id="edu-select">
        <div class="ant-select-selector">
          <span class="ant-select-selection-search">
            <input class="ant-select-selection-search-input" role="combobox" autocomplete="off" />
          </span>
          <span class="ant-select-selection-placeholder">请选择</span>
        </div>
        <div class="ant-select-dropdown">
          <div class="ant-select-item ant-select-item-option" role="option">大专</div>
          <div class="ant-select-item ant-select-item-option" role="option">本科</div>
          <div class="ant-select-item ant-select-item-option" role="option">硕士</div>
        </div>
      </div>
    </div>
  </div>

  <div class="el-form-item">
    <label class="el-form-item__label">手机号</label>
    <div class="el-form-item__content">
      <input class="el-input__inner" name="phone" />
    </div>
  </div>

  <div class="el-form-item">
    <label class="el-form-item__label">意向城市</label>
    <div class="el-form-item__content">
      <div class="el-select" id="city-select">
        <div class="el-select__wrapper"><input class="el-input__inner" readonly /></div>
        <ul class="el-select-dropdown">
          <li class="el-select-dropdown__item">北京</li>
          <li class="el-select-dropdown__item">深圳</li>
        </ul>
      </div>
    </div>
  </div>

  <div class="el-form-item is-required">
    <label class="el-form-item__label">政治面貌</label>
    <div class="el-form-item__content">
      <div class="el-radio-group">
        <label class="el-radio"><span class="el-radio__input"><input type="radio" name="political" value="中共党员" /></span><span class="el-radio__label">中共党员</span></label>
        <label class="el-radio"><span class="el-radio__input"><input type="radio" name="political" value="群众" /></span><span class="el-radio__label">群众</span></label>
      </div>
    </div>
  </div>

  <div class="ant-form-item">
    <div class="ant-form-item-label"><label>邮箱</label></div>
    <div class="ant-form-item-control">
      <input class="ant-input" name="email" />
      <div class="ant-form-item-explain-error">邮箱格式不正确</div>
    </div>
  </div>
</form>
<script>
  document.querySelectorAll('input[name="gender"]').forEach((input) => {
    input.addEventListener('change', () => {
      document.querySelectorAll('.ant-radio-wrapper').forEach((w) => w.classList.remove('ant-radio-wrapper-checked'));
      input.closest('.ant-radio-wrapper').classList.add('ant-radio-wrapper-checked');
    });
  });
  document.querySelectorAll('input[name="political"]').forEach((input) => {
    input.addEventListener('change', () => {
      document.querySelectorAll('.el-radio').forEach((w) => w.classList.remove('is-checked'));
      input.closest('.el-radio').classList.add('is-checked');
    });
  });

  const eduSelect = document.getElementById('edu-select');
  const eduDropdown = eduSelect.querySelector('.ant-select-dropdown');
  eduSelect.addEventListener('click', (event) => {
    const option = event.target.closest('.ant-select-item-option');
    if (option) {
      let item = eduSelect.querySelector('.ant-select-selection-item');
      if (!item) {
        item = document.createElement('span');
        item.className = 'ant-select-selection-item';
        eduSelect.querySelector('.ant-select-selector').prepend(item);
      }
      item.textContent = option.textContent.trim();
      eduDropdown.style.display = 'none';
      return;
    }
    if (event.target.closest('.ant-select-item-option')) return;
    eduDropdown.style.display = eduDropdown.style.display === 'block' ? 'none' : 'block';
  });

  const citySelect = document.getElementById('city-select');
  const cityDropdown = citySelect.querySelector('.el-select-dropdown');
  const cityInput = citySelect.querySelector('input');
  citySelect.addEventListener('click', (event) => {
    const option = event.target.closest('.el-select-dropdown__item');
    if (option) {
      cityInput.value = option.textContent.trim();
      cityDropdown.style.display = 'none';
      return;
    }
    cityDropdown.style.display = cityDropdown.style.display === 'block' ? 'none' : 'block';
  });
</script>
</body></html>"""


class _AtsFormHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        data = ATS_FORM_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


def test_antd_and_element_form_controls_are_filled_and_verified(tmp_path: Path) -> None:
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    for key, value in (
        ("full_name", "张三"),
        ("gender", "男"),
        ("education", "本科"),
        ("phone", "13800001234"),
        ("preferred_city", "深圳"),
        ("political_status", "中共党员"),
    ):
        runtime.profile.upsert_confirmed_field(field_key=key, value=value, entity_key="self")

    server = ThreadingHTTPServer(("127.0.0.1", 0), _AtsFormHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    cfg = AppConfig(
        app_data_dir=tmp_path / "browser",
        headless=True,
        bypass_proxy_for_loopback=True,
    )
    runtime.resolver.register_url("url:ats", f"{base_url}/apply")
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
        assert tools.navigate(NavigateArgs(approved_url_ref="url:ats")).status == "ok"
        obs = tools.observe()
        by_label = {
            el.label: el
            for el in obs.elements
            if el.role not in ("button", "link")
        }
        assert by_label["姓名"].required is True
        assert by_label["性别"].input_type == "custom_radio"
        assert [opt.label for opt in by_label["性别"].options] == ["男", "女"]
        assert by_label["学历"].input_type == "custom_select"
        assert by_label["学历"].required is True
        assert by_label["手机号"].role == "textbox"
        assert by_label["意向城市"].input_type == "custom_select"
        assert by_label["政治面貌"].input_type == "custom_radio"
        assert by_label["政治面貌"].required is True
        assert [opt.label for opt in by_label["政治面貌"].options] == ["中共党员", "群众"]
        assert by_label["邮箱"].validation_error == "邮箱格式不正确"

        def fill(label: str, value_ref: str) -> None:
            current = tools.observe()
            element = next(
                el
                for el in current.elements
                if el.label == label and el.role not in ("button", "link")
            )
            result = tools.fill(
                FillArgs(
                    observation_id=current.observation_id,
                    element_id=element.element_id,
                    value_ref=value_ref,
                )
            )
            assert result.status == "ok", (label, result.code, result.safe_message)

        fill("姓名", "live:full_name")
        fill("性别", "live:gender")
        fill("学历", "live:education")
        fill("手机号", "live:phone")
        fill("意向城市", "live:preferred_city")
        fill("政治面貌", "live:political_status")

        # Re-read and verify each custom control against the confirmed profile value.
        final = tools.observe()
        for label, value_ref in (
            ("性别", "live:gender"),
            ("学历", "live:education"),
            ("意向城市", "live:preferred_city"),
            ("政治面貌", "live:political_status"),
        ):
            element = next(el for el in final.elements if el.label == label)
            assert element.filled is True, label
            verified = tools.verify_field(
                VerifyFieldArgs(
                    observation_id=final.observation_id,
                    element_id=element.element_id,
                    value_ref=value_ref,
                )
            )
            assert verified.status == "ok", (label, verified.code, verified.safe_message)
    finally:
        session.close()
        server.shutdown()
        server.server_close()
        try:
            runtime.checkpoints.close()
        except Exception:
            pass
