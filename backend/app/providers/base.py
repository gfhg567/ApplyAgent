"""Base planner provider protocol and offline FakeReplayProvider for contract testing."""

from __future__ import annotations

from typing import Protocol

from pydantic import ValidationError

from backend.app.domain.exceptions import ApplyAgentError, PolicyDeniedError
from backend.app.policy.redaction import RedactionGuard
from backend.app.providers.context_builder import PlannerContext
from backend.app.providers.schemas import ActionPlan, parse_action_plan


class BasePlannerProvider(Protocol):
    """Pluggable provider contract returning a strictly validated ActionPlan."""

    @property
    def provider_name(self) -> str: ...

    def plan_next_action(self, context: PlannerContext) -> ActionPlan: ...


class FakeReplayProvider:
    """Deterministic offline provider replaying scripted JSON responses for contract tests."""

    def __init__(
        self,
        *,
        responses: list[str | dict[str, object]],
        redaction: RedactionGuard,
        max_schema_retries: int = 2,
    ) -> None:
        self._responses = list(responses)
        self._redaction = redaction
        self._max_schema_retries = max_schema_retries
        self.calls_received: list[PlannerContext] = []

    @property
    def provider_name(self) -> str:
        return "offline:fake_replay"

    def plan_next_action(self, context: PlannerContext) -> ActionPlan:
        # Inbound/outbound canary check even on offline provider
        if self._redaction.find_leaks(context.user_payload):
            raise PolicyDeniedError("Sensitive canary detected in provider input")
        self.calls_received.append(context)

        attempts = 0
        while attempts <= self._max_schema_retries:
            if not self._responses:
                raise ApplyAgentError(
                    code="MODEL_INVALID_OUTPUT",
                    safe_message="Replay provider exhausted scripted responses",
                    retryable=False,
                )
            raw = self._responses.pop(0)
            attempts += 1
            try:
                plan = parse_action_plan(raw)
                # Ensure model output itself never echoes a registered secret canary
                if self._redaction.find_leaks(plan.model_dump_json()):
                    raise PolicyDeniedError("Model output contained sensitive canary")
                return plan
            except ValidationError:
                if attempts > self._max_schema_retries:
                    raise ApplyAgentError(
                        code="MODEL_INVALID_OUTPUT",
                        safe_message="Model output failed ActionPlan schema validation after retries",
                        retryable=False,
                    )
        raise ApplyAgentError(
            code="MODEL_INVALID_OUTPUT",
            safe_message="Model output validation failed",
            retryable=False,
        )
