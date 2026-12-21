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


SINGLE_OPTION_SELECT_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>绑定</title></head>
<body>
<form onsubmit="return false;">
  <div class="form-item form-item--phoenix">
    <div class="form-item__title"><a class="form-item__required"></a><label class="form-item__text">意向工作地点</label></div>
    <div class="form-item__control">
      <div class="phoenix-select phoenix-select--editable">
        <div class="phoenix-select__placeHolder">请选择</div>
        <ul class="phoenix-select__content">
          <li class="phoenix-select__inputWrapper">
            <input class="phoenix-select__input" value="" />
          </li>
        </ul>
        <div class="phoenix-select__switchArrow">v</div>
      </div>
    </div>
  </div>
  <div class="phoenix-selectList" style="display:none;position:absolute;left:20px;top:80px;width:260px;">
    <div class="phoenix-selectList__contentWraper" style="max-height:282px;overflow-y:auto;">
      <div class="phoenix-selectList__virtualList">
        <div class="phoenix-selectList__virtualList-holder">
          <div class="phoenix-selectList__virtualList-holder-inner">
            <li class="phoenix-selectList__listItem">
              <div class="phoenix-selectList__singleLabel"><span>湖南省/长沙市</span></div>
            </li>
          </div>
        </div>
      </div>
    </div>
  </div>
</form>
<script>
  const sel = document.querySelector('.phoenix-select');
  const list = document.querySelector('.phoenix-selectList');
  const input = document.querySelector('.phoenix-select__input');
  sel.addEventListener('click', () => {
    list.style.display = 'block';
    sel.classList.add('phoenix-select--active');
    input.focus();
  });
  list.addEventListener('click', (event) => {
    const li = event.target.closest('.phoenix-selectList__listItem');
    if (!li) return;
    const text = li.innerText.trim();
    input.value = text;
    document.querySelector('.phoenix-select__placeHolder').textContent = text;
    list.style.display = 'none';
  });
