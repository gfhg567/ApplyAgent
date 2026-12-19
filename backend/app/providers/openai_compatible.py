"""OpenAI-compatible planner provider adapter with strict schema & privacy guardrails (S02-07).

Supports both user-configured local runtimes (Ollama / LM Studio at loopback) and cloud
OpenAI-compatible endpoints. Requires HTTPS for non-loopback endpoints, never logs API
keys, and keeps the strict ActionPlan schema + outbound canary firewall.
"""

from __future__ import annotations

import ipaddress
import json
import re
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

from backend.app.domain.exceptions import ApplyAgentError, PolicyDeniedError
from backend.app.policy.redaction import RedactionGuard
from backend.app.providers.context_builder import PlannerContext
from backend.app.providers.schemas import ActionPlan, parse_action_plan

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


def validate_provider_base_url(base_url: str) -> str:
    """Allow loopback HTTP or remote HTTPS only; reject credentials/query/fragment."""
    cleaned = base_url.strip()
    parsed = urlsplit(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise PolicyDeniedError("Provider base_url must be a valid http(s) URL")
    if parsed.username or parsed.password:
        raise PolicyDeniedError("Provider base_url must not embed credentials")
    if parsed.query or parsed.fragment:
        raise PolicyDeniedError("Provider base_url must not include query or fragment")
    if parsed.scheme == "http":
        host = parsed.hostname.lower()
        is_loopback = host in _LOOPBACK_HOSTS
        if not is_loopback:
            try:
                is_loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                is_loopback = False
        if not is_loopback:
            raise PolicyDeniedError("Only HTTPS is allowed for non-loopback model providers")
    return cleaned.rstrip("/")


def _extract_json_text(content: str) -> str:
    match = _JSON_FENCE_RE.match(content)
    return match.group(1) if match else content.strip()


def _content_to_text(content: Any) -> str:
    """Flatten string or multimodal content parts into text for canary scanning."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict):
                if part.get("type") == "text":
                    parts.append(str(part.get("text") or ""))
                elif part.get("type") == "image_url":
                    parts.append("[image]")
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(parts)
    return str(content or "")


def _messages_outbound_text(messages: list[dict[str, Any]]) -> str:
    """Flatten message contents plus assistant tool-call arguments for canary scanning."""
    parts: list[str] = []
    for message in messages:
        text = _content_to_text(message.get("content", ""))
        if text:
            parts.append(text)
        tool_calls = message.get("tool_calls")
        if tool_calls:
            try:
                parts.append(json.dumps(tool_calls, ensure_ascii=False))
            except (TypeError, ValueError):
                parts.append(str(tool_calls))
    return "\n".join(parts)


def _has_image_parts(messages: list[dict[str, Any]]) -> bool:
    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            continue
        if any(
            isinstance(part, dict) and part.get("type") == "image_url"
            for part in content
        ):
            return True
    return False


def _strip_image_parts(
    messages: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    """Replace image parts with a text placeholder for text-only models."""
    changed = False
    stripped: list[dict[str, Any]] = []
    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            stripped.append(message)
            continue
        parts: list[Any] = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "image_url":
                parts.append(
                    {"type": "text", "text": "[截图因当前模型不支持图片输入已省略]"}
                )
                changed = True
            else:
                parts.append(part)
        if parts and all(
            isinstance(part, dict) and part.get("type") == "text" for part in parts
        ):
            stripped.append(
                {
                    **message,
                    "content": "\n".join(
                        str(part.get("text") or "") for part in parts
                    ),
                }
            )
        else:
            stripped.append({**message, "content": parts})
    return stripped, changed


class OpenAICompatibleProvider:
    """Adapter for OpenAI-compatible chat/completions endpoints returning strict ActionPlan JSON."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None = None,
        model: str,
        redaction: RedactionGuard,
        timeout_s: float = 30.0,
        max_schema_retries: int = 2,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._base_url = validate_provider_base_url(base_url)
        if not model or not model.strip():
            raise PolicyDeniedError("Provider model must be configured")
        self._api_key = (api_key or "").strip()
        self._model = model.strip()
        self._redaction = redaction
        self._timeout_s = timeout_s
        self._max_schema_retries = max_schema_retries
        self._http_client = http_client

    @property
    def provider_name(self) -> str:
        return f"openai_compatible:{self._model}"

    def _post_chat(
        self,
        client: httpx.Client,
        messages: list[dict[str, str]],
        *,
        json_mode: bool,
    ) -> dict[str, object]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        payload: dict[str, object] = {
            "model": self._model,
            "temperature": 0,
            "messages": messages,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        resp = client.post(
            f"{self._base_url}/chat/completions",
            headers=headers,
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("response is not a JSON object")
        return data

    def plan_next_action(self, context: PlannerContext) -> ActionPlan:
        # Outbound firewall: refuse transmission if any canary leaked into context
        if self._redaction.find_leaks(context.system_prompt + "\n" + context.user_payload):
            raise PolicyDeniedError(
                "Refusing outbound LLM request: sensitive canary detected in context"
            )

        messages: list[dict[str, str]] = [
            {"role": "system", "content": context.system_prompt},
            {"role": "user", "content": context.user_payload},
        ]

        client = self._http_client or httpx.Client(timeout=self._timeout_s)
        close_client = self._http_client is None
        json_mode = True
        schema_attempts = 0
        try:
            while True:
                try:
                    data = self._post_chat(client, messages, json_mode=json_mode)
                    choices = data.get("choices")
                    if not isinstance(choices, list) or not choices:
                        raise ValueError("missing choices")
                    message = choices[0].get("message") if isinstance(choices[0], dict) else None
                    content = message.get("content") if isinstance(message, dict) else None
                    if not isinstance(content, str):
                        raise ValueError("missing message content")
                except httpx.HTTPStatusError as exc:
                    # Some local runtimes don't support OpenAI response_format=json_object.
                    if json_mode and exc.response.status_code in (400, 422):
                        json_mode = False
                        continue
                    raise ApplyAgentError(
                        code="MODEL_REQUEST_FAILED",
                        safe_message=f"Provider HTTP error: {exc.response.status_code}",
                        retryable=exc.response.status_code >= 500 or exc.response.status_code == 429,
                    ) from exc
                except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
                    raise ApplyAgentError(
                        code="MODEL_REQUEST_FAILED",
                        safe_message=f"Provider request failed: {type(exc).__name__}",
                        retryable=True,
                    ) from exc

                try:
                    plan = parse_action_plan(_extract_json_text(content))
                    if self._redaction.find_leaks(plan.model_dump_json()):
                        raise PolicyDeniedError("Model response leaked sensitive canary")
                    return plan
                except ValidationError:
                    schema_attempts += 1
                    if schema_attempts > self._max_schema_retries:
                        raise ApplyAgentError(
                            code="MODEL_INVALID_OUTPUT",
                            safe_message="Provider returned invalid ActionPlan schema after retry",
                            retryable=False,
                        )
                    messages.append(
                        {
                            "role": "user",
                            "content": "上一次输出不符合 ActionPlan 严格 JSON schema，请仅输出合法的单个 ActionPlan JSON 对象，不得包含额外字段。",
                        }
                    )
        finally:
            if close_client:
                client.close()

    def chat_completion(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        max_tokens: int = 2000,
    ) -> str:
        """Free-form AI assistant chat (JSON tool protocol, optional images, canary firewall)."""
        outbound_text = system_prompt + "\n" + "\n".join(
            _content_to_text(m.get("content", "")) for m in messages
        )
        if self._redaction.find_leaks(outbound_text):
            raise PolicyDeniedError(
                "Refusing outbound AI chat request: sensitive canary detected in context"
            )
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        request_messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            *messages,
        ]
        has_images = _has_image_parts(request_messages)
        image_fallback_attempted = False
        client = self._http_client or httpx.Client(timeout=self._timeout_s)
        close_client = self._http_client is None
        try:
            while True:
                payload: dict[str, object] = {
                    "model": self._model,
                    "temperature": 0.2,
                    "max_tokens": max_tokens,
                    "messages": request_messages,
                }
                try:
                    resp = client.post(
                        f"{self._base_url}/chat/completions",
                        headers=headers,
                        json=payload,
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    break
                except httpx.HTTPStatusError as exc:
                    status_code = exc.response.status_code
                    if (
                        status_code in (400, 422)
                        and has_images
                        and not image_fallback_attempted
                    ):
                        stripped, changed = _strip_image_parts(request_messages)
                        if changed:
                            request_messages = stripped
                            has_images = False
                            image_fallback_attempted = True
                            continue
                    raise ApplyAgentError(
                        code="MODEL_REQUEST_FAILED",
                        safe_message=f"Provider HTTP error: {status_code}",
                        retryable=status_code >= 500 or status_code == 429,
                    ) from exc
                except (httpx.HTTPError, ValueError) as exc:
                    raise ApplyAgentError(
                        code="MODEL_REQUEST_FAILED",
                        safe_message=f"Provider request failed: {type(exc).__name__}",
                        retryable=True,
                    ) from exc
            choices = data.get("choices") if isinstance(data, dict) else None
            if not isinstance(choices, list) or not choices:
                raise ApplyAgentError(
                    code="MODEL_INVALID_OUTPUT",
                    safe_message="Provider returned no chat choices",
                    retryable=False,
                )
            message = choices[0].get("message") if isinstance(choices[0], dict) else None
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, str) or not content.strip():
                raise ApplyAgentError(
                    code="MODEL_INVALID_OUTPUT",
                    safe_message="Provider returned empty chat reply",
                    retryable=False,
                )
            clean = content.strip()
            if self._redaction.find_leaks(clean):
                raise PolicyDeniedError("AI chat reply leaked sensitive canary")
            return clean[:12000]
        finally:
            if close_client:
                client.close()

    def tool_chat_completion(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int = 2000,
        tool_choice: str = "auto",
    ) -> dict[str, Any]:
        """Native OpenAI-compatible function calling for the AI assistant agent.

        Returns ``{"content": str, "tool_calls": [{"id", "name", "arguments"}]}``.
        Raises ``MODEL_TOOL_CALL_UNSUPPORTED`` when the endpoint rejects tool calling so
        the caller can transparently fall back to the JSON ReAct protocol.
        """
        outbound_text = system_prompt + "\n" + _messages_outbound_text(messages)
        if self._redaction.find_leaks(outbound_text):
            raise PolicyDeniedError(
                "Refusing outbound AI tool request: sensitive canary detected in context"
            )
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        request_messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            *messages,
        ]
        has_images = _has_image_parts(request_messages)
        image_fallback_attempted = False
        client = self._http_client or httpx.Client(timeout=self._timeout_s)
        close_client = self._http_client is None
        try:
            while True:
                payload: dict[str, object] = {
                    "model": self._model,
                    "temperature": 0.2,
                    "max_tokens": max_tokens,
                    "messages": request_messages,
                    "tools": tools,
                    "tool_choice": tool_choice,
                }
                try:
                    resp = client.post(
                        f"{self._base_url}/chat/completions",
                        headers=headers,
                        json=payload,
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    break
                except httpx.HTTPStatusError as exc:
                    status_code = exc.response.status_code
                    if (
                        status_code in (400, 422)
                        and has_images
                        and not image_fallback_attempted
                    ):
                        stripped, changed = _strip_image_parts(request_messages)
                        if changed:
                            request_messages = stripped
                            has_images = False
                            image_fallback_attempted = True
                            continue
                    if status_code in (400, 404, 422):
                        raise ApplyAgentError(
                            code="MODEL_TOOL_CALL_UNSUPPORTED",
                            safe_message=f"模型服务不支持工具调用（{status_code}）",
                            retryable=False,
                        ) from exc
                    raise ApplyAgentError(
                        code="MODEL_REQUEST_FAILED",
                        safe_message=f"Provider HTTP error: {status_code}",
                        retryable=status_code >= 500 or status_code == 429,
                    ) from exc
                except (httpx.HTTPError, ValueError) as exc:
                    raise ApplyAgentError(
                        code="MODEL_REQUEST_FAILED",
                        safe_message=f"Provider request failed: {type(exc).__name__}",
                        retryable=True,
                    ) from exc

            choices = data.get("choices") if isinstance(data, dict) else None
            if not isinstance(choices, list) or not choices:
                raise ApplyAgentError(
                    code="MODEL_INVALID_OUTPUT",
                    safe_message="Provider returned no chat choices",
                    retryable=False,
                )
            message = choices[0].get("message") if isinstance(choices[0], dict) else None
            if not isinstance(message, dict):
                raise ApplyAgentError(
                    code="MODEL_INVALID_OUTPUT",
                    safe_message="Provider returned invalid chat message",
                    retryable=False,
                )
            raw_content = message.get("content")
            content = raw_content.strip() if isinstance(raw_content, str) else ""
            normalized_calls: list[dict[str, Any]] = []
            raw_calls = message.get("tool_calls")
            if isinstance(raw_calls, list):
                for index, raw_call in enumerate(raw_calls[:8]):
                    if not isinstance(raw_call, dict):
                        continue
                    function = (
                        raw_call.get("function")
                        if isinstance(raw_call.get("function"), dict)
                        else {}
                    )
                    name = str(function.get("name") or raw_call.get("name") or "").strip()
                    if not name:
                        continue
                    raw_args = function.get("arguments", raw_call.get("arguments"))
                    args: dict[str, Any] = {}
                    if isinstance(raw_args, dict):
                        args = raw_args
                    elif isinstance(raw_args, str) and raw_args.strip():
                        try:
                            parsed_args = json.loads(raw_args)
                            if isinstance(parsed_args, dict):
                                args = parsed_args
                        except (ValueError, TypeError):
                            args = {}
                    normalized_calls.append(
                        {
                            "id": str(raw_call.get("id") or f"call_{index + 1}"),
                            "name": name,
                            "arguments": args,
                        }
                    )
            serialized = json.dumps(
                {"content": content, "tool_calls": normalized_calls},
                ensure_ascii=False,
            )
            if self._redaction.find_leaks(serialized):
                raise PolicyDeniedError("AI tool reply leaked sensitive canary")
            return {"content": content[:12000], "tool_calls": normalized_calls}
        finally:
            if close_client:
                client.close()
