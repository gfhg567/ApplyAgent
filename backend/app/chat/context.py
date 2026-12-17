"""Build a sanitized local context summary for the AI assistant chat."""

from __future__ import annotations

from typing import Any

from backend.app.policy.redaction import RedactionGuard
from backend.app.tasks.agent_activity import STATE_LABELS_ZH, build_task_activity


def build_chat_context_summary(
    *,
    profile: Any,
    memory: Any,
    store: Any,
    registry: Any,
    redaction: RedactionGuard,
    vault: Any | None = None,
    task_id: str | None = None,
) -> str:
    """Return a concise, sanitized summary of confirmed profile/memories/tasks for chat."""
    sections: list[str] = []

    if task_id:
        try:
            task = store.get_task(task_id)
            job = None
            try:
                job = registry.get_job(task.job_ref)
            except Exception:
                job = None
            lines = ["[当前投递任务]"]
            if job is not None:
                lines.append(f"- 公司 / 岗位: {job.company_name} / {job.title}")
            lines.append(f"- 任务状态: {STATE_LABELS_ZH.get(task.state.value, task.state.value)}")
            if task.error_code:
                lines.append(f"- 最近错误码: {task.error_code}")
            pending = store.list_human_requests(task_id, status="pending")
            for req in pending[:5]:
                label = req.field_label or req.field_key
                question = str((req.question_schema or {}).get("question") or "").strip()
                suffix = f"（{question}）" if question and question != label else ""
                lines.append(f"- 待你处理: {label}{suffix}")
            activity = build_task_activity(task_id, store=store, redaction=redaction, limit=16)
            if activity:
                lines.append("- 当前 Agent 最近动作:")
                for step in activity:
                    lines.append(f"  · {step['text']}")
            sections.append("\n".join(lines))
        except Exception:
            pass

    try:
        fields = [
            item
            for item in profile.list_fields()
            if item.get("current_revision_id")
            and item.get("status") == "confirmed"
            and item.get("masked_value") is not None
        ]
        fields.sort(key=lambda item: (str(item.get("entity_key")), str(item.get("field_key"))))
        if fields:
            lines = ["[已确认个人资料（私密/机密已掩码）]"]
            for item in fields[:80]:
                lines.append(
                    f"- {item.get('entity_key')}.{item.get('field_key')}: {item.get('masked_value')}"
                )
            sections.append("\n".join(lines))
    except Exception:
        pass

    try:
        entries = memory.list_memories(status="confirmed", limit=50)
        lines = []
        for entry in entries:
            sensitivity = getattr(entry.sensitivity, "value", str(entry.sensitivity))
            if sensitivity in ("private", "secret") or entry.value_vault_ref:
                value = "[SENSITIVE_MASKED]"
            else:
                value = redaction.sanitize_text(entry.value_plain or "")
            lines.append(f"- {entry.mem_key} ({entry.scope_type}): {value[:160]}")
        if lines:
            sections.append("[已确认 AI 记忆（私密/机密已掩码）]\n" + "\n".join(lines))
    except Exception:
        pass

    try:
        tasks = store.list_tasks(limit=8)
        lines = []
        for task in tasks:
            company = ""
            title = ""
            try:
                job = registry.get_job(task.job_ref)
                company = job.company_name
                title = job.title
            except Exception:
                pass
            err = f" 错误={task.error_code}" if task.error_code else ""
            label = " ".join(part for part in (company, title) if part).strip() or task.job_ref
            lines.append(f"- {task.id}: {label} 状态={task.state.value}{err}")
        if lines:
            sections.append("[最近投递任务]\n" + "\n".join(lines))
    except Exception:
        pass

    if vault is not None:
        try:
            attachments = vault.list_attachments()
            lines = [
                f"- {att.display_name} ({att.mime})" for att in attachments[:20]
            ]
            if lines:
                sections.append("[本地附件清单]\n" + "\n".join(lines))
        except Exception:
            pass

    if not sections:
        sections.append("[本地资料摘要] 暂无已确认资料、AI 记忆或任务记录。")
    return redaction.sanitize_text("\n\n".join(sections))[:6000]
