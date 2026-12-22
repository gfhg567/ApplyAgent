"""Deterministic task control commands recognized in task-scoped chat.

User utterances such as "暂停" / "继续" / "查看进度" are matched conservatively
(plain questions like "为什么暂停了？" must fall through to normal AI chat) and
executed through the existing worker control plane only. No model, no browser
interaction, no memory/profile writes and never any submit/approve action.
"""

from __future__ import annotations

import re
from typing import Any

from backend.app.domain.exceptions import ApplyAgentError
from backend.app.domain.state_machine import TaskState
from backend.app.tasks.agent_activity import STATE_LABELS_ZH, build_task_activity

NO_TASK_MESSAGE = "请先在右侧选择或打开一个投递任务，再对我说暂停/继续/查看进度。"
SUBMIT_GUARD_MESSAGE = (
    "最终提交需要你本人在「人工介入与审核」页面核对确认清单后授权，助手不会自动提交。"
)

_PUNCT_RE = re.compile(r"[\s，。！!、,.~～…：:；;“”\"'‘’()（）【】\[\]<>《》]+")

_PREFIX = r"(?:(?:请|麻烦)(?:你)?(?:帮我|帮忙)?|帮我|帮忙|给我)?"
_OBJECT = r"(?:把)?(?:当前|这个|该)?(?:投递)?(?:任务)?"
_SUFFIX = r"(?:(?:一下|下|任务|吧|啊|呀|哦|呗|一次|执行|填写|运行|掉)){0,2}"

_PAUSE_RE = re.compile(rf"^{_PREFIX}{_OBJECT}(?:先)?暂停{_SUFFIX}$")
_RESUME_RE = re.compile(
    rf"^{_PREFIX}{_OBJECT}(?:先)?(?:继续|恢复|接着|继续执行|继续填写|继续运行){_SUFFIX}$"
)
_CANCEL_RE = re.compile(
    rf"^{_PREFIX}{_OBJECT}(?:先)?(?:取消|停止|停掉|不投了|别投了|不要投了|不投|放弃){_SUFFIX}$"
)
_RETRY_RE = re.compile(
    rf"^{_PREFIX}{_OBJECT}(?:先)?(?:重试|重新执行|重新运行|重跑|再试一次|再试一下|再试){_SUFFIX}$"
)

_SUBMIT_PATTERNS = (
    "帮我提交",
    "自动提交",
    "帮我点提交",
    "直接提交",
    "替我提交",
    "点击提交",
    "提交吧",
    "提交申请",
    "提交掉",
    "马上提交",
    "立即提交",
    "帮忙提交",
    "给我提交",
    "帮我确认提交",
)

_STATUS_EXACT = {
    "进度",
    "状态",
    "查看进度",
    "看进度",
    "看下进度",
    "查看状态",
    "看看进度",
    "看看状态",
    "当前状态",
    "现在状态",
    "任务状态",
    "目前状态",
    "现在进度",
    "当前进度",
    "任务进度",
    "查看进展",
    "进展",
    "在干嘛",
    "现在在干嘛",
    "在干什么",
    "在做什么",
    "现在在干什么",
    "现在在做什么",
    "到哪了",
    "到哪一步了",
    "到哪一步",
    "现在到哪一步了",
    "填到哪了",
    "现在填到哪了",
    "做到哪了",
    "完成了吗",
    "怎么样了",
    "现在怎么样了",
    "任务怎么样了",
}

_STATUS_CONTAINS = (
    "查看进度",
    "看进度",
    "看下进度",
    "看看进度",
    "看下状态",
    "查看状态",
    "看看状态",
    "现在填到哪",
    "填到哪了",
    "到哪了",
    "做到哪",
    "现在在干",
    "在干嘛",
    "在干什么",
    "在做什么",
    "当前状态",
    "现在状态",
    "目前状态",
    "任务状态",
    "什么状态",
    "进度怎么样",
    "进展如何",
    "目前进度",
    "完成了吗",
    "怎么样了",
    "任务怎么样",
    "现在怎么样",
)

