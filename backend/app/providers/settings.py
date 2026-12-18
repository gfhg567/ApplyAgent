"""Local model settings: persisted non-secret options + vault-encrypted cloud API key."""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal

import httpx
from pydantic import BaseModel, ConfigDict

from backend.app.config import AppConfig
from backend.app.domain.exceptions import ApplyAgentError, PolicyDeniedError
from backend.app.domain.models import SensitivityLevel
from backend.app.policy.redaction import RedactionGuard
from backend.app.providers.base import BasePlannerProvider
from backend.app.providers.openai_compatible import (
    OpenAICompatibleProvider,
    validate_provider_base_url,
)
from backend.app.providers.router import FallbackPlannerProvider
from backend.app.vault.service import PrivateVaultService

LLMMode = Literal["off", "local", "cloud", "hybrid"]
LLMTarget = Literal["local", "cloud"]

DEFAULT_LOCAL_BASE_URL = "http://127.0.0.1:11434/v1"
DEFAULT_LOCAL_MODEL = "qwen3.5:9b"
DEFAULT_CLOUD_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_CLOUD_MODEL = "qwen-plus"
_SETTINGS_FILENAME = "llm-settings.json"
_CLOUD_KEY_RECORD = "llm:cloud_api_key"


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StoredLLMSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: LLMMode = "off"
    local_base_url: str = DEFAULT_LOCAL_BASE_URL
    local_model: str = DEFAULT_LOCAL_MODEL
    cloud_base_url: str = DEFAULT_CLOUD_BASE_URL
    cloud_model: str = DEFAULT_CLOUD_MODEL
    cloud_api_key_ref: str | None = None
    updated_at: str | None = None
    last_test_target: str | None = None
    last_test_ok: bool | None = None
    last_test_model: str | None = None
    last_test_message: str | None = None
    last_test_at: str | None = None


@dataclass(frozen=True)
class LLMProbeResult:
    ok: bool
    message: str
    latency_ms: int
    model: str

    def as_dict(self, *, target: LLMTarget, provider_name: str) -> dict[str, object]:
        return {
            "ok": self.ok,
            "target": target,
            "provider_name": provider_name,
            "model": self.model,
            "message": self.message,
            "latency_ms": self.latency_ms,
        }


def _http_error_message(status_code: int) -> str:
    if status_code in (401, 403):
        return "认证失败：请检查 API Key 是否正确"
    if status_code == 404:
        return "接口地址或模型不可用（404）"
    if status_code == 429:
        return "请求过于频繁或额度不足（429）"
    if status_code >= 500:
        return f"模型服务暂时不可用（{status_code}）"
    return f"模型请求被拒绝（{status_code}），请检查模型名称和接口地址"


def probe_openai_compatible(
    *,
    base_url: str,
    api_key: str | None,
    model: str,
    timeout_s: float = 15.0,
    http_client: httpx.Client | None = None,
) -> LLMProbeResult:
    """Lightweight connectivity/credential probe. Never returns API keys or raw response bodies."""
    try:
        cleaned = validate_provider_base_url(base_url)
    except PolicyDeniedError as exc:
        return LLMProbeResult(False, str(exc), 0, model)
    cleaned_model = model.strip()
    if not cleaned_model:
        return LLMProbeResult(False, "模型名称不能为空", 0, model)

    headers = {"Content-Type": "application/json"}
    if api_key and api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"

    client = http_client or httpx.Client(timeout=timeout_s)
    close_client = http_client is None
    started = time.monotonic()
    try:
        resp = client.post(
            f"{cleaned}/chat/completions",
            headers=headers,
            json={
                "model": cleaned_model,
                "messages": [{"role": "user", "content": "Reply with OK."}],
                "max_tokens": 8,
                "temperature": 0,
                "stream": False,
            },
        )
        latency_ms = int((time.monotonic() - started) * 1000)
        if resp.status_code >= 400:
            return LLMProbeResult(False, _http_error_message(resp.status_code), latency_ms, cleaned_model)
        try:
            data = resp.json()
            choices = data.get("choices") if isinstance(data, dict) else None
            if not isinstance(choices, list) or not choices:
                return LLMProbeResult(False, "服务响应格式不是 OpenAI 兼容格式", latency_ms, cleaned_model)
        except ValueError:
            return LLMProbeResult(False, "服务响应不是合法 JSON", latency_ms, cleaned_model)
        return LLMProbeResult(True, f"连接成功，模型 {cleaned_model} 可用", latency_ms, cleaned_model)
    except httpx.TimeoutException:
        latency_ms = int((time.monotonic() - started) * 1000)
        return LLMProbeResult(False, "连接超时，请检查模型服务是否已启动或网络是否可用", latency_ms, cleaned_model)
    except httpx.HTTPError as exc:
        latency_ms = int((time.monotonic() - started) * 1000)
        return LLMProbeResult(False, f"无法连接模型服务（{type(exc).__name__}）", latency_ms, cleaned_model)
    except Exception as exc:  # pragma: no cover - defensive boundary
        latency_ms = int((time.monotonic() - started) * 1000)
        return LLMProbeResult(False, f"连接测试失败（{type(exc).__name__}）", latency_ms, cleaned_model)
    finally:
        if close_client:
            client.close()


