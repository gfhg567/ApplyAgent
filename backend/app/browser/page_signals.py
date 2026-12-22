"""Read-only page semantic helpers shared by observer, review, planner and executor."""

from __future__ import annotations

import re

from backend.app.domain.models import ObservedElement, PageKind, PageObservation
from backend.app.policy.gateway import SUBMIT_TEXT_PATTERN

_SEARCH_LABEL_RE = re.compile(r"(搜索|搜职位|搜岗位|关键词|search|keyword)", re.IGNORECASE)
_SEARCH_NAME_RE = re.compile(r"(^|[_\-\s])(search|keyword|query)($|[_\-\s])", re.IGNORECASE)
_LANDING_PATH_RE = re.compile(
    r"(/index(?:\.html)?$|/home$|/search$|/jobs?$|/custom/index$)", re.IGNORECASE
)

_EXPAND_LABELS = {
    "展开",
    "展开更多",
    "展开全部",
    "查看更多",
    "查看全部",
    "显示更多",
    "加载更多",
    "更多",
    "showmore",
    "viewmore",
    "loadmore",
    "more",
}
_ADD_ENTRY_RE = re.compile(r"(添加|新增|继续添加|增加|再加一条|add(?:another|entry|education|experience|item)?)", re.IGNORECASE)
_ADD_ENTRY_EXCLUDE_RE = re.compile(
    r"(删除|移除|取消|提交|保存|清空|附件|上传|简历|remove|delete|submit|save|cancel|upload|resume)",
    re.IGNORECASE,
)

_APPLICATION_FIELD_ROLES = {
    "textbox",
    "searchbox",
    "combobox",
    "radio",
    "checkbox",
    "file_input",
    "spinbutton",
}


def is_search_like_element(el: ObservedElement) -> bool:
    """Return True for site-level search boxes (never an application field)."""
    if el.role == "searchbox":
        return True
    if (el.input_type or "").lower() == "search":
        return True
    if el.role not in ("textbox", "combobox") and el.tag not in ("input", "textarea"):
        return False
    meta = " ".join(filter(None, [el.label, el.name_attr]))
    return bool(_SEARCH_LABEL_RE.search(meta) or _SEARCH_NAME_RE.search(meta or ""))


def application_field_elements(obs: PageObservation) -> list[ObservedElement]:
    """Visible, actionable non-search form controls on the page."""
    result: list[ObservedElement] = []
    for el in obs.elements:
        if not el.visible or el.disabled or el.is_submit_like:
            continue
        if el.role in ("button", "link"):
            continue
        if is_search_like_element(el):
            continue
        if el.role in _APPLICATION_FIELD_ROLES or el.tag in ("input", "textarea", "select"):
            result.append(el)
    return result


def is_non_form_page(obs: PageObservation) -> bool:
    """True when the page is NOT an active application form (0 visible actionable form fields).

    Covers job description detail pages (`/detail.html`, `/job/...`), regional/campus portals,
    expired job notices, and redirect screens that must NEVER be marked as 'ready_for_review'.
    """
    if obs.page_kind in (
        PageKind.LOGIN,
        PageKind.CAPTCHA,
        PageKind.REVIEW_PAGE,
        PageKind.RECEIPT_PAGE,
        PageKind.APPLICATIONS_LIST,
    ):
        return False
    return len(application_field_elements(obs)) == 0


_PROVINCIAL_PORTAL_RE = re.compile(
    r"((?:北京|天津|上海|重庆|河北|山西|辽宁|吉林|黑龙江|江苏|浙江|安徽|福建|江西|山东|河南|湖北|湖南|广东|海南|四川|贵州|云南|陕西|甘肃|青海|内蒙古|广西|西藏|宁夏|新疆)省?市?(?:24365|高校|大学生)?(?:毕业生)?就业(?:服务|信息)?平台"
    r"|ahbys24365|bysjy\.com\.cn|毕业生登录|学生身份绑定|学号登录)",
    re.IGNORECASE,
)


def detect_regional_portal_hint(obs: PageObservation) -> str | None:
    """Detect provincial/university-restricted employment portals from URL, title, and visible text."""
    blob = " ".join(
        filter(
            None,
            [
                obs.origin,
                obs.url_path,
                obs.title,
                obs.page_text_excerpt,
                " ".join((el.label or "") for el in obs.elements if el.visible)[:400],
            ],
        )
    )
    match = _PROVINCIAL_PORTAL_RE.search(blob)
    if not match:
        return None
    return match.group(0).strip()


def is_landing_or_search_page(obs: PageObservation) -> bool:
    """Detect homepage/search/portal pages that must never be treated as application forms."""
    if obs.page_kind in (
        PageKind.LOGIN,
        PageKind.CAPTCHA,
        PageKind.REVIEW_PAGE,
        PageKind.RECEIPT_PAGE,
        PageKind.APPLICATIONS_LIST,
    ):
        return False
    if application_field_elements(obs):
        return False
    has_visible_search = any(
        el.visible and is_search_like_element(el) for el in obs.elements
    )
    if has_visible_search:
        return True
    path = (obs.url_path or "").strip()
    return bool(_LANDING_PATH_RE.search(path))


def _compact_label(label: str | None) -> str:
    return re.sub(r"[\s∨▼▾▸>·•]+", "", (label or "").strip()).lower()


def is_safe_expand_label(label: str | None) -> bool:
    """Safe non-submit expand/collapse trigger labels."""
    raw = (label or "").strip()
    if not raw or len(raw) > 24 or SUBMIT_TEXT_PATTERN.search(raw):
        return False
    return _compact_label(raw) in _EXPAND_LABELS


def is_safe_add_entry_label(label: str | None) -> bool:
    """Safe non-submit 'add another entry' trigger labels (never upload/remove/submit)."""
    raw = (label or "").strip()
    if not raw or len(raw) > 24 or SUBMIT_TEXT_PATTERN.search(raw):
        return False
    if _ADD_ENTRY_EXCLUDE_RE.search(raw):
        return False
    return bool(_ADD_ENTRY_RE.search(raw))


def _is_safe_form_control(el: ObservedElement) -> bool:
    return bool(el.visible and not el.disabled and not el.is_submit_like)


def find_expand_control(obs: PageObservation) -> ObservedElement | None:
    for el in obs.elements:
        if el.role not in ("button", "link") or not _is_safe_form_control(el):
            continue
        if is_safe_expand_label(el.label):
            return el
    return None


def find_all_add_entry_controls(obs: PageObservation) -> list[ObservedElement]:
    out: list[ObservedElement] = []
    for el in obs.elements:
        if el.role not in ("button", "link") or not _is_safe_form_control(el):
            continue
        if not is_safe_add_entry_label(el.label):
            continue
        out.append(el)
    return out


def find_add_entry_control(obs: PageObservation) -> ObservedElement | None:
    found = find_all_add_entry_controls(obs)
    return found[0] if found else None
