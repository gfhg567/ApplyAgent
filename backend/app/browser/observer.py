"""Sanitized DOM page observer with staleness & fingerprint verification (S01-04)."""

from __future__ import annotations

import hashlib
import json
from typing import Any
from urllib.parse import urlsplit

from playwright.sync_api import Locator, Page

from backend.app.browser.session import BrowserSession
from backend.app.browser.shared import unwrap_sync_proxy
from backend.app.domain.exceptions import (
    ElementAmbiguousError,
    ElementNotFoundError,
    StaleObservationError,
)
from backend.app.domain.models import (
    ObservedElement,
    OptionDescriptor,
    PageKind,
    PageObservation,
    SensitivityLevel,
)
from backend.app.policy.gateway import SUBMIT_TEXT_PATTERN, canonical_origin
from backend.app.policy.redaction import RedactionGuard, sha256_text

_SECRET_FIELD_NAMES = {"id_number", "idcard", "identity", "password", "passwd", "ssn"}
_PRIVATE_FIELD_NAMES = {"phone", "mobile", "telephone", "tel"}

# Fixed read-only extraction script (NOT an arbitrary model-callable JS tool)
_EXTRACT_JS = r"""
(options) => {
  let assignUid = false;
  let uidPrefix = 'aa_';
  if (typeof options === 'boolean') {
    assignUid = options;
  } else if (options && typeof options === 'object') {
    assignUid = Boolean(options.assign);
    if (typeof options.prefix === 'string' && options.prefix) uidPrefix = options.prefix;
  }
  if (assignUid && typeof window.__aaUidCounter !== 'number') {
    window.__aaUidCounter = 0;
  }
  const selector = 'input:not([type="hidden"]), textarea, select, button, a[href], .phoenix-radio-group, .ant-radio-group, .el-radio-group, .arco-radio-group, .ivu-radio-group, [role="radiogroup"], [class*="radio-group"], [class*="radioGroup"], [role="combobox"]:not(select)';
  const nodes = Array.from(document.querySelectorAll(selector));
  const extraClickable = new Set();

  function isVisible(el) {
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 || rect.height > 0 || el.type === 'file';
  }

  const RADIO_GROUP_SEL = '.phoenix-radio-group, .ant-radio-group, .el-radio-group, .arco-radio-group, .ivu-radio-group, [role="radiogroup"], [class*="radio-group"], [class*="radioGroup"]';
  const RADIO_OPTION_SEL = '.phoenix-radio, .ant-radio-wrapper, .el-radio, .arco-radio, .ivu-radio-wrapper, [role="radio"], label';
  const SELECT_ROOT_SEL = '.phoenix-select, .ant-select, .el-select, .arco-select, .ivu-select';
  const FORM_ITEM_SEL = '.form-item, .ant-form-item, .el-form-item, .arco-form-item, .ivu-form-item, .form-item__content, .field, .field-item, .question-item, .form-group';
  const LABEL_SEL = '.form-item__title .form-item__text, .form-item__text, .ant-form-item-label label, .ant-form-item-label, .el-form-item__label, .arco-form-item-label, .ivu-form-item-label, legend, .form-label, .field-label, .question-title, .question-label';
  const ERROR_SEL = '.field-error, .ant-form-item-explain-error, .el-form-item__error, .arco-form-item-message, .ivu-form-item-error-tip, [role="alert"]';

  function normText(node) {
    return ((node && (node.innerText || node.textContent)) || '').replace(/\s+/g, ' ').trim();
  }

  function findLabel(el) {
    const aria = el.getAttribute('aria-label');
    if (aria && aria.trim()) return aria.trim();
    const formItem = el.closest && el.closest(FORM_ITEM_SEL);
    if (formItem) {
      const formLabel = formItem.querySelector(LABEL_SEL);
      if (formLabel && normText(formLabel)) return normText(formLabel);
    }
    if (el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl && normText(lbl)) return normText(lbl);
    }
    const parentLabel = el.closest && el.closest('label');
    if (parentLabel && normText(parentLabel)) return normText(parentLabel);
    if (el.tagName === 'BUTTON' || el.tagName === 'A' || extraClickable.has(el)) {
      return normText(el);
    }
    return (el.getAttribute('placeholder') || el.getAttribute('aria-placeholder') || el.getAttribute('name') || el.id || '').trim();
  }

  function findValidationError(el) {
    if (el.id) {
      const err = document.getElementById(`${el.id}-error`);
      if (err && normText(err)) return normText(err);
    }
    const scope = (el.closest && el.closest(FORM_ITEM_SEL)) || el.parentElement;
    if (scope) {
      const err = scope.querySelector(ERROR_SEL);
      if (err && normText(err)) return normText(err);
    }
    const parent = el.parentElement;
    if (parent) {
      const err = parent.querySelector(ERROR_SEL);
      if (err && normText(err)) return normText(err);
    }
    return null;
  }

  function radioOptionText(opt) {
    return normText(opt) || (opt.getAttribute('aria-label') || '').trim();
  }
  function radioOptionChecked(opt) {
    if (opt.getAttribute && opt.getAttribute('aria-checked') === 'true') return true;
    const cls = typeof opt.className === 'string' ? opt.className : '';
    if (/(^|[-_\s])(checked|selected)($|[-_\s])/i.test(cls)) return true;
    if (opt.matches && opt.matches('input[type="radio"]')) return Boolean(opt.checked);
    const input = opt.querySelector && opt.querySelector('input[type="radio"]');
    return Boolean(input && input.checked);
  }
  function collectRadioOptions(root) {
    const out = [];
    for (const opt of Array.from(root.querySelectorAll(RADIO_OPTION_SEL))) {
      if (opt === root) continue;
      const cls = typeof opt.className === 'string' ? opt.className : '';
      if (opt.tagName === 'LABEL' && !opt.querySelector('input[type="radio"], [role="radio"]') && !/radio/i.test(cls)) continue;
      const text = radioOptionText(opt);
      if (!text) continue;
      if (out.some(item => item.label === text)) continue;
      out.push({ label: text.slice(0, 120), value: text, selected: radioOptionChecked(opt) });
    }
    return out;
  }
  function readCustomSelectValue(root) {
    if (!root) return '';
    const valueSelectors = [
      '.ant-select-selection-item', '.el-select__selected-item', '.arco-select-view-value',
      '.ivu-select-selected-value', '.phoenix-select__input', 'input'
    ];
    for (const sel of valueSelectors) {
      const node = root.querySelector(sel);
      if (!node) continue;
      if (node.tagName === 'INPUT' || node.tagName === 'TEXTAREA') {
        const value = String(node.value || '').trim();
        if (value) return value;
      } else {
        const text = normText(node);
        if (text) return text;
      }
    }
    if (!root.querySelector('input, select')) {
      const text = normText(root);
      if (text && text.length <= 80) return text;
    }
    return '';
  }

  const SECTION_KEYWORDS = [
    '家庭成员', '家庭主要成员', '主要家庭成员', '家庭成员信息', '亲属', '社会关系',
    '教育经历', '教育背景', '学历信息', '教育信息',
    '实习经历', '工作经历', '职业经历', '工作经验',
    '项目经历', '项目经验', '科研经历',
    '获奖情况', '获奖经历', '荣誉奖项', '获奖记录',
    '成绩单', '成绩表', '证书', '资格证书', '作品集', '其他附件', '补充材料'
  ];
  function normalizeHint(text) {
    const cleaned = (text || '').replace(/\s+/g, ' ').trim();
    if (!cleaned || cleaned.length > 30) return '';
    return SECTION_KEYWORDS.some(k => cleaned.includes(k)) ? cleaned : '';
  }
  function findSectionHint(el) {
    let node = el.parentElement;
    for (let depth = 0; node && depth < 8; depth += 1, node = node.parentElement) {
      if (node === document.body || node === document.documentElement) break;
      const attrHit = normalizeHint(
        [node.getAttribute && node.getAttribute('data-title'), node.getAttribute && node.getAttribute('aria-label')]
          .filter(Boolean)
          .join(' ')
      );
      if (attrHit) return attrHit;
      if (node.previousElementSibling) {
        const prevHit = normalizeHint(node.previousElementSibling.innerText || node.previousElementSibling.textContent || '');
        if (prevHit) return prevHit;
      }
      if (node.querySelectorAll) {
        const headings = node.querySelectorAll(
          ':scope > legend, :scope > caption, :scope > h1, :scope > h2, :scope > h3, :scope > h4, :scope > .form-item__title, :scope > .section-title, :scope > .card-title, :scope > .panel-title'
        );
        for (const heading of Array.from(headings).slice(0, 4)) {
          const hit = normalizeHint(heading.innerText || heading.textContent || '');
          if (hit) return hit;
        }
      }
      if (node.tagName === 'TABLE' && node.caption) {
        const captionHit = normalizeHint(node.caption.innerText || node.caption.textContent || '');
        if (captionHit) return captionHit;
      }
    }
    return '';
  }

  // Some portals render clickable actions as plain spans/divs (e.g. Beisen "获取验证码").
  // Include short, leaf-like clickable send-code controls so they can be observed as buttons.
  const SEND_CODE_TEXT_RE = /^(获取验证码|发送验证码|重新发送|重新获取|获取短信验证码|发送短信|发送动态码|获取动态码|获取邮箱验证码|发送邮箱验证码|获取语音验证码)(\s*[（(]?\s*\d+\s*[sS秒]?\s*[)）]?)?$/;
  for (const el of Array.from(document.querySelectorAll('span, div, label, strong, a'))) {
    if (el.tagName === 'A' && el.hasAttribute('href')) continue;
    const rawText = el.textContent || '';
    if (!rawText || rawText.length > 80) continue;
    const text = rawText.replace(/\s+/g, ' ').trim();
    if (!text || text.length > 24 || !SEND_CODE_TEXT_RE.test(text)) continue;
    if (Array.from(el.children).some(child => (child.textContent || '').replace(/\s+/g, ' ').trim() === text)) continue;
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden') continue;
    const roleAttr = (el.getAttribute('role') || '').toLowerCase();
    const clickable = style.cursor === 'pointer' || roleAttr === 'button' || el.hasAttribute('onclick');
    if (!clickable) continue;
    if (el.closest && el.closest('#apply-agent-panel-root')) continue;
    extraClickable.add(el);
    nodes.push(el);
  }

  const elements = [];
  for (const el of nodes) {
    const tag = el.tagName.toLowerCase();
    const roleAttr = el.getAttribute('role');
    const isRadioGroup = Boolean(el.matches && el.matches(RADIO_GROUP_SEL));
    if (isRadioGroup && el.parentElement) {
      // Generic [class*="radio-group"] also matches BEM children such as
      // `.phoenix-radio-group__radioItem` / `.phoenix-radio-group__radio`; only represent the
      // outermost radio group so duplicate labels are not emitted for each nested option.
      const outerGroup = el.parentElement.closest(RADIO_GROUP_SEL);
      if (outerGroup && outerGroup !== el) continue;
    }
    const selectRoot = el.closest && el.closest(SELECT_ROOT_SEL);
    const selectByRole = roleAttr === 'combobox' && tag !== 'select' && tag !== 'input';
    if (
      tag !== 'input' && tag !== 'select' && tag !== 'textarea' && !isRadioGroup &&
      selectByRole && el.querySelector('input, select')
    ) {
      // Prefer the inner input/native select; avoids duplicate custom-select controls.
      continue;
    }
    let inputType = tag === 'input' || tag === 'button' ? (el.getAttribute('type') || (tag === 'input' ? 'text' : '')).toLowerCase() : null;
    if (isRadioGroup) {
      inputType = 'custom_radio';
    } else if (
      tag !== 'select' &&
      (Boolean(selectRoot) || (tag === 'input' && roleAttr === 'combobox') || selectByRole)
    ) {
      inputType = 'custom_select';
    }
    if (tag === 'input' && inputType === 'radio') {
      const radioGroup = el.closest && el.closest(RADIO_GROUP_SEL);
      if (radioGroup) continue;  // represented by the enclosing custom radio group
    }
    let uid = el.getAttribute('data-aa-uid');
    if (!uid && assignUid) {
      window.__aaUidCounter += 1;
      uid = uidPrefix + window.__aaUidCounter;
      el.setAttribute('data-aa-uid', uid);
    }

    const explicitRole = el.getAttribute('role');
    let role = extraClickable.has(el) ? 'button' : explicitRole;
    if (inputType === 'custom_select' || inputType === 'custom_radio') {
      role = 'combobox';
    } else if (!role) {
      if (tag === 'select') role = 'combobox';
      else if (tag === 'textarea') role = 'textbox';
      else if (tag === 'button') role = 'button';
      else if (tag === 'a') role = 'link';
      else if (tag === 'input') {
        if (inputType === 'checkbox') role = 'checkbox';
        else if (inputType === 'radio') role = 'radio';
        else if (inputType === 'submit' || inputType === 'button') role = 'button';
        else if (inputType === 'file') role = 'file_input';
        else role = 'textbox';
      } else {
        role = 'generic';
      }
    }

    const options = [];
    if (tag === 'select') {
      for (const opt of Array.from(el.options)) {
        options.push({
          label: (opt.text || '').trim(),
          value: opt.value,
          selected: Boolean(opt.selected),
        });
      }
    } else if (isRadioGroup) {
      for (const opt of collectRadioOptions(el)) options.push(opt);
    }

    let rawValue = '';
    let filled = false;
    let uploadedFilename = null;
    if (tag === 'input' && inputType === 'file') {
      if (el.files && el.files.length > 0) {
        filled = true;
        uploadedFilename = el.files[0].name;
      }
    } else if (isRadioGroup) {
      const selectedOption = options.find(opt => opt.selected);
      rawValue = selectedOption ? String(selectedOption.value) : '';
      filled = Boolean(selectedOption);
    } else if (inputType === 'custom_select') {
      const root = selectRoot || (selectByRole ? el : null);
      rawValue = readCustomSelectValue(root) || (tag === 'input' ? String(el.value || '').trim() : '');
      filled = rawValue.trim() !== '';
    } else if (tag === 'input' && (inputType === 'checkbox' || inputType === 'radio')) {
      filled = Boolean(el.checked);
      rawValue = el.checked ? (el.value || 'checked') : '';
    } else if (tag === 'select') {
      rawValue = el.value || '';
      filled = rawValue !== '';
    } else if (tag === 'input' || tag === 'textarea') {
      rawValue = el.value || '';
      filled = rawValue.trim() !== '';
    }

    const inForm = Boolean(el.closest('form'));
    const attrSubmit = (el.getAttribute('data-submit') || '').toLowerCase() === 'true';
    const attrAction = (el.getAttribute('data-action') || '').toLowerCase();
    const onclickAttr = (el.getAttribute('onclick') || '').toLowerCase();
    const formActionAttr = (el.getAttribute('formaction') || '').toLowerCase();
    const implicitButtonSubmit = tag === 'button' && inForm && (!el.hasAttribute('type') || inputType === 'submit');
    const explicitInputSubmit = tag === 'input' && inputType === 'submit';

    const isSubmitAttr = Boolean(
      attrSubmit ||
      attrAction === 'submit' ||
      explicitInputSubmit ||
      implicitButtonSubmit ||
      formActionAttr.includes('submit') ||
      onclickAttr.includes('.submit(')
    );

    const formItemForReq = el.closest && el.closest(FORM_ITEM_SEL);
    const formReqClass = formItemForReq && typeof formItemForReq.className === 'string' ? formItemForReq.className : '';
    const formRequired = Boolean(
      formItemForReq && (
        formItemForReq.querySelector('.form-item__required, .ant-form-item-required, .el-form-item.is-required, .el-form-item__label.is-required, .arco-form-item-label-required-symbol, .ivu-form-item-required, .is-required, .required') ||
        /(^|\s)(is-required|required)(\s|$)/.test(formReqClass)
      )
    );

    elements.push({
      dom_uid: uid || '',
      tag,
      input_type: inputType,
      name_attr: el.getAttribute('name'),
      label: findLabel(el),
      section_hint: findSectionHint(el),
      role,
      required: Boolean(el.required || el.getAttribute('aria-required') === 'true' || formRequired),
      filled,
      disabled: Boolean(el.disabled),
      visible: isVisible(el),
      validation_error: findValidationError(el),
      sensitivity_attr: (el.getAttribute('data-sensitivity') || '').toLowerCase(),
      raw_value: rawValue,
      uploaded_filename: uploadedFilename,
      options,
      is_submit_attr: isSubmitAttr,
    });
  }

  const formErrors = Array.from(document.querySelectorAll(ERROR_SEL))
    .map(n => (n.innerText || '').trim())
    .filter(Boolean);

  function isVisibleBox(el) {
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  const loginTextRe = /^(登录|登录\s*\/\s*注册|立即登录|登录后报名|登录后申请|请先登录|账号登录|扫码登录)$/;
  let loginCta = false;
  for (const el of Array.from(document.querySelectorAll('button, a, [role="button"], div, span'))) {
    if (el.children.length > 3) continue;
    const txt = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
    if (!loginTextRe.test(txt)) continue;
    const cls = typeof el.className === 'string' ? el.className : '';
    const id = el.id || '';
    const tag = el.tagName.toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();
    if (
      (tag === 'button' || tag === 'a' || role === 'button' || /login|signin|register/i.test(`${cls} ${id}`)) &&
      isVisibleBox(el)
    ) {
      loginCta = true;
      break;
    }
  }
  const passwordInput = Array.from(document.querySelectorAll('input[type="password"]')).some(isVisibleBox);
  const passwordHint = Boolean(passwordInput);

  let captchaHint = false;
  const captchaFieldRe = /(验证码|图形码|校验码|captcha|verification\s*code|verifycode|vcode|smscode)/i;
  for (const el of Array.from(document.querySelectorAll('input, textarea'))) {
    if (!isVisibleBox(el)) continue;
    const meta = [el.getAttribute('placeholder') || '', el.getAttribute('name') || '', el.id || '', findLabel(el) || ''].join(' ');
    if (captchaFieldRe.test(meta)) {
      captchaHint = true;
      break;
    }
  }
  if (!captchaHint) {
    const captchaNodes = document.querySelectorAll(
      '[class*="captcha" i], [id*="captcha" i], [class*="slider-verify" i], [class*="verify-slider" i]'
    );
    for (const el of Array.from(captchaNodes)) {
      if (isVisibleBox(el)) {
        captchaHint = true;
        break;
      }
    }
  }
  if (!captchaHint) {
    for (const el of Array.from(document.querySelectorAll('div, span, p'))) {
      if (el.children.length > 0) continue;
      const txt = (el.innerText || el.textContent || '').trim();
      if (/(拖动滑块|请完成安全验证|滑动验证|人机验证)/.test(txt) && isVisibleBox(el)) {
        captchaHint = true;
        break;
      }
    }
  }

  const body = document.body;
  const pageKindAttr = body ? (body.getAttribute('data-page-kind') || '') : '';
  const stepAttr = body ? body.getAttribute('data-step') : null;
  const totalStepsAttr = body ? body.getAttribute('data-total-steps') : null;

  return {
    url: window.location.href,
    title: document.title || '',
    page_kind_attr: pageKindAttr,
    step_index: stepAttr ? parseInt(stepAttr, 10) : null,
    total_steps: totalStepsAttr ? parseInt(totalStepsAttr, 10) : null,
    elements,
    form_errors: formErrors,
    login_hint: Boolean(loginCta || passwordInput),
    password_hint: passwordHint,
    captcha_hint: captchaHint,
  };
}
"""