_ACTION_QUESTION_MARKERS = (
    "为什么",
    "为啥",
    "怎么",
    "如何",
    "是否",
    "能不能",
    "可不可以",
    "可以吗",
    "要不要",
    "会不会",
    "是不是",
    "什么意思",
    "怎么办",
    "什么原因",
    "哪里",
    "哪个",
    "多久",
    "吗",
    "呢",
)
_STATUS_QUESTION_MARKERS = (
    "为什么",
    "为啥",
    "如何",
    "是否",
    "能不能",
    "可不可以",
    "可以吗",
    "要不要",
    "会不会",
    "是不是",
    "什么意思",
    "什么原因",
    "多久",
)
_STATUS_HOW_GUARD_RE = re.compile(r"怎么(?!样)")


def compact_text(text: str) -> str:
    """Normalize Chinese/English punctuation and whitespace for command matching."""
    return _PUNCT_RE.sub("", (text or "").strip())


def detect_task_command(content: str) -> str | None:
    """Return a deterministic command key, or None when the text is not a clear command."""
    compact = compact_text(content)
    if not compact:
        return None

    # --- Submit guard (explicit submit requests are always refused, never executed) ---
    if compact in ("提交", "提交吧", "帮我提交", "直接提交", "自动提交"):
        return "blocked_submit"
    if any(pattern in compact for pattern in _SUBMIT_PATTERNS):
        if not _is_question_like(compact, _ACTION_QUESTION_MARKERS):
            return "blocked_submit"

    # --- Status (question phrasing is expected and allowed here) ---
    status_text = compact.rstrip("？?")
    if status_text in _STATUS_EXACT:
        return "status"
    if any(pattern in status_text for pattern in _STATUS_CONTAINS):
        if not any(
            marker in status_text for marker in _STATUS_QUESTION_MARKERS
        ) and not _STATUS_HOW_GUARD_RE.search(status_text):
            return "status"

    # --- Action commands: conservative, whole-utterance match only ---
    if _is_question_like(compact, _ACTION_QUESTION_MARKERS):
        return None
    if len(compact) > 24:
        return None
    if _PAUSE_RE.match(compact):
        return "pause"
    if _RESUME_RE.match(compact):
        return "resume"
    if _CANCEL_RE.match(compact):
        return "cancel"
    if _RETRY_RE.match(compact):
        return "retry"
    return None


def _is_question_like(compact: str, markers: tuple[str, ...]) -> bool:
    if "?" in compact or "？" in compact:
        return True
    return any(marker in compact for marker in markers)


def _state_label(state: Any) -> str:
    value = getattr(state, "value", str(state))
    return STATE_LABELS_ZH.get(value, value)


def _pending_questions(store: Any, task_id: str) -> list[str]:
    try:
        pending = store.list_human_requests(task_id, status="pending")
    except Exception:
        return []
    items: list[str] = []
    for req in pending:
        schema = req.question_schema or {}
        question = str(schema.get("question") or "").strip()
        label = str(req.field_label or req.field_key or "").strip()
        if req.kind == "login":
            label = label or "登录"
        elif req.kind == "captcha":
            label = label or "验证码"
        if question and label and question != label:
            items.append(f"{label}（{question}）")
        else:
            items.append(question or label or "待处理事项")
    return items


def _result(
    command: str,
    *,
    ok: bool,
    message: str,
    task_id: str | None,
    state: str | None,
    revision: int | None,
    matched: bool = True,
    blocked: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "matched": matched,
        "ok": ok,
        "command": command,
        "message": message,
        "task_id": task_id,
        "state": state,
        "revision": revision,
    }
    if blocked:
        payload["blocked"] = True
    return payload


def _friendly_error(exc: ApplyAgentError, command: str) -> str:
    raw = (getattr(exc, "safe_message", "") or str(exc) or "").strip()
    code = getattr(exc, "code", "")
    if command == "retry" and "submission" in raw.lower():
        return "任务已有提交记录，为避免重复投递不能自动重试，请到「人工介入与审核」页面查看。"
    if raw and re.search(r"[\u4e00-\u9fff]", raw):
        return raw
    mapping = {
        "WORKER_UNAVAILABLE": "后台任务服务还没有启动，请稍候再试。",
        "VERSION_CONFLICT": "任务状态刚刚有更新，请再说一次试试。",
        "STATE_CONFLICT": "当前任务状态不支持这个操作。",
        "RESOURCE_NOT_FOUND": "找不到对应的投递任务，请重新选择任务后再试。",
    }
    return mapping.get(code, "操作没有成功，请稍后再试。")


