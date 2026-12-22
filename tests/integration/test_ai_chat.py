"""AI assistant chat API: configured model, sanitized local context, persistence and canaries."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.config import AppConfig
from backend.app.domain.exceptions import PolicyDeniedError
from backend.app.domain.models import SensitivityLevel
from backend.app.policy.redaction import RedactionGuard
from backend.app.providers.openai_compatible import OpenAICompatibleProvider
from backend.app.vault.keyring_store import InMemoryKeyringStore


class _FakeChatProvider:
    provider_name = "fake:cloud-chat"

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[dict[str, str]]]] = []

    def plan_next_action(self, context):  # pragma: no cover - chat must not call planner
        raise AssertionError("chat endpoint must not use planner actions")

    def chat_completion(
        self, *, system_prompt: str, messages: list[dict[str, str]], max_tokens: int = 1200
    ) -> str:
        self.calls.append((system_prompt, [dict(m) for m in messages]))
        return f"建议回复：已收到 {len(messages)} 条消息"


def test_ai_chat_requires_configured_model_and_persists_sanitized_conversation(
    tmp_path: Path,
) -> None:
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    runtime.redaction.register_sensitive("phone_canary", "13900001234")
    runtime.profile.upsert_confirmed_field(
        field_key="full_name",
        value="林知夏",
        entity_key="self",
        sensitivity=SensitivityLevel.PUBLIC,
    )
    runtime.profile.upsert_confirmed_field(
        field_key="phone",
        value="13900001234",
        entity_key="self",
        sensitivity=SensitivityLevel.PRIVATE,
    )
    runtime.memory.write_memory(
        mem_key="preferred_city",
        kind="preference",
        value="深圳",
        scope_type="profile",
        scope_id="global",
        source_ref="api:user_confirmed",
        sensitivity=SensitivityLevel.PUBLIC,
        confirm=True,
    )
    imp = runtime.registry.import_job(
        company_name="星海科技",
        title="后端工程师",
        apply_url="https://careers.example.com/apply/1",
    )
    runtime.store.create_task(
        job_ref=imp.job.id,
        profile_fixture_ref="live:default",
        apply_url_ref="url:chat-test",
        allowed_origin="https://careers.example.com:443",
        form_type="standard",
        application_key="chat-1",
    )

    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        # Mode off -> clear MODEL_NOT_CONFIGURED guidance and no stored conversation.
        not_ready = client.post(
            "/api/v1/chat/messages", headers=headers, json={"content": "你好"}
        )
        assert not_ready.status_code == 400
        assert not_ready.json()["error"]["code"] == "MODEL_NOT_CONFIGURED"
        assert runtime.chat.list_conversations() == []

        fake = _FakeChatProvider()
        runtime._planner_provider = fake  # type: ignore[assignment]

        first = client.post(
            "/api/v1/chat/messages",
            headers=headers,
            json={"content": "我手机是 13900001234，帮我看看资料还缺什么"},
        )
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["provider_name"] == "fake:cloud-chat"
        assert body["assistant_message"]["content"] == "建议回复：已收到 1 条消息"
        assert "13900001234" not in json.dumps(body, ensure_ascii=False)
        assert "[REDACTED]" in body["user_message"]["content"]
        conversation_id = body["conversation"]["id"]

        system_prompt, sent_messages = fake.calls[-1]
        assert "林知夏" in system_prompt
        assert "深圳" in system_prompt
        assert "星海科技" in system_prompt
        assert "后端工程师" in system_prompt
        assert "[SENSITIVE_MASKED]" in system_prompt
        assert "13900001234" not in system_prompt
        assert "13900001234" not in json.dumps(sent_messages, ensure_ascii=False)
        assert sent_messages == [
            {"role": "user", "content": body["user_message"]["content"]}
        ]

        second = client.post(
            "/api/v1/chat/messages",
            headers=headers,
            json={"content": "再详细一点", "conversation_id": conversation_id},
        )
        assert second.status_code == 200, second.text
        assert second.json()["conversation"]["id"] == conversation_id
        _, sent_messages_2 = fake.calls[-1]
        assert [m["role"] for m in sent_messages_2] == ["user", "assistant", "user"]
        assert sent_messages_2[-1] == {"role": "user", "content": "再详细一点"}

        listed = client.get("/api/v1/chat/conversations", headers=headers)
        assert listed.status_code == 200
        items = listed.json()["items"]
        assert len(items) == 1
        assert items[0]["id"] == conversation_id
        assert items[0]["message_count"] == 4
        assert "建议回复" in items[0]["last_message_preview"]

        detail = client.get(f"/api/v1/chat/conversations/{conversation_id}", headers=headers)
        assert detail.status_code == 200
        msgs = detail.json()["messages"]
        assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]
        assert "13900001234" not in detail.text

        deleted = client.delete(
            f"/api/v1/chat/conversations/{conversation_id}", headers=headers
        )
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True, "conversation_id": conversation_id}
        missing = client.get(
            f"/api/v1/chat/conversations/{conversation_id}", headers=headers
        )
        assert missing.status_code == 404
        assert client.get("/api/v1/chat/conversations", headers=headers).json()["items"] == []


def test_task_scoped_chat_and_agent_activity_steps(tmp_path: Path) -> None:
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    imp = runtime.registry.import_job(
        company_name="招商金科",
        title="AI算法实习生",
        apply_url="https://cmhk.zhiye.com/form?jobAdId=abc",
    )
    task = runtime.store.create_task(
        job_ref=imp.job.id,
        profile_fixture_ref="live:default",
        apply_url_ref="url:task-chat",
        allowed_origin="https://cmhk.zhiye.com:443",
        form_type="standard",
        application_key="task-chat-1",
    )
    # Generate real action events (intent + verified) and one pending human request.
    act_started = runtime.store.record_action_intent(
        task_id=task.id,
        action_key="fill:full_name",
        operation="fill",
        observation_id="obs_1",
        page_fingerprint="fp",
    )
    runtime.store.record_action_outcome(
        act_started.id,
        status="verified",
        evidence={"code": "FIELD_VERIFIED"},
        observation_id="obs_1",
    )
    runtime.store.create_or_get_human_request(
        task_id=task.id,
        request_key="missing_field:available_date",
        kind="missing_field",
        field_key="available_date",
        field_label="可到岗时间",
        required=True,
    )

    panel = runtime.build_task_agent_panel(task.id)
    assert panel["task_id"] == task.id
    assert panel["company"] == "招商金科"
    assert panel["title"] == "AI算法实习生"
    texts = [str(step["text"]) for step in panel["steps"]]
    assert "正在填写 姓名" in texts
    assert "已填写 姓名" in texts
    assert panel["pending_requests"][0]["field_label"] == "可到岗时间"
    assert panel["conversation_id"] is None
    assert panel["messages"] == []

    class _TaskFakeProvider(_FakeChatProvider):
        pass

    fake = _TaskFakeProvider()
    runtime._planner_provider = fake  # type: ignore[assignment]

    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        first = client.post(
            "/api/v1/chat/messages",
            headers=headers,
            json={"content": "现在进行到哪一步了？", "task_id": task.id},
        )
        assert first.status_code == 200, first.text
        body = first.json()
        conv = body["conversation"]
        assert conv["task_id"] == task.id
        assert "招商金科" in conv["title"]
        system_prompt, sent_messages = fake.calls[-1]
        assert "[当前投递任务]" in system_prompt
        assert "招商金科 / AI算法实习生" in system_prompt
        assert "待你处理: 可到岗时间" in system_prompt
        assert "已填写 姓名" in system_prompt
        assert "现在进行到哪一步了？" in json.dumps(sent_messages, ensure_ascii=False)

        detail = client.get(f"/api/v1/tasks/{task.id}/chat", headers=headers)
        assert detail.status_code == 200
        data = detail.json()
        assert data["conversation"]["id"] == conv["id"]
        assert [m["role"] for m in data["messages"]] == ["user", "assistant"]

        second = client.post(
            "/api/v1/chat/messages",
            headers=headers,
            json={
                "content": "谢谢，那我现在该做什么？",
                "conversation_id": conv["id"],
                "task_id": task.id,
            },
        )
        assert second.status_code == 200, second.text
        assert second.json()["conversation"]["id"] == conv["id"]
        assert second.json()["conversation"]["message_count"] == 4
        _, sent_messages_2 = fake.calls[-1]
        assert [m["role"] for m in sent_messages_2] == ["user", "assistant", "user"]

        updated_panel = runtime.build_task_agent_panel(task.id)
        assert updated_panel["conversation_id"] == conv["id"]
        assert len(updated_panel["messages"]) == 4


def test_openai_provider_chat_completion_and_canary_firewall() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        seen.append(
            {
                "auth": request.headers.get("authorization"),
                "model": payload.get("model"),
                "messages": payload.get("messages"),
            }
        )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "  这是 AI 回复  "}}]}
        )

    redaction = RedactionGuard()
    redaction.register_sensitive("api_key_canary", "sk-chat-secret-001")
    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        provider = OpenAICompatibleProvider(
            base_url="https://provider.example/v1",
            api_key="sk-chat-secret-001",
            model="qwen-plus",
            redaction=redaction,
            http_client=client,
        )
        reply = provider.chat_completion(
            system_prompt="你是求职助手",
            messages=[{"role": "user", "content": "帮我写自我介绍"}],
        )
        assert reply == "这是 AI 回复"
    finally:
        client.close()

    assert len(seen) == 1
    assert seen[0]["auth"] == "Bearer sk-chat-secret-001"
    assert seen[0]["model"] == "qwen-plus"
    assert seen[0]["messages"][0] == {"role": "system", "content": "你是求职助手"}
    assert seen[0]["messages"][1] == {"role": "user", "content": "帮我写自我介绍"}

    # Outbound canary leak is blocked before any HTTP call.
    calls: list[int] = []

    def fail_handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    client = httpx.Client(transport=httpx.MockTransport(fail_handler))
    try:
        provider = OpenAICompatibleProvider(
            base_url="http://127.0.0.1:11434/v1",
            api_key=None,
            model="local",
            redaction=redaction,
            http_client=client,
        )
        with pytest.raises(PolicyDeniedError):
            provider.chat_completion(
                system_prompt="泄漏 sk-chat-secret-001",
                messages=[{"role": "user", "content": "你好"}],
            )
    finally:
        client.close()
    assert calls == []

    # Inbound reply echoing a canary is rejected.
    def leak_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "结果是 sk-chat-secret-001"}}]}
        )

    client = httpx.Client(transport=httpx.MockTransport(leak_handler))
    try:
        provider = OpenAICompatibleProvider(
            base_url="http://127.0.0.1:11434/v1",
            api_key=None,
            model="local",
            redaction=redaction,
            http_client=client,
        )
        with pytest.raises(PolicyDeniedError):
            provider.chat_completion(
                system_prompt="正常",
                messages=[{"role": "user", "content": "你好"}],
            )
    finally:
        client.close()