</script>
</body></html>"""


class _SingleOptionHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        data = SINGLE_OPTION_SELECT_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


def test_required_custom_select_with_single_option_selects_sole_option(
    tmp_path: Path,
) -> None:
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    runtime.profile.upsert_confirmed_field(
        field_key="preferred_city", value="深圳，广州", entity_key="self"
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SingleOptionHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    cfg = AppConfig(
        app_data_dir=tmp_path / "browser",
        headless=True,
        bypass_proxy_for_loopback=True,
    )
    runtime.resolver.register_url("url:single", base_url)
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
        assert tools.navigate(NavigateArgs(approved_url_ref="url:single")).status == "ok"
        obs = tools.observe()
        element = next(el for el in obs.elements if el.label == "意向工作地点")
        assert element.input_type == "custom_select"
        assert element.required is True
        result = tools.fill(
            FillArgs(
                observation_id=obs.observation_id,
                element_id=element.element_id,
                value_ref="live:preferred_city",
            )
        )
        assert result.status == "ok", (result.code, result.safe_message)
        assert session.page.locator(".phoenix-select__input").input_value() == "湖南省/长沙市"
    finally:
        session.close()
        server.shutdown()
        server.server_close()
        try:
            runtime.checkpoints.close()
        except Exception:
            pass


PHOENIX_PICKERS_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>绑定</title></head>
<body>
<form onsubmit="return false;">
  <div class="form-item form-item--phoenix">
    <div class="form-item__title"><a class="form-item__required"></a><label class="form-item__text">性别</label></div>
    <div class="form-item__control">
      <div class="phoenix-radio-group">
        <div class="phoenix-radio-group__radioItem">
          <div class="phoenix-radio phoenix-radio-group__radio"><span>男</span></div>
        </div>
        <div class="phoenix-radio-group__radioItem">
          <div class="phoenix-radio phoenix-radio-group__radio"><span>女</span></div>
        </div>
        <div class="phoenix-radio-group__radioItem">
          <div class="phoenix-radio phoenix-radio-group__radio"><span>保密</span></div>
        </div>
      </div>
    </div>
  </div>
  <div class="form-item form-item--phoenix">
    <div class="form-item__title"><a class="form-item__required"></a><label class="form-item__text">民族</label></div>
    <div class="form-item__control">
      <div class="phoenix-select phoenix-select--editable" id="ethnic-select">
        <div class="phoenix-select__placeHolder">请选择</div>
        <ul class="phoenix-select__content">
          <li class="phoenix-select__inputWrapper"><input class="phoenix-select__input" value="" /></li>
        </ul>
      </div>
    </div>
  </div>
  <div class="constant-main-selector-container" id="ethnic-panel"
       style="display:none;position:absolute;left:20px;top:140px;width:360px;background:#fff;">
    <div class="content-search"><input class="phoenix-input__input" type="text" placeholder="搜索" /></div>
    <div class="content-container">
      <div class="left-container">
        <div class="list-item-container">
          <span class="icon-container">o</span><span class="item-text-label">汉族</span>
        </div>
        <div class="list-item-container">
          <span class="icon-container">o</span><span class="item-text-label">回族</span>
        </div>
      </div>
    </div>
    <div class="selector-footer-button">
      <div class="phoenix-button"><div class="phoenix-button__content">取消</div></div>
      <div class="phoenix-button"><div class="phoenix-button__content">确定</div></div>
    </div>
  </div>
</form>
<script>
  const radios = Array.from(document.querySelectorAll('.phoenix-radio'));
  radios.forEach((radio) => {
    radio.addEventListener('click', () => {
      radios.forEach((r) => r.classList.remove('phoenix-radio--checked'));
      radio.classList.add('phoenix-radio--checked');
    });
  });
  const ethnicSelect = document.getElementById('ethnic-select');
  const ethnicInput = ethnicSelect.querySelector('.phoenix-select__input');
  const ethnicPanel = document.getElementById('ethnic-panel');
  let pendingEthnic = '';
  ethnicSelect.addEventListener('click', () => { ethnicPanel.style.display = 'block'; });
  ethnicPanel.querySelectorAll('.list-item-container').forEach((item) => {
    item.querySelector('.icon-container').addEventListener('click', () => {
      pendingEthnic = item.querySelector('.item-text-label').textContent.trim();
    });
  });
  ethnicPanel.querySelectorAll('.selector-footer-button .phoenix-button').forEach((btn) => {
    btn.addEventListener('click', () => {
      if (btn.innerText.trim() === '确定' && pendingEthnic) {
        ethnicInput.value = pendingEthnic;
        ethnicSelect.querySelector('.phoenix-select__placeHolder').textContent = pendingEthnic;
      }
      ethnicPanel.style.display = 'none';
    });
  });
</script>
</body></html>"""


class _PhoenixPickersHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        data = PHOENIX_PICKERS_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


def test_phoenix_radio_group_nesting_and_constant_selector(tmp_path: Path) -> None:
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    runtime.profile.upsert_confirmed_field(field_key="gender", value="女", entity_key="self")
    runtime.profile.upsert_confirmed_field(field_key="ethnicity", value="汉族", entity_key="self")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _PhoenixPickersHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    cfg = AppConfig(
        app_data_dir=tmp_path / "browser",
        headless=True,
        bypass_proxy_for_loopback=True,
    )
    runtime.resolver.register_url("url:pickers", base_url)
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
        assert tools.navigate(NavigateArgs(approved_url_ref="url:pickers")).status == "ok"
        obs = tools.observe()
        gender_elements = [el for el in obs.elements if el.label == "性别"]
        # BEM children like .phoenix-radio-group__radio must not duplicate the radio group.
        assert len(gender_elements) == 1
        gender = gender_elements[0]
        assert gender.input_type == "custom_radio"
        assert [opt.label for opt in gender.options] == ["男", "女", "保密"]
        ethnicity = next(el for el in obs.elements if el.label == "民族")
        assert ethnicity.input_type == "custom_select"
        for label, ref in (("性别", "live:gender"), ("民族", "live:ethnicity")):
            current = tools.observe()
            element = next(el for el in current.elements if el.label == label)
            result = tools.fill(
                FillArgs(
                    observation_id=current.observation_id,
                    element_id=element.element_id,
                    value_ref=ref,
                )
            )
            assert result.status == "ok", (label, result.code, result.safe_message)
        assert session.page.locator("#ethnic-select .phoenix-select__input").input_value() == "汉族"
        assert session.page.locator(".phoenix-radio--checked").inner_text().strip() == "女"
    finally:
        session.close()
        server.shutdown()
        server.server_close()
        try:
            runtime.checkpoints.close()
        except Exception:
            pass


