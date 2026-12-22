"""Sanitized DOM page observer with staleness & fingerprint verification (S01-04)."""

from __future__ import annotations

import hashlib
import json
import uuid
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
import re
from backend.app.memory.resume_parser import scrub_sensitive_resume_text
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
  const selector = 'input:not([type="hidden"]), textarea, select, button, a[href], .phoenix-radio-group, .ant-radio-group, .el-radio-group, .arco-radio-group, .ivu-radio-group, .ud__radio-group, .atsx-radio-group, [role="radiogroup"], [class*="radio-group"], [class*="radioGroup"], .ud__select, .atsx-select, [role="combobox"]:not(select)';
  const nodes = Array.from(document.querySelectorAll(selector));
  const extraClickable = new Set();

  function isVisible(el) {
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 || rect.height > 0 || el.type === 'file';
  }

  const RADIO_GROUP_SEL = '.phoenix-radio-group, .ant-radio-group, .el-radio-group, .arco-radio-group, .ivu-radio-group, .ud__radio-group, .atsx-radio-group, [role="radiogroup"], [class*="radio-group"], [class*="radioGroup"]';
  const RADIO_OPTION_SEL = '.phoenix-radio, .ant-radio-wrapper, .el-radio, .arco-radio, .ivu-radio-wrapper, .ud__radio, .atsx-radio-wrapper, [role="radio"], label';
  const SELECT_ROOT_SEL = '.phoenix-select, .ant-select, .el-select, .arco-select, .ivu-select, .ud__select, .atsx-select, .atsx-cascader, .ud__cascader, .ant-picker, .el-date-editor, .arco-picker, .ud__picker, .atsx-picker, .ud__date-picker, .atsx-date-picker';
  const FORM_ITEM_SEL = '.form-item, .ant-form-item, .el-form-item, .arco-form-item, .ivu-form-item, .ud__form-item, .atsx-form-item, [class*="form-item"]:not([class*="form-item-control"]):not([class*="form-item-explain"]):not([class*="form-item-label"]), [class*="formItem"]:not([class*="Control"]):not([class*="Label"]), [class*="FormItem"]:not([class*="Control"]):not([class*="Label"]), .form-item__content, .field, .field-item, .question-item, .form-group';
  const LABEL_SEL = '.form-item__title .form-item__text, .form-item__text, .ant-form-item-label label, .ant-form-item-label, .el-form-item__label, .arco-form-item-label, .ivu-form-item-label, .ud__form-item-label, .atsx-form-item-label label, .atsx-form-item-label, [class*="form-item-label"], [class*="formItemLabel"], [class*="field-label"], [class*="fieldLabel"], [class*="field-title"], [class*="fieldTitle"], legend, .form-label, .question-title, .question-label';
  const ERROR_SEL = '.field-error, .ant-form-item-explain-error, .el-form-item__error, .arco-form-item-message, .ivu-form-item-error-tip, .atsx-form-item-explain-error, .ud__form-item-error, [class*="form-item-explain-error"], [role="alert"]';
  const CTRL_COUNT_SEL = 'input:not([type="hidden"]), textarea, select, [role="combobox"], [role="radiogroup"]';
  const PLACEHOLDER_NOISE_RE = /^(请选择|请输入|请填写|请上传|选择|输入|YYYY|yyyy|MM|DD|点击|拖拽|添加|删除|取消|确定|提交)/;

  function normText(node) {
    return ((node && (node.innerText || node.textContent)) || '').replace(/\s+/g, ' ').trim();
  }

  function cleanLabelText(raw) {
    return String(raw || '').replace(/\s+/g, ' ').replace(/^[*＊\s]+/, '').replace(/[*＊:：\s]+$/, '').trim();
  }

  function looksLikeFieldLabel(raw) {
    const cleaned = cleanLabelText(raw);
    if (!cleaned || cleaned.length > 36) return '';
    if (PLACEHOLDER_NOISE_RE.test(cleaned)) return '';
    return cleaned;
  }

  function findLabelAndRequired(el) {
    let label = '';
    let hasAsterisk = false;

    const checkStar = (node) => {
      if (!node) return false;
      const raw = (node.innerText || node.textContent || '').trim();
      if (/^[*＊]|[*＊]$/.test(raw)) return true;
      const cls = typeof node.className === 'string' ? node.className : '';
      if (/required/i.test(cls)) return true;
      if (node.querySelector && node.querySelector('[class*="required" i], .required, .is-required')) return true;
      try {
        const before = window.getComputedStyle(node, '::before').content || '';
        const after = window.getComputedStyle(node, '::after').content || '';
        if (before.includes('*') || after.includes('*') || before.includes('＊') || after.includes('＊')) return true;
      } catch (e) {}
      return false;
    };

    const aria = el.getAttribute('aria-label');
    if (aria && aria.trim()) {
      label = cleanLabelText(aria);
    }
    if (!label) {
      const labelledBy = el.getAttribute('aria-labelledby');
      if (labelledBy) {
        const parts = labelledBy.split(/\s+/).map(id => document.getElementById(id)).filter(Boolean);
        const joined = parts.map(normText).filter(Boolean).join(' ');
        if (joined) {
          label = cleanLabelText(joined);
          if (parts.some(checkStar)) hasAsterisk = true;
        }
      }
    }
    if (!label) {
      const formItem = el.closest && el.closest(FORM_ITEM_SEL);
      if (formItem) {
        const formLabel = formItem.querySelector(LABEL_SEL);
        if (formLabel && !formLabel.contains(el) && normText(formLabel)) {
          label = cleanLabelText(normText(formLabel));
          if (checkStar(formLabel)) hasAsterisk = true;
        }
      }
    }
    if (!label && el.id) {
      try {
        const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lbl && normText(lbl)) {
          label = cleanLabelText(normText(lbl));
          if (checkStar(lbl)) hasAsterisk = true;
        }
      } catch (e) {}
    }
    if (!label) {
      const parentLabel = el.closest && el.closest('label');
      if (parentLabel && normText(parentLabel)) {
        label = cleanLabelText(normText(parentLabel));
        if (checkStar(parentLabel)) hasAsterisk = true;
      }
    }
    if (!label && (el.tagName === 'BUTTON' || el.tagName === 'A' || extraClickable.has(el))) {
      return { label: normText(el), hasAsterisk: false };
    }

    // Universal structural fallback for CSS-module / Universe Design / Feishu / Moka SPAs:
    // walk up single-field wrappers (stopping before containers holding 2+ unrelated controls)
    // and look for a clean preceding label sibling or non-control title node.
    if (!label && el.tagName !== 'BUTTON' && el.tagName !== 'A') {
      let cur = el;
      for (let depth = 0; cur && cur.parentElement && depth < 7; depth += 1) {
        const parent = cur.parentElement;
        if (parent === document.body || parent === document.documentElement) break;
        const ctrlNodes = Array.from(parent.querySelectorAll(CTRL_COUNT_SEL)).filter((n) => {
          if (n === el) return true;
          if (n.contains(el) || el.contains(n)) return false;
          // Ignore nested helper input inside the same select/picker wrapper
          const sr = n.closest && n.closest(SELECT_ROOT_SEL);
          const mySr = el.closest && el.closest(SELECT_ROOT_SEL);
          if (sr && mySr && sr === mySr) return false;
          return true;
        });
        if (ctrlNodes.length > 2) break;
        // Check immediate preceding siblings of `cur`
        let prev = cur.previousElementSibling;
        for (let sib = 0; prev && sib < 3; sib += 1, prev = prev.previousElementSibling) {
          if (prev.querySelector && prev.querySelector(CTRL_COUNT_SEL)) continue;
          if (prev.matches && prev.matches(CTRL_COUNT_SEL)) continue;
          if (prev.matches && prev.matches('button, a, script, style, svg')) continue;
          const cand = looksLikeFieldLabel(normText(prev));
          if (cand) {
            label = cand;
            if (checkStar(prev)) hasAsterisk = true;
            break;
          }
        }
        if (label) break;
        // Check a known label element inside this single-control parent
        if (ctrlNodes.length <= 1) {
          const innerLabel = parent.querySelector(LABEL_SEL);
          if (innerLabel && !innerLabel.contains(el)) {
            const cand = looksLikeFieldLabel(normText(innerLabel));
            if (cand) {
              label = cand;
              if (checkStar(innerLabel)) hasAsterisk = true;
              break;
            }
          }
        }
        cur = parent;
      }
    }

    if (!label) {
      label = (el.getAttribute('placeholder') || el.getAttribute('aria-placeholder') || el.getAttribute('name') || el.id || '').trim();
    }
    return { label, hasAsterisk };
  }

  function findLabel(el) {
    return findLabelAndRequired(el).label;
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
      '.ivu-select-selected-value', '.phoenix-select__input',
      '.atsx-select-selection-item', '.atsx-select-selection-selected-value',
      '.ud__select__selection', '.ud__select__value',
      '[class*="select-selection-item"]', '[class*="select__value"]',
      'input'
    ];
    for (const sel of valueSelectors) {
      const node = root.querySelector(sel);
      if (!node) continue;
      const cls = typeof node.className === 'string' ? node.className : '';
      if (/placeholder/i.test(cls)) continue;
      if (node.tagName === 'INPUT' || node.tagName === 'TEXTAREA') {
        const value = String(node.value || '').trim();
        if (value) return value;
      } else {
        const text = normText(node);
        if (text && !/^(请选择|选择|select)$/i.test(text)) return text;
      }
    }
    if (!root.querySelector('input, select')) {
      const text = normText(root);
      if (text && text.length <= 80 && !/^(请选择|选择|select)$/i.test(text)) return text;
    }
    return '';
  }

  const SECTION_KEYWORDS = [
    '家庭成员', '家庭主要成员', '主要家庭成员', '家庭成员信息', '亲属关系', '社会关系',
    '教育经历', '教育背景', '学历信息', '教育信息',
    '实习经历', '工作经历', '职业经历', '工作经验', '实习背景', '工作背景',
    '项目经历', '项目经验', '科研经历',
    '校园经历', '校内经历', '在校经历', '学生工作', '学生干部', '校园活动',
    '社团经历', '社团活动', '在校职务', '校内职务', '社会实践', '志愿服务', '实践经历', '组织经历',
    '学术成果', '科研成果', '论文', '专利', '竞赛经历', '竞赛获奖',
    '获奖情况', '获奖经历', '荣誉奖项', '获奖记录', '荣誉奖励', '奖学金',
    '语言能力', '语言水平', '外语能力', '外语水平', '专业技能', '技能特长', '个人特长', '自我评价',
    '基本信息', '个人信息', '求职意向', '其他信息',
    '成绩单', '成绩表', '证书', '资格证书', '作品集', '其他附件', '补充材料'
  ];
  const FORM_CONTROL_DESCENDANT_SEL =
    'input, select, textarea, [role="radiogroup"], [role="combobox"], ' +
    '.form-item, [class*="form-item"], [class*="radio-group"], [class*="radioGroup"], ' +
    '[class*="phoenix-select"], [class*="phoenix-radio"]';
  function normalizeHint(text) {
    const cleaned = (text || '').replace(/\s+/g, ' ').replace(/^[\*\s]+/, '').trim();
    if (!cleaned || cleaned.length > 36) return '';
    if (/^(是否|有无|请填写|请选择|请输入)/.test(cleaned) || /[？?]/.test(cleaned)) return '';
    return SECTION_KEYWORDS.some(k => cleaned.includes(k)) ? cleaned : '';
  }
  function normalizeGenericHeading(text) {
    const cleaned = (text || '').replace(/\s+/g, ' ').replace(/^[\*\s]+/, '').trim();
    if (!cleaned || cleaned.length < 2 || cleaned.length > 18) return '';
    if (/^(是否|有无|请填写|请选择|请输入|添加|新增|删除|保存|提交)/.test(cleaned)) return '';
    if (/[？?:：,，。]/.test(cleaned)) return '';
    return cleaned;
  }
  const NAV_ANCESTOR_SEL =
    'nav, aside, footer, [role="navigation"], [role="tablist"], [role="menu"], ' +
    '[class*="anchor"], [class*="sidebar"], [class*="aside"], [class*="toc"], ' +
    '[class*="nav-"], [class*="navbar"], [class*="menu"], [class*="step"], #apply-agent-panel-root';

  // Pre-collect visible form section headings with their true document Y coordinate so deeply
  // nested SPA controls (e.g. Beisen/Moka/Feishu wrappers 15-30 divs deep) and clickable
  // "+ 添加" spans/divs ALWAYS inherit the right section regardless of DOM nesting depth.
  const sectionHeadings = [];
  {
    const headingCandidates = [];
    const candNodes = Array.from(
      document.querySelectorAll(
        'h1, h2, h3, h4, h5, legend, caption, [class*="title"], [class*="Title"], ' +
        '[class*="heading"], [class*="header"], [class*="section"], div, span, p'
      )
    );
    for (const h of candNodes) {
      if (h.closest && (h.closest(NAV_ANCESTOR_SEL) || h.closest(FORM_ITEM_SEL))) continue;
      if (h.matches && h.matches('.form-item__title, [class*="form-item__title"], [class*="form-item__label"]')) continue;
      if (h.querySelector && h.querySelector(FORM_CONTROL_DESCENDANT_SEL)) continue;
      const raw = h.textContent || '';
      if (!raw || raw.length > 48) continue;
      const hit = normalizeHint(raw);
      if (!hit) continue;
      if (Array.from(h.children).some(ch => normalizeHint(ch.textContent || '') === hit)) continue;
      if (!isVisible(h)) continue;
      let fixedAnc = false;
      for (let p = h, d = 0; p && d < 7; d += 1, p = p.parentElement) {
        const ps = window.getComputedStyle(p);
        if (ps && ps.position === 'fixed') { fixedAnc = true; break; }
      }
      if (fixedAnc) continue;
      const rect = h.getBoundingClientRect();
      if (rect.height <= 0 || rect.width <= 0) continue;
      headingCandidates.push({
        el: h,
        text: hit,
        top: rect.top + window.scrollY,
        left: rect.left + window.scrollX,
      });
    }
    for (const cand of headingCandidates) {
      // Ignore horizontal tab bars where 3+ distinct section keywords sit on the exact same row
      const sameRow = headingCandidates.filter(other => Math.abs(other.top - cand.top) <= 6);
      if (sameRow.length >= 3) continue;
      if (sectionHeadings.some(ex => ex.text === cand.text && Math.abs(ex.top - cand.top) <= 12)) continue;
      sectionHeadings.push(cand);
    }
    sectionHeadings.sort((a, b) => a.top - b.top);
  }

  function findSectionHint(el) {
    const ownFormItem = el.closest && el.closest(FORM_ITEM_SEL);
    let node = el.parentElement;
    let genericFallback = '';
    for (let depth = 0; node && depth < 24; depth += 1, node = node.parentElement) {
      if (node === document.body || node === document.documentElement) break;
      const attrHit = normalizeHint(
        [node.getAttribute && node.getAttribute('data-title'), node.getAttribute && node.getAttribute('aria-label')]
          .filter(Boolean)
          .join(' ')
      );
      if (attrHit) return attrHit;
      let prev = node.previousElementSibling;
      for (let sib = 0; prev && sib < 5; sib += 1, prev = prev.previousElementSibling) {
        if (prev.matches && prev.matches(FORM_CONTROL_DESCENDANT_SEL)) continue;
        if (prev.querySelector && prev.querySelector(FORM_CONTROL_DESCENDANT_SEL)) continue;
        const prevText = prev.innerText || prev.textContent || '';
        const prevHit = normalizeHint(prevText);
        if (prevHit) return prevHit;
        if (!genericFallback && prev.matches && prev.matches('h1, h2, h3, h4, legend, [class*="title"], [class*="Title"], [class*="heading"], [class*="header"]')) {
          genericFallback = normalizeGenericHeading(prevText);
        }
      }
      if (node.querySelectorAll && node !== ownFormItem) {
        const headings = node.querySelectorAll(
          ':scope > legend, :scope > caption, :scope > h1, :scope > h2, :scope > h3, :scope > h4, ' +
          ':scope > .section-title, :scope > .block-title, :scope > .card-title, :scope > .panel-title, ' +
          ':scope > [class*="title"], :scope > [class*="Title"], :scope > [class*="header"], :scope > [class*="heading"], ' +
          ':scope > div > h1, :scope > div > h2, :scope > div > h3, :scope > div > h4, ' +
          ':scope > div > [class*="title"], :scope > div > [class*="Title"], :scope > div > [class*="heading"]'
        );
        for (const heading of Array.from(headings).slice(0, 6)) {
          if (ownFormItem && ownFormItem.contains(heading)) continue;
          if (heading.matches && heading.matches('.form-item__title, [class*="form-item__title"]')) continue;
          if (heading.querySelector && heading.querySelector(FORM_CONTROL_DESCENDANT_SEL)) continue;
          const hText = heading.innerText || heading.textContent || '';
          const hit = normalizeHint(hText);
          if (hit) return hit;
          if (!genericFallback) {
            genericFallback = normalizeGenericHeading(hText);
          }
        }
      }
      if (node.tagName === 'TABLE' && node.caption) {
        const captionHit = normalizeHint(node.caption.innerText || node.caption.textContent || '');
        if (captionHit) return captionHit;
      }
    }
    // Universal visual Y-coordinate fallback: immune to arbitrary framework div nesting.
    if (sectionHeadings.length > 0 && isVisible(el)) {
      const elTop = el.getBoundingClientRect().top + window.scrollY;
      let bestHeading = null;
      for (const h of sectionHeadings) {
        if (h.top <= elTop + 12) {
          bestHeading = h;
        } else {
          break;
        }
      }
      if (bestHeading) return bestHeading.text;
    }
    return genericFallback;
  }

  // Universal discovery of non-native clickable controls (spans, divs, href-less anchors) used by
  // modern React/Vue ATS frameworks (Beisen Phoenix, Moka, Feishu, AntD, Element UI) for
  // "+ 添加", "添加教育经历", "展开更多", "下一步", and "获取验证码".
  const SEND_CODE_TEXT_RE = /^(获取验证码|发送验证码|重新发送|重新获取|获取短信验证码|发送短信验证码|获取手机验证码|发送手机验证码|免费获取验证码|发送短信|发送动态码|获取动态码|获取校验码|发送校验码|获取邮箱验证码|发送邮箱验证码|获取语音验证码)(\s*[（(]?\s*\d+\s*[sS秒]?\s*[)）]?)?$/;
  const ADD_OR_AUX_TEXT_RE = /^[+＋•·\s]*(添加|新增|继续添加|增加|再加一条|展开|展开更多|展开全部|查看更多|显示更多|add(\s+(another|entry|education|experience|item|more))?|show\s*more)[\u4e00-\u9fffa-zA-Z0-9\s/（）()]{0,14}$/i;
  const REMOVE_ENTRY_TEXT_RE = /^(删除|移除|删除该条|删除本条|删除此项|删除此段|remove|delete)$/i;
  const AUX_EXCLUDE_RE = /(取消|提交|保存|清空|附件|上传|简历|下载|登录|注册|搜索|submit|save|cancel|upload|resume|download|login|search)/i;
  const nodeSet = new Set(nodes);
  const extraCandidates = [];
  for (const el of Array.from(document.querySelectorAll('span, div, label, strong, a, p'))) {
    if (nodeSet.has(el)) continue;
    if (el.tagName === 'A' && el.hasAttribute('href')) continue;
    if (el.closest && el.closest('#apply-agent-panel-root')) continue;
    if (el.querySelector && el.querySelector('button, a[href], input, select, textarea')) continue;
    const rawText = el.textContent || '';
    if (!rawText || rawText.length > 60) continue;
    const text = rawText.replace(/\s+/g, ' ').trim();
    if (!text || text.length > 24) continue;
    const isSendCode = SEND_CODE_TEXT_RE.test(text);
    const isRemoveEntry = !isSendCode && REMOVE_ENTRY_TEXT_RE.test(text) && !(el.closest && el.closest(NAV_ANCESTOR_SEL));
    const isAddOrAux = !isSendCode && !isRemoveEntry && ADD_OR_AUX_TEXT_RE.test(text) && !AUX_EXCLUDE_RE.test(text);
    if (!isSendCode && !isAddOrAux && !isRemoveEntry) continue;
    if (Array.from(el.children).some(child => (child.textContent || '').replace(/\s+/g, ' ').trim() === text)) continue;
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden') continue;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) continue;
    const roleAttr = (el.getAttribute('role') || '').toLowerCase();
    const cls = typeof el.className === 'string' ? el.className : '';
    const clickable = (
      isSendCode ||
      style.cursor === 'pointer' ||
      roleAttr === 'button' ||
      el.hasAttribute('onclick') ||
      el.tagName === 'A' ||
      ((isAddOrAux || isRemoveEntry) && /(^|[-_\s])(btn|button|add|plus|del|delete|remove|action|link|expand)([-_\s]|$)/i.test(cls))
    );
    if (!clickable) continue;
    extraCandidates.push(el);
  }
  // Keep only the innermost matching clickable element when nested (e.g. div.add-btn > span)
  for (const cand of extraCandidates) {
    if (extraCandidates.some(other => other !== cand && cand.contains(other))) continue;
    extraClickable.add(cand);
    nodes.push(cand);
  }
  // Keep all observed elements in true top-to-bottom DOM order
  if (extraClickable.size > 0) {
    nodes.sort((a, b) => {
      if (a === b) return 0;
      const pos = a.compareDocumentPosition(b);
      return (pos & Node.DOCUMENT_POSITION_FOLLOWING) ? -1 : 1;
    });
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
    const selectByRole = (roleAttr === 'combobox' || Boolean(el.matches && el.matches('.ud__select, .atsx-select'))) && tag !== 'select' && tag !== 'input';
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
      } else {
        // Modern SPA uploaders (Beisen Phoenix / AntD / Element UI) often clear el.value after
        // XHR upload and render the uploaded filename pill or preview thumbnail inside formItem.
        const container = el.closest && (el.closest(FORM_ITEM_SEL) || el.parentElement);
        if (container) {
          const pill = container.querySelector(
            '.ant-upload-list-item-name, .el-upload-list__item-name, [class*="upload"][class*="name"], [class*="file-name"], [class*="fileName"], a[href*=".pdf"], a[href*=".doc"]'
          );
          const pillText = pill ? normText(pill) : '';
          if (pillText && /\.(pdf|docx?|png|jpe?g|webp)$/i.test(pillText)) {
            filled = true;
            uploadedFilename = pillText.slice(0, 120);
          } else {
            const containerText = normText(container);
            const fileMatch = containerText.match(/[^\s/\\:：]{1,60}\.(pdf|docx?|png|jpe?g|webp)\b/i);
            if (fileMatch) {
              filled = true;
              uploadedFilename = fileMatch[0].slice(0, 120);
            }
          }
        }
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
    const labelMeta = findLabelAndRequired(el);
    const formRequired = Boolean(
      labelMeta.hasAsterisk ||
      (formItemForReq && (
        formItemForReq.querySelector('.form-item__required, .ant-form-item-required, .atsx-form-item-required, .ud__form-item-required, .el-form-item.is-required, .el-form-item__label.is-required, .arco-form-item-label-required-symbol, .ivu-form-item-required, .is-required, .required') ||
        /(^|\s)(is-required|required)(\s|$)/.test(formReqClass)
      ))
    );

    elements.push({
      dom_uid: uid || '',
      tag,
      input_type: inputType,
      name_attr: el.getAttribute('name'),
      label: labelMeta.label,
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

  const loginTextRe = /^(登录|登录\s*\/\s*注册|立即登录|登录后报名|登录后申请|请先登录|账号登录|扫码登录|毕业生登录|学生登录|求职者登录|个人登录|账号密码登录|手机验证码登录|一键登录|绑定并登录|绑定账号|sign\s*in|log\s*in)$/i;
  let loginCta = false;
  for (const el of Array.from(document.querySelectorAll('button, a, [role="button"], div, span, h1, h2, h3'))) {
    if (el.closest && el.closest('#apply-agent-panel-root')) continue;
    if (el.children.length > 3) continue;
    const txt = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
    if (!loginTextRe.test(txt)) continue;
    const cls = typeof el.className === 'string' ? el.className : '';
    const id = el.id || '';
    const tag = el.tagName.toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();
    if (
      (tag === 'button' || tag === 'a' || tag === 'h1' || tag === 'h2' || tag === 'h3' || role === 'button' || /login|signin|register|binduser/i.test(`${cls} ${id}`)) &&
      isVisibleBox(el)
    ) {
      loginCta = true;
      break;
    }
  }
  const passwordInput = Array.from(document.querySelectorAll('input[type="password"]')).some(
    (el) => !(el.closest && el.closest('#apply-agent-panel-root')) && isVisibleBox(el)
  );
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

  // Collect sanitized visible structural text (headings, notices, job description snippets)
  // excluding the injected ApplyAgent panel and input values so the LLM can reason about
  // page purpose, regional/school restrictions, and portal redirects.
  let pageTextExcerpt = '';
  try {
    const snippets = [];
    const seenSnippets = new Set();
    const pushText = (raw) => {
      const cleaned = String(raw || '').replace(/\s+/g, ' ').trim();
      if (!cleaned || cleaned.length < 2) return;
      if (seenSnippets.has(cleaned)) return;
      seenSnippets.add(cleaned);
      snippets.push(cleaned);
    };
    const rootNodes = document.querySelectorAll('h1, h2, h3, h4, [role="alert"], .alert, .notice, .tips, main, article, section, p, li, label, button, a');
    let totalLen = 0;
    for (const node of Array.from(rootNodes)) {
      if (totalLen >= 1400) break;
      if (node.closest && node.closest('#apply-agent-panel-root, script, style, noscript, svg, nav, footer')) continue;
      if (!isVisibleBox(node)) continue;
      if (node.tagName && /^(MAIN|ARTICLE|SECTION)$/i.test(node.tagName) && node.children.length > 6) continue;
      const txt = (node.innerText || '').replace(/\s+/g, ' ').trim();
      if (!txt || txt.length > 320) continue;
      pushText(txt);
      totalLen += txt.length + 1;
    }
    if (snippets.length === 0 && body) {
      const clone = body.cloneNode(true);
      if (clone.querySelectorAll) {
        for (const rm of Array.from(clone.querySelectorAll('#apply-agent-panel-root, script, style, noscript, svg, input, textarea, select'))) {
          rm.remove();
        }
      }
      pushText((clone.innerText || clone.textContent || '').slice(0, 1200));
    }
    pageTextExcerpt = snippets.join(' | ').slice(0, 1400);
  } catch (e) {
    pageTextExcerpt = '';
  }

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
    page_text_excerpt: pageTextExcerpt,
  };
}
"""


_SECRET_LABEL_RE = re.compile(r"(身份证|证件号|护照号|银行卡|密码|password|id\s*number|ssn)", re.IGNORECASE)
_PRIVATE_LABEL_RE = re.compile(r"(手机号|手机号码|联系电话|电话|手机|微信号|微信|紧急联系|phone|mobile|wechat)", re.IGNORECASE)


def _infer_sensitivity(
    name_attr: str | None,
    sensitivity_attr: str,
    input_type: str | None,
    label: str | None = None,
) -> SensitivityLevel:
    if sensitivity_attr == "secret" or (input_type or "").lower() == "password":
        return SensitivityLevel.SECRET
    if sensitivity_attr == "private":
        return SensitivityLevel.PRIVATE
    name_l = (name_attr or "").lower()
    if name_l in _SECRET_FIELD_NAMES:
        return SensitivityLevel.SECRET
    if name_l in _PRIVATE_FIELD_NAMES:
        return SensitivityLevel.PRIVATE
    lbl = (label or "").strip()
    if lbl:
        if _SECRET_LABEL_RE.search(lbl):
            return SensitivityLevel.SECRET
        if _PRIVATE_LABEL_RE.search(lbl):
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
        for marker in (
            "/login",
            "/signin",
            "/register",
            "/passport",
            "/binduser",
            "/sso/",
            "/oauth",
            "/cas/login",
            "/user/login",
            "login.html",
        )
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
        self._session_nonce = uuid.uuid4().hex[:6]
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
        obs_id = f"obs_{self._session_nonce}_{self._counter}"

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
                item["name_attr"], item["sensitivity_attr"], item["input_type"], item.get("label")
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
                        scrub_sensitive_resume_text(
                            self._redaction.mask_value(raw_val, sensitivity)
                        )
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
        raw_excerpt = str(raw.get("page_text_excerpt") or "").strip()
        page_text_excerpt = (
            self._redaction.sanitize_text(scrub_sensitive_resume_text(raw_excerpt))[:1200]
            if raw_excerpt
            else ""
        )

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
            page_text_excerpt=page_text_excerpt,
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
