"""Controlled atomic browser tools with strict schema validation and read-back (S01-05)."""

from __future__ import annotations

import re
import time
import uuid
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from playwright.sync_api import Error as PlaywrightError
from pydantic import ValidationError

from backend.app.browser.observer import PageObserver
from backend.app.browser.page_signals import is_landing_or_search_page
from backend.app.browser.session import BrowserSession
from backend.app.domain.exceptions import (
    ApplyAgentError,
    PolicyDeniedError,
    VerificationFailedError,
)
from backend.app.domain.models import (
    ClickArgs,
    FillArgs,
    NavigateArgs,
    PageKind,
    PageObservation,
    SelectArgs,
    ToolResult,
    UploadArgs,
    VerifyFieldArgs,
)
from backend.app.policy.fixtures import FixtureValueResolver
from backend.app.policy.gateway import PolicyGateway
from backend.app.policy.redaction import RedactionGuard, sha256_text


_ADMIN_SUFFIX_RE = re.compile(
    r"(?:壮族自治区|回族自治区|维吾尔自治区|自治区|特别行政区|自治州|省|市|县|区)"
)

_READ_CUSTOM_CONTROL_JS = r"""
(el) => {
  const norm = (v) => String(v || '').replace(/\s+/g, ' ').trim();
  const root = (el.closest && el.closest(
    '.phoenix-radio-group, .ant-radio-group, .el-radio-group, .arco-radio-group, ' +
    '.ivu-radio-group, .ud__radio-group, .atsx-radio-group, [role="radiogroup"], [class*="radio-group"], [class*="radioGroup"], ' +
    '.phoenix-select, .ant-select, .el-select, .arco-select, .ivu-select, .ud__select, .atsx-select, .ud__cascader, .atsx-cascader'
  )) || el;
  const opts = Array.from(root.querySelectorAll(
    '.phoenix-radio, .ant-radio-wrapper, .el-radio, .arco-radio, ' +
    '.ivu-radio-wrapper, .ud__radio, .atsx-radio-wrapper, [role="radio"], label'
  ));
  for (const opt of opts) {
    const cls = typeof opt.className === 'string' ? opt.className : '';
    const checked = /(^|[-_\s])(checked|selected)($|[-_\s])/i.test(cls)
      || opt.getAttribute('aria-checked') === 'true'
      || Boolean(opt.querySelector('input[type="radio"]:checked'));
    if (checked) {
      const text = norm(opt.innerText || opt.textContent);
      if (text) return text;
    }
  }
  const selectors = [
    '.ant-select-selection-item', '.el-select__selected-item', '.arco-select-view-value',
    '.ivu-select-selected-value', '.phoenix-select__input',
    '.atsx-select-selection-item', '.atsx-select-selection-selected-value',
    '.ud__select__selection', '.ud__select__value',
    '[class*="select-selection-item"]', '[class*="select__value"]',
    'input'
  ];
  for (const sel of selectors) {
    const node = root.querySelector(sel);
    if (!node) continue;
    const cls = typeof node.className === 'string' ? node.className : '';
    if (/placeholder/i.test(cls)) continue;
    if (node.tagName === 'INPUT' || node.tagName === 'TEXTAREA') {
      const value = norm(node.value);
      if (value) return value;
    } else {
      const text = norm(node.innerText || node.textContent);
      if (text && !/^(请选择|选择|select)$/i.test(text)) return text;
    }
  }
  if (!root.querySelector('input, select')) {
    const text = norm(root.innerText || root.textContent);
    if (text && text.length <= 80 && !/^(请选择|选择|select)$/i.test(text)) return text;
  }
  return '';
}
"""


_DATE_VALUE_RE = re.compile(
    r"^(\d{4})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})\s*日?$"
)
_MONTH_VALUE_RE = re.compile(
    r"^(\d{4})\s*[年\-/.]\s*(\d{1,2})\s*月?$"
)
_GENERIC_OPTION_RE = re.compile(r"^(其他|其它|other)", re.IGNORECASE)
_CHINESE_MONTH_LABELS: dict[int, tuple[str, ...]] = {
    1: ("1月", "01月", "一月", "jan", "january"),
    2: ("2月", "02月", "二月", "feb", "february"),
    3: ("3月", "03月", "三月", "mar", "march"),
    4: ("4月", "04月", "四月", "apr", "april"),
    5: ("5月", "05月", "五月", "may"),
    6: ("6月", "06月", "六月", "jun", "june"),
    7: ("7月", "07月", "七月", "jul", "july"),
    8: ("8月", "08月", "八月", "aug", "august"),
    9: ("9月", "09月", "九月", "sep", "sept", "september"),
    10: ("10月", "十月", "oct", "october"),
    11: ("11月", "十一月", "nov", "november"),
    12: ("12月", "十二月", "dec", "december"),
}
_DATE_PICKER_OVERLAY_SELECTOR = (
    ".phoenix-date-picker, .phoenix-month-picker, .phoenix-calendar-month-panel, "
    ".phoenix-calendar-month-calendar, .phoenix-calendar, "
    ".ant-picker-dropdown:not(.ant-picker-dropdown-hidden), "
    ".el-picker-panel, .arco-picker-container"
)


def _parse_year_month_day(raw: str) -> tuple[int, int, int | None] | None:
    text = (raw or "").strip()
    m_full = re.search(r"(\d{4})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})", text)
    if m_full:
        year, month, day = (int(m_full.group(i)) for i in (1, 2, 3))
        if 1900 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31:
            return year, month, day
    m_ym = re.search(r"(\d{4})\s*[年\-/.]\s*(\d{1,2})\s*月?", text)
    if m_ym:
        year, month = int(m_ym.group(1)), int(m_ym.group(2))
        if 1900 <= year <= 2100 and 1 <= month <= 12:
            return year, month, None
    m_year = re.fullmatch(r"(\d{4})\s*年?", text)
    if m_year:
        year = int(m_year.group(1))
        if 1900 <= year <= 2100:
            return year, 6, None
    return None


def _norm_choice(value: str) -> str:
    return "".join((value or "").split()).lower()


def _region_form(value: str) -> str:
    return _ADMIN_SUFFIX_RE.sub("", _norm_choice(value))


def values_compatible(expected: str, actual: str) -> bool:
    """Read-back comparison tolerant to region suffixes/separators, dates/months, and multi-value text."""
    exp = _norm_choice(expected)
    act = _norm_choice(actual)
    if exp == act:
        return True
    exp_date = _DATE_VALUE_RE.match(exp)
    act_date = _DATE_VALUE_RE.match(act)
    if exp_date and act_date:
        return tuple(int(part) for part in exp_date.groups()) == tuple(
            int(part) for part in act_date.groups()
        )
    exp_ym = _MONTH_VALUE_RE.match(exp)
    act_ym = _MONTH_VALUE_RE.match(act)
    if exp_ym and act_ym:
        return (int(exp_ym.group(1)), int(exp_ym.group(2))) == (
            int(act_ym.group(1)),
            int(act_ym.group(2)),
        )
    if exp_ym and act_date:
        return (int(exp_ym.group(1)), int(exp_ym.group(2))) == (
            int(act_date.group(1)),
            int(act_date.group(2)),
        )
    if exp_date and act_ym:
        return (int(exp_date.group(1)), int(exp_date.group(2))) == (
            int(act_ym.group(1)),
            int(act_ym.group(2)),
        )
    exp_yr = re.fullmatch(r"(\d{4})年?", exp)
    if exp_yr and (act_ym or act_date):
        act_year = int((act_ym or act_date).group(1))  # type: ignore[union-attr]
        return int(exp_yr.group(1)) == act_year
    exp_plain = re.sub(r"[/\-_·,，|]+", "", exp)
    act_plain = re.sub(r"[/\-_·,，|]+", "", act)
    if exp_plain == act_plain:
        return True
    if len(exp_plain) >= 2 and (exp_plain in act_plain or act_plain in exp_plain):
        return True
    exp_region = _region_form(exp_plain)
    act_region = _region_form(act_plain)
    if exp_region and act_region and len(exp_region) >= 2:
        return (
            exp_region == act_region
            or exp_region in act_region
            or act_region in exp_region
        )
    return False


