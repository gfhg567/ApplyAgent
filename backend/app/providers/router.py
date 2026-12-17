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
