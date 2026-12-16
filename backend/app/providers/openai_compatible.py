"""OpenAI-compatible planner provider adapter with strict schema & privacy guardrails (S02-07).

NOTE: In Sprint 02 this adapter is contract-verified against local mock HTTP / replay
fixtures only. Real cloud LLM accuracy is NOT claimed until separately evaluated with
user-approved provider credentials and budget (AGENTS.md §5).
"""

from __future__ import annotations

import httpx
from pydantic import ValidationError

from backend.app.domain.exceptions import ApplyAgentError, PolicyDeniedError
from backend.app.policy.redaction import RedactionGuard
from backend.app.providers.context_builder import PlannerContext
from backend.app.providers.schemas import ActionPlan, parse_action_plan


class OpenAICompatibleProvider:
    """Adapter for OpenAI-compatible chat/completions endpoints returning strict ActionPlan JSON."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        redaction: RedactionGuard,
        timeout_s: float = 20.0,
        max_schema_retries: int = 1,
        http_client: httpx.Client | None = None,
    ) -> None:
        if not base_url.startswith(("http://", "https://")):
            raise PolicyDeniedError("Provider base_url must use http or https")
        if not api_key or not model:
            raise PolicyDeniedError("Provider api_key and model must be configured")
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._redaction = redaction
        self._timeout_s = timeout_s
        self._max_schema_retries = max_schema_retries
        self._http_client = http_client

    @property
    def provider_name(self) -> str:
        return f"openai_compatible:{self._model}"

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
        try:
            for attempt in range(self._max_schema_retries + 1):
                try:
                    resp = client.post(
                        f"{self._base_url}/chat/completions",
                        headers={
                            "Authorization": f"Bearer {self._api_key}",
                            "Content-Type": "application/json",
                        },
                        json={
                            "model": self._model,
                            "temperature": 0,
                            "response_format": {"type": "json_object"},
                            "messages": messages,
                        },
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    content = data["choices"][0]["message"]["content"]
                except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
                    raise ApplyAgentError(
                        code="MODEL_REQUEST_FAILED",
                        safe_message=f"Provider request failed: {type(exc).__name__}",
                        retryable=True,
                    ) from exc

                try:
                    plan = parse_action_plan(content)
                    if self._redaction.find_leaks(plan.model_dump_json()):
                        raise PolicyDeniedError("Model response leaked sensitive canary")
                    return plan
                except ValidationError:
                    if attempt >= self._max_schema_retries:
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

        raise ApplyAgentError(
            code="MODEL_INVALID_OUTPUT",
            safe_message="Provider failed to return valid ActionPlan",
            retryable=False,
        )