def pick_choice_label(target: str, labels: list[str]) -> str | None:
    """Match a profile value to an option label (multi-value text and 省/市 suffix tolerant)."""
    candidates = [target, *re.split(r"[，,、;；/|\s]+", target or "")]
    for candidate in candidates:
        norm_target = _norm_choice(candidate)
        if not norm_target:
            continue
        for label in labels:
            if _norm_choice(label) == norm_target:
                return label
        if len(norm_target) >= 2:
            for label in labels:
                norm_label = _norm_choice(label)
                if norm_target in norm_label or norm_label in norm_target:
                    return label
    for candidate in candidates:
        region_target = _region_form(candidate)
        if len(region_target) < 2:
            continue
        for label in labels:
            if _region_form(label) == region_target:
                return label
        for label in labels:
            region_label = _region_form(label)
            if len(region_label) >= 2 and (
                region_target in region_label or region_label in region_target
            ):
                return label
    return None


class BrowserTools:
    """Atomic browser tool surface adhering strictly to 08_Agent §6.

    Note: Final submission is intentionally NOT exposed in this class; it lives
    in the physically isolated SubmitController (AGENTS.md §3).
    """

    def __init__(
        self,
        *,
        session: BrowserSession,
        observer: PageObserver,
        policy: PolicyGateway,
        resolver: FixtureValueResolver,
        redaction: RedactionGuard,
    ) -> None:
        self._session = session
        self._observer = observer
        self._policy = policy
        self._resolver = resolver
        self._redaction = redaction

    def _new_evidence_ref(self) -> str:
        return f"local:{uuid.uuid4().hex[:12]}"

    def _safe_error(
        self,
        exc: ApplyAgentError,
        *,
        observation_id: str | None = None,
    ) -> ToolResult:
        status = "denied" if isinstance(exc, PolicyDeniedError) else "error"
        return ToolResult(
            status=status,
            code=exc.code,
            observation_id=observation_id,
            evidence_ref=self._new_evidence_ref(),
            safe_message=self._redaction.sanitize_text(exc.safe_message),
        )

    def _safe_validation_error(self, exc: ValidationError) -> ToolResult:
        return ToolResult(
            status="denied",
            code="VALIDATION_ERROR",
            observation_id=(
                self._observer.current_observation.observation_id
                if self._observer.current_observation
                else None
            ),
            evidence_ref=self._new_evidence_ref(),
            safe_message=self._redaction.sanitize_text(
                f"Invalid tool arguments: {exc.error_count()} validation error(s)"
            ),
        )

    @property
    def current_observation(self) -> PageObservation | None:
        return self._observer.current_observation

    def observe(self) -> PageObservation:
        """Read-only sanitized page observation."""
        return self._observer.observe()

    def _pick_choice(self, target: str, labels: list[str]) -> str | None:
        return pick_choice_label(target, labels)

    def _choose_region_picker(self, target_value: str) -> str | None:
        """Select 省/市/区 from the Phoenix unmodeled area cascader (籍贯/出生地)."""
        page = self._session.page
        layer = page.locator(".common-unmodeled-layer .area-selector-container")
        # Phoenix/Beisen region pickers hydrate their province/city list asynchronously; wait briefly
        # when the unmodeled layer is present so we don't bail before items render.
        try:
            unmodeled = page.locator(".common-unmodeled-layer")
            if layer.count() == 0 or not layer.first.is_visible():
                if unmodeled.count() == 0 or not unmodeled.first.is_visible():
                    return None
                for _ in range(10):
                    page.wait_for_timeout(150)
                    if layer.count() > 0 and layer.first.is_visible():
                        break
                if layer.count() == 0 or not layer.first.is_visible():
                    return None
        except PlaywrightError:
            return None
        remaining_region = _region_form(re.sub(r"[/\\\-_·,，、|\s]+", "", target_value or ""))
        if not remaining_region:
            return None
        chosen: str | None = None
        for _ in range(4):
            items = layer.locator(".area-item-container")
            count = 0
            for _ in range(10):
                try:
                    count = items.count()
                except PlaywrightError:
                    count = 0
                    break
                if count > 0:
                    break
                page.wait_for_timeout(150)
            if count == 0:
                break
            match_index = -1
            match_label = ""
            match_has_children = False
            best_len = 0
            for idx in range(min(count, 120)):
                item = items.nth(idx)
                try:
                    label_loc = item.locator(".area-text-label")
                    if label_loc.count() == 0:
                        continue
                    label = (label_loc.first.inner_text() or "").strip()
                except PlaywrightError:
                    continue
                if not label or label == "全国":
                    continue
                region_label = _region_form(label)
                if len(region_label) < 2:
                    continue
                if region_label in remaining_region and len(region_label) > best_len:
                    best_len = len(region_label)
                    match_index = idx
                    match_label = label
                    try:
                        match_has_children = item.locator(".area-icon-right").count() > 0
                    except PlaywrightError:
                        match_has_children = False
            if match_index < 0:
                break
            region_label = _region_form(match_label)
            pos = remaining_region.find(region_label)
            remaining_region = remaining_region[pos + len(region_label) :]
            item = items.nth(match_index)
            try:
                if remaining_region and match_has_children:
                    item.locator(".area-item-name").click()
                    page.wait_for_timeout(550)
                    continue
                radio = item.locator(".icon-container")
                if radio.count() > 0 and radio.first.is_visible():
                    radio.first.click()
                else:
                    item.locator(".area-item-name").click()
                page.wait_for_timeout(350)
                chosen = match_label
                break
            except PlaywrightError as exc:
                raise ApplyAgentError(
                    "CUSTOM_SELECT_FAILED",
                    f"Failed to choose region option: {type(exc).__name__}",
                    retryable=True,
                ) from exc
        if chosen is not None:
            # Newer Phoenix region pickers (e.g. Sany 户口所在地) require an explicit 确定
            # footer click; pressing Escape here would discard the just-selected city.
            try:
                footer_buttons = page.locator(
                    ".common-unmodeled-layer .area-footer-button .phoenix-button, "
                    ".common-unmodeled-layer .selector-footer-button .phoenix-button"
                )
                for idx in range(footer_buttons.count()):
                    btn = footer_buttons.nth(idx)
                    try:
                        if not btn.is_visible():
                            continue
                        if (btn.inner_text() or "").strip() in ("确定", "确认", "完成", "应用"):
                            btn.click()
                            page.wait_for_timeout(450)
                            break
                    except PlaywrightError:
                        continue
            except PlaywrightError:
                pass
        else:
            try:
                still_open = (
                    page.locator(".common-unmodeled-layer").count() > 0
                    and page.locator(".common-unmodeled-layer").first.is_visible()
                )
                if still_open:
                    page.keyboard.press("Escape")
            except PlaywrightError:
                pass
        return chosen

    def _find_visible_date_picker(self) -> Any | None:
        page = self._session.page
        overlays = page.locator(_DATE_PICKER_OVERLAY_SELECTOR)
        try:
            count = min(overlays.count(), 10)
            for idx in range(count):
                cand = overlays.nth(idx)
                try:
                    if cand.is_visible():
                        return cand
                except PlaywrightError:
                    continue
        except PlaywrightError:
            return None
        return None

    def _click_picker_confirm_if_present(self, picker: Any) -> None:
        page = self._session.page
        try:
            buttons = picker.locator(
                "button, .phoenix-button, .ant-btn, .el-button, [role='button']"
            )
            for idx in range(min(buttons.count(), 12)):
                btn = buttons.nth(idx)
                try:
                    if not btn.is_visible():
                        continue
                    if (btn.inner_text() or "").strip() in ("确定", "确认", "完成", "应用"):
                        btn.click()
                        page.wait_for_timeout(300)
                        return
                except PlaywrightError:
                    continue
        except PlaywrightError:
            pass

    def _choose_month_in_picker(self, picker: Any, year: int, month: int) -> str | None:
        """Select (year, month) in a visible month-panel picker (Phoenix / Ant / Element / Arco / column)."""
        page = self._session.page
        month_aliases = set(_CHINESE_MONTH_LABELS.get(month, ())) | {str(month), f"{month:02d}"}

        def _is_month_label(raw_text: str) -> bool:
            norm = "".join((raw_text or "").split()).lower()
            return norm in month_aliases

        def _read_visible_year() -> int | None:
            year_selectors = (
                ".phoenix-calendar-month-panel-year-select",
                ".phoenix-calendar-year-select",
                ".phoenix-calendar-ym-select",
                ".ant-picker-year-btn",
                ".ant-picker-header-view",
                ".el-date-picker__header-label",
                ".arco-picker-header-value",
            )
            for sel in year_selectors:
                try:
                    nodes = picker.locator(sel)
                    for idx in range(min(nodes.count(), 4)):
                        node = nodes.nth(idx)
                        if not node.is_visible():
                            continue
                        ym = re.search(r"((?:19|20)\d{2})", (node.inner_text() or "").strip())
                        if ym:
                            return int(ym.group(1))
                except PlaywrightError:
                    continue
            return None

        def _click_year_step(direction: int) -> bool:
            selectors = (
                (
                    ".phoenix-calendar-month-panel-prev-year-btn",
                    ".phoenix-calendar-prev-year-btn",
                    ".ant-picker-header-super-prev-btn",
                    ".el-icon-d-arrow-left",
                    "[class*='prev-year']",
                    "[class*='prevYear']",
                )
                if direction < 0
                else (
                    ".phoenix-calendar-month-panel-next-year-btn",
                    ".phoenix-calendar-next-year-btn",
                    ".ant-picker-header-super-next-btn",
                    ".el-icon-d-arrow-right",
                    "[class*='next-year']",
                    "[class*='nextYear']",
                )
            )
            for sel in selectors:
                try:
                    btn = picker.locator(sel)
                    for idx in range(min(btn.count(), 4)):
                        item = btn.nth(idx)
                        if item.is_visible():
                            item.click()
                            page.wait_for_timeout(110)
                            return True
                except PlaywrightError:
                    continue
            return False

        # Step 1: Align the picker year using header buttons (if this is a header+grid month picker)
        current_year = _read_visible_year()
        if current_year is not None:
            for _ in range(48):
                if current_year == year:
                    break
                stepped = _click_year_step(-1 if current_year > year else 1)
                if not stepped:
                    break
                next_year = _read_visible_year()
                if next_year is None or next_year == current_year:
                    break
                current_year = next_year
            if current_year != year:
                # Some pickers expose clickable year list items (e.g. two-column year/month picker)
                year_targets = {str(year), f"{year}年"}
                year_nodes = picker.locator("li, td, [class*='year'], [class*='item']")
                clicked_year = False
                for idx in range(min(year_nodes.count(), 120)):
                    yn = year_nodes.nth(idx)
                    try:
                        if not yn.is_visible():
                            continue
                        if (yn.inner_text() or "").strip() in year_targets:
                            yn.click()
                            page.wait_for_timeout(200)
                            clicked_year = True
                            break
                    except PlaywrightError:
                        continue
                if not clicked_year:
                    return None
        else:
            # Column/wheel picker without a single year header: click year item first if present
            year_targets = {str(year), f"{year}年"}
            year_nodes = picker.locator("li, td, [class*='item'], [class*='cell']")
            for idx in range(min(year_nodes.count(), 120)):
                yn = year_nodes.nth(idx)
                try:
                    if not yn.is_visible():
                        continue
                    if (yn.inner_text() or "").strip() in year_targets:
                        yn.click()
                        page.wait_for_timeout(200)
                        break
                except PlaywrightError:
                    continue

        # Step 2: Click the matching month cell
        month_cells = picker.locator(
            ".phoenix-calendar-month-panel-cell, .phoenix-calendar-month-panel-table td, "
            ".ant-picker-month-panel td, .el-month-table td, .arco-picker-cell, td, li"
        )
        for idx in range(min(month_cells.count(), 80)):
            cell = month_cells.nth(idx)
            try:
                if not cell.is_visible():
                    continue
                if not _is_month_label(cell.inner_text() or ""):
                    continue
                cls = (cell.get_attribute("class") or "").lower()
                if "disabled" in cls:
                    continue
                cell.click()
                page.wait_for_timeout(320)
                self._click_picker_confirm_if_present(picker)
                return f"{year:04d}-{month:02d}"
            except PlaywrightError:
                continue
        return None

    def _choose_phoenix_date_picker(self, target_value: str) -> str | None:
        """Choose a date (YYYY-MM-DD), year-month (YYYY-MM), or explicit '至今' button in pickers."""
        page = self._session.page
        cleaned = (target_value or "").strip()
        if cleaned in ("至今", "目前", "现在", "Present", "present"):
            picker = self._find_visible_date_picker()
            if picker is not None:
                try:
                    btn = picker.locator("button, a, span, div").filter(has_text=re.compile(r"^\s*(至今|目前|现在)\s*$"))
                    for idx in range(min(btn.count(), 8)):
                        cand = btn.nth(idx)
                        if cand.is_visible():
                            cand.click()
                            page.wait_for_timeout(280)
                            return "至今"
                except PlaywrightError:
                    pass
            try:
                page.keyboard.press("Escape")
                page.wait_for_timeout(260)
            except PlaywrightError:
                pass
            return None
        parsed = _parse_year_month_day(cleaned)
        if parsed is None:
            try:
                page.keyboard.press("Escape")
                page.wait_for_timeout(260)
            except PlaywrightError:
                pass
            return None
        year, month, day = parsed
        picker = self._find_visible_date_picker()
        if picker is None:
            return None

        try:
            # 1. Detect Month-only panel first (handles YYYY-MM and YYYY-MM-DD cleanly)
            has_month_panel = False
            for msel in (
                ".phoenix-calendar-month-panel",
                ".phoenix-calendar-month-panel-table",
                ".ant-picker-month-panel",
                ".el-month-table",
            ):
                try:
                    loc = picker.locator(msel)
                    if loc.count() > 0 and loc.first.is_visible():
                        has_month_panel = True
                        break
                except PlaywrightError:
                    continue
            if not has_month_panel:
                # Also detect month mode if visible cells show 月 labels (e.g. 一月/1月..12月)
                try:
                    has_month_panel = bool(
                        picker.evaluate(
                            """(root) => {
                              const cells = Array.from(root.querySelectorAll('td, li'));
                              let monthHits = 0;
                              for (const c of cells) {
                                const t = (c.innerText || '').trim();
                                if (/^(?:[1-9]|1[0-2]|0[1-9]|一|二|三|四|五|六|七|八|九|十|十一|十二)月$/.test(t)) {
                                  monthHits += 1;
                                }
                              }
                              return monthHits >= 6;
                            }"""
                        )
                    )
                except PlaywrightError:
                    has_month_panel = False

            if has_month_panel:
                chosen_ym = self._choose_month_in_picker(picker, year, month)
                if chosen_ym is not None:
                    return chosen_ym
                page.keyboard.press("Escape")
                return None

            # 2. Day Calendar panel (Phoenix / Ant / Element / Arco). If only YYYY-MM was given,
            # default to day=1 so a day-calendar input still accepts education/work start/end dates.
            eff_day = day if day is not None else 1

            def _read_ym() -> tuple[int, int] | None:
                ym_selectors = (
                    ".phoenix-calendar-ym-select",
                    ".ant-picker-header-view",
                    ".el-date-picker__header",
                    ".arco-picker-header-value",
                )
                for sel in ym_selectors:
                    try:
                        loc = picker.locator(sel)
                        if loc.count() == 0 or not loc.first.is_visible():
                            continue
                        htxt = (loc.first.inner_text() or "").strip()
                        hm = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", htxt)
                        if hm:
                            return int(hm.group(1)), int(hm.group(2))
                    except PlaywrightError:
                        continue
                return None

            for _ in range(48):
                cur = _read_ym()
                if cur is None:
                    break
                current_year, current_month = cur
                if current_year == year and current_month == month:
                    break
                if current_year > year:
                    btn_sels = (
                        ".phoenix-calendar-prev-year-btn",
                        ".ant-picker-header-super-prev-btn",
                        ".el-icon-d-arrow-left",
                        "[class*='prev-year']",
                    )
                elif current_year < year:
                    btn_sels = (
                        ".phoenix-calendar-next-year-btn",
                        ".ant-picker-header-super-next-btn",
                        ".el-icon-d-arrow-right",
                        "[class*='next-year']",
                    )
                elif current_month > month:
                    btn_sels = (
                        ".phoenix-calendar-prev-month-btn",
                        ".ant-picker-header-prev-btn",
                        ".el-icon-arrow-left",
                        "[class*='prev-month']",
                    )
                else:
                    btn_sels = (
                        ".phoenix-calendar-next-month-btn",
                        ".ant-picker-header-next-btn",
                        ".el-icon-arrow-right",
                        "[class*='next-month']",
                    )
                clicked = False
                for bsel in btn_sels:
                    try:
                        b = picker.locator(bsel)
                        if b.count() > 0 and b.first.is_visible():
                            b.first.click()
                            page.wait_for_timeout(110)
                            clicked = True
                            break
                    except PlaywrightError:
                        continue
                if not clicked:
                    break
            cur = _read_ym()
            if cur is None or cur != (year, month):
                page.keyboard.press("Escape")
                return None
            cells = picker.locator(
                ".phoenix-calendar-table td, .ant-picker-date-panel td, .el-date-table td"
            )
            cell_count = min(cells.count(), 80)
            candidates: list[tuple[bool, Any]] = []
            for idx in range(cell_count):
                cell = cells.nth(idx)
                try:
                    if not cell.is_visible():
                        continue
                    if (cell.inner_text() or "").strip() != str(eff_day):
                        continue
                    cls = (cell.get_attribute("class") or "").lower()
                    if re.search(r"(other|prev|next|disabled|outside)", cls):
                        continue
                    candidates.append((("in-view" in cls or "current" in cls), cell))
                except PlaywrightError:
                    continue
            if not candidates:
                page.keyboard.press("Escape")
                return None
            chosen = next((cell for preferred, cell in candidates if preferred), candidates[0][1])
            chosen.click()
            page.wait_for_timeout(350)
            self._click_picker_confirm_if_present(picker)
            return f"{year:04d}-{month:02d}-{eff_day:02d}"
        except PlaywrightError:
            try:
                page.keyboard.press("Escape")
            except PlaywrightError:
                pass
            return None

    def _choose_constant_selector(self, target_value: str) -> str | None:
        """Pick an option in a Phoenix constant selector panel (radio list + 确定 footer)."""
        page = self._session.page
        containers = page.locator(".constant-main-selector-container")
        try:
            if containers.count() == 0 or not containers.first.is_visible():
                return None
            container = containers.first
        except PlaywrightError:
            return None

        def collect() -> list[tuple[str, Any]]:
            scope = container.locator(".left-container .list-item-container")
            try:
                if scope.count() == 0:
                    scope = container.locator(".list-item-container")
                count = min(scope.count(), 120)
            except PlaywrightError:
                return []
            found: list[tuple[str, Any]] = []
            seen: set[str] = set()
            for idx in range(count):
                item = scope.nth(idx)
                try:
                    if not item.is_visible():
                        continue
                    text = (item.inner_text() or "").strip()
                except PlaywrightError:
                    continue
                if text and text not in seen:
                    seen.add(text)
                    found.append((text, item))
            return found

        entries = collect()
        match = self._pick_choice(target_value, [text for text, _ in entries])
        if match is None:
            try:
                search = container.locator(
                    "input[placeholder*='搜索'], input[type='text'], input:not([type])"
                ).first
                if search.count() > 0:
                    search.fill(target_value)
                    page.wait_for_timeout(450)
                    entries = collect()
                    match = self._pick_choice(target_value, [text for text, _ in entries])
            except PlaywrightError:
                match = None
        if match is None:
            try:
                page.keyboard.press("Escape")
                page.wait_for_timeout(150)
            except PlaywrightError:
                pass
            return None
        item = next(node for text, node in entries if text == match)
        try:
            icon = item.locator(".icon-container")
            if icon.count() > 0:
                icon.first.click()
            else:
                item.click()
            page.wait_for_timeout(250)
            buttons = container.locator(".selector-footer-button .phoenix-button")
            button_count = buttons.count()
            for idx in range(button_count):
                btn = buttons.nth(idx)
                try:
                    if not btn.is_visible():
                        continue
                    label = (btn.inner_text() or "").strip()
                    if label in ("确定", "确认", "完成", "应用"):
                        btn.click()
                        page.wait_for_timeout(500)
                        return match
                except PlaywrightError:
                    continue
            page.keyboard.press("Escape")
            return None
        except PlaywrightError:
            return None

    def _choose_custom_select(
        self, locator: Any, target_value: str, *, allow_single_fallback: bool = False
    ) -> str:
        """Open a custom dropdown (Phoenix/Beisen, Ant Design, Element, Arco, iView) and click an option."""
        page = self._session.page
        # A previous failed attempt may have left a dropdown/listbox open; clicking the trigger
        # again would toggle it closed and make the retry see zero options. Dismiss leftovers first.
        self._dismiss_custom_select_overlay(locator)
        select_root = locator.locator(
            "xpath=ancestor-or-self::*["
            "contains(concat(' ', normalize-space(@class), ' '), ' phoenix-select ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' ant-select ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' el-select ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' arco-select ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' ivu-select ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' ud__select ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' atsx-select ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' ud__cascader ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' atsx-cascader ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' ant-picker ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' el-date-editor ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' arco-picker ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' ud__picker ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' atsx-picker ')"
            "][1]"
        )
        target_root = select_root if select_root.count() > 0 else locator
        try:
            try:
                target_root.scroll_into_view_if_needed(timeout=2000)
            except PlaywrightError:
                pass
            try:
                target_root.click(timeout=2800)
            except PlaywrightError:
                # Feishu/Arco/AntD selects often place a placeholder span over the inner input;
                # clicking the select trigger with force=True opens the popup cleanly.
                target_root.click(force=True, timeout=2800)
            page.wait_for_timeout(280)
        except PlaywrightError as exc:
            raise ApplyAgentError(
                "CUSTOM_SELECT_FAILED",
                f"Failed to open custom dropdown: {type(exc).__name__}",
                retryable=True,
            ) from exc
        try:
            if self._find_visible_date_picker() is not None:
                date_choice = self._choose_phoenix_date_picker(target_value)
                if date_choice is not None:
                    return date_choice
                self._dismiss_custom_select_overlay(locator)
                page.wait_for_timeout(260)
                raise VerificationFailedError(
                    f"Date/month picker could not select '{target_value}'"
                )
        except PlaywrightError:
            pass
        region_choice = self._choose_region_picker(target_value)
        if region_choice is not None:
            return region_choice
        constant_choice = self._choose_constant_selector(target_value)
        if constant_choice is not None:
            return constant_choice

        option_selector = (
            "[class*='phoenix-selectList__listItem'], [role='option'], "
            ".ant-select-item-option, .el-select-dropdown__item, "
            ".arco-select-option, .ivu-select-item, .ant-cascader-menu-item, "
            ".atsx-select-dropdown-menu-item, .atsx-select-item-option, "
            ".ud__select__option, .ud__select-option, "
            "[class*='atsx-select-dropdown'] li, [class*='atsx-select-dropdown'] [class*='item'], "
            "[class*='ud__select'][class*='option'], [class*='ud__select'][class*='item'], "
            "[class*='select-dropdown'] li, [class*='select-dropdown'] [class*='option'], "
            "[class*='select-dropdown'] [class*='item'], [role='listbox'] li"
        )

        def collect_entries() -> list[tuple[str, Any]]:
            option_nodes = page.locator(option_selector)
            found: list[tuple[str, Any]] = []
            seen: set[str] = set()
            for idx in range(min(option_nodes.count(), 160)):
                opt = option_nodes.nth(idx)
                try:
                    if not opt.is_visible():
                        continue
                    text = (opt.inner_text() or "").strip()
                    if text and text not in seen:
                        seen.add(text)
                        found.append((text, opt))
                except PlaywrightError:
                    continue
            return found

        entries = collect_entries()
        if not entries:
            # Toggle dropdowns that were still open (or focus-first React selects) may need a
            # second click on the trigger before their popup list renders visible options.
            try:
                target_root.click(force=True, timeout=2400)
                page.wait_for_timeout(280)
                if self._find_visible_date_picker() is not None:
                    date_choice = self._choose_phoenix_date_picker(target_value)
                    if date_choice is not None:
                        return date_choice
                region_choice = self._choose_region_picker(target_value)
                if region_choice is not None:
                    return region_choice
                constant_choice = self._choose_constant_selector(target_value)
                if constant_choice is not None:
                    return constant_choice
                entries = collect_entries()
            except PlaywrightError:
                pass
        match = self._pick_choice(target_value, [text for text, _ in entries])
        if match is None:
            # Searchable selects (Ant Design / Arco / iView) filter options while typing.
            try:
                tag_name = str(locator.evaluate("el => el.tagName.toLowerCase()"))
                readonly = locator.get_attribute("readonly")
                if tag_name == "input" and readonly is None:
                    previous_value = locator.input_value()
                    locator.fill(target_value)
                    page.wait_for_timeout(350)
                    entries = collect_entries()
                    match = self._pick_choice(target_value, [text for text, _ in entries])
                    if match is None:
                        locator.fill(previous_value if previous_value else "")
                        page.wait_for_timeout(120)
            except PlaywrightError:
                pass
        if match is None:
            # Long option lists (e.g. provinces) are virtualized: scroll the dropdown to reveal more.
            has_scroll_box = page.evaluate(
                """() => {
                  const items = document.querySelectorAll("[class*='phoenix-selectList__listItem'], [role='option'], .ant-select-item-option, .el-select-dropdown__item, .arco-select-option, .ivu-select-item, .ant-cascader-menu-item, .atsx-select-dropdown-menu-item, .atsx-select-item-option, .ud__select__option, .ud__select-option");
                  for (const item of items) {
                    let box = item.parentElement;
                    while (box) {
                      const style = getComputedStyle(box);
                      if ((style.overflowY === 'auto' || style.overflowY === 'scroll') &&
                          box.scrollHeight > box.clientHeight + 4) {
                        window.__aaScrollBox = box;
                        return true;
                      }
                      box = box.parentElement;
                    }
                  }
                  return false;
                }"""
            )
            if has_scroll_box:
                for _ in range(14):
                    page.evaluate(
                        """() => {
                          const box = window.__aaScrollBox;
                          if (box) box.scrollTop = box.scrollTop + Math.max(box.clientHeight * 0.8, 120);
                        }"""
                    )
                    page.wait_for_timeout(180)
                    entries = collect_entries()
                    match = self._pick_choice(target_value, [text for text, _ in entries])
                    if match is not None:
                        break
        if match is None and allow_single_fallback:
            if len(entries) == 1:
                # Required custom select with exactly one available option (e.g. a job with a
                # single work location): there is no choice to guess, so select the sole option.
                match = entries[0][0]
            else:
                # Enumerated options often end with a catch-all "其他" (e.g. 毕业届别 only lists
                # 2025届/2026届/其他 while the user graduates in 2028): when the confirmed value
                # is not listed, "其他" is the only truthful category rather than a guess.
                generic = next(
                    (
                        text
                        for text, _ in entries
                        if _GENERIC_OPTION_RE.match(text.strip())
                    ),
                    None,
                )
                if generic is not None:
                    match = generic
        if match is None:
            self._dismiss_custom_select_overlay(locator)
            available = "、".join(text for text, _ in entries[:8])
            suffix = f"（页面可选项：{available}）" if available else ""
            raise VerificationFailedError(
                f"Custom dropdown has no matching option for '{target_value}'{suffix}"
            )
        chosen = next(opt for text, opt in entries if text == match)
        try:
            chosen.click()
            page.wait_for_timeout(180)
        except PlaywrightError as exc:
            raise ApplyAgentError(
                "CUSTOM_SELECT_FAILED",
                f"Failed to choose custom option: {type(exc).__name__}",
                retryable=True,
            ) from exc
        return match

    def _dismiss_custom_select_overlay(self, locator: Any) -> None:
        """Close a leftover dropdown overlay so the next open click starts from a clean state."""
        page = self._session.page
        overlay_selector = (
            "[class*='phoenix-selectList'], .ant-select-dropdown, .el-select-dropdown, "
            ".arco-select-popup, .ivu-select-dropdown, .atsx-select-dropdown, "
            ".ud__select-dropdown, .ud__popover, [role='listbox'], "
            ".common-unmodeled-layer, .constant-main-selector-container, "
            ".phoenix-date-picker, .phoenix-month-picker, .phoenix-calendar, "
            ".ant-picker-dropdown, .el-picker-panel, .arco-picker-container, "
            ".atsx-picker-dropdown, .ud__picker-dropdown"
        )
        try:
            overlays = page.locator(overlay_selector)
            visible = any(
                overlays.nth(i).is_visible()
                for i in range(min(overlays.count(), 8))
            )
        except PlaywrightError:
            return
        if not visible:
            return
        try:
            page.keyboard.press("Escape")
            page.wait_for_timeout(160)
        except PlaywrightError:
            pass
        try:
            overlays = page.locator(overlay_selector)
            still_visible = any(
                overlays.nth(i).is_visible()
                for i in range(min(overlays.count(), 8))
            )
        except PlaywrightError:
            still_visible = False
        if not still_visible:
            return
        try:
            title = locator.locator(
                "xpath=ancestor::*[contains(concat(' ', normalize-space(@class), ' '), ' form-item ')][1]//*[contains(@class,'form-item__title')]"
            )
            if title.count() > 0 and title.first.is_visible():
                title.first.click()
            else:
                page.mouse.click(8, 8)
            page.wait_for_timeout(180)
        except PlaywrightError:
            pass

    def _choose_custom_radio(self, locator: Any, target_value: str) -> str:
        """Click a matching option inside a custom radio group and verify it stuck."""
        page = self._session.page
        radios = locator.locator(
            ".phoenix-radio, .ant-radio-wrapper, .el-radio, .arco-radio, "
            ".ivu-radio-wrapper, .atsx-radio-wrapper, .ud__radio, [role='radio'], label"
        )
        entries: list[tuple[str, Any]] = []
        seen: set[str] = set()
        for idx in range(min(radios.count(), 40)):
            radio = radios.nth(idx)
            try:
                if not radio.is_visible():
                    continue
                text = (radio.inner_text() or "").strip()
                if not text or text in seen:
                    continue
                if radio.evaluate(
                    "el => el.tagName.toLowerCase() === 'label' && "
                    "!el.querySelector('input[type=\"radio\"], [role=\"radio\"]') && "
                    "!/radio/i.test(typeof el.className === 'string' ? el.className : '')"
                ):
                    continue
                seen.add(text)
                entries.append((text, radio))
            except PlaywrightError:
                continue
        match = self._pick_choice(target_value, [text for text, _ in entries])
        if match is None:
            available = "、".join(text for text, _ in entries[:12])
            suffix = f"（页面可选项：{available}）" if available else ""
            raise VerificationFailedError(
                f"Custom radio group has no matching option for '{target_value}'{suffix}"
            )
        target = next(radio for text, radio in entries if text == match)
        try:
            target.click()
            page.wait_for_timeout(150)
        except PlaywrightError as exc:
            raise ApplyAgentError(
                "CUSTOM_RADIO_FAILED",
                f"Failed to choose custom radio option: {type(exc).__name__}",
                retryable=True,
            ) from exc
        check_text = ""
        try:
            root = locator
            check_text = str(
                root.evaluate(
                    """(root) => {
                      const opts = Array.from(root.querySelectorAll(
                        '.phoenix-radio, .ant-radio-wrapper, .el-radio, .arco-radio, ' +
                        '.ivu-radio-wrapper, [role="radio"], label'
                      ));
                      for (const opt of opts) {
                        const cls = typeof opt.className === 'string' ? opt.className : '';
                        const checked = /(^|[-_\\s])(checked|selected)($|[-_\\s])/i.test(cls)
                          || opt.getAttribute('aria-checked') === 'true'
                          || Boolean(opt.querySelector('input[type="radio"]:checked'));
                        if (!checked) continue;
                        const text = (opt.innerText || opt.textContent || '').replace(/\\s+/g, ' ').trim();
                        if (text) return text;
                      }
                      return '';
                    }"""
                )
                or ""
            )
        except PlaywrightError:
            pass
        if _norm_choice(check_text) != _norm_choice(match):
            raise VerificationFailedError(
                f"Custom radio selection did not stick for '{match}'"
            )
        return match

    def observe_settled(self, timeout_ms: int = 6000) -> PageObservation:
        """Wait briefly when a client-rendered page is still empty before deciding its kind."""
        page = self._session.page
        deadline = time.monotonic() + timeout_ms / 1000
        obs = self._observer.observe()
        while obs.page_kind == PageKind.UNKNOWN and not any(el.visible for el in obs.elements):
            if time.monotonic() >= deadline or page.is_closed():
                break
            try:
                page.wait_for_timeout(250)
            except PlaywrightError:
                break
            obs = self._observer.observe()
        return obs

    def _authorized_redirect_candidate(self, source_url: str, current_url: str) -> str | None:
        """Resolve a same-origin goto/redirect target when a login URL lands on a portal page."""
        parsed = urlsplit(source_url)
        params = parse_qs(parsed.query)
        keys = ("goto", "redirect", "redirect_uri", "returnurl", "return_url", "next", "backurl")
        for key, values in params.items():
            if key.lower() not in keys:
                continue
            for value in values:
                raw = (value or "").strip()
                if not raw or raw.startswith("javascript:"):
                    continue
                candidate = urljoin(source_url, raw)
                cp = urlsplit(candidate)
                if cp.scheme not in ("http", "https") or cp.username or cp.password:
                    continue
                if cp.path in ("", "/"):
                    continue
                if candidate.split("#", 1)[0] == current_url.split("#", 1)[0]:
                    continue
                try:
                    self._policy.authorize_url(candidate)
                except PolicyDeniedError:
                    continue
                return candidate
        # Beisen/Zhiye job-detail routes (e.g. /custom/xq?hideAll=true&jobAdId=...) can render
        # blank when opened outside the portal shell; fall back to the same-origin /form URL.
        for raw_url in (source_url, current_url):
            p = urlsplit(raw_url)
            if (p.path or "").lower() == "/form":
                continue
            host = (p.hostname or "").lower()
            if not (host.endswith(".zhiye.com") or "/custom/xq" in (p.path or "").lower()):
                continue
            q = parse_qs(p.query)
            job_ad_id = next(
                (
                    (vals[0] or "").strip()
                    for k, vals in q.items()
                    if k.lower() == "jobadid" and vals and (vals[0] or "").strip()
                ),
                "",
            )
            if not job_ad_id:
                continue
            candidate = (
                f"{p.scheme}://{p.netloc}/form?"
                f"{urlencode({'fromPage': 'job', 'jobAdId': job_ad_id})}"
            )
            if candidate.split("#", 1)[0] == current_url.split("#", 1)[0]:
                continue
            try:
                self._policy.authorize_url(candidate)
            except PolicyDeniedError:
                continue
            return candidate
        return None

    def navigate(self, args: NavigateArgs | dict[str, Any]) -> ToolResult:
        try:
            validated = (
                args
                if isinstance(args, NavigateArgs)
                else NavigateArgs.model_validate(args)
            )
        except ValidationError as exc:
            return self._safe_validation_error(exc)

        try:
            url, _ = self._policy.authorize_url_ref(validated.approved_url_ref)
            self._session.clear_blocked_urls()
            page = self._session.page
            try:
                page.goto(url, wait_until="domcontentloaded")
            except PlaywrightError as exc:
                if self._session.blocked_urls:
                    self._observer.invalidate()
                    # Allow Chromium's async chrome-error commit to settle cleanly
                    try:
                        page.wait_for_timeout(150)
                    except PlaywrightError:
                        pass
                    raise PolicyDeniedError(
                        "Navigation or redirect blocked by origin policy"
                    ) from exc
                if "interrupted by another navigation" in str(exc):
                    page.wait_for_timeout(150)
                    page.goto(url, wait_until="domcontentloaded")
                else:
                    raise ApplyAgentError(
                        code="NAVIGATION_FAILED",
                        safe_message=f"Navigation failed: {type(exc).__name__}",
                        retryable=True,
                    ) from exc

            # Wait for any client-side auth redirect/API hydration before observing.
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except PlaywrightError:
                pass

            # Re-verify final landing URL after any redirect
            self._policy.authorize_subresource_url(page.url)
            fast_beisen_shell = (
                "/custom/xq" in (urlsplit(page.url).path or "").lower()
                and "jobadid=" in (urlsplit(page.url).query or "").lower()
            )
            obs = self.observe_settled(timeout_ms=1500 if fast_beisen_shell else 12000)
            is_unrecognized_blank = obs.page_kind == PageKind.UNKNOWN and not any(
                el.visible for el in obs.elements
            )
            if is_landing_or_search_page(obs) or is_unrecognized_blank:
                # Some sites redirect an already-authenticated /login?goto=... link to their
                # homepage/search portal, or render a blank job-detail shell (/custom/xq?jobAdId=...);
                # follow the authorized same-origin form/goto target instead.
                candidate = self._authorized_redirect_candidate(url, page.url)
                if candidate is not None:
                    try:
                        page.goto(candidate, wait_until="domcontentloaded")
                        try:
                            page.wait_for_load_state("networkidle", timeout=8000)
                        except PlaywrightError:
                            pass
                        self._policy.authorize_subresource_url(page.url)
                        obs = self.observe_settled(timeout_ms=12000)
                    except (PlaywrightError, ApplyAgentError):
                        self._observer.invalidate()
                        obs = self.observe_settled(timeout_ms=4000)
            return ToolResult(
                status="ok",
                code="NAVIGATED",
                observation_id=obs.observation_id,
                evidence_ref=self._new_evidence_ref(),
                safe_message=self._redaction.sanitize_text(
                    f"Navigated to authorized path {obs.url_path}"
                ),
            )
        except ApplyAgentError as exc:
            return self._safe_error(exc)

    def fill(self, args: FillArgs | dict[str, Any]) -> ToolResult:
        try:
            validated = (
                args if isinstance(args, FillArgs) else FillArgs.model_validate(args)
            )
        except ValidationError as exc:
            return self._safe_validation_error(exc)

        try:
            element, locator = self._observer.require_live_element(
                validated.observation_id, validated.element_id
            )
            field = self._policy.authorize_fill(element, validated.value_ref)
            if element.tag == "input" and ("\n" in field.value or "\r" in field.value):
                raise PolicyDeniedError(
                    f"Newline characters are forbidden when filling single-line input '{element.element_id}'"
                )

            if element.input_type in ("custom_select", "custom_radio"):
                try:
                    if element.input_type == "custom_select":
                        target_text = (
                            validated.option_label.strip()
                            if validated.option_label
                            else field.value
                        )
                        self._choose_custom_select(
                            locator,
                            target_text,
                            allow_single_fallback=bool(element.required),
                        )
                    else:
                        radio_target = (
                            validated.option_label.strip()
                            if validated.option_label
                            else field.value
                        )
                        self._choose_custom_radio(locator, radio_target)
                except PlaywrightError as exc:
                    raise ApplyAgentError(
                        code="FILL_FAILED",
                        safe_message=(
                            f"Failed to fill custom control '{element.label}': {type(exc).__name__}"
                        ),
                        retryable=True,
                    ) from exc
                obs = self._observer.observe()
                updated_el = next(
                    (e for e in obs.elements if e.dom_uid == element.dom_uid), None
                )
                if updated_el is None or not updated_el.filled:
                    raise VerificationFailedError(
                        f"Custom control '{element.label}' read-back did not confirm a selection"
                    )
                if updated_el.validation_error:
                    raise VerificationFailedError(
                        f"Field '{element.label}' failed page validation: {updated_el.validation_error}"
                    )
                return ToolResult(
                    status="ok",
                    code="FIELD_VERIFIED",
                    observation_id=obs.observation_id,
                    evidence_ref=self._new_evidence_ref(),
                    safe_message=self._redaction.sanitize_text(
                        f"Custom control '{element.label}' selected and locally verified"
                    ),
                )

            try:
                locator.fill(field.value)
                # Trigger blur so async validation listeners run
                locator.evaluate("el => el.blur()")
                try:
                    # Brief wait for blur-triggered validators without stalling 1.5s per textbox.
                    self._session.page.wait_for_timeout(60)
                    self._session.page.wait_for_load_state("networkidle", timeout=280)
                except PlaywrightError:
                    pass
                # Mandatory local read-back verification (B02)
                actual_val = locator.input_value()
            except PlaywrightError as exc:
                raise ApplyAgentError(
                    code="FILL_FAILED",
                    safe_message=f"Failed to fill field '{element.label}': {type(exc).__name__}",
                    retryable=True,
                ) from exc
            obs = self._observer.observe()

            # Check if element now has a validation error or read-back mismatch
            updated_el = next(
                (e for e in obs.elements if e.dom_uid == element.dom_uid), None
            )
            if sha256_text(actual_val) != sha256_text(field.value):
                raise VerificationFailedError(
                    f"Read-back mismatch for field '{element.label}'"
                )
            if updated_el is not None and updated_el.validation_error:
                raise VerificationFailedError(
                    f"Field '{element.label}' failed page validation: {updated_el.validation_error}"
                )

            return ToolResult(
                status="ok",
                code="FIELD_VERIFIED",
                observation_id=obs.observation_id,
                evidence_ref=self._new_evidence_ref(),
                safe_message=self._redaction.sanitize_text(
                    f"Field '{element.label}' filled and locally verified"
                ),
            )
        except ApplyAgentError as exc:
            return self._safe_error(
                exc,
                observation_id=(
                    self._observer.current_observation.observation_id
                    if self._observer.current_observation
                    else None
                ),
            )

    def fill_batch(
        self, observation_id: str, items: list[tuple[str, str]]
    ) -> list[tuple[str, str, ToolResult]]:
        """Safely fill multiple plain <input>/<textarea> fields against one verified observation.

        Every item still passes PolicyGateway.authorize_fill, newline guard, and SHA-256 read-back
        verification; running ONE observe() at the end cuts 20-field fill time from ~45s to ~1-2s.
        """
        if not items:
            return []
        obs = self._observer.current_observation
        if obs is None or obs.observation_id != observation_id:
            err = self._safe_error(
                ApplyAgentError(
                    code="STALE_OBSERVATION",
                    safe_message=f"Observation '{observation_id}' is stale; re-observe required",
                    retryable=True,
                ),
                observation_id=obs.observation_id if obs else None,
            )
            return [(eid, vref, err) for eid, vref in items]

        # Validate DOM freshness once before mutating the batch.
        try:
            self._observer.require_live_element(observation_id, items[0][0])
        except ApplyAgentError as exc:
            err = self._safe_error(exc, observation_id=obs.observation_id)
            return [(eid, vref, err) for eid, vref in items]

        page = self._session.page
        staged: list[tuple[str, str, Any, Any, str | None]] = []
        early_results: dict[int, ToolResult] = {}

        for idx, (element_id, value_ref) in enumerate(items):
            element = obs.get_element(element_id)
            if element is None:
                early_results[idx] = self._safe_error(
                    ApplyAgentError(
                        code="ELEMENT_NOT_FOUND",
                        safe_message=f"Element '{element_id}' not present in observation",
                        retryable=True,
                    ),
                    observation_id=obs.observation_id,
                )
                continue
            if element.input_type in ("custom_select", "custom_radio"):
                early_results[idx] = self._safe_error(
                    ApplyAgentError(
                        code="VALIDATION_FAILED",
                        safe_message=f"Element '{element_id}' is a custom control and must use fill()",
                        retryable=False,
                    ),
                    observation_id=obs.observation_id,
                )
                continue
            try:
                field = self._policy.authorize_fill(element, value_ref)
                if element.tag == "input" and ("\n" in field.value or "\r" in field.value):
                    raise PolicyDeniedError(
                        f"Newline characters are forbidden when filling single-line input '{element.element_id}'"
                    )
                target_frame = self._observer._element_frames.get(element.dom_uid, page)
                locator = target_frame.locator(f'[data-aa-uid="{element.dom_uid}"]')
                if locator.count() != 1:
                    raise ApplyAgentError(
                        code="STALE_OBSERVATION",
                        safe_message=f"Element '{element_id}' detached from DOM during batch fill",
                        retryable=True,
                    )
                locator.fill(field.value)
                locator.evaluate("el => el.blur()")
                actual_val = locator.input_value()
                if sha256_text(actual_val) != sha256_text(field.value):
                    raise VerificationFailedError(
                        f"Read-back mismatch for field '{element.label}'"
                    )
                staged.append((element_id, value_ref, element, field, None))
            except PlaywrightError as exc:
                early_results[idx] = self._safe_error(
                    ApplyAgentError(
                        code="FILL_FAILED",
                        safe_message=f"Failed to fill field '{element.label}': {type(exc).__name__}",
                        retryable=True,
                    ),
                    observation_id=obs.observation_id,
                )
            except ApplyAgentError as exc:
                early_results[idx] = self._safe_error(exc, observation_id=obs.observation_id)

        try:
            page.wait_for_timeout(80)
        except PlaywrightError:
            pass
        fresh_obs = self._observer.observe()
        by_uid = {el.dom_uid: el for el in fresh_obs.elements}

        staged_iter = iter(staged)
        results: list[tuple[str, str, ToolResult]] = []
        for idx, (element_id, value_ref) in enumerate(items):
            if idx in early_results:
                results.append((element_id, value_ref, early_results[idx]))
                continue
            _, _, element, _, _ = next(staged_iter)
            updated_el = by_uid.get(element.dom_uid)
            if updated_el is not None and updated_el.validation_error:
                results.append(
                    (
                        element_id,
                        value_ref,
                        self._safe_error(
                            VerificationFailedError(
                                f"Field '{element.label}' failed page validation: {updated_el.validation_error}"
                            ),
                            observation_id=fresh_obs.observation_id,
                        ),
                    )
                )
            else:
                results.append(
                    (
                        element_id,
                        value_ref,
                        ToolResult(
                            status="ok",
                            code="FIELD_VERIFIED",
                            observation_id=fresh_obs.observation_id,
                            evidence_ref=self._new_evidence_ref(),
                            safe_message=self._redaction.sanitize_text(
                                f"Field '{element.label}' filled and locally verified"
                            ),
                        ),
                    )
                )
        return results

    def peek_custom_select_options(self, observation_id: str, element_id: str) -> list[str]:
        """Read-only option peek for an unopened custom dropdown (never mutates the field value)."""
        page = self._session.page
        try:
            element, locator = self._observer.require_live_element(observation_id, element_id)
        except ApplyAgentError:
            return []
        if element.input_type != "custom_select":
            return []
        self._dismiss_custom_select_overlay(locator)
        select_root = locator.locator(
            "xpath=ancestor-or-self::*["
            "contains(concat(' ', normalize-space(@class), ' '), ' phoenix-select ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' ant-select ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' el-select ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' arco-select ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' ivu-select ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' ud__select ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' atsx-select ')"
            "][1]"
        )
        target_root = select_root if select_root.count() > 0 else locator
        option_selector = (
            "[class*='phoenix-selectList__listItem'], [role='option'], "
            ".ant-select-item-option, .el-select-dropdown__item, "
            ".arco-select-option, .ivu-select-item, .ant-cascader-menu-item, "
            ".atsx-select-dropdown-menu-item, .atsx-select-item-option, "
            ".ud__select__option, .ud__select-option, "
            "[class*='atsx-select-dropdown'] li, [class*='atsx-select-dropdown'] [class*='item'], "
            "[class*='ud__select'][class*='option'], [class*='ud__select'][class*='item'], "
            "[class*='select-dropdown'] li, [class*='select-dropdown'] [class*='option'], "
            "[class*='select-dropdown'] [class*='item'], [role='listbox'] li"
        )
        options: list[str] = []
        try:
            try:
                target_root.scroll_into_view_if_needed(timeout=2000)
            except PlaywrightError:
                pass
            try:
                target_root.click(timeout=2500)
            except PlaywrightError:
                target_root.click(force=True, timeout=2500)
            # Poll briefly until dropdown list items appear (or abort early if date/region picker opened)
            for _ in range(6):
                page.wait_for_timeout(60)
                if self._find_visible_date_picker() is not None:
                    break
                if (
                    page.locator(".common-unmodeled-layer .area-selector-container").count() > 0
                    and page.locator(".common-unmodeled-layer .area-selector-container").first.is_visible()
                ):
                    break
                nodes = page.locator(option_selector)
                seen: set[str] = set()
                for idx in range(min(nodes.count(), 40)):
                    opt = nodes.nth(idx)
                    try:
                        if not opt.is_visible():
                            continue
                        text = self._redaction.sanitize_text((opt.inner_text() or "").strip())[:80]
                        if text and text not in seen:
                            seen.add(text)
                            options.append(text)
                    except PlaywrightError:
                        continue
                if options:
                    break
        except PlaywrightError:
            options = []
        finally:
            self._dismiss_custom_select_overlay(locator)
        return options[:30]

    def select(self, args: SelectArgs | dict[str, Any]) -> ToolResult:
        try:
            validated = (
                args
                if isinstance(args, SelectArgs)
                else SelectArgs.model_validate(args)
            )
        except ValidationError as exc:
            return self._safe_validation_error(exc)

        try:
            element, locator = self._observer.require_live_element(
                validated.observation_id, validated.element_id
            )
            expected_label = self._policy.authorize_select(element, validated.option_id)
            raw_opt_value = self._observer.get_raw_option_value(
                validated.element_id, validated.option_id
            )

            try:
                locator.select_option(value=raw_opt_value)
                # Allow async change handlers (e.g., cascading SPA fetches) to initiate & settle
                try:
                    self._session.page.wait_for_timeout(80)
                    self._session.page.wait_for_load_state("networkidle", timeout=2000)
                except PlaywrightError:
                    pass
                actual_val = locator.input_value()
            except PlaywrightError as exc:
                raise ApplyAgentError(
                    code="SELECT_FAILED",
                    safe_message=f"Failed to select option for '{element.label}': {type(exc).__name__}",
                    retryable=True,
                ) from exc
            if actual_val != raw_opt_value:
                raise VerificationFailedError(
                    f"Select read-back failed for field '{element.label}'"
                )

            # Invalidate old observation by capturing fresh state (captures cascading DOM updates)
            obs = self._observer.observe()
            return ToolResult(
                status="ok",
                code="OPTION_SELECTED",
                observation_id=obs.observation_id,
                evidence_ref=self._new_evidence_ref(),
                safe_message=self._redaction.sanitize_text(
                    f"Selected '{expected_label}' for '{element.label}'"
                ),
            )
        except ApplyAgentError as exc:
            return self._safe_error(
                exc,
                observation_id=(
                    self._observer.current_observation.observation_id
                    if self._observer.current_observation
                    else None
                ),
            )

    def click(self, args: ClickArgs | dict[str, Any]) -> ToolResult:
        try:
            validated = (
                args if isinstance(args, ClickArgs) else ClickArgs.model_validate(args)
            )
        except ValidationError as exc:
            return self._safe_validation_error(exc)

        try:
            element, locator = self._observer.require_live_element(
                validated.observation_id, validated.element_id
            )
            self._policy.authorize_click(element, validated.intent)
            self._session.clear_blocked_urls()

            try:
                locator.click()
                # Allow async click handlers (e.g., fetch -> location navigation or SPA adding a new block)
                try:
                    settle_ms = 220 if validated.intent.value in ("add_entry", "remove_entry") else 100
                    self._session.page.wait_for_timeout(settle_ms)
                    self._session.page.wait_for_load_state("domcontentloaded", timeout=2000)
                    self._session.page.wait_for_load_state("networkidle", timeout=1500)
                except PlaywrightError:
                    pass
            except PlaywrightError as exc:
                if self._session.blocked_urls:
                    raise PolicyDeniedError(
                        "Click navigation blocked by origin policy"
                    ) from exc
                raise ApplyAgentError(
                    code="CLICK_FAILED",
                    safe_message=f"Click failed: {type(exc).__name__}",
                    retryable=True,
                ) from exc

            if self._session.blocked_urls:
                raise PolicyDeniedError(
                    "Click triggered unauthorized cross-origin request"
                )

            self._policy.authorize_subresource_url(self._session.page.url)
            obs = self._observer.observe()
            return ToolResult(
                status="ok",
                code="CLICKED",
                observation_id=obs.observation_id,
                evidence_ref=self._new_evidence_ref(),
                safe_message=self._redaction.sanitize_text(
                    f"Clicked '{element.label}' with intent '{validated.intent.value}'"
                ),
            )
        except ApplyAgentError as exc:
            return self._safe_error(
                exc,
                observation_id=(
                    self._observer.current_observation.observation_id
                    if self._observer.current_observation
                    else None
                ),
            )

    def upload(self, args: UploadArgs | dict[str, Any]) -> ToolResult:
        try:
            validated = (
                args
                if isinstance(args, UploadArgs)
                else UploadArgs.model_validate(args)
            )
        except ValidationError as exc:
            return self._safe_validation_error(exc)

        try:
            element, locator = self._observer.require_live_element(
                validated.observation_id, validated.element_id
            )
            att = self._policy.authorize_upload(element, validated.attachment_ref)
            try:
                payload = self._resolver.read_attachment_payload(
                    validated.attachment_ref
                )
                target_loc = locator
                if target_loc.count() == 0:
                    # React/Feishu dropzones frequently recreate <input type="file"> on re-render.
                    fallback_inputs = self._session.page.locator("input[type='file']")
                    if fallback_inputs.count() == 1:
                        target_loc = fallback_inputs.first
                target_loc.set_input_files(payload, timeout=5000)  # type: ignore[arg-type]
                expected_filename = str(payload["name"])
                # Local read-back of attached filename: short timeout because React uploaders
                # (e.g. Feishu Hire / Beisen) often immediately unmount or clear input.value=''
                # inside onChange right after launching the cloud upload.
                attached_name = ""
                try:
                    attached_name = str(
                        target_loc.evaluate(
                            "el => (el.files && el.files.length > 0) ? el.files[0].name : ''",
                            timeout=1500,
                        )
                        or ""
                    )
                except PlaywrightError:
                    attached_name = ""
                try:
                    self._session.page.wait_for_timeout(550)
                except PlaywrightError:
                    pass
            except PlaywrightError as exc:
                raise ApplyAgentError(
                    code="UPLOAD_FAILED",
                    safe_message=f"Failed to upload attachment to '{element.label}': {type(exc).__name__}",
                    retryable=True,
                ) from exc
            obs = self._observer.observe()
            expected_stem = expected_filename.rsplit(".", 1)[0]
            dom_confirmed = False
            if attached_name == expected_filename:
                dom_confirmed = True
            else:
                for el in obs.elements:
                    if el.role == "file_input" and (
                        el.uploaded_filename == expected_filename
                        or (expected_stem and len(expected_stem) >= 3 and el.uploaded_filename and expected_stem in el.uploaded_filename)
                    ):
                        dom_confirmed = True
                        break
                if not dom_confirmed and expected_stem and len(expected_stem) >= 3:
                    excerpt = obs.page_text_excerpt or ""
                    if expected_filename in excerpt or expected_stem in excerpt:
                        dom_confirmed = True
                if not dom_confirmed and attached_name == "":
                    # React uploader cleared input.value='' immediately upon onChange; check upload progress/pill markers.
                    excerpt = obs.page_text_excerpt or ""
                    if any(marker in excerpt for marker in ("重新上传", "上传成功", "上传中", "解析中", "已上传", "预览简历")):
                        dom_confirmed = True
            if not dom_confirmed:
                raise VerificationFailedError(
                    f"Attachment read-back mismatch on '{element.label}'"
                )

            return ToolResult(
                status="ok",
                code="FILE_UPLOADED",
                observation_id=obs.observation_id,
                evidence_ref=self._new_evidence_ref(),
                safe_message=self._redaction.sanitize_text(
                    f"Uploaded authorized attachment '{att.display_name}'"
                ),
            )
        except ApplyAgentError as exc:
            return self._safe_error(
                exc,
                observation_id=(
                    self._observer.current_observation.observation_id
                    if self._observer.current_observation
                    else None
                ),
            )

    def verify_field(self, args: VerifyFieldArgs | dict[str, Any]) -> ToolResult:
        """Locally compare live DOM field value against value_ref without returning raw values."""
        try:
            validated = (
                args
                if isinstance(args, VerifyFieldArgs)
                else VerifyFieldArgs.model_validate(args)
            )
        except ValidationError as exc:
            return self._safe_validation_error(exc)

        try:
            element, locator = self._observer.require_live_element(
                validated.observation_id, validated.element_id
            )
            field = self._resolver.resolve_field(validated.value_ref)

            try:
                if element.input_type in ("custom_select", "custom_radio"):
                    display_text = str(
                        locator.evaluate(_READ_CUSTOM_CONTROL_JS) or ""
                    ).strip()
                    matched = bool(display_text) and (
                        values_compatible(field.value, display_text)
                        or pick_choice_label(field.value, [display_text]) is not None
                    )
                elif element.tag == "select":
                    actual_text: str = locator.evaluate(
                        "el => el.options[el.selectedIndex] ? el.options[el.selectedIndex].text.trim() : ''"
                    )
                    actual_val: str = locator.input_value()
                    matched = values_compatible(field.value, actual_text) or values_compatible(
                        field.value, actual_val
                    )
                else:
                    actual_val = locator.input_value()
                    matched = values_compatible(field.value, actual_val)
            except PlaywrightError as exc:
                raise ApplyAgentError(
                    code="VERIFY_FAILED",
                    safe_message=f"Failed to verify field '{element.label}': {type(exc).__name__}",
                    retryable=True,
                ) from exc

            live_error = self._observer.read_live_validation_error(element.dom_uid)
            if not matched or element.validation_error or live_error:
                raise VerificationFailedError(
                    f"Local verification failed for '{element.label}'"
                )

            return ToolResult(
                status="ok",
                code="FIELD_VERIFIED",
                observation_id=validated.observation_id,
                evidence_ref=self._new_evidence_ref(),
                safe_message=self._redaction.sanitize_text(
                    f"Field '{element.label}' matches expected value_ref"
                ),
            )
        except ApplyAgentError as exc:
            return self._safe_error(exc, observation_id=validated.observation_id)