def _infer_sensitivity(name_attr: str | None, sensitivity_attr: str, input_type: str | None) -> SensitivityLevel:
    if sensitivity_attr == "secret" or (input_type or "").lower() == "password":
        return SensitivityLevel.SECRET
    if sensitivity_attr == "private":
        return SensitivityLevel.PRIVATE
    name_l = (name_attr or "").lower()
    if name_l in _SECRET_FIELD_NAMES:
        return SensitivityLevel.SECRET
    if name_l in _PRIVATE_FIELD_NAMES:
        return SensitivityLevel.PRIVATE
    return SensitivityLevel.PUBLIC


def _infer_page_kind(
    page_kind_attr: str,
    url_path: str,
    *,
    has_form_inputs: bool = False,
    login_hint: bool = False,
    captcha_hint: bool = False,
    password_hint: bool = False,
) -> PageKind:
    mapping = {
        "application_form": PageKind.APPLICATION_FORM,
        "multi_step_form": PageKind.MULTI_STEP_FORM,
        "review_page": PageKind.REVIEW_PAGE,
        "receipt_page": PageKind.RECEIPT_PAGE,
        "applications_list": PageKind.APPLICATIONS_LIST,
        "login": PageKind.LOGIN,
        "captcha": PageKind.CAPTCHA,
    }
    if page_kind_attr in mapping:
        return mapping[page_kind_attr]
    if captcha_hint:
        return PageKind.CAPTCHA
    route_text = url_path.lower()
    if any(
        marker in route_text
        for marker in ("/login", "/signin", "/register", "/passport", "login.html")
    ):
        return PageKind.LOGIN
    # A public header "登录" link on an otherwise visible application form must not be
    # misclassified as a login wall on arbitrary sites; a password input still wins.
    if password_hint or (login_hint and not has_form_inputs):
        return PageKind.LOGIN
    if "/receipt/" in url_path:
        return PageKind.RECEIPT_PAGE
    if "/applications" in url_path:
        return PageKind.APPLICATIONS_LIST
    if has_form_inputs:
        return PageKind.APPLICATION_FORM
    return PageKind.UNKNOWN


