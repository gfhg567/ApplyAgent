"""Human-readable agent activity steps derived from sanitized task events."""

from __future__ import annotations

from typing import Any

from backend.app.persistence.repositories import TaskEventRecord
from backend.app.policy.redaction import RedactionGuard

STATE_LABELS_ZH: dict[str, str] = {
    "queued": "排队等待执行",
    "running": "正在自动填写",
    "waiting_human": "等待你处理",
    "paused": "已暂停",
    "review": "等待你审核确认",
    "submitting": "正在提交",
    "verifying": "提交结果待核验",
    "succeeded": "投递成功",
    "failed": "执行失败",
    "cancelled": "已取消",
}

FIELD_LABELS_ZH: dict[str, str] = {
    "full_name": "姓名",
    "gender": "性别",
    "birth_date": "出生日期",
    "id_type": "证件类型",
    "id_number": "证件号码",
    "phone": "手机号",
    "email": "邮箱",
    "wechat": "微信号",
    "emergency_contact_name": "紧急联系人",
    "emergency_contact_phone": "紧急联系电话",
    "address": "通讯地址",
    "ethnicity": "民族",
    "political_status": "政治面貌",
    "marital_status": "婚姻状况",
    "native_place": "籍贯",
    "birth_place": "出生地",
    "nationality": "国籍",
    "photo": "证件照",
    "preferred_city": "意向城市",
    "track": "求职方向",
    "subtrack": "细分岗位",
    "summary": "自我评价",
    "hobbies": "兴趣爱好",
    "offer_status": "手头 Offer 情况",
    "skills": "技能特长",
    "available_date": "可到岗时间",
    "expected_salary": "期望薪资",
    "university": "学校",
    "major": "专业",
    "degree": "最高学历",
    "academic_degree": "最高学位",
    "study_form": "学习形式",
    "start_date": "开始时间",
    "graduation_date": "毕业时间",
    "work_experience": "实习/工作经历",
    "project_experience": "项目经历",
    "award": "获奖情况",
    "family_relation": "家庭成员关系",
    "family_name": "家庭成员姓名",
    "family_employer": "家庭成员工作单位",
    "family_phone": "家庭成员电话",
    "resume_file": "简历附件",
}

_OPERATION_LABELS = {
    "navigate": "打开招聘页面",
    "fill": "填写",
    "select": "选择",
    "upload": "上传",
    "verify_field": "核对",
    "observe": "查看页面",
    "scroll": "滚动页面",
}

_CLICK_INTENT_LABELS = {
    "next_step": "下一步",
    "prev_step": "上一步",
    "open_dropdown": "下拉选项",
    "add_entry": "添加经历条目",
    "remove_entry": "删除空白条目",
    "expand_section": "展开更多",
    "save_draft": "保存草稿",
    "navigate_tab": "切换标签",
    "toggle_checkbox": "勾选同意项",
    "select_radio": "单选项",
    "review_form": "审核/预览页",
}

_REVIEW_REASON_LABELS = {
    "superseded_by_new_review": "页面内容有更新，需要重新确认",
    "expired": "确认已超时，需要重新确认",
    "requeued_for_review": "任务返回后需要重新确认",
    "digest_changed": "页面内容发生变化，需要重新确认",
}

_EVENT_LABELS = {
    "task.created": "任务已创建",
    "task.state_changed": "任务状态变更",
    "action.started": "开始执行动作",
    "action.verified": "填写内容已核对",
    "action.failed": "动作失败",
    "human.requested": "请求人工补充",
    "human.resolved": "人工请求已处理",
    "memory.updated": "已保存的信息有更新",
    "review.ready": "提交前确认清单已生成",
    "review.invalidated": "提交前确认已失效",
    "submission.intent": "提交意图已保存",
    "submission.verified": "提交结果已核验",
    "submission.unknown": "提交结果待确认",
}