PHOENIX_DATE_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>绑定</title></head>
<body>
<form onsubmit="return false;">
  <div class="form-item form-item--phoenix">
    <div class="form-item__title"><a class="form-item__required"></a><label class="form-item__text">出生日期</label></div>
    <div class="form-item__control">
      <div class="phoenix-select phoenix-select--editable" id="birth-select">
        <div class="phoenix-select__placeHolder">请选择</div>
        <ul class="phoenix-select__content">
          <li class="phoenix-select__inputWrapper"><input class="phoenix-select__input" value="" /></li>
        </ul>
      </div>
    </div>
  </div>
  <div class="phoenix-date-picker" id="birth-picker"
       style="display:none;position:absolute;left:20px;top:140px;width:260px;background:#fff;">
    <div class="phoenix-calendar">
      <div class="phoenix-calendar-header">
        <a class="phoenix-calendar-prev-year-btn">«</a>
        <a class="phoenix-calendar-prev-month-btn">‹</a>
        <span class="phoenix-calendar-ym-select"></span>
        <a class="phoenix-calendar-next-month-btn">›</a>
        <a class="phoenix-calendar-next-year-btn">»</a>
      </div>
      <table class="phoenix-calendar-table"><tbody id="birth-days"></tbody></table>
    </div>
  </div>
</form>
<script>
  const picker = document.getElementById('birth-picker');
  const birthSelect = document.getElementById('birth-select');
  const birthInput = birthSelect.querySelector('.phoenix-select__input');
  let cy = 2026, cm = 12;
  function renderCalendar() {
    document.querySelector('.phoenix-calendar-ym-select').textContent = cy + '年' + cm + '月';
    const body = document.getElementById('birth-days');
    body.innerHTML = '';
    const days = new Date(cy, cm, 0).getDate();
    let row = document.createElement('tr');
    for (let d = 1; d <= days; d += 1) {
      if ((d - 1) % 7 === 0 && d > 1) { body.appendChild(row); row = document.createElement('tr'); }
      const td = document.createElement('td');
      td.className = 'phoenix-calendar-cell phoenix-calendar-cell-in-view';
      td.textContent = String(d);
      td.addEventListener('click', () => {
        const mm = String(cm).padStart(2, '0');
        const dd = String(d).padStart(2, '0');
        birthInput.value = cy + '-' + mm + '-' + dd;
        birthSelect.querySelector('.phoenix-select__placeHolder').textContent = birthInput.value;
        picker.style.display = 'none';
      });
      row.appendChild(td);
    }
    body.appendChild(row);
  }
  document.querySelector('.phoenix-calendar-prev-year-btn').addEventListener('click', () => { cy -= 1; renderCalendar(); });
  document.querySelector('.phoenix-calendar-next-year-btn').addEventListener('click', () => { cy += 1; renderCalendar(); });
  document.querySelector('.phoenix-calendar-prev-month-btn').addEventListener('click', () => { cm -= 1; if (cm < 1) { cm = 12; cy -= 1; } renderCalendar(); });
  document.querySelector('.phoenix-calendar-next-month-btn').addEventListener('click', () => { cm += 1; if (cm > 12) { cm = 1; cy += 1; } renderCalendar(); });
  birthSelect.addEventListener('click', () => { picker.style.display = 'block'; renderCalendar(); });