def _pause_message_for_state(task: Any, pending: list[str]) -> str:
    state = task.state
    if state == TaskState.QUEUED:
        return "任务还在排队等待执行，目前不需要暂停；需要的话可以对我说“取消”。"
    if state == TaskState.PAUSED:
        return "任务已经暂停了，可以对我说“继续”恢复执行。"
    if state == TaskState.WAITING_HUMAN:
        detail = "、".join(pending) if pending else "待你处理的事项"
        return f"任务当前在等待你处理：{detail}，不需要暂停，请先在右侧卡片处理。"
    if state == TaskState.REVIEW:
        return "任务已填写完成，正在等待你审核确认，不需要暂停。"
    if state == TaskState.SUBMITTING:
        return "任务正在提交，无法暂停。"
    if state == TaskState.VERIFYING:
        return "任务正在核验提交结果，无法暂停。"
    if state == TaskState.SUCCEEDED:
        return "任务已经投递成功，无需暂停。"
    if state == TaskState.CANCELLED:
        return "任务已经取消，无需暂停。"
    if state == TaskState.FAILED:
        return "任务已经失败，无需暂停；可以对我说“重试”重新执行。"
    return f"当前任务状态是「{_state_label(state)}」，暂时不能暂停。"


def _resume_message_for_state(task: Any, pending: list[str]) -> tuple[str, bool]:
    state = task.state
    if state == TaskState.WAITING_HUMAN:
        detail = "、".join(pending) if pending else "待你处理的事项"
        return f"当前正在等待你处理：{detail}，请先在右侧卡片处理后再继续。", False
    if state == TaskState.QUEUED:
        return "任务已经在排队等待执行了，请稍候，不需要重复操作。", True
    if state == TaskState.RUNNING:
        return "任务正在自动填写中，不需要继续操作。", True
    if state == TaskState.REVIEW:
        return "任务已填写完成，正在等待你审核确认，请到「人工介入与审核」页面核对后决定是否提交。", False
    if state == TaskState.FAILED:
        return "任务当前是失败状态，可以对我说“重试”重新执行。", False
    if state == TaskState.SUCCEEDED:
        return "任务已经投递成功，无需继续。", False
    if state == TaskState.CANCELLED:
        return "任务已经取消，无法继续；如需重新投递请新建任务。", False
    if state == TaskState.SUBMITTING:
        return "任务正在提交，请稍候。", False
    if state == TaskState.VERIFYING:
        return "任务正在核验提交结果，请稍候。", False
    return f"当前任务状态是「{_state_label(state)}」，暂时不能继续。", False


def _status_message(task: Any, pending: list[str], steps: list[dict[str, Any]]) -> str:
    lines = [f"当前状态：{_state_label(task.state)}。"]
    if task.state == TaskState.VERIFYING:
        lines.append(
            "说明：之前已点击过一次提交，为防重复投递系统暂停在待核验。"
            "请在左侧「待我处理」点「打开原岗位网页核对」看官网状态，确认后直接点「我已确认投递成功」或「未投递，直接重新填表」；"
            "也可以直接在这里回复我「我确认已投递成功」或「确认未投递，帮我重新填表」。"
        )
    if pending:
        lines.append("待你处理：" + "；".join(pending) + "。")
    if steps:
        lines.append("最近进展：")
        for step in steps:
            text = str(step.get("text") or "").strip()
            if text:
                lines.append(f"- {text}")
    else:
        lines.append("暂时还没有执行记录。")
    return "\n".join(lines)