def _str(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    return value if isinstance(value, str) else ""


def _field_label_from_key(action_key: str) -> str:
    raw = action_key.split(":", 1)[1] if ":" in action_key else action_key
    raw = raw.split("#", 1)[0]
    for part in reversed(raw.split(":")):
        if part in FIELD_LABELS_ZH:
            return FIELD_LABELS_ZH[part]
    if raw in FIELD_LABELS_ZH:
        return FIELD_LABELS_ZH[raw]
    # e.g. profile:edu_1:university already resolved above; fallback strips prefix
    if ":" in raw:
        raw = raw.rsplit(":", 1)[-1]
    return FIELD_LABELS_ZH.get(raw, raw)


def _describe_action(payload: dict[str, Any]) -> tuple[str, str]:
    event_status = _str(payload, "status")
    action_key = _str(payload, "action_key")
    operation = _str(payload, "operation")
    intent = event_status == "intent" or not event_status
    verified = event_status in ("verified", "ok")
    denied = event_status == "denied"
    failed = event_status in ("failed", "unknown", "denied")

    if operation == "ai_option":
        label = _str(payload, "field_label") or _field_label_from_key(action_key) or "字段"
        chosen = _str(payload, "chosen")
        reason = _str(payload, "reason")
        text = f"AI 分析选项：{label} → {chosen}" if chosen else f"AI 分析字段：{label}"
        if reason:
            text = f"{text}（{reason}）"
        return text[:160], "key"
    if operation == "ai_fill":
        label = _str(payload, "field_label") or _field_label_from_key(action_key) or "字段"
        reason = _str(payload, "reason")
        text = f"AI 智能填写：{label}"
        if reason:
            text = f"{text}（{reason}）"
        return text[:160], "key"
    if operation == "ai_question":
        label = _str(payload, "field_label") or _field_label_from_key(action_key) or "字段"
        return f"AI 正在组织追问：{label}", "key"
    if operation == "ai_audit_fix":
        label = _str(payload, "field_label") or _field_label_from_key(action_key) or "字段"
        reason = _str(payload, "reason")
        text = f"AI 复核修正：{label}" + (f"（{reason}）" if reason else "")
        return text[:160], "warn"
    if operation == "ai_audit_ok":
        count = _str(payload, "summary") or "整页已填项"
        return f"AI 全页复核通过（{count}）", "ok"
    if operation == "ai_page_analysis":
        summary = _str(payload, "summary") or _str(payload, "headline") or "已分析当前页面状态"
        tone = "warn" if payload.get("warn") else "key"
        return f"AI 页面分析：{summary}"[:160], tone
    if operation == "ai_memory":
        summary = _str(payload, "summary") or "已记住你的补充经历与偏好"
        return f"已永久记住：{summary}"[:160], "ok"
    if operation == "verify":
        summary = _str(payload, "summary") or "已打开原岗位页面供你核对投递状态"
        return summary[:160], "err" if failed else "ok"
    if operation == "navigate":
        label = "招聘页面"
        if intent:
            return "正在打开招聘页面", ""
        if verified:
            return "已打开招聘页面", "ok"
        return "打开招聘页面未成功", "err"
    if operation == "click":
        parts = action_key.split(":")
        click_intent = parts[1] if len(parts) > 1 else ""
        label = _CLICK_INTENT_LABELS.get(click_intent, "页面按钮")
        if intent:
            return f"正在点击「{label}」", ""
        if verified:
            return f"已点击「{label}」", "ok"
        return f"点击「{label}」未成功", "err"
    if operation == "observe":
        return "正在查看页面", ""
    if operation in ("fill", "select", "upload", "verify_field"):
        field_label = _field_label_from_key(action_key) or "字段"
        verb = _OPERATION_LABELS.get(operation, "操作")
        if intent:
            return f"正在{verb} {field_label}", ""
        if verified:
            return f"已{verb} {field_label}", "ok"
        if denied:
            return f"{verb} {field_label} 被安全策略拦截", "err"
        if failed:
            return f"{verb} {field_label} 未成功", "err"
        return f"{verb} {field_label}", ""
    verb = _OPERATION_LABELS.get(operation, operation or "执行操作")
    return (f"正在{verb}", "") if intent else (f"已{verb}", "ok")


def _describe_state_change(payload: dict[str, Any]) -> tuple[str, str]:
    to_state = _str(payload, "to_state")
    from_state = _str(payload, "from_state")
    if to_state == "running":
        return "开始自动查看并填写申请表单", "key"
    if to_state == "waiting_human":
        return "需要你补充信息或人工处理", "warn"
    if to_state == "review":
        return "表单已填写完成，等待你审核确认", "warn"
    if to_state == "submitting":
        return "已获得你的授权，正在提交申请", "key"
    if to_state == "verifying":
        return "提交结果待核验，不会自动重复提交", "warn"
    if to_state == "succeeded":
        return "投递成功，提交结果已核验", "ok"
    if to_state == "failed":
        return "任务执行失败", "err"
    if to_state == "cancelled":
        return "任务已取消", ""
    if to_state == "paused":
        return "任务已暂停", "warn"
    if to_state == "queued":
        return "任务已进入队列，等待执行", ""
    return f"{STATE_LABELS_ZH.get(from_state, from_state or '—')} → {STATE_LABELS_ZH.get(to_state, to_state or '—')}", ""


def describe_task_event(event: TaskEventRecord, *, redaction: RedactionGuard | None = None) -> dict[str, Any]:
    """Convert one sanitized TaskEventRecord into a chat-friendly agent step."""
    payload = event.payload or {}
    ev_type = event.type
    text = _EVENT_LABELS.get(ev_type, ev_type)
    tone = ""

    if ev_type == "task.created":
        text = "任务已创建，准备自动投递"
    elif ev_type == "task.state_changed":
        text, tone = _describe_state_change(payload)
    elif ev_type.startswith("action."):
        text, tone = _describe_action(payload)
    elif ev_type == "human.requested":
        kind = _str(payload, "kind")
        if kind == "login":
            text = "等待你本人在可见浏览器中登录网站"
        elif kind == "captcha":
            text = "等待你本人完成验证码"
        else:
            label = _str(payload, "field_label") or _field_label_from_key(_str(payload, "field_key"))
            text = f"需要你补充：{label or '信息'}"
        tone = "warn"
    elif ev_type == "human.resolved":
        label = _str(payload, "field_label") or _field_label_from_key(_str(payload, "field_key"))
        text = f"已收到你填写的信息：{label or '信息'}"
        tone = "ok"
    elif ev_type == "review.ready":
        text = "已生成提交前确认清单，等待你审核"
        tone = "ok"
    elif ev_type == "review.invalidated":
        reason = _str(payload, "reason")
        text = _REVIEW_REASON_LABELS.get(reason, "提交前确认已更新，请重新确认")
        tone = "warn"
    elif ev_type == "submission.unknown":
        text = "提交结果暂时无法确认，已进入待核验"
        tone = "warn"
    elif ev_type == "submission.verified":
        receipt = _str(payload, "receipt_id")
        text = f"提交成功，回执 {receipt}" if receipt else "提交结果已核验"
        tone = "ok"
    elif ev_type == "submission.intent":
        text = "正在提交申请"
        tone = "key"
    elif ev_type == "memory.updated":
        text = "已更新 AI 记忆"

    if redaction is not None:
        text = redaction.sanitize_text(text)
    return {
        "id": f"evt-{event.event_id}",
        "at": event.created_at,
        "event": ev_type,
        "tone": tone,
        "text": text[:240],
    }


def build_task_activity(
    task_id: str,
    *,
    store: Any,
    redaction: RedactionGuard | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Return the latest agent activity steps for a task (chronological, sanitized)."""
    try:
        events = store.list_events(task_id, limit=500)
    except Exception:
        return []
    selected = events[-limit:] if limit > 0 else events
    return [describe_task_event(ev, redaction=redaction) for ev in selected]
