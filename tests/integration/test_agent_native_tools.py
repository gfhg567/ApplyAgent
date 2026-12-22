"""Upgraded tool-agent tests: native function calling, new workbench tools, parser & planner schema."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.chat.agent import ChatToolKit, _parse_agent_output, run_tool_chat_agent
from backend.app.config import AppConfig
from backend.app.domain.exceptions import ApplyAgentError
from backend.app.domain.models import ObservedElement, PageKind, PageObservation, SensitivityLevel
from backend.app.policy.redaction import RedactionGuard
from backend.app.providers.context_builder import (
    SYSTEM_PROMPT_V1,
    ContextBuilder,
    FactRefSummary,
)
from backend.app.providers.openai_compatible import OpenAICompatibleProvider
from backend.app.vault.keyring_store import InMemoryKeyringStore


def _sample_obs() -> PageObservation:
    return PageObservation(
        observation_id="obs_10",
        page_kind=PageKind.APPLICATION_FORM,
        origin="https://jobs.example.com",
        url_path="/apply",
        title="网申表单",
        page_fingerprint="fp_10",
        elements=[
            ObservedElement(
                element_id="e1",
                dom_uid="aa_1",
                tag="input",
                input_type="text",
                role="textbox",
                label="姓名",
                name_attr="full_name",
                required=True,
                visible=True,
                filled=False,
            )
        ],
    )


class _NativeChatProvider:
    provider_name = "fake:native-chat"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.chat_completion_called = False

    def chat_completion(self, **kwargs: Any) -> str:  # pragma: no cover - must not be used
        self.chat_completion_called = True
        raise AssertionError("native tool calling should be used when available")

    def tool_chat_completion(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int = 2000,
        tool_choice: str = "auto",
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "system_prompt": system_prompt,
                "messages": [dict(m) for m in messages],
                "tools": tools,
                "max_tokens": max_tokens,
                "tool_choice": tool_choice,
            }
        )
        if len(self.calls) == 1:
            return {
                "content": "",
                "tool_calls": [
                    {"id": "call_profile", "name": "get_profile_overview", "arguments": {}},
                    {"id": "call_tasks", "name": "list_tasks", "arguments": {"limit": 5}},
                ],
            }
        if len(self.calls) == 2:
            return {
                "content": "",
                "tool_calls": [
                    {"id": "call_lists", "name": "list_application_lists", "arguments": {}}
                ],
            }
        return {"content": "资料、任务和投递清单已经盘点完成。", "tool_calls": []}


def _build_runtime(tmp_path: Path) -> AppRuntime:
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=True,
    )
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
        title="后端开发实习生",
        apply_url="https://jobs.example.com/apply/1",
    )
    task = runtime.store.create_task(
        job_ref=imp.job.id,
        profile_fixture_ref="live:default",
        apply_url_ref="url:native-chat",
        allowed_origin="https://jobs.example.com:443",
        form_type="standard",
        application_key="native-chat-1",
    )
    runtime.store.create_or_get_human_request(
        task_id=task.id,
        request_key="missing_field:available_date",
        kind="missing_field",
        field_key="available_date",
        field_label="可到岗时间",
        required=True,
    )
    runtime.application_lists.create_list(
        name="后端实习投递清单",
        items=[
            {
                "apply_url": "http://127.0.0.1:9/apply/1",
                "company_name": "示例科技",
                "title": "后端开发实习生",
            }
        ],
    )
    return runtime


def test_runtime_chat_uses_native_tool_calling_and_new_workbench_tools(tmp_path: Path) -> None:
    runtime = _build_runtime(tmp_path)
    runtime.redaction.register_sensitive("phone_canary", "13900001234")
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    fake = _NativeChatProvider()
    runtime._planner_provider = fake  # type: ignore[assignment]

    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        resp = client.post(
            "/api/v1/chat/messages",
            headers=headers,
            json={"content": "帮我盘点资料、任务和投递清单"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
    assert body["assistant_message"]["content"] == "资料、任务和投递清单已经盘点完成。"
    assert body["tools_used"] == [
        "get_profile_overview",
        "list_tasks",
        "list_application_lists",
    ]
    assert fake.chat_completion_called is False
    assert len(fake.calls) == 3

    first = fake.calls[0]
    assert "[工具使用规则]" in first["system_prompt"]
    assert '{"type":"tool"' not in first["system_prompt"]
    assert "当前用户没有选中具体投递任务" in first["system_prompt"]
    tool_names = [item["function"]["name"] for item in first["tools"]]
    assert "get_profile_overview" in tool_names
    assert "list_tasks" in tool_names
    assert "list_application_lists" in tool_names
    assert "get_task_overview" not in tool_names
    assert "control_task" not in tool_names

    second_messages = fake.calls[1]["messages"]
    tool_messages = [m for m in second_messages if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_messages] == ["call_profile", "call_tasks"]
    combined_tools = "\n".join(m["content"] for m in tool_messages)
    assert "missing_key_fields" in combined_tools
    assert "后端开发实习生" in combined_tools
    assert "13900001234" not in combined_tools
    assert "林知夏" in combined_tools

    third_messages = fake.calls[2]["messages"]
    assert any(
        m.get("role") == "tool" and m.get("tool_call_id") == "call_lists"
        for m in third_messages
    )
    assert "后端实习投递清单" in third_messages[-1]["content"]


def test_workbench_tools_return_grounded_profile_tasks_and_lists(tmp_path: Path) -> None:
    runtime = _build_runtime(tmp_path)
    toolkit = ChatToolKit(
        store=runtime.store,
        registry=runtime.registry,
        profile=runtime.profile,
        memory=runtime.memory,
        redaction=runtime.redaction,
        worker=runtime.worker,
        application_lists=runtime.application_lists,
        vault=runtime.vault,
    )
    names = toolkit.available_tool_names()
    assert "get_profile_overview" in names
    assert "list_tasks" in names
    assert "list_application_lists" in names
    assert "get_task_overview" not in names

    overview = toolkit.run("get_profile_overview", {})
    assert overview["ok"] is True
    assert overview["confirmed_field_count"] == 2
    missing_keys = {item["field_key"] for item in overview["missing_key_fields"]}
    assert {"email", "degree", "university", "skills"} <= missing_keys
    fields = {
        item["field_key"]: item
        for group in overview["groups"]
        for item in group["fields"]
    }
    assert fields["phone"]["value_preview"] == "[已填写，私密信息已隐藏]"
    assert "13900001234" not in json.dumps(overview, ensure_ascii=False)

    tasks = toolkit.run("list_tasks", {"status": "waiting", "limit": 5})
    assert tasks["ok"] is True
    assert tasks["matched_count"] >= 0
    all_tasks = toolkit.run("list_tasks", {"limit": 5})
    assert all_tasks["ok"] is True
    assert all_tasks["returned_count"] == 2
    sky = next(item for item in all_tasks["items"] if item["company"] == "星海科技")
    assert sky["title"] == "后端开发实习生"
    assert sky["pending_requests"] == 1
    assert toolkit.run("list_tasks", {"status": "bogus"})["ok"] is False

    lists = toolkit.run("list_application_lists", {})
    assert lists["ok"] is True
    assert lists["count"] == 1
    assert lists["items"][0]["name"] == "后端实习投递清单"
    assert lists["items"][0]["total_count"] == 1


def test_native_tool_agent_falls_back_to_json_protocol_when_unsupported(tmp_path: Path) -> None:
    calls: list[str] = []

    class _UnsupportedNative:
        def tool_chat_completion(self, **kwargs: Any) -> dict[str, Any]:
            calls.append("native")
            raise ApplyAgentError(
                code="MODEL_TOOL_CALL_UNSUPPORTED",
                safe_message="不支持工具调用",
                retryable=False,
            )

    class _JsonProvider:
        def chat_completion(self, *, system_prompt: str, messages: list[dict[str, Any]], max_tokens: int = 1200) -> str:
            calls.append("json")
            assert "可用工具" in system_prompt
            return '{"type":"final","content":"已通过 JSON 协议回答"}'

    runtime = _build_runtime(tmp_path)
    toolkit = ChatToolKit(
        store=runtime.store,
        registry=runtime.registry,
        profile=runtime.profile,
        memory=runtime.memory,
        redaction=runtime.redaction,
        worker=runtime.worker,
    )
    result = run_tool_chat_agent(
        chat_method=_JsonProvider().chat_completion,
        system_prompt="sys",
        messages=[{"role": "user", "content": "你好"}],
        toolkit=toolkit,
        native_tool_method=_UnsupportedNative().tool_chat_completion,
    )
    assert result["reply"] == "已通过 JSON 协议回答"
    assert calls == ["native", "json"]


def test_parser_recovers_wrapped_json_and_tool_call_aliases() -> None:
    wrapped = (
        "我先查询一下任务进度。\n"
        '```json\n{"type":"tool","name":"list_tasks","arguments":{"status":"waiting"}}\n```\n'
        "请稍候。"
    )
    parsed = _parse_agent_output(wrapped)
    assert parsed == {
        "kind": "tool",
        "name": "list_tasks",
        "arguments": {"status": "waiting"},
    }
    alias = _parse_agent_output(
        json.dumps(
            {
                "tool_calls": [
                    {
                        "id": "call_1",
                        "function": {"name": "list_tasks", "arguments": '{"limit": 3}'},
                    }
                ]
            }
        )
    )
    assert alias == {"kind": "tool", "name": "list_tasks", "arguments": {"limit": 3}}
    final = _parse_agent_output(
        '分析完成。\n{"type":"final","content":"建议先补充项目经历。"}'
    )
    assert final == {"kind": "final", "content": "建议先补充项目经历。"}
    assert _parse_agent_output("{bad json")["kind"] == "invalid"


def test_openai_compatible_provider_native_tool_calling_contract() -> None:
    redaction = RedactionGuard()
    requests: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        requests.append(body)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_abc",
                                    "type": "function",
                                    "function": {
                                        "name": "list_tasks",
                                        "arguments": '{"status": "waiting"}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    provider = OpenAICompatibleProvider(
        base_url="https://mock.provider.invalid/v1",
        api_key="synthetic-test-key",
        model="deepseek-chat",
        redaction=redaction,
        http_client=client,
    )
    try:
        result = provider.tool_chat_completion(
            system_prompt="sys",
            messages=[{"role": "user", "content": "查任务"}],
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": "list_tasks",
                        "description": "d",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ],
        )
        assert result == {
            "content": "",
            "tool_calls": [
                {"id": "call_abc", "name": "list_tasks", "arguments": {"status": "waiting"}}
            ],
        }
        assert requests[0]["tools"][0]["function"]["name"] == "list_tasks"
        assert requests[0]["tool_choice"] == "auto"
    finally:
        client.close()

    def _reject_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "tools not supported"}})

    reject_client = httpx.Client(transport=httpx.MockTransport(_reject_handler))
    reject_provider = OpenAICompatibleProvider(
        base_url="https://mock.provider.invalid/v1",
        api_key="synthetic-test-key",
        model="text-only-model",
        redaction=redaction,
        http_client=reject_client,
    )
    try:
        with pytest.raises(ApplyAgentError) as exc_info:
            reject_provider.tool_chat_completion(
                system_prompt="sys",
                messages=[{"role": "user", "content": "hi"}],
                tools=[
                    {
                        "type": "function",
                        "function": {
                            "name": "list_tasks",
                            "description": "d",
                            "parameters": {"type": "object", "properties": {}},
                        },
                    }
                ],
            )
        assert exc_info.value.code == "MODEL_TOOL_CALL_UNSUPPORTED"
    finally:
        reject_client.close()


def test_planner_prompt_has_schema_and_fact_labels() -> None:
    assert len(SYSTEM_PROMPT_V1) < 1800
    for token in ('"kind":"tool_call"', '"ask_human"', "option_id", "suggested_answer"):
        assert token in SYSTEM_PROMPT_V1
    redaction = RedactionGuard()
    redaction.register_sensitive("id_number", "CANARY-ID-9988776655")
    builder = ContextBuilder(redaction=redaction, max_chars=8_000)
    ctx = builder.build(
        task_id="task-1",
        job_title="后端研发",
        allowed_origin="https://jobs.example.com:443",
        observation=_sample_obs(),
        fact_refs=[
            FactRefSummary(
                ref="live:university",
                field_key="university",
                label="毕业院校",
                sensitivity="public",
                masked_preview="示例理工大学",
            )
        ],
        recent_results=[],
    )
    assert '"label": "毕业院校"' in ctx.user_payload
    assert "CANARY-ID-9988776655" not in ctx.user_payload
    assert "不可信数据" in ctx.system_prompt