</script>
</body></html>"""


class _PhoenixDateHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        data = PHOENIX_DATE_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


def test_phoenix_date_picker_selects_chinese_date_and_verifies(tmp_path: Path) -> None:
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    runtime.profile.upsert_confirmed_field(
        field_key="birth_date", value="2003年8月11日", entity_key="self"
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), _PhoenixDateHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    cfg = AppConfig(
        app_data_dir=tmp_path / "browser",
        headless=True,
        bypass_proxy_for_loopback=True,
    )
    runtime.resolver.register_url("url:birthdate", base_url)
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
        assert tools.navigate(NavigateArgs(approved_url_ref="url:birthdate")).status == "ok"
        obs = tools.observe()
        element = next(el for el in obs.elements if el.label == "出生日期")
        assert element.input_type == "custom_select"
        result = tools.fill(
            FillArgs(
                observation_id=obs.observation_id,
                element_id=element.element_id,
                value_ref="live:birth_date",
            )
        )
        assert result.status == "ok", (result.code, result.safe_message)
        assert session.page.locator("#birth-select .phoenix-select__input").input_value() == "2003-08-11"
        current = tools.observe()
        filled = next(el for el in current.elements if el.label == "出生日期")
        assert filled.filled is True
        verified = tools.verify_field(
            VerifyFieldArgs(
                observation_id=current.observation_id,
                element_id=filled.element_id,
                value_ref="live:birth_date",
            )
        )
        assert verified.status == "ok", (verified.code, verified.safe_message)
    finally:
        session.close()
        server.shutdown()
        server.server_close()
        try:
            runtime.checkpoints.close()
        except Exception:
            pass


GENERIC_OPTION_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>绑定</title></head>
<body>
<form onsubmit="return false;">
  <div class="form-item form-item--phoenix">
    <div class="form-item__title"><a class="form-item__required"></a><label class="form-item__text">毕业届别</label></div>
    <div class="form-item__control">
      <div class="phoenix-select phoenix-select--editable">
        <div class="phoenix-select__placeHolder">请选择</div>
        <ul class="phoenix-select__content">
          <li class="phoenix-select__inputWrapper"><input class="phoenix-select__input" value="" /></li>
        </ul>
      </div>
    </div>
  </div>
  <div class="phoenix-selectList" style="display:none;position:absolute;left:20px;top:80px;width:260px;">
    <div class="phoenix-selectList__contentWraper">
      <ul class="phoenix-selectList__list">
        <li class="phoenix-selectList__listItem"><span class="phoenix-selectList__singleLabel">2025届</span></li>
        <li class="phoenix-selectList__listItem"><span class="phoenix-selectList__singleLabel">2026届</span></li>
        <li class="phoenix-selectList__listItem"><span class="phoenix-selectList__singleLabel">其他</span></li>
      </ul>
    </div>
  </div>
</form>
<script>
  const sel = document.querySelector('.phoenix-select');
  const list = document.querySelector('.phoenix-selectList');
  const input = document.querySelector('.phoenix-select__input');
  sel.addEventListener('click', () => { list.style.display = 'block'; });
  list.addEventListener('click', (event) => {
    const li = event.target.closest('.phoenix-selectList__listItem');
    if (!li) return;
    const text = li.innerText.trim();
    input.value = text;
    document.querySelector('.phoenix-select__placeHolder').textContent = text;
    list.style.display = 'none';
  });
</script>
</body></html>"""


class _GenericOptionHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        data = GENERIC_OPTION_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


def test_required_select_falls_back_to_other_when_value_not_listed(tmp_path: Path) -> None:
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    runtime.profile.upsert_confirmed_field(
        field_key="graduation_year", value="2028届", entity_key="self"
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), _GenericOptionHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    cfg = AppConfig(
        app_data_dir=tmp_path / "browser",
        headless=True,
        bypass_proxy_for_loopback=True,
    )
    runtime.resolver.register_url("url:generic", base_url)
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
        assert tools.navigate(NavigateArgs(approved_url_ref="url:generic")).status == "ok"
        obs = tools.observe()
        element = next(el for el in obs.elements if el.label == "毕业届别")
        assert element.input_type == "custom_select"
        result = tools.fill(
            FillArgs(
                observation_id=obs.observation_id,
                element_id=element.element_id,
                value_ref="live:graduation_year",
            )
        )
        assert result.status == "ok", (result.code, result.safe_message)
        assert session.page.locator(".phoenix-select__input").input_value() == "其他"
    finally:
        session.close()
        server.shutdown()
        server.server_close()
        try:
            runtime.checkpoints.close()
        except Exception:
            pass