def _compute_structural_fingerprint(raw: dict[str, Any]) -> str:
    """Compute deterministic structural fingerprint of page origin, URL path, and interactive DOM."""
    parsed = urlsplit(raw["url"])
    origin = (
        canonical_origin(raw["url"])
        if parsed.scheme in ("http", "https")
        else f"{parsed.scheme}://"
    )
    sig_elements = [
        {
            "uid": e["dom_uid"],
            "tag": e["tag"],
            "type": e["input_type"],
            "name": e["name_attr"],
            "label": e["label"],
            "req": e["required"],
            "dis": e["disabled"],
            "vis": e["visible"],
            "frame": e.get("frame_url") or "",
            "opts": [
                {"l": o["label"], "vh": sha256_text(o["value"])}
                for o in e["options"]
            ],
        }
        for e in raw["elements"]
    ]
    payload = {
        "origin": origin,
        "path": parsed.path,
        "step": raw["step_index"],
        "kind": raw["page_kind_attr"],
        "elements": sig_elements,
    }
    return sha256_text(json.dumps(payload, ensure_ascii=False, sort_keys=True))


class PageObserver:
    """Produces versioned sanitized PageObservations and enforces observation freshness."""

    def __init__(
        self,
        *,
        session: BrowserSession,
        redaction: RedactionGuard,
    ) -> None:
        self._session = session
        self._redaction = redaction
        self._counter = 0
        self._current_obs: PageObservation | None = None
        # Internal maps scoped to current observation_id (never leaked to external callers)
        self._option_raw_values: dict[tuple[str, str], str] = {}
        self._element_sensitivity: dict[str, SensitivityLevel] = {}
        # dom_uid -> same-origin child Frame object (empty for main-frame elements)
        self._element_frames: dict[str, Any] = {}

    @property
    def current_observation(self) -> PageObservation | None:
        return self._current_obs

    def invalidate(self) -> None:
        """Explicitly invalidate the current observation."""
        self._current_obs = None
        self._option_raw_values.clear()
        self._element_sensitivity.clear()
        self._element_frames.clear()

    def _extract_all(self, assign_uid: bool) -> tuple[dict[str, Any], dict[str, Any]]:
        """Extract main-document controls plus same-origin iframe controls (read-only).

        Cross-origin frames are never inspected. Element uids are prefixed per frame so main
        document and iframe DOM nodes never collide.
        """
        page: Page = self._session.page
        raw_any: Any = page.evaluate(
            _EXTRACT_JS, {"assign": assign_uid, "prefix": "aa_"}
        )
        raw: dict[str, Any] = raw_any if isinstance(raw_any, dict) else {}
        merged_elements = list(raw.get("elements") or [])
        merged_errors = list(raw.get("form_errors") or [])
        frame_map: dict[str, Any] = {}

        try:
            frames = list(page.frames)
        except Exception:
            frames = []
        main_target = None
        try:
            main_target = unwrap_sync_proxy(page.main_frame)
        except Exception:
            main_target = None
        top_url = str(raw.get("url") or "")
        top_origin = ""
        try:
            top_parsed = urlsplit(top_url)
            if top_parsed.scheme in ("http", "https"):
                top_origin = canonical_origin(top_url)
            else:
                top_origin = f"{top_parsed.scheme}://"
        except Exception:
            top_origin = ""

        for frame in frames:
            if main_target is not None and unwrap_sync_proxy(frame) is main_target:
                continue
            try:
                frame_url = str(frame.url or "")
            except Exception:
                continue
            if frame_url and not frame_url.startswith("about:blank"):
                try:
                    parsed_frame = urlsplit(frame_url)
                    if parsed_frame.scheme not in ("http", "https"):
                        continue
                    if canonical_origin(frame_url) != top_origin:
                        # Cross-origin iframe contents are intentionally left unread.
                        continue
                except Exception:
                    continue
            digest = hashlib.sha1(frame_url.encode("utf-8")).hexdigest()[:6]
            try:
                frame_raw = frame.evaluate(
                    _EXTRACT_JS,
                    {"assign": assign_uid, "prefix": f"f{digest}_aa_"},
                )
            except Exception:
                continue
            if not isinstance(frame_raw, dict):
                continue
            for hint_key in ("login_hint", "password_hint", "captcha_hint"):
                raw[hint_key] = bool(raw.get(hint_key)) or bool(frame_raw.get(hint_key))
            for item in frame_raw.get("elements") or []:
                if not isinstance(item, dict):
                    continue
                copied = dict(item)
                copied["frame_url"] = str(frame_raw.get("url") or frame_url)
                uid = str(copied.get("dom_uid") or "")
                if uid:
                    frame_map[uid] = frame
                merged_elements.append(copied)
            merged_errors.extend(frame_raw.get("form_errors") or [])
            if not raw.get("page_kind_attr") and frame_raw.get("page_kind_attr"):
                raw["page_kind_attr"] = frame_raw.get("page_kind_attr")
            if raw.get("step_index") is None and frame_raw.get("step_index") is not None:
                raw["step_index"] = frame_raw.get("step_index")
            if raw.get("total_steps") is None and frame_raw.get("total_steps") is not None:
                raw["total_steps"] = frame_raw.get("total_steps")

        raw["elements"] = merged_elements
        raw["form_errors"] = merged_errors
        return raw, frame_map

    def observe(self) -> PageObservation:
        """Capture a fresh, sanitized observation of the live page."""
        raw, frame_map = self._extract_all(True)
        self._element_frames = frame_map

        self._counter += 1
        obs_id = f"obs_{self._counter}"

        parsed = urlsplit(raw["url"])
        origin = (
            canonical_origin(raw["url"])
            if parsed.scheme in ("http", "https")
            else f"{parsed.scheme}://"
        )
        fingerprint = _compute_structural_fingerprint(raw)
        # SPA hash routes (e.g. #/practiceApply?id=...) participate in login/route detection.
        route_text = f"{parsed.path}#{parsed.fragment}"
        has_visible_form_inputs = any(
            item["visible"]
            and not item["disabled"]
            and item["role"] in ("textbox", "searchbox", "combobox", "file_input")
            for item in raw["elements"]
        )
        page_kind = _infer_page_kind(
            raw["page_kind_attr"],
            route_text,
            has_form_inputs=has_visible_form_inputs,
            login_hint=bool(raw.get("login_hint")),
            captcha_hint=bool(raw.get("captcha_hint")),
            password_hint=bool(raw.get("password_hint")),
        )
        # Login/captcha takeover pages may contain user-typed passwords/verification codes:
        # never capture raw value previews or hashes from them (S05-02 / BOSS-L02).
        takeover_page = page_kind in (PageKind.LOGIN, PageKind.CAPTCHA)

        elements: list[ObservedElement] = []
        option_raw_values: dict[tuple[str, str], str] = {}
        element_sensitivity: dict[str, SensitivityLevel] = {}

        for idx, item in enumerate(raw["elements"], start=1):
            el_id = f"e{idx}"
            sensitivity = _infer_sensitivity(
                item["name_attr"], item["sensitivity_attr"], item["input_type"]
            )
            element_sensitivity[el_id] = sensitivity

            raw_val: str = item["raw_value"]
            if takeover_page:
                val_hash = None
                preview = None
            else:
                val_hash = sha256_text(raw_val) if raw_val else None
                preview = (
                    self._redaction.sanitize_text(
                        self._redaction.mask_value(raw_val, sensitivity)
                    )
                    if raw_val
                    else None
                )

            opt_descs: list[OptionDescriptor] = []
            for o_idx, opt in enumerate(item["options"], start=1):
                opt_id = f"opt_{idx}_{o_idx}"
                option_raw_values[(el_id, opt_id)] = opt["value"]
                opt_descs.append(
                    OptionDescriptor(
                        option_id=opt_id,
                        label=self._redaction.sanitize_text(opt["label"]),
                        value_hash=sha256_text(opt["value"]),
                        selected=opt["selected"],
                    )
                )

            label_clean = self._redaction.sanitize_text(item["label"])
            raw_hint = (item.get("section_hint") or "").strip()
            section_hint = self._redaction.sanitize_text(raw_hint[:40]) if raw_hint else None
            is_submit_like = bool(
                item["is_submit_attr"]
                or (
                    item["role"] in ("button", "link")
                    and SUBMIT_TEXT_PATTERN.search(label_clean)
                )
            )

            val_err = (
                self._redaction.sanitize_text(item["validation_error"])
                if item["validation_error"]
                else None
            )
            safe_name = (
                self._redaction.sanitize_text(item["name_attr"])
                if item["name_attr"]
                else None
            )
            safe_upload = (
                self._redaction.sanitize_text(item["uploaded_filename"])
                if item["uploaded_filename"]
                else None
            )

            elements.append(
                ObservedElement(
                    element_id=el_id,
                    label=label_clean,
                    role=item["role"],
                    tag=item["tag"],
                    input_type=item["input_type"],
                    name_attr=safe_name,
                    required=item["required"],
                    filled=item["filled"],
                    disabled=item["disabled"],
                    visible=item["visible"],
                    validation_error=val_err,
                    options=opt_descs,
                    is_submit_like=is_submit_like,
                    value_hash=val_hash,
                    masked_preview=preview,
                    uploaded_filename=safe_upload,
                    section_hint=section_hint,
                    dom_uid=item["dom_uid"],
                )
            )

        form_errors = [
            self._redaction.sanitize_text(err) for err in raw["form_errors"]
        ]

        obs = PageObservation(
            observation_id=obs_id,
            page_kind=page_kind,
            origin=origin,
            url_path=parsed.path,
            title=self._redaction.sanitize_text(raw["title"]),
            step_index=raw["step_index"],
            total_steps=raw["total_steps"],
            page_fingerprint=fingerprint,
            elements=elements,
            form_errors=form_errors,
        )

        self._current_obs = obs
        self._option_raw_values = option_raw_values
        self._element_sensitivity = element_sensitivity
        return obs

    def require_live_element(
        self, observation_id: str, element_id: str
    ) -> tuple[ObservedElement, Locator]:
        """Verify observation_id freshness & DOM stability before returning element + Locator."""
        obs = self._current_obs
        if obs is None or obs.observation_id != observation_id:
            raise StaleObservationError(
                f"Observation '{observation_id}' is stale or unknown; re-observe required"
            )

        element = obs.get_element(element_id)
        if element is None:
            raise ElementNotFoundError(
                f"Element '{element_id}' not present in observation '{observation_id}'"
            )

        # Re-check live page structural fingerprint without mutating DOM
        page = self._session.page
        live_raw, _ = self._extract_all(False)
        live_fp = _compute_structural_fingerprint(live_raw)
        if live_fp != obs.page_fingerprint:
            raise StaleObservationError(
                "Page DOM structure changed after observation; re-observe required"
            )

        target = self._element_frames.get(element.dom_uid, page)
        locator = target.locator(f'[data-aa-uid="{element.dom_uid}"]')
        count = locator.count()
        if count == 0:
            raise StaleObservationError(
                f"Element '{element_id}' detached from DOM; re-observe required"
            )
        if count > 1:
            raise ElementAmbiguousError(
                f"Element '{element_id}' matched {count} live nodes"
            )

        return element, locator

    def get_raw_option_value(self, element_id: str, option_id: str) -> str:
        key = (element_id, option_id)
        if key not in self._option_raw_values:
            raise StaleObservationError(
                f"Option '{option_id}' is not bound to current observation"
            )
        return self._option_raw_values[key]

    def read_live_validation_error(self, dom_uid: str) -> str | None:
        """Read current live validation error message for an element (sanitized)."""
        live_raw, _ = self._extract_all(False)
        for item in live_raw.get("elements", []):
            if item["dom_uid"] == dom_uid:
                err = item["validation_error"]
                return self._redaction.sanitize_text(err) if err else None
        return None