ProbeFn = Callable[..., LLMProbeResult]


class LLMSettingsService:
    """Reads/writes local LLM settings, encrypting the cloud API key in PrivateVaultService."""

    def __init__(
        self,
        *,
        vault: PrivateVaultService,
        config: AppConfig,
        probe_fn: ProbeFn | None = None,
    ) -> None:
        self._vault = vault
        self._config = config
        self._path = config.app_data_dir / _SETTINGS_FILENAME
        self._probe_fn = probe_fn or probe_openai_compatible
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def _load(self) -> StoredLLMSettings:
        if not self._path.exists():
            return StoredLLMSettings()
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            return StoredLLMSettings.model_validate(raw)
        except Exception:
            return StoredLLMSettings()

    def _save(self, record: StoredLLMSettings) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(record.model_dump(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, self._path)

    def get_public(self) -> dict[str, object]:
        record = self._load()
        has_key = bool(record.cloud_api_key_ref)
        local_ready = bool(record.local_base_url and record.local_model)
        cloud_ready = bool(
            record.cloud_api_key_ref and record.cloud_base_url and record.cloud_model
        )
        if record.mode == "local":
            ready = local_ready
        elif record.mode == "cloud":
            ready = cloud_ready
        elif record.mode == "hybrid":
            ready = local_ready or cloud_ready
        else:
            ready = False
        last_test: dict[str, object] | None = None
        if record.last_test_at is not None:
            last_test = {
                "target": record.last_test_target,
                "ok": bool(record.last_test_ok),
                "model": record.last_test_model or "",
                "message": record.last_test_message or "",
                "tested_at": record.last_test_at,
            }
        return {
            "mode": record.mode,
            "local_base_url": record.local_base_url,
            "local_model": record.local_model,
            "cloud_base_url": record.cloud_base_url,
            "cloud_model": record.cloud_model,
            "has_cloud_api_key": has_key,
            "updated_at": record.updated_at,
            "local_ready": local_ready,
            "cloud_ready": cloud_ready,
            "ready": ready,
            "last_test": last_test,
        }

    def _validate_url(self, label: str, value: str) -> str:
        try:
            return validate_provider_base_url(value)
        except PolicyDeniedError as exc:
            raise ApplyAgentError(
                code="INVALID_INPUT",
                safe_message=f"{label}无效：{exc.safe_message}",
                retryable=False,
            ) from exc

    def update(self, payload: dict[str, Any]) -> dict[str, object]:
        with self._lock:
            record = self._load()
            mode = payload.get("mode", record.mode)
            if mode not in ("off", "local", "cloud", "hybrid"):
                raise ApplyAgentError(
                    code="INVALID_INPUT", safe_message="不支持的模型模式", retryable=False
                )
            local_base = self._validate_url(
                "本地模型地址", str(payload.get("local_base_url", record.local_base_url)).strip()
            )
            cloud_base = self._validate_url(
                "云端模型地址", str(payload.get("cloud_base_url", record.cloud_base_url)).strip()
            )
            local_model = str(payload.get("local_model", record.local_model)).strip()
            cloud_model = str(payload.get("cloud_model", record.cloud_model)).strip()
            if not local_model or not cloud_model:
                raise ApplyAgentError(
                    code="INVALID_INPUT", safe_message="模型名称不能为空", retryable=False
                )

            clear_key = bool(payload.get("clear_cloud_api_key"))
            incoming = payload.get("cloud_api_key")
            key_text = str(incoming).strip() if incoming is not None else ""
            existing_ref = record.cloud_api_key_ref
            effective_ref = None if clear_key else existing_ref
            if mode == "cloud" and not effective_ref and not key_text:
                raise ApplyAgentError(
                    code="INVALID_INPUT",
                    safe_message="启用云端模型前请填写 API Key",
                    retryable=False,
                )

            # Mutate vault only after all validation has passed.
            ref = existing_ref
            if clear_key:
                if existing_ref:
                    self._vault.delete_secret(existing_ref)
                ref = None
            if key_text:
                old_ref = ref
                stored = self._vault.store_secret(
                    record_key=_CLOUD_KEY_RECORD,
                    plaintext=key_text,
                    sensitivity=SensitivityLevel.SECRET,
                )
                ref = stored.vault_ref
                if old_ref and old_ref != ref:
                    self._vault.delete_secret(old_ref)

            config_changed = (
                mode != record.mode
                or local_base != record.local_base_url
                or local_model != record.local_model
                or cloud_base != record.cloud_base_url
                or cloud_model != record.cloud_model
                or ref != record.cloud_api_key_ref
            )
            updated = StoredLLMSettings(
                mode=mode,
                local_base_url=local_base,
                local_model=local_model,
                cloud_base_url=cloud_base,
                cloud_model=cloud_model,
                cloud_api_key_ref=ref,
                updated_at=_iso_now(),
                last_test_target=None if config_changed else record.last_test_target,
                last_test_ok=None if config_changed else record.last_test_ok,
                last_test_model=None if config_changed else record.last_test_model,
                last_test_message=None if config_changed else record.last_test_message,
                last_test_at=None if config_changed else record.last_test_at,
            )
            self._save(updated)
            return self.get_public()

    def _cloud_key(self, record: StoredLLMSettings) -> str | None:
        if not record.cloud_api_key_ref:
            return None
        try:
            plaintext, _ = self._vault.decrypt_secret(record.cloud_api_key_ref)
            return plaintext
        except Exception:
            return None

    def build_provider(self, redaction: RedactionGuard) -> BasePlannerProvider | None:
        record = self._load()
        if record.mode == "off":
            return None
        local_provider: BasePlannerProvider | None = None
        cloud_provider: BasePlannerProvider | None = None
        try:
            if record.mode in ("local", "hybrid"):
                local_provider = OpenAICompatibleProvider(
                    base_url=record.local_base_url,
                    api_key=None,
                    model=record.local_model,
                    redaction=redaction,
                    timeout_s=60.0,
                )
            if record.mode in ("cloud", "hybrid"):
                cloud_key = self._cloud_key(record)
                if cloud_key:
                    cloud_provider = OpenAICompatibleProvider(
                        base_url=record.cloud_base_url,
                        api_key=cloud_key,
                        model=record.cloud_model,
                        redaction=redaction,
                        timeout_s=45.0,
                    )
        except Exception:
            return None

        if record.mode == "local":
            return local_provider
        if record.mode == "cloud":
            return cloud_provider
        if local_provider is None:
            return cloud_provider
        # hybrid: local first, cloud fallback when configured
        return FallbackPlannerProvider(primary=local_provider, fallback=cloud_provider)

    def test_connection(
        self,
        *,
        target: LLMTarget,
        base_url: str,
        model: str,
        api_key: str | None = None,
    ) -> dict[str, object]:
        cleaned_base = self._validate_url(
            "本地模型地址" if target == "local" else "云端模型地址", base_url
        )
        cleaned_model = model.strip()
        if not cleaned_model:
            raise ApplyAgentError(
                code="INVALID_INPUT", safe_message="模型名称不能为空", retryable=False
            )
        key: str | None = None
        if target == "cloud":
            key = (api_key or "").strip() or self._cloud_key(self._load())
            if not key:
                return {
                    "ok": False,
                    "target": target,
                    "provider_name": f"openai_compatible:{cleaned_model}",
                    "model": cleaned_model,
                    "message": "尚未配置云端 API Key",
                    "latency_ms": 0,
                }
        result = self._probe_fn(
            base_url=cleaned_base,
            api_key=key,
            model=cleaned_model,
        )
        self._record_test_if_matches(
            target=target,
            base_url=cleaned_base,
            model=cleaned_model,
            used_key=key,
            result=result,
        )
        return result.as_dict(
            target=target,
            provider_name=f"openai_compatible:{cleaned_model}",
        )

    def _record_test_if_matches(
        self,
        *,
        target: LLMTarget,
        base_url: str,
        model: str,
        used_key: str | None,
        result: LLMProbeResult,
    ) -> None:
        """Persist the last real connectivity result only for the saved configuration."""
        with self._lock:
            record = self._load()
            if target == "local":
                matches = record.local_base_url == base_url and record.local_model == model
            else:
                saved_key = self._cloud_key(record)
                matches = bool(
                    saved_key
                    and record.cloud_base_url == base_url
                    and record.cloud_model == model
                    and used_key == saved_key
                )
            if not matches:
                return
            updated = record.model_copy(
                update={
                    "last_test_target": target,
                    "last_test_ok": result.ok,
                    "last_test_model": model,
                    "last_test_message": result.message[:300],
                    "last_test_at": _iso_now(),
                }
            )
            self._save(updated)
