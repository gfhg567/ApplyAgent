"""Deterministic task control commands in task-scoped chat (no model required)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.chat.commands import detect_task_command, execute_task_command
from backend.app.config import AppConfig
from backend.app.domain.exceptions import ApplyAgentError
from backend.app.domain.state_machine import TaskState
from backend.app.vault.keyring_store import InMemoryKeyringStore


class _FakeChatProvider:
    provider_name = "fake:cloud-chat"

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[dict[str, str]]]] = []

    def chat_completion(
        self, *, system_prompt: str, messages: list[dict[str, str]], max_tokens: int = 1200
    ) -> str:
        self.calls.append((system_prompt, [dict(m) for m in messages]))
        return f"建议回复：已收到 {len(messages)} 条消息"


def _make_runtime(tmp_path: Path) -> AppRuntime:
    return AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )


def _create_task(runtime: AppRuntime, *, key: str = "chat-cmd-1"):
    imp = runtime.registry.import_job(
        company_name="星海科技",
        title="后端工程师",
        apply_url="https://careers.example.com/apply/1",
    )
    return runtime.store.create_task(
        job_ref=imp.job.id,
        profile_fixture_ref="live:default",
        apply_url_ref="url:chat-cmd",
        allowed_origin="https://careers.example.com:443",
        form_type="standard",
        application_key=key,
    )


def _move(runtime: AppRuntime, task_id: str, *states: TaskState):
    task = runtime.store.get_task(task_id)
    for state in states:
        task = runtime.store.transition_state(
            task_id, expected_revision=task.revision, target_state=state
        )
    return task


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("暂停", "pause"),
        ("暂停一下", "pause"),
        ("帮我暂停任务", "pause"),
        ("请暂停任务", "pause"),
        ("把当前任务暂停一下", "pause"),
        ("暂停任务吧", "pause"),
        ("继续", "resume"),
        ("继续一下", "resume"),
        ("恢复", "resume"),
        ("帮我继续任务", "resume"),
        ("恢复任务", "resume"),
        ("继续填写", "resume"),
        ("取消", "cancel"),
        ("取消任务", "cancel"),
        ("停止", "cancel"),
        ("帮我停止任务", "cancel"),
        ("不投了", "cancel"),
        ("别投了", "cancel"),
        ("取消吧", "cancel"),
        ("重试", "retry"),
        ("重试一下", "retry"),
        ("重新执行", "retry"),
        ("再试一次", "retry"),
        ("帮我重新执行任务", "retry"),
        ("进度", "status"),
        ("查看进度", "status"),
        ("当前状态", "status"),
        ("现在在干嘛", "status"),
        ("到哪一步了", "status"),
        ("到哪一步了？", "status"),
        ("现在填到哪了", "status"),
        ("进度怎么样？", "status"),
        ("完成了吗？", "status"),
        ("帮我提交", "blocked_submit"),
        ("自动提交", "blocked_submit"),
        ("帮我点提交", "blocked_submit"),
        ("直接提交吧", "blocked_submit"),
        ("提交", "blocked_submit"),
    ],
)
def test_detect_task_command_matches_clear_commands(content: str, expected: str) -> None:
    assert detect_task_command(content) == expected


@pytest.mark.parametrize(
    "content",
    [
        "为什么暂停了？",
        "暂停后怎么继续？",
        "暂停可以吗",
        "为什么不能自动提交？",
        "怎么取消任务",
        "如何恢复任务",
        "取消后还能恢复吗？",
        "我要不要继续等等",
        "任务暂停了怎么办",
        "我的进度为什么这么慢？",
        "我的申请到哪一步了？",
        "现在进行到哪一步了？",
        "帮我写一段自我介绍",
        "你好",
        "",
    ],
)
def test_detect_task_command_does_not_misread_questions(content: str) -> None:
    assert detect_task_command(content) is None


def test_execute_task_command_without_task_context_guides_user() -> None:
    class _Store:
        def get_task(self, task_id: str):  # pragma: no cover - must not be called
            raise AssertionError("store must not be queried without task_id")

    class _Worker:
        def __getattr__(self, name: str):  # pragma: no cover - must not be called
            raise AssertionError(f"worker.{name} must not be called without task_id")

    result = execute_task_command("pause", store=_Store(), worker=_Worker(), task_id=None)
    assert result["matched"] is True
    assert result["ok"] is False
    assert result["command"] == "pause"
    assert result["task_id"] is None
    assert result["state"] is None
    assert result["revision"] is None
    assert "请先在右侧选择或打开一个投递任务" in result["message"]


def test_execute_task_command_surfaces_chinese_safe_message_and_hides_english_errors(
    tmp_path: Path,
) -> None:
    runtime = _make_runtime(tmp_path)
    task = _create_task(runtime)
    _move(runtime, task.id, TaskState.RUNNING)

    def _english_error(task_id: str, *, expected_revision: int):
        raise ApplyAgentError(code="STATE_CONFLICT", safe_message="Cannot pause task in state")

    runtime.worker.request_pause = _english_error  # type: ignore[method-assign]
    result = execute_task_command(
        "pause",
        store=runtime.store,
        worker=runtime.worker,
        redaction=runtime.redaction,
        task_id=task.id,
    )
    assert result["ok"] is False
    assert "Cannot" not in result["message"]
    assert "STATE_CONFLICT" not in result["message"]

    def _chinese_error(task_id: str, *, expected_revision: int):
        raise ApplyAgentError(code="STATE_CONFLICT", safe_message="后台任务服务暂时不可用，请稍后再试。")

    runtime.worker.request_pause = _chinese_error  # type: ignore[method-assign]
    result = execute_task_command(
        "pause",
        store=runtime.store,
        worker=runtime.worker,
        redaction=runtime.redaction,
        task_id=task.id,
    )
    assert result["ok"] is False
    assert result["message"] == "后台任务服务暂时不可用，请稍后再试。"


def test_chat_commands_work_without_model_and_persist_in_task_conversation(
    tmp_path: Path,
) -> None:
    runtime = _make_runtime(tmp_path)
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    task = _create_task(runtime)
    act_started = runtime.store.record_action_intent(
        task_id=task.id,
        action_key="fill:full_name",
        operation="fill",
        observation_id="obs_1",
        page_fingerprint="fp",
    )
    runtime.store.record_action_outcome(
        act_started.id, status="verified", evidence={"code": "FIELD_VERIFIED"}
    )
    runtime.store.create_or_get_human_request(
        task_id=task.id,
        request_key="missing_field:available_date",
        kind="missing_field",
        field_key="available_date",
        field_label="可到岗时间",
        required=True,
        question_schema={"question": "你什么时候可以到岗？"},
    )
    memory_before = runtime.memory.list_memories(limit=50)

    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        # Status works with no model configured, including pending question and activity steps.
        status_resp = client.post(
            "/api/v1/chat/messages",
            headers=headers,
            json={"content": "现在填到哪了？", "task_id": task.id},
        )
        assert status_resp.status_code == 200, status_resp.text
        body = status_resp.json()
        assert body["provider_name"] == "command"
        result = body["command_result"]
        assert result["command"] == "status"
        assert result["ok"] is True
        assert result["task_id"] == task.id
        assert result["state"] == "queued"
        assert result["revision"] == task.revision
        assert "排队等待执行" in result["message"]
        assert "可到岗时间" in result["message"]
        assert "你什么时候可以到岗？" in result["message"]
        assert "已填写 姓名" in result["message"]
        conv = body["conversation"]
        assert conv["task_id"] == task.id
        assert "星海科技" in conv["title"]
        assert [m["role"] for m in [body["user_message"], body["assistant_message"]]] == [
            "user",
            "assistant",
        ]

        # Pause on a queued task -> friendly explanation, state unchanged, same conversation.
        pause_resp = client.post(
            "/api/v1/chat/messages",
            headers=headers,
            json={"content": "暂停", "conversation_id": conv["id"]},
        )
        assert pause_resp.status_code == 200, pause_resp.text
        pause_body = pause_resp.json()
        assert pause_body["conversation"]["id"] == conv["id"]
        assert pause_body["conversation"]["message_count"] == 4
        pause_result = pause_body["command_result"]
        assert pause_result["command"] == "pause"
        assert pause_result["ok"] is False
        assert pause_result["state"] == "queued"
        assert "排队" in pause_result["message"]
        assert "暂停" in pause_result["message"]

        # Cancel queued task -> cancelled through worker control plane.
        cancel_resp = client.post(
            "/api/v1/chat/messages",
            headers=headers,
            json={"content": "不投了", "conversation_id": conv["id"]},
        )
        assert cancel_resp.status_code == 200, cancel_resp.text
        cancel_result = cancel_resp.json()["command_result"]
        assert cancel_result["command"] == "cancel"
        assert cancel_result["ok"] is True
        assert cancel_result["state"] == "cancelled"
        assert cancel_result["revision"] > task.revision
        assert runtime.store.get_task(task.id).state == TaskState.CANCELLED

        # Non-command text still requires a configured model, and does not add messages.
        before_count = runtime.store.get_task(task.id).revision
        not_ready = client.post(
            "/api/v1/chat/messages",
            headers=headers,
            json={"content": "为什么暂停了？", "task_id": task.id},
        )
        assert not_ready.status_code == 400
        assert not_ready.json()["error"]["code"] == "MODEL_NOT_CONFIGURED"
        assert runtime.store.get_task(task.id).revision == before_count

        detail = client.get(f"/api/v1/tasks/{task.id}/chat", headers=headers)
        assert detail.status_code == 200
        msgs = detail.json()["messages"]
        assert [m["role"] for m in msgs] == [
            "user",
            "assistant",
            "user",
            "assistant",
            "user",
            "assistant",
        ]
        assert "已取消该投递任务" in msgs[-1]["content"]

    assert runtime.memory.list_memories(limit=50) == memory_before


def test_chat_commands_pause_resume_and_retry_state_flows(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    task = _create_task(runtime)

    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        running = _move(runtime, task.id, TaskState.RUNNING)
        # Pause running task -> control request recorded.
        paused_req = client.post(
            "/api/v1/chat/messages",
            headers=headers,
            json={"content": "帮我暂停任务", "task_id": task.id},
        )
        assert paused_req.status_code == 200, paused_req.text
        pause_result = paused_req.json()["command_result"]
        assert pause_result["ok"] is True
        assert pause_result["state"] == "running"
        assert pause_result["revision"] == running.revision + 1
        fresh = runtime.store.get_task(task.id)
        assert fresh.control_request == "pause"

        # Simulate worker reaching the pause boundary, then say "继续".
        store_paused = runtime.store.transition_state(
            task.id, expected_revision=fresh.revision, target_state=TaskState.PAUSED
        )
        resume_resp = client.post(
            "/api/v1/chat/messages",
            headers=headers,
            json={"content": "继续", "conversation_id": paused_req.json()["conversation"]["id"]},
        )
        assert resume_resp.status_code == 200, resume_resp.text
        resume_result = resume_resp.json()["command_result"]
        assert resume_result["command"] == "resume"
        assert resume_result["ok"] is True
        assert resume_result["state"] == "running"
        assert resume_result["revision"] == store_paused.revision + 2
        assert runtime.store.get_task(task.id).state in (
            TaskState.RUNNING,
            TaskState.FAILED,
        )

        # Failed task -> retry re-queues it.
        failed_task = _create_task(runtime, key="chat-cmd-failed")
        failed = _move(runtime, failed_task.id, TaskState.RUNNING, TaskState.FAILED)
        retry_resp = client.post(
            "/api/v1/chat/messages",
            headers=headers,
            json={"content": "再试一次", "task_id": failed_task.id},
        )
        assert retry_resp.status_code == 200, retry_resp.text
        retry_result = retry_resp.json()["command_result"]
        assert retry_result["command"] == "retry"
        assert retry_result["ok"] is True
        assert retry_result["state"] == "queued"
        assert retry_result["revision"] == failed.revision + 1

        # Retry on a non-failed task is explained, never executed.
        queued_retry = client.post(
            "/api/v1/chat/messages",
            headers=headers,
            json={"content": "重试", "task_id": failed_task.id},
        )
        assert queued_retry.status_code == 200
        assert queued_retry.json()["command_result"]["ok"] is False
        assert "只有执行失败的任务" in queued_retry.json()["command_result"]["message"]


def test_chat_resume_waiting_human_explains_pending_question(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    task = _create_task(runtime)
    _move(runtime, task.id, TaskState.RUNNING, TaskState.WAITING_HUMAN)
    runtime.store.create_or_get_human_request(
        task_id=task.id,
        request_key="missing_field:available_date",
        kind="missing_field",
        field_key="available_date",
        field_label="可到岗时间",
        required=True,
    )
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        resp = client.post(
            "/api/v1/chat/messages",
            headers=headers,
            json={"content": "继续", "task_id": task.id},
        )
        assert resp.status_code == 200, resp.text
        result = resp.json()["command_result"]
        assert result["command"] == "resume"
        assert result["ok"] is False
        assert result["state"] == "waiting_human"
        assert "当前正在等待你处理" in result["message"]
        assert "可到岗时间" in result["message"]
        assert "右侧卡片" in result["message"]
        assert runtime.store.get_task(task.id).state == TaskState.WAITING_HUMAN


def test_chat_submit_guard_blocks_and_never_calls_submit_or_changes_state(
    tmp_path: Path,
) -> None:
    runtime = _make_runtime(tmp_path)
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    task = _create_task(runtime)
    _move(runtime, task.id, TaskState.RUNNING, TaskState.REVIEW)
    before = runtime.store.get_task(task.id)

    def _forbidden(*args, **kwargs):
        raise AssertionError("submit/approve must never be called from chat commands")

    runtime.worker.request_approve_and_submit = _forbidden  # type: ignore[method-assign]
    runtime.worker.request_start = _forbidden  # type: ignore[method-assign]

    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        for phrase in ("帮我提交", "自动提交", "帮我点提交", "直接提交吧"):
            resp = client.post(
                "/api/v1/chat/messages",
                headers=headers,
                json={"content": phrase, "task_id": task.id},
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            result = body["command_result"]
            assert result["command"] == "blocked_submit"
            assert result["ok"] is False
            assert result["blocked"] is True
            assert "最终提交需要你本人在「人工介入与审核」页面核对确认清单后授权" in result["message"]
            assert "助手不会自动提交" in result["message"]
            assert result["state"] == "review"

    after = runtime.store.get_task(task.id)
    assert after.state == before.state
    assert after.revision == before.revision
    assert runtime.store.list_submission_attempts(task.id) == []


def test_chat_command_without_task_id_returns_guidance_and_no_model_needed(
    tmp_path: Path,
) -> None:
    runtime = _make_runtime(tmp_path)
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        resp = client.post(
            "/api/v1/chat/messages", headers=headers, json={"content": "暂停"}
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        result = body["command_result"]
        assert result["command"] == "pause"
        assert result["ok"] is False
        assert result["task_id"] is None
        assert result["state"] is None
        assert result["revision"] is None
        assert "请先在右侧选择或打开一个投递任务" in result["message"]
        assert body["provider_name"] == "command"
        assert body["conversation"]["task_id"] is None
        assert body["assistant_message"]["content"] == result["message"]


def test_chat_command_hit_does_not_call_model_and_redacts_user_input(
    tmp_path: Path,
) -> None:
    runtime = _make_runtime(tmp_path)
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    runtime.redaction.register_sensitive("phone_canary", "13900001234")
    task = _create_task(runtime)
    fake = _FakeChatProvider()
    runtime._planner_provider = fake  # type: ignore[assignment]

    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        resp = client.post(
            "/api/v1/chat/messages",
            headers=headers,
            json={"content": "我手机是 13900001234，帮我看看还缺什么", "task_id": task.id},
        )
        # Not a control command -> goes to model with redaction as before.
        assert resp.status_code == 200, resp.text
        assert len(fake.calls) == 1
        assert "13900001234" not in resp.text
        assert "[REDACTED]" in resp.json()["user_message"]["content"]
        assert resp.json()["command_result"] is None

        fake.calls.clear()
        cmd = client.post(
            "/api/v1/chat/messages",
            headers=headers,
            json={"content": "进度", "task_id": task.id},
        )
        assert cmd.status_code == 200, cmd.text
        assert fake.calls == []
        assert cmd.json()["provider_name"] == "command"
        assert cmd.json()["command_result"]["command"] == "status"
