"""Build a sanitized local context summary for the AI assistant chat."""

from __future__ import annotations

from typing import Any

from backend.app.policy.redaction import RedactionGuard
from backend.app.tasks.agent_activity import STATE_LABELS_ZH, build_task_activity

CONTEXT_SUMMARY_LIMIT = 12000
ACTIVITY_LIMIT = 20
UNFILLED_PREVIEW_LIMIT = 12
ACTIVE_REVIEW_STATUSES = ("pending", "approved")


def summarize_task_review(
    store: Any, task_id: str, *, active_only: bool = True
) -> dict[str, Any] | None:
    """Return sanitized review-manifest statistics and field details for a task.

    When ``active_only=True`` (default), stale ``consumed`` / ``invalid`` / ``expired``
    snapshots from earlier attempts are ignored so the model never confuses historical
    state with the live open webpage.
    """
    try:
        snapshot = store.get_latest_review(task_id)
    except Exception:
        return None
    if snapshot is None:
        return None
    if active_only and str(snapshot.status or "").lower() not in ACTIVE_REVIEW_STATUSES:
        return None
    manifest = snapshot.manifest if isinstance(snapshot.manifest, dict) else {}
    raw_fields = manifest.get("fields") if isinstance(manifest.get("fields"), list) else []
    fields: list[dict[str, Any]] = []
    for item in raw_fields:
        if not isinstance(item, dict):
            continue
        uploaded = item.get("uploaded_filename")
        fields.append(
            {
                "name": str(item.get("name") or ""),
                "label": str(item.get("label") or ""),
                "role": str(item.get("role") or ""),
                "required": bool(item.get("required")),
                "filled": bool(item.get("filled")),
                "masked_preview": str(item.get("masked_preview") or ""),
                "uploaded_filename": str(uploaded) if uploaded else None,
            }
        )
    unfilled = [field for field in fields if not field["filled"]]
    required_unfilled = [field for field in unfilled if field["required"]]
    raw_attachments = (
        manifest.get("attachments") if isinstance(manifest.get("attachments"), list) else []
    )
    attachments = [
        str(item.get("display_name") or "")[:120]
        for item in raw_attachments
        if isinstance(item, dict) and item.get("display_name")
    ]
    return {
        "review_id": snapshot.id,
        "revision": snapshot.revision,
        "status": snapshot.status,
        "digest": snapshot.digest,
        "expires_at": snapshot.expires_at,
        "url_path": str(manifest.get("url_path") or ""),
        "field_count": len(fields),
        "filled_count": len(fields) - len(unfilled),
        "unfilled_count": len(unfilled),
        "required_unfilled_count": len(required_unfilled),
        "attachment_count": len(raw_attachments),
        "fields": fields,
        "unfilled_fields": unfilled,
        "required_unfilled_fields": required_unfilled,
        "attachments": attachments,
    }


def _review_context_lines(review: dict[str, Any]) -> list[str]:
    lines = [
        f"- 审核清单: 共 {review['field_count']} 个字段，已填 {review['filled_count']}，"
        f"未填 {review['unfilled_count']}（必填未填 {review['required_unfilled_count']}），"
        f"附件 {review['attachment_count']} 个，状态 {review['status']}"
    ]
    unfilled = review.get("unfilled_fields") or []
    if unfilled:
        examples = "、".join(
            f"{field['label'] or field['name']}{'（必填）' if field['required'] else ''}"
            for field in unfilled[:UNFILLED_PREVIEW_LIMIT]
        )
        more = f" 等共 {len(unfilled)} 个" if len(unfilled) > UNFILLED_PREVIEW_LIMIT else ""
        lines.append(f"- 未填字段: {examples}{more}")
    return lines


def build_chat_context_summary(
    *,
    profile: Any,
    memory: Any,
    store: Any,
    registry: Any,
    redaction: RedactionGuard,
    vault: Any | None = None,
    task_id: str | None = None,
    site_experience: Any | None = None,
    application_lists: Any | None = None,
    worker: Any | None = None,
) -> str:
    """Return a concise, sanitized summary of live page + confirmed profile/memories/tasks."""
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
            lines.append(f"- 任务状态: {STATE_LABELS_ZH.get(task.state.value, task.state.value)} ({task.state.value})")
            if task.error_code:
                lines.append(f"- 最近错误码: {task.error_code}")
            # Live open webpage is ALWAYS the highest-authority ground truth over stale logs/history.
            live_blocks = None
            if worker is not None and callable(getattr(worker, "read_live_blocks_summary", None)):
                try:
                    live_blocks = worker.read_live_blocks_summary(task_id, max_chars=2600)
                except Exception:
                    live_blocks = None
            if live_blocks:
                lines.append("- 浏览器状态: 已打开当前投递网页（下方为实时网页真相，优先于历史聊天与旧记录）")
                sections.append(
                    "[当前实时打开的网页（最高真相源，可直接调用 page_* 工具原地修改）]\n"
                    + live_blocks
                )
            else:
                lines.append("- 浏览器状态: 当前无已打开标签页")
            pending = store.list_human_requests(task_id, status="pending")
            for req in pending[:5]:
                label = req.field_label or req.field_key
                question = str((req.question_schema or {}).get("question") or "").strip()
                suffix = f"（{question}）" if question and question != label else ""
                lines.append(f"- 待你处理: {label}{suffix}")
            review = summarize_task_review(store, task_id, active_only=True)
            if review is not None:
                lines.extend(_review_context_lines(review))
            if site_experience is not None:
                notes = ""
                try:
                    notes = site_experience.format_for_context(task.allowed_origin, limit=6)
                except Exception:
                    notes = ""
                if notes:
                    lines.append("- 站点经验（本地沉淀，仅作参考）:")
                    for note in str(notes).splitlines():
                        lines.append(f"  {note}")
            activity = build_task_activity(
                task_id, store=store, redaction=redaction, limit=ACTIVITY_LIMIT
            )
            if activity:
                lines.append("- 当前 Agent 最近动作:")
                for step in activity:
                    lines.append(f"  · {step['text']}")
            sections.insert(0, "\n".join(lines))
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
            for item in fields[:100]:
                lines.append(
                    f"- {item.get('entity_key')}.{item.get('field_key')}: {item.get('masked_value')}"
                )
            sections.append("\n".join(lines))
        from backend.app.agent.form_blocks import format_stage_linked_hints

        stage_hints = format_stage_linked_hints(profile, redaction=redaction)
        if stage_hints:
            sections.append(
                "[教育阶段与成果关联（硕士/本科对应奖项与成果）]\n"
                + "\n".join(f"- {hint}" for hint in stage_hints)
            )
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
        tasks = store.list_tasks(limit=10)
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

    if application_lists is not None:
        try:
            summaries = application_lists.list_summaries(limit=8)
            lines = []
            for item in summaries:
                lines.append(
                    f"- {item.get('name') or '投递清单'}（{item.get('status')}）："
                    f"共 {item.get('total_count', 0)} 条，成功 {item.get('succeeded_count', 0)}，"
                    f"进行中 {item.get('active_count', 0)}，待人工 {item.get('waiting_count', 0)}，"
                    f"失败 {item.get('failed_count', 0)}"
                )
            if lines:
                sections.append("[投递清单]\n" + "\n".join(lines))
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
    return redaction.sanitize_text("\n\n".join(sections))[:CONTEXT_SUMMARY_LIMIT]