RETRY_SELECT_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>绑定</title></head>
<body>
<form onsubmit="return false;">
  <div class="form-item form-item--phoenix">
    <div class="form-item__title"><label class="form-item__text">英语等级</label></div>
    <div class="form-item__control">
      <div class="phoenix-select phoenix-select--editable">
        <div class="phoenix-select__placeHolder">请选择</div>
        <ul class="phoenix-select__content">
          <li class="phoenix-select__inputWrapper"><input class="phoenix-select__input" value="" /></li>
        </ul>
      </div>
    </div>
  </div>
  <div class="phoenix-selectList" style="display:none;position:absolute;left:20px;top:80px;width:260px;">
    <div class="phoenix-selectList__contentWraper">
      <ul class="phoenix-selectList__list">
        <li class="phoenix-selectList__listItem"><span class="phoenix-selectList__singleLabel">四级</span></li>
        <li class="phoenix-selectList__listItem"><span class="phoenix-selectList__singleLabel">六级</span></li>
      </ul>
    </div>
  </div>
</form>
<script>
  const sel = document.querySelector('.phoenix-select');
  const list = document.querySelector('.phoenix-selectList');
  const input = document.querySelector('.phoenix-select__input');
  sel.addEventListener('click', (event) => {
    event.stopPropagation();
    list.style.display = list.style.display === 'block' ? 'none' : 'block';
  });
  list.addEventListener('click', (event) => {
    const li = event.target.closest('.phoenix-selectList__listItem');
    if (!li) return;
    const text = li.innerText.trim();
    input.value = text;
    document.querySelector('.phoenix-select__placeHolder').textContent = text;
    list.style.display = 'none';
  });
  document.addEventListener('click', (event) => {
    if (!sel.contains(event.target) && !list.contains(event.target)) list.style.display = 'none';
  });
</script>
</body></html>"""


class _RetrySelectHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        data = RETRY_SELECT_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


def test_failed_custom_select_closes_overlay_so_immediate_retry_works(
    tmp_path: Path,
) -> None:
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    runtime.profile.upsert_confirmed_field(
        field_key="english_bad", value="CET—6", entity_key="self"
    )
    runtime.profile.upsert_confirmed_field(
        field_key="english_good", value="六级", entity_key="self"
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RetrySelectHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    cfg = AppConfig(
        app_data_dir=tmp_path / "browser",
        headless=True,
        bypass_proxy_for_loopback=True,
    )
    runtime.resolver.register_url("url:retry", base_url)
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
        assert tools.navigate(NavigateArgs(approved_url_ref="url:retry")).status == "ok"
        obs = tools.observe()
        element = next(el for el in obs.elements if el.label == "英语等级")
        assert element.input_type == "custom_select"
        failed = tools.fill(
            FillArgs(
                observation_id=obs.observation_id,
                element_id=element.element_id,
                value_ref="live:english_bad",
            )
        )
        assert failed.status == "error"
        assert "页面可选项：四级、六级" in failed.safe_message
        assert not session.page.locator(".phoenix-selectList").first.is_visible()
        retried = tools.fill(
            FillArgs(
                observation_id=obs.observation_id,
                element_id=element.element_id,
                value_ref="live:english_good",
            )
        )
        assert retried.status == "ok", (retried.code, retried.safe_message)
        assert session.page.locator(".phoenix-select__input").input_value() == "六级"
    finally:
        session.close()
        server.shutdown()
        server.server_close()
        try:
            runtime.checkpoints.close()
        except Exception:
            pass
