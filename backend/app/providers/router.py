"""Hybrid planner router: local model first, optional cloud fallback on transient/model errors."""

from __future__ import annotations

from backend.app.domain.exceptions import ApplyAgentError, PolicyDeniedError
from backend.app.providers.base import BasePlannerProvider
from backend.app.providers.context_builder import PlannerContext
from backend.app.providers.schemas import ActionPlan


class FallbackPlannerProvider:
    """Try the primary provider, then fall back only on configuration/request/schema failures.

    PolicyDeniedError (outbound canary leak / policy violation) is never swallowed or retried
    against another provider.
    """

    def __init__(
        self,
        *,
        primary: BasePlannerProvider,
        fallback: BasePlannerProvider | None = None,
    ) -> None:
        self._primary = primary
        self._fallback = fallback

    @property
    def provider_name(self) -> str:
        if self._fallback is None:
            return self._primary.provider_name
        return f"hybrid:{self._primary.provider_name}|{self._fallback.provider_name}"

    def plan_next_action(self, context: PlannerContext) -> ActionPlan:
        try:
            return self._primary.plan_next_action(context)
        except PolicyDeniedError:
            raise
        except ApplyAgentError:
            if self._fallback is None:
                raise
            return self._fallback.plan_next_action(context)

    def choose_option(self, **kwargs: object) -> dict[str, object] | None:
        """Model-assisted option matching with the same local-first/cloud-fallback semantics."""
        try:
            method = getattr(self._primary, "choose_option", None)
            if not callable(method):
                raise AttributeError("primary provider does not support option matching")
            return method(**kwargs)
        except PolicyDeniedError:
            raise
        except (ApplyAgentError, AttributeError):
            if self._fallback is None:
                return None
            method = getattr(self._fallback, "choose_option", None)
            if not callable(method):
                return None
            return method(**kwargs)

    def suggest_missing_field(self, **kwargs: object) -> dict[str, object] | None:
        """Model-drafted missing-field follow-up with local-first/cloud-fallback semantics."""
        try:
            method = getattr(self._primary, "suggest_missing_field", None)
            if not callable(method):
                raise AttributeError("primary provider does not support missing-field drafting")
            return method(**kwargs)
        except PolicyDeniedError:
            raise
        except (ApplyAgentError, AttributeError):
            if self._fallback is None:
                return None
            method = getattr(self._fallback, "suggest_missing_field", None)
            if not callable(method):
                return None
            return method(**kwargs)

    def chat_completion(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, str]],
        max_tokens: int = 1200,
    ) -> str:
        """AI assistant chat with the same local-first/cloud-fallback semantics."""
        try:
            return self._primary.chat_completion(  # type: ignore[attr-defined]
                system_prompt=system_prompt,
                messages=messages,
                max_tokens=max_tokens,
            )
        except PolicyDeniedError:
            raise
        except (ApplyAgentError, AttributeError):
            if self._fallback is None:
                raise
            return self._fallback.chat_completion(  # type: ignore[attr-defined]
                system_prompt=system_prompt,
                messages=messages,
                max_tokens=max_tokens,
            )

    def tool_chat_completion(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, object]],
        tools: list[dict[str, object]],
        max_tokens: int = 2000,
        tool_choice: str = "auto",
    ) -> dict[str, object]:
        """Native tool calling with local-first / cloud-fallback semantics."""
        try:
            method = getattr(self._primary, "tool_chat_completion", None)
            if not callable(method):
                raise AttributeError("primary provider does not support tool calling")
            return method(
                system_prompt=system_prompt,
                messages=messages,
                tools=tools,
                max_tokens=max_tokens,
                tool_choice=tool_choice,
            )
        except PolicyDeniedError:
            raise
        except (ApplyAgentError, AttributeError):
            if self._fallback is None:
                raise
            method = getattr(self._fallback, "tool_chat_completion", None)
            if not callable(method):
                raise ApplyAgentError(
                    code="MODEL_TOOL_CALL_UNSUPPORTED",
                    safe_message="当前模型不支持工具调用",
                    retryable=False,
                )
            return method(
                system_prompt=system_prompt,
                messages=messages,
                tools=tools,
                max_tokens=max_tokens,
                tool_choice=tool_choice,
            )
