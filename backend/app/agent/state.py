"""Sanitized LangGraph AgentState schema (08_Agent §3).

SECURITY INVARIANT: AgentState persists ONLY opaque references and sanitized metadata
into `checkpoints.sqlite`. It NEVER stores raw DOM, raw screenshots, plaintext private/secret
values, raw model messages, or browser objects.
"""

from __future__ import annotations

import json
from typing import TypedDict

from backend.app.domain.exceptions import PolicyDeniedError
from backend.app.policy.redaction import RedactionGuard


class AgentState(TypedDict):
    task_id: str
    thread_id: str
    observation_id: str | None
    page_fingerprint: str | None
    page_kind: str
    field_progress: dict[str, str]
    pending_request_id: str | None
    pending_field_key: str | None
    pending_field_label: str | None
    pending_request_kind: str | None
    pending_question: str | None
    pending_suggestion: str | None
    pending_interaction: str | None
    # Safe SMS control metadata only: {"can_send": bool, "send_label": str|None, "has_phone_input": bool}
    pending_sms_controls: dict[str, object] | None
    plan_action_json: str | None
    review_id: str | None
    review_revision: int | None
    action_budget: int
    no_progress_count: int
    failure_counts: dict[str, int]
    last_error_code: str | None
    last_tool_status: str | None
    last_tool_code: str | None
    used_attachment_refs: list[str]
    recent_results: list[dict[str, str]]
    next_route: str
    navigated: bool
    done: bool


def initial_agent_state(
    *,
    task_id: str,
    thread_id: str,
    action_budget: int = 30,
    navigated: bool = False,
) -> AgentState:
    return AgentState(
        task_id=task_id,
        thread_id=thread_id,
        observation_id=None,
        page_fingerprint=None,
        page_kind="unknown",
        field_progress={},
        pending_request_id=None,
        pending_field_key=None,
        pending_field_label=None,
        pending_request_kind=None,
        pending_question=None,
        pending_suggestion=None,
        pending_interaction=None,
        pending_sms_controls=None,
        plan_action_json=None,
        review_id=None,
        review_revision=None,
        action_budget=action_budget,
        no_progress_count=0,
        failure_counts={},
        last_error_code=None,
        last_tool_status=None,
        last_tool_code=None,
        used_attachment_refs=[],
        recent_results=[],
        next_route="initialize",
        navigated=navigated,
        done=False,
    )


def assert_state_sanitized(state: dict[str, object], redaction: RedactionGuard) -> None:
    """Defense-in-depth check preventing any sensitive canary from entering checkpoints.sqlite."""
    blob = json.dumps(state, ensure_ascii=False, sort_keys=True, default=str)
    leaks = redaction.find_leaks(blob)
    if leaks:
        raise PolicyDeniedError(
            f"Refusing to persist AgentState containing sensitive canary: {leaks}"
        )
