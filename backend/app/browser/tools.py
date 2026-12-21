"""Controlled atomic browser tools with strict schema validation and read-back (S01-05)."""

from __future__ import annotations

import re
import time
import uuid
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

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
    '.ivu-radio-group, [role="radiogroup"], [class*="radio-group"], [class*="radioGroup"], ' +
    '.phoenix-select, .ant-select, .el-select, .arco-select, .ivu-select'
  )) || el;
  const opts = Array.from(root.querySelectorAll(
    '.phoenix-radio, .ant-radio-wrapper, .el-radio, .arco-radio, ' +
    '.ivu-radio-wrapper, [role="radio"], label'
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
    '.ivu-select-selected-value', '.phoenix-select__input', 'input'
  ];
  for (const sel of selectors) {
    const node = root.querySelector(sel);
    if (!node) continue;
    if (node.tagName === 'INPUT' || node.tagName === 'TEXTAREA') {
      const value = norm(node.value);
      if (value) return value;
    } else {
      const text = norm(node.innerText || node.textContent);
      if (text) return text;
    }
  }
  if (!root.querySelector('input, select')) {
    const text = norm(root.innerText || root.textContent);
    if (text && text.length <= 80) return text;
  }
  return '';
}
"""


_DATE_VALUE_RE = re.compile(
    r"^(\d{4})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})\s*日?$"
)
_GENERIC_OPTION_RE = re.compile(r"^(其他|其它|other)", re.IGNORECASE)


def _norm_choice(value: str) -> str:
    return "".join((value or "").split()).lower()


def _region_form(value: str) -> str:
    return _ADMIN_SUFFIX_RE.sub("", _norm_choice(value))


def values_compatible(expected: str, actual: str) -> bool:
    """Read-back comparison tolerant to region suffixes/separators and multi-value text."""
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

    def observe(self) -> PageObservation:
        """Read-only sanitized page observation."""
        return self._observer.observe()

    def _pick_choice(self, target: str, labels: list[str]) -> str | None:
        return pick_choice_label(target, labels)

    def _choose_region_picker(self, target_value: str) -> str | None:
        """Select 省/市/区 from the Phoenix unmodeled area cascader (籍贯/出生地)."""
        page = self._session.page
        layer = page.locator(".common-unmodeled-layer .area-selector-container")
        try:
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
            try:
                count = items.count()
            except PlaywrightError:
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
                    page.wait_for_timeout(350)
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

    def _choose_phoenix_date_picker(self, target_value: str) -> str | None:
        """Choose a Gregorian date in a Phoenix date picker calendar (Chinese/ISO input)."""
        page = self._session.page
        parsed = re.search(
            r"(\d{4})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})", target_value or ""
        )
        if not parsed:
            try:
                page.keyboard.press("Escape")
            except PlaywrightError:
                pass
            return None
        year, month, day = (int(parsed.group(i)) for i in (1, 2, 3))
        if not (1 <= month <= 12 and 1 <= day <= 31):
            try:
                page.keyboard.press("Escape")
            except PlaywrightError:
                pass
            return None
        try:
            picker = page.locator(".phoenix-date-picker").first
            for _ in range(48):
                header = picker.locator(".phoenix-calendar-ym-select").first
                text = (header.inner_text() or "").strip()
                hm = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", text)
                if not hm:
                    raise VerificationFailedError(
                        f"无法读取日期选择器当前年月：{text[:30]}"
                    )
                current_year, current_month = int(hm.group(1)), int(hm.group(2))
                if current_year == year and current_month == month:
                    break
                if current_year > year:
                    selector = ".phoenix-calendar-prev-year-btn"
                elif current_year < year:
                    selector = ".phoenix-calendar-next-year-btn"
                elif current_month > month:
                    selector = ".phoenix-calendar-prev-month-btn"
                else:
                    selector = ".phoenix-calendar-next-month-btn"
                picker.locator(selector).first.click()
                page.wait_for_timeout(110)
            header = picker.locator(".phoenix-calendar-ym-select").first
            hm = re.search(
                r"(\d{4})\s*年\s*(\d{1,2})\s*月", (header.inner_text() or "").strip()
            )
            if not hm or (int(hm.group(1)), int(hm.group(2))) != (year, month):
                page.keyboard.press("Escape")
                return None
            cells = picker.locator(".phoenix-calendar-table td")
            cell_count = min(cells.count(), 80)
            candidates: list[tuple[bool, Any]] = []
            for idx in range(cell_count):
                cell = cells.nth(idx)
                try:
                    if not cell.is_visible():
                        continue
                    if (cell.inner_text() or "").strip() != str(day):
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
            return f"{year:04d}-{month:02d}-{day:02d}"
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
            "xpath=ancestor::*["
            "contains(concat(' ', normalize-space(@class), ' '), ' phoenix-select ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' ant-select ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' el-select ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' arco-select ') or "
            "contains(concat(' ', normalize-space(@class), ' '), ' ivu-select ')"
            "][1]"
        )
        target_root = select_root if select_root.count() > 0 else locator
        try:
            target_root.click()
            page.wait_for_timeout(450)
        except PlaywrightError as exc:
            raise ApplyAgentError(
                "CUSTOM_SELECT_FAILED",
                f"Failed to open custom dropdown: {type(exc).__name__}",
                retryable=True,
            ) from exc
        try:
            if page.locator(".phoenix-date-picker").first.is_visible():
                date_choice = self._choose_phoenix_date_picker(target_value)
                if date_choice is not None:
                    return date_choice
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
            ".arco-select-option, .ivu-select-item, .ant-cascader-menu-item"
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
                  const items = document.querySelectorAll("[class*='phoenix-selectList__listItem'], [role='option'], .ant-select-item-option, .el-select-dropdown__item, .arco-select-option, .ivu-select-item, .ant-cascader-menu-item");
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
            page.wait_for_timeout(350)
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
            ".arco-select-popup, .ivu-select-dropdown, [role='listbox']"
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
            ".ivu-radio-wrapper, [role='radio'], label"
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
            raise VerificationFailedError(
                f"Custom radio group has no matching option for '{target_value}'"
            )
        target = next(radio for text, radio in entries if text == match)
        try:
            target.click()
            page.wait_for_timeout(250)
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
            obs = self.observe_settled(timeout_ms=12000)
            if is_landing_or_search_page(obs):
                # Some sites redirect an already-authenticated /login?goto=... link to their
                # homepage/search portal; follow the authorized same-origin goto target instead.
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
                        self._choose_custom_radio(locator, field.value)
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
                    # Let blur-triggered async validators start their request before waiting.
                    self._session.page.wait_for_timeout(150)
                    self._session.page.wait_for_load_state("networkidle", timeout=1500)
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
                # Allow async click handlers (e.g., fetch -> location navigation) to initiate
                try:
                    self._session.page.wait_for_timeout(100)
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
                locator.set_input_files(payload)  # type: ignore[arg-type]
                expected_filename = str(payload["name"])
                # Local read-back of attached filename
                attached_name: str = locator.evaluate(
                    "el => (el.files && el.files.length > 0) ? el.files[0].name : ''"
                )
            except PlaywrightError as exc:
                raise ApplyAgentError(
                    code="UPLOAD_FAILED",
                    safe_message=f"Failed to upload attachment to '{element.label}': {type(exc).__name__}",
                    retryable=True,
                ) from exc
            obs = self._observer.observe()
            if attached_name != expected_filename:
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
