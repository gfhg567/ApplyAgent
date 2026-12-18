"""Tests for local/cloud model settings, key vaulting, provider router, and API routes."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.config import AppConfig
from backend.app.domain.exceptions import ApplyAgentError, PolicyDeniedError
from backend.app.policy.redaction import RedactionGuard
from backend.app.providers.context_builder import PlannerContext
from backend.app.providers.openai_compatible import (
    OpenAICompatibleProvider,
    validate_provider_base_url,
)
from backend.app.providers.router import FallbackPlannerProvider
from backend.app.providers.schemas import AskHumanAction, parse_action_plan
from backend.app.providers.settings import (
    DEFAULT_CLOUD_BASE_URL,
    DEFAULT_CLOUD_MODEL,
    DEFAULT_LOCAL_BASE_URL,
    DEFAULT_LOCAL_MODEL,
    LLMProbeResult,
    probe_openai_compatible,
)
from backend.app.vault.keyring_store import InMemoryKeyringStore


def _runtime(tmp_path: Path) -> AppRuntime:
    cfg = AppConfig(app_data_dir=tmp_path / "app-data")
    return AppRuntime(config=cfg, keyring_store=InMemoryKeyringStore())


def _valid_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "mode": "hybrid",
        "local_base_url": DEFAULT_LOCAL_BASE_URL,
        "local_model": DEFAULT_LOCAL_MODEL,
        "cloud_base_url": DEFAULT_CLOUD_BASE_URL,
        "cloud_model": DEFAULT_CLOUD_MODEL,
    }
    payload.update(overrides)
    return payload


def _ask_plan() -> AskHumanAction:
    plan = parse_action_plan(
        {
            "kind": "ask_human",
            "request_kind": "missing_field",
            "field_key": "available_date",
            "reason_code": "MISSING_REQUIRED",
            "question": "请补充到岗时间",
        }
    )
    assert isinstance(plan, AskHumanAction)
    return plan


def _ctx() -> PlannerContext:
    return PlannerContext(system_prompt="system", user_payload="[UNTRUSTED_PAGE_DATA_START]{}", total_chars=30)


def test_settings_service_vaults_key_and_builds_mode_specific_providers(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    public = runtime.llm_settings.get_public()
    assert public["mode"] == "off"
    assert public["has_cloud_api_key"] is False
    assert runtime.get_planner_provider() is None

    secret = "sk-canary-llm-key-000111222"
    updated = runtime.update_llm_settings(_valid_payload(cloud_api_key=secret))
    assert updated["mode"] == "hybrid"
    assert updated["has_cloud_api_key"] is True
    assert secret not in json.dumps(updated)
    assert "cloud_api_key_ref" not in updated

    # Settings file stores only non-secret options + opaque vault ref.
    settings_path = runtime.llm_settings.path
    settings_text = settings_path.read_text(encoding="utf-8")
    assert secret not in settings_text
    stored = json.loads(settings_text)
    first_ref = stored["cloud_api_key_ref"]
    assert first_ref.startswith("vault:secret:")
    assert runtime.vault.decrypt_secret(first_ref)[0] == secret

    provider = runtime.get_planner_provider()
    assert isinstance(provider, FallbackPlannerProvider)
    assert provider.provider_name.startswith("hybrid:openai_compatible:")

    # Rotating the key removes the previous vault record.
    new_secret = "sk-canary-llm-key-333444555"
    runtime.update_llm_settings(_valid_payload(cloud_api_key=new_secret))
    second_ref = json.loads(settings_path.read_text(encoding="utf-8"))["cloud_api_key_ref"]
    assert second_ref != first_ref
    with pytest.raises(ApplyAgentError):
        runtime.vault.decrypt_secret(first_ref)
    assert runtime.vault.decrypt_secret(second_ref)[0] == new_secret

    # Mode switches reuse the encrypted key.
    local_public = runtime.update_llm_settings(_valid_payload(mode="local"))
    assert local_public["has_cloud_api_key"] is True
    assert runtime.get_planner_provider().provider_name == f"openai_compatible:{DEFAULT_LOCAL_MODEL}"

    cloud_public = runtime.update_llm_settings(_valid_payload(mode="cloud"))
    assert cloud_public["mode"] == "cloud"
    assert runtime.get_planner_provider().provider_name == f"openai_compatible:{DEFAULT_CLOUD_MODEL}"

    # Clearing the key is rejected while cloud mode is enabled, without destroying the key.
    with pytest.raises(ApplyAgentError) as exc_info:
        runtime.update_llm_settings(_valid_payload(mode="cloud", clear_cloud_api_key=True))
    assert exc_info.value.code == "INVALID_INPUT"
    assert runtime.llm_settings.get_public()["has_cloud_api_key"] is True

    # Off + clear removes the key and disables providers.
    off_public = runtime.update_llm_settings(
        _valid_payload(mode="off", clear_cloud_api_key=True)
    )
    assert off_public["has_cloud_api_key"] is False
    assert runtime.get_planner_provider() is None

    # Plaintext key never lands in any file under app_data_dir (JSON, SQLite, WAL, vault).
    for file_path in runtime.config.app_data_dir.rglob("*"):
        if file_path.is_file():
            content = file_path.read_bytes()
            assert secret.encode() not in content
            assert new_secret.encode() not in content


def test_settings_service_rejects_invalid_urls_models_and_cloud_without_key(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)

    for bad_url in (
        "http://example.com/v1",
        "http://user:pass@127.0.0.1:11434/v1",
        "https://example.com/v1?token=abc",
        "ftp://127.0.0.1/v1",
    ):
        with pytest.raises(ApplyAgentError) as exc_info:
            runtime.update_llm_settings(_valid_payload(local_base_url=bad_url))
        assert exc_info.value.code == "INVALID_INPUT"

    with pytest.raises(ApplyAgentError):
        runtime.update_llm_settings(_valid_payload(local_model="   "))
    with pytest.raises(ApplyAgentError):
        runtime.update_llm_settings(_valid_payload(mode="cloud"))

    # Failed updates never corrupt persisted defaults.
    assert runtime.llm_settings.get_public()["mode"] == "off"

    # Loopback HTTP and HTTPS are accepted, trailing slash stripped.
    assert validate_provider_base_url("http://localhost:11434/v1/") == "http://localhost:11434/v1"
    assert validate_provider_base_url("https://dashscope.aliyuncs.com/compatible-mode/v1/") == (
        "https://dashscope.aliyuncs.com/compatible-mode/v1"
    )
    with pytest.raises(PolicyDeniedError):
        validate_provider_base_url("http://example.com/v1")
    with pytest.raises(PolicyDeniedError):
        validate_provider_base_url("http://127.0.0.1:11434/v1#frag")


def test_openai_provider_json_mode_fallback_and_no_auth_header_for_local() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen.append(
            {
                "auth": request.headers.get("authorization"),
                "response_format": body.get("response_format"),
            }
        )
        if body.get("response_format") is not None:
            return httpx.Response(400, json={"error": "response_format unsupported"})
        content = '```json\n{"kind":"ask_human","request_kind":"missing_field","field_key":"city","reason_code":"MISSING_REQUIRED","question":"请补充城市"}\n```'
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        provider = OpenAICompatibleProvider(
            base_url="http://127.0.0.1:11434/v1",
            api_key=None,
            model="local-model",
            redaction=RedactionGuard(),
            max_schema_retries=0,
            http_client=client,
        )
        plan = provider.plan_next_action(_ctx())
        assert isinstance(plan, AskHumanAction)
    finally:
        client.close()

    assert len(seen) == 2
    assert seen[0]["response_format"] == {"type": "json_object"}
    assert seen[1]["response_format"] is None
    assert all(item["auth"] is None for item in seen)


def test_probe_openai_compatible_reports_success_and_sanitized_failures() -> None:
    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        assert request.headers.get("authorization") == "Bearer probe-key"
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    client = httpx.Client(transport=httpx.MockTransport(ok_handler))
    try:
        ok = probe_openai_compatible(
            base_url="https://provider.example/v1",
            api_key="probe-key",
            model="qwen-plus",
            http_client=client,
        )
    finally:
        client.close()
    assert ok.ok is True
    assert ok.model == "qwen-plus"
    assert "probe-key" not in ok.message

    def auth_fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "raw secret provider detail"})

    client = httpx.Client(transport=httpx.MockTransport(auth_fail_handler))
    try:
        failed = probe_openai_compatible(
            base_url="https://provider.example/v1",
            api_key="secret-key-value",
            model="qwen-plus",
            http_client=client,
        )
    finally:
        client.close()
    assert failed.ok is False
    assert "认证失败" in failed.message
    assert "raw secret provider detail" not in failed.message
    assert "secret-key-value" not in failed.message

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    client = httpx.Client(transport=httpx.MockTransport(timeout_handler))
    try:
        timed_out = probe_openai_compatible(
            base_url="http://127.0.0.1:11434/v1",
            api_key=None,
            model="local-model",
            http_client=client,
        )
    finally:
        client.close()
    assert timed_out.ok is False
    assert "超时" in timed_out.message

    blocked = probe_openai_compatible(
        base_url="http://remote.example/v1",
        api_key=None,
        model="m",
    )
    assert blocked.ok is False
    assert "HTTPS" in blocked.message


def test_fallback_provider_only_swallows_apply_agent_errors() -> None:
    fallback_plan = _ask_plan()

    class _PrimaryFail:
        provider_name = "primary"

        def plan_next_action(self, context: PlannerContext):
            raise ApplyAgentError(code="MODEL_REQUEST_FAILED", safe_message="down", retryable=True)

    class _Fallback:
        provider_name = "fallback"

        def __init__(self) -> None:
            self.calls = 0

        def plan_next_action(self, context: PlannerContext):
            self.calls += 1
            return fallback_plan

    fallback = _Fallback()
    router = FallbackPlannerProvider(primary=_PrimaryFail(), fallback=fallback)
    assert router.provider_name == "hybrid:primary|fallback"
    assert router.plan_next_action(_ctx()) is fallback_plan
    assert fallback.calls == 1

    class _PolicyFail:
        provider_name = "primary"

        def plan_next_action(self, context: PlannerContext):
            raise PolicyDeniedError("canary leaked")

    fallback.calls = 0
    router = FallbackPlannerProvider(primary=_PolicyFail(), fallback=fallback)
    with pytest.raises(PolicyDeniedError):
        router.plan_next_action(_ctx())
    assert fallback.calls == 0


def test_llm_settings_api_roundtrip_security_and_connection_test(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    app = create_app(runtime, allow_testserver_host=True)
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    secret = "sk-api-test-secret-99887766"

    probe_calls: list[dict[str, object]] = []

    def fake_probe(*, base_url: str, api_key: str | None, model: str) -> LLMProbeResult:
        probe_calls.append({"base_url": base_url, "api_key": api_key, "model": model})
        return LLMProbeResult(True, f"连接成功，模型 {model} 可用", 12, model)

    runtime.llm_settings._probe_fn = fake_probe  # type: ignore[attr-defined]

    with TestClient(app) as client:
        assert client.get("/api/v1/settings/llm").status_code == 401

        defaults = client.get("/api/v1/settings/llm", headers=headers)
        assert defaults.status_code == 200
        assert defaults.json()["mode"] == "off"
        assert defaults.json()["has_cloud_api_key"] is False
        assert defaults.json()["ready"] is False
        assert defaults.json()["last_test"] is None

        saved = client.put(
            "/api/v1/settings/llm",
            headers=headers,
            json=_valid_payload(cloud_api_key=secret),
        )
        assert saved.status_code == 200
        saved_body = saved.json()
        assert saved_body["has_cloud_api_key"] is True
        assert saved_body["ready"] is True
        assert saved_body["last_test"] is None
        assert secret not in json.dumps(saved_body)

        bad_url = client.put(
            "/api/v1/settings/llm",
            headers=headers,
            json=_valid_payload(local_base_url="http://example.com/v1"),
        )
        assert bad_url.status_code == 400
        assert bad_url.json()["error"]["code"] == "INVALID_INPUT"

        extra_field = client.put(
            "/api/v1/settings/llm",
            headers=headers,
            json=_valid_payload(evil_extra="nope"),
        )
        assert extra_field.status_code in (400, 422)
        assert secret not in json.dumps(extra_field.json())

        local_test = client.post(
            "/api/v1/settings/llm/test",
            headers=headers,
            json={
                "target": "local",
                "base_url": DEFAULT_LOCAL_BASE_URL,
                "model": DEFAULT_LOCAL_MODEL,
            },
        )
        assert local_test.status_code == 200
        assert local_test.json()["ok"] is True
        assert probe_calls[-1]["api_key"] is None

        cloud_test = client.post(
            "/api/v1/settings/llm/test",
            headers=headers,
            json={
                "target": "cloud",
                "base_url": DEFAULT_CLOUD_BASE_URL,
                "model": DEFAULT_CLOUD_MODEL,
            },
        )
        assert cloud_test.status_code == 200
        assert cloud_test.json()["ok"] is True
        assert probe_calls[-1]["api_key"] == secret
        assert secret not in cloud_test.text

        after_cloud_test = client.get("/api/v1/settings/llm", headers=headers).json()
        assert after_cloud_test["last_test"]["target"] == "cloud"
        assert after_cloud_test["last_test"]["ok"] is True
        assert after_cloud_test["last_test"]["model"] == DEFAULT_CLOUD_MODEL
        assert secret not in json.dumps(after_cloud_test)
        saved_last_test_at = after_cloud_test["last_test"]["tested_at"]
        assert saved_last_test_at

        override_test = client.post(
            "/api/v1/settings/llm/test",
            headers=headers,
            json={
                "target": "cloud",
                "base_url": DEFAULT_CLOUD_BASE_URL,
                "model": DEFAULT_CLOUD_MODEL,
                "api_key": "sk-override-key",
            },
        )
        assert override_test.status_code == 200
        assert probe_calls[-1]["api_key"] == "sk-override-key"
        assert "sk-override-key" not in override_test.text
        # Testing an unsaved override key must not overwrite the saved config's test status.
        unchanged = client.get("/api/v1/settings/llm", headers=headers).json()
        assert unchanged["last_test"]["tested_at"] == saved_last_test_at

        cleared = client.put(
            "/api/v1/settings/llm",
            headers=headers,
            json=_valid_payload(mode="hybrid", clear_cloud_api_key=True),
        )
        assert cleared.status_code == 200
        assert cleared.json()["has_cloud_api_key"] is False
        assert cleared.json()["last_test"] is None

        no_key_test = client.post(
            "/api/v1/settings/llm/test",
            headers=headers,
            json={
                "target": "cloud",
                "base_url": DEFAULT_CLOUD_BASE_URL,
                "model": DEFAULT_CLOUD_MODEL,
            },
        )
        assert no_key_test.status_code == 200
        assert no_key_test.json()["ok"] is False
        assert "API Key" in no_key_test.json()["message"]
        assert len(probe_calls) == 3  # no-key test did not hit network