def execute_task_command(
    command: str,
    *,
    store: Any,
    worker: Any,
    redaction: Any | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Execute one recognized command against fresh task state. Never raises ApplyAgentError."""
    if command == "blocked_submit":
        state: str | None = None
        revision: int | None = None
        if task_id:
            try:
                task = store.get_task(task_id)
            except Exception:
                task = None
            if task is not None:
                state = task.state.value
                revision = task.revision
        message = SUBMIT_GUARD_MESSAGE
        if redaction is not None:
            message = redaction.sanitize_text(message)
        return _result(
            command,
            ok=False,
            message=message,
            task_id=task_id,
            state=state,
            revision=revision,
            blocked=True,
        )

    if not task_id:
        message = NO_TASK_MESSAGE
        if redaction is not None:
            message = redaction.sanitize_text(message)
        return _result(
            command,
            ok=False,
            message=message,
            task_id=None,
            state=None,
            revision=None,
        )

    try:
        task = store.get_task(task_id)
    except ApplyAgentError as exc:
        message = _friendly_error(exc, command)
        if redaction is not None:
            message = redaction.sanitize_text(message)
        return _result(
            command,
            ok=False,
            message=message,
            task_id=task_id,
            state=None,
            revision=None,
        )

    pending = _pending_questions(store, task_id)

    def _finish(
        ok: bool,
        message: str,
        *,
        current: Any | None = None,
        blocked: bool = False,
    ) -> dict[str, Any]:
        final_task = current if current is not None else task
        text = message
        if redaction is not None:
            text = redaction.sanitize_text(text)
        return _result(
            command,
            ok=ok,
            message=text,
            task_id=task_id,
            state=final_task.state.value,
            revision=final_task.revision,
            blocked=blocked,
        )

    if command == "status":
        steps = build_task_activity(
            task_id, store=store, redaction=redaction, limit=5
        )
        return _finish(True, _status_message(task, pending, steps))

    if command == "pause":
        if task.state != TaskState.RUNNING:
            return _finish(False, _pause_message_for_state(task, pending))
        try:
            updated = worker.request_pause(task_id, expected_revision=task.revision)
        except ApplyAgentError as exc:
            return _finish(False, _friendly_error(exc, command))
        current = updated if updated is not None else store.get_task(task_id)
        return _finish(
            True,
            "已请求暂停任务，当前正在执行的动作完成后会停下来。",
            current=current,
        )

    if command == "resume":
        if task.state == TaskState.PAUSED:
            try:
                updated = worker.request_resume(task_id, expected_revision=task.revision)
            except ApplyAgentError as exc:
                return _finish(False, _friendly_error(exc, command))
            current = updated if updated is not None else store.get_task(task_id)
            if getattr(worker, "is_running", False):
                try:
                    started = worker.request_start(
                        task_id, expected_revision=current.revision
                    )
                    if started is not None:
                        current = started
                except ApplyAgentError:
                    current = store.get_task(task_id)
            message = (
                "已恢复任务，正在继续执行。"
                if current.state == TaskState.RUNNING
                else "已恢复任务，已重新排队，稍后会继续执行。"
            )
            return _finish(True, message, current=current)
        message, ok = _resume_message_for_state(task, pending)
        return _finish(ok, message)

    if command == "cancel":
        if task.state == TaskState.CANCELLED:
            return _finish(True, "任务已经处于取消状态，无需重复操作。")
        if task.state == TaskState.SUCCEEDED:
            return _finish(False, "任务已经投递成功，无法取消。")
        if task.state in (TaskState.SUBMITTING, TaskState.VERIFYING):
            return _finish(False, "任务正在提交或核验结果，无法取消。")
        try:
            updated = worker.request_cancel(task_id, expected_revision=task.revision)
        except ApplyAgentError as exc:
            return _finish(False, _friendly_error(exc, command))
        current = updated if updated is not None else store.get_task(task_id)
        if current.state == TaskState.CANCELLED:
            return _finish(True, "已取消该投递任务。", current=current)
        return _finish(
            True,
            "已请求取消任务，当前动作完成后会停止。",
            current=current,
        )

    if command == "retry":
        if task.state != TaskState.FAILED:
            if task.state == TaskState.SUCCEEDED:
                return _finish(False, "任务已经投递成功，无需重试。")
            if task.state == TaskState.CANCELLED:
                return _finish(False, "任务已经取消，无法重试；如需重新投递请新建任务。")
            if task.state in (TaskState.SUBMITTING, TaskState.VERIFYING):
                return _finish(False, "任务正在提交或核验结果，暂时不能重试。")
            if task.state == TaskState.RUNNING:
                return _finish(False, "任务正在自动填写中，只有执行失败后才能重试。")
            return _finish(
                False,
                f"当前任务状态是「{_state_label(task.state)}」，只有执行失败的任务才需要重试。",
            )
        try:
            updated = worker.request_retry(task_id, expected_revision=task.revision)
        except ApplyAgentError as exc:
            return _finish(False, _friendly_error(exc, command))
        current = updated if updated is not None else store.get_task(task_id)
        return _finish(
            True,
            "任务已重新排队，稍后会再次执行。",
            current=current,
        )

    return _result(
        command,
        ok=False,
        message="暂不支持这个任务操作。",
        task_id=task_id,
        state=task.state.value,
        revision=task.revision,
        matched=False,
    )
