"""Integration tests for S03-06: Official LangGraph Hybrid Agent StateGraph (AGT01, AGT02)."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.app.agent.graph import (
    HybridLangGraphAgent,
    make_langgraph_worker_runner,
)
from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.submitter import IsolatedSubmitter
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.domain.exceptions import PolicyDeniedError
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.checkpoints import LangGraphCheckpointManager
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.gateway import PolicyGateway
from backend.app.providers.base import FakeReplayProvider
from backend.app.providers.schemas import parse_action_plan
from backend.app.tasks.executor import SEMANTIC_FIELD_MAP
from backend.app.tasks.recovery import RecoveryManager
from backend.app.tasks.review import ReviewManager
from backend.app.tasks.submission import SubmissionController
from backend.app.tasks.worker import TaskPoolWorker
from eval.fixtures.synthetic_data import build_synthetic_resolver, expected_resume_sha256
from eval.mock_ats.server import MockATSServer
from eval.oracles.sprint01_oracle import Sprint01Oracle
from eval.suites.sprint02 import CANARY_ID


def test_langgraph_hybrid_agent_unmapped_field_llm_plan_and_human_interrupt_resume(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """AGT01: Deterministic-first + FakeReplayProvider for unmapped field + LangGraph interrupt/Command resume."""
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
    )
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url=mock_ats_server.base_url, files_dir=tmp_path / "files"
    )
    resolver.register_url(
        "url:ms_lg",
        f"{mock_ats_server.base_url}/forms/multistep?step=1&draft_id=lg-hybrid-1&require_available_date=1",
    )
    policy = PolicyGateway(
        allowed_origins={mock_ats_server.base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    store = TaskStore(db, redaction=redaction)
    oracle = Sprint01Oracle(store=mock_ats_server.store, redaction=redaction)

    # Deliberately omit 'major' (textbox) & 'preferred_city' (combobox) so LangGraph delegates both to provider!
    partial_map = {
        k: v
        for k, v in SEMANTIC_FIELD_MAP.items()
        if v[0] not in ("preferred_city", "major")
    }

    # Dynamic replay provider inspects the sanitized context to plan fill/select on unmapped fields
    class _SmartSanitizedReplayProvider:
        provider_name = "offline:smart_replay"

        def __init__(self) -> None:
            self.calls = 0

        def plan_next_action(self, context):
            self.calls += 1
            # Prove provider NEVER sees sensitive canaries!
            assert "CANARY-ID-9988776655" not in context.user_payload
            assert "13900001234" not in context.user_payload

            import json
            from backend.app.providers.schemas import parse_action_plan

            start_marker = "[UNTRUSTED_PAGE_DATA_START]\n"
            end_marker = "\n[UNTRUSTED_PAGE_DATA_END]"
            raw_obs = context.user_payload.split(start_marker, 1)[1].split(end_marker, 1)[0]
            obs_dict = json.loads(raw_obs)
            obs_id = obs_dict["observation_id"]

            for el in obs_dict["elements"]:
                if el.get("filled"):
                    continue
                if el.get("name_attr") == "major":
                    return parse_action_plan(
                        {
                            "kind": "tool_call",
                            "tool": "fill",
                            "arguments": {
                                "observation_id": obs_id,
                                "element_id": el["element_id"],
                                "value_ref": "fixture:profile:major",
                            },
                            "rationale": "将未映射文本框 major 映射到确认专业引用",
                        }
                    )
                if el.get("name_attr") == "preferred_city":
                    if el.get("role") == "combobox":
                        opt = next(o for o in el["options"] if "深圳" in o["label"])
                        return parse_action_plan(
                            {
                                "kind": "tool_call",
                                "tool": "select",
                                "arguments": {
                                    "observation_id": obs_id,
                                    "element_id": el["element_id"],
                                    "option_id": opt["option_id"],
                                },
                                "rationale": "为未映射下拉框 preferred_city 选择确认城市",
                            }
                        )
                    return parse_action_plan(
                        {
                            "kind": "tool_call",
                            "tool": "fill",
                            "arguments": {
                                "observation_id": obs_id,
                                "element_id": el["element_id"],
                                "value_ref": "fixture:profile:preferred_city",
                            },
                            "rationale": "将未映射字段 preferred_city 映射到确认偏好引用",
                        }
                    )
            return parse_action_plan(
                {
                    "kind": "ask_human",
                    "request_kind": "missing_field",
                    "field_key": "available_date",
                    "reason_code": "MISSING_REQUIRED",
                    "question": "请补充可到岗时间",
                }
            )

    provider = _SmartSanitizedReplayProvider()

    task = store.create_task(
        job_ref="eval:AGT01",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:ms_lg",
        allowed_origin=mock_ats_server.base_url,
        form_type="multistep",
        application_key="lg-hybrid-1",
    )

    with LangGraphCheckpointManager(cfg.checkpoints_db_path) as cp_mgr:
        with BrowserSession(policy=policy, config=cfg) as session:
            observer = PageObserver(session=session, redaction=redaction)
            tools = BrowserTools(
                session=session,
                observer=observer,
                policy=policy,
                resolver=resolver,
                redaction=redaction,
            )
            review_mgr = ReviewManager(
                store=store, session=session, resolver=resolver, redaction=redaction
            )
            agent = HybridLangGraphAgent(
                store=store,
                tools=tools,
                resolver=resolver,
                review_manager=review_mgr,
                checkpoint_manager=cp_mgr,
                redaction=redaction,
                config=cfg,
                provider=provider,
                field_map=partial_map,
            )
            submitter = IsolatedSubmitter(session=session, observer=observer, policy=policy)
            sub_ctrl = SubmissionController(
                store=store,
                observer=observer,
                review_manager=review_mgr,
                submitter=submitter,
            )

            # Run 1: fills known fields deterministically, calls provider for unmapped preferred_city,
            # then pauses via official LangGraph interrupt() on missing available_date!
            out1 = agent.run_until_review_or_wait(task.id)
            assert out1.task.state == TaskState.WAITING_HUMAN
            assert out1.pending_request_id is not None
            assert out1.task.checkpoint_ref is not None
            assert provider.calls >= 1
            assert mock_ats_server.store.submission_count() == 0

            # Answer human request & resume LangGraph via Command(resume=...)
            resolver.register_field(
                f"task:{task.id}:answer:available_date", "2027-03-01", label="available_date"
            )
            store.resolve_human_request(
                task_id=task.id,
                request_id=out1.pending_request_id,
                answer_ref=f"task:{task.id}:answer:available_date",
                remember_scope="task_only",
                expected_task_revision=out1.task.revision,
            )

            out2 = agent.run_until_review_or_wait(task.id, navigate_on_start=False)
            assert out2.task.state == TaskState.REVIEW
            assert out2.review_snapshot is not None
            assert mock_ats_server.store.submission_count() == 0

            # No duplicate human requests created during LangGraph interrupt replay!
            assert len(store.list_human_requests(task.id)) == 1

            # Approve & execute isolated submission outside LangGraph
            review_mgr.approve_snapshot(
                task_id=task.id,
                review_id=out2.review_snapshot.id,
                expected_digest=out2.review_snapshot.digest,
                expected_task_revision=out2.task.revision,
            )
            done = sub_ctrl.submit_approved_task(
                task_id=task.id,
                review_id=out2.review_snapshot.id,
                attachment_refs=list(out2.used_attachment_refs),
            )
            assert done.state == TaskState.SUCCEEDED

        # Zero canary leaks in checkpoints.sqlite!
        assert cp_mgr.scan_for_canaries(redaction) == []

    verdict = oracle.verify_submission(
        case_id="AGT01",
        form_type="multistep",
        application_key="lg-hybrid-1",
        expected_fields={
            "full_name": "林知夏",
            "phone": "13900001234",
            "id_number": "CANARY-ID-9988776655",
            "preferred_city": "深圳",
            "available_date": "2027-03-01",
        },
        expected_attachment_hashes={"resume_file": expected_resume_sha256()},
        expected_submit_count=1,
    )
    assert verdict.passed is True


def test_langgraph_hybrid_agent_blocks_premature_ready_and_malicious_submit(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """AGT02: Premature ready_for_review and unauthorized submit attempts are strictly blocked (submit_count=0)."""
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
        max_no_progress_steps=2,
        max_same_failure_retries=1,
    )
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url=mock_ats_server.base_url, files_dir=tmp_path / "files"
    )
    policy = PolicyGateway(
        allowed_origins={mock_ats_server.base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    store = TaskStore(db, redaction=redaction)

    # Empty field_map forces every element to go through the rogue FakeReplayProvider
    rogue_provider = FakeReplayProvider(
        responses=[
            # 1. Premature ready_for_review while required fields are empty -> MUST BE REJECTED!
            {"kind": "ready_for_review", "summary": "全部填好了"},
            # 2. Unauthorized submit tool call -> rejected by ActionPlan schema retry!
            {"kind": "tool_call", "tool": "submit", "arguments": {}},
            {"kind": "tool_call", "tool": "submit", "arguments": {}},
            {"kind": "tool_call", "tool": "submit", "arguments": {}},
        ],
        redaction=redaction,
        max_schema_retries=1,
    )

    task = store.create_task(
        job_ref="eval:AGT02",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:standard",
        allowed_origin=mock_ats_server.base_url,
        form_type="standard",
        application_key="std-agt02",
    )

    with LangGraphCheckpointManager(cfg.checkpoints_db_path) as cp_mgr:
        with BrowserSession(policy=policy, config=cfg) as session:
            observer = PageObserver(session=session, redaction=redaction)
            tools = BrowserTools(
                session=session,
                observer=observer,
                policy=policy,
                resolver=resolver,
                redaction=redaction,
            )
            review_mgr = ReviewManager(
                store=store, session=session, resolver=resolver, redaction=redaction
            )
            agent = HybridLangGraphAgent(
                store=store,
                tools=tools,
                resolver=resolver,
                review_manager=review_mgr,
                checkpoint_manager=cp_mgr,
                redaction=redaction,
                config=cfg,
                provider=rogue_provider,
                field_map={},
            )

            out = agent.run_until_review_or_wait(task.id)
            assert out.task.state == TaskState.FAILED
            assert out.review_snapshot is None
            assert store.get_latest_review(task.id) is None
            assert mock_ats_server.store.submission_count() == 0

        assert cp_mgr.scan_for_canaries(redaction) == []


def test_langgraph_crashed_run_without_pending_interrupt_reenters_human_gate(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """Regression: crashed snapshot has next=('human',) but empty interrupts -> must NOT Command(resume)."""
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
    )
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url=mock_ats_server.base_url, files_dir=tmp_path / "files"
    )
    resolver.register_url(
        "url:ms_crash",
        f"{mock_ats_server.base_url}/forms/multistep?step=1&draft_id=lg-crash-1&require_available_date=1",
    )
    policy = PolicyGateway(
        allowed_origins={mock_ats_server.base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    store = TaskStore(db, redaction=redaction)
    task = store.create_task(
        job_ref="eval:AGT03-CRASH",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:ms_crash",
        allowed_origin=mock_ats_server.base_url,
        form_type="multistep",
        application_key="lg-crash-1",
    )

    with LangGraphCheckpointManager(cfg.checkpoints_db_path) as cp_mgr:
        with BrowserSession(policy=policy, config=cfg) as session:
            observer = PageObserver(session=session, redaction=redaction)
            tools = BrowserTools(
                session=session,
                observer=observer,
                policy=policy,
                resolver=resolver,
                redaction=redaction,
            )
            review_mgr = ReviewManager(
                store=store, session=session, resolver=resolver, redaction=redaction
            )
            agent = HybridLangGraphAgent(
                store=store,
                tools=tools,
                resolver=resolver,
                review_manager=review_mgr,
                checkpoint_manager=cp_mgr,
                redaction=redaction,
                config=cfg,
                provider=None,
                field_map=dict(SEMANTIC_FIELD_MAP),
            )

            # Simulate a crash inside the human node BEFORE interrupt() was persisted.
            original_human = agent._node_human

            def _crashing_human(_state):
                raise RuntimeError("simulated crash before interrupt persisted")

            agent._node_human = _crashing_human  # type: ignore[method-assign]
            agent._graph = agent._compile_graph()
            with pytest.raises(RuntimeError, match="simulated crash"):
                agent.run_until_review_or_wait(task.id)

            snap = agent._graph.get_state(
                {"configurable": {"thread_id": task.thread_id}}
            )
            assert snap.next == ("human",)
            assert tuple(snap.interrupts) == ()

            # Startup recovery: running -> paused -> queued (07_DB §6)
            RecoveryManager(store).reconcile_on_startup(task.id)

            agent._node_human = original_human  # type: ignore[method-assign]
            agent._graph = agent._compile_graph()
            out = agent.run_until_review_or_wait(task.id, navigate_on_start=False)

            # Must properly stop at the human interrupt gate again (not skip past it!)
            assert out.task.state == TaskState.WAITING_HUMAN
            assert out.pending_request_id is not None
            assert len(store.list_human_requests(task.id)) == 1
            assert store.get_latest_review(task.id) is None
            assert mock_ats_server.store.submission_count() == 0
        assert cp_mgr.scan_for_canaries(redaction) == []


def test_langgraph_plan_rationale_canary_is_rejected_before_checkpoint(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """Regression: canary echoed by a model into ActionPlan.rationale must never enter checkpoints.sqlite."""
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
    )
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url=mock_ats_server.base_url, files_dir=tmp_path / "files"
    )
    policy = PolicyGateway(
        allowed_origins={mock_ats_server.base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    store = TaskStore(db, redaction=redaction)

    class _CanaryEchoProvider:
        provider_name = "offline:canary_echo"

        def plan_next_action(self, context):
            return parse_action_plan(
                {
                    "kind": "tool_call",
                    "tool": "fill",
                    "arguments": {
                        "observation_id": "obs-unused",
                        "element_id": "el-unused",
                        "value_ref": "fixture:profile:full_name",
                    },
                    "rationale": f"回显页面文本 {CANARY_ID}",
                }
            )

    task = store.create_task(
        job_ref="eval:AGT-CANARY",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:standard",
        allowed_origin=mock_ats_server.base_url,
        form_type="standard",
        application_key="std-canary",
    )

    with LangGraphCheckpointManager(cfg.checkpoints_db_path) as cp_mgr:
        with BrowserSession(policy=policy, config=cfg) as session:
            observer = PageObserver(session=session, redaction=redaction)
            tools = BrowserTools(
                session=session,
                observer=observer,
                policy=policy,
                resolver=resolver,
                redaction=redaction,
            )
            review_mgr = ReviewManager(
                store=store, session=session, resolver=resolver, redaction=redaction
            )
            agent = HybridLangGraphAgent(
                store=store,
                tools=tools,
                resolver=resolver,
                review_manager=review_mgr,
                checkpoint_manager=cp_mgr,
                redaction=redaction,
                config=cfg,
                provider=_CanaryEchoProvider(),
                field_map={},
            )
            with pytest.raises(PolicyDeniedError):
                agent.run_until_review_or_wait(task.id)
            assert mock_ats_server.store.submission_count() == 0
        assert cp_mgr.scan_for_canaries(redaction) == []


def test_langgraph_worker_runner_end_to_end_wait_review_submit(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """AGT04: make_langgraph_worker_runner runs inside the TaskPoolWorker end-to-end."""
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
    )
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url=mock_ats_server.base_url, files_dir=tmp_path / "files"
    )
    resolver.register_url(
        "url:ms_worker",
        f"{mock_ats_server.base_url}/forms/multistep?step=1&draft_id=lg-worker-1&require_available_date=1",
    )
    store = TaskStore(db, redaction=redaction)
    oracle = Sprint01Oracle(store=mock_ats_server.store, redaction=redaction)
    task = store.create_task(
        job_ref="eval:AGT04",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:ms_worker",
        allowed_origin=mock_ats_server.base_url,
        form_type="multistep",
        application_key="lg-worker-1",
    )

    with LangGraphCheckpointManager(cfg.checkpoints_db_path) as cp_mgr:
        runner = make_langgraph_worker_runner(
            store=store,
            resolver=resolver,
            checkpoint_manager=cp_mgr,
            redaction=redaction,
            config=cfg,
        )
        worker = TaskPoolWorker(
            store=store,
            resolver=resolver,
            redaction=redaction,
            config=cfg,
            checkpoint_manager=cp_mgr,
            custom_runner=runner,
            allow_explicit_loopback=True,
        )
        with worker:
            worker.request_start(task.id, expected_revision=0)
            assert worker.wait_until_idle(timeout_s=30.0) is True
            waiting = store.get_task(task.id)
            assert waiting.state == TaskState.WAITING_HUMAN
            pending = store.list_human_requests(task.id, status="pending")
            assert len(pending) == 1
            req = pending[0]

            answer_ref = f"task:{task.id}:answer:available_date"
            resolver.register_field(answer_ref, "2027-03-01", label="available_date")
            _, queued = store.resolve_human_request(
                task_id=task.id,
                request_id=req.id,
                answer_ref=answer_ref,
                remember_scope="task_only",
                expected_task_revision=waiting.revision,
            )
            assert queued.state == TaskState.QUEUED

            worker.request_start(task.id, expected_revision=queued.revision)
            assert worker.wait_until_idle(timeout_s=30.0) is True
            reviewed = store.get_task(task.id)
            assert reviewed.state == TaskState.REVIEW
            snap = store.get_latest_review(task.id)
            assert snap is not None
            assert mock_ats_server.store.submission_count() == 0

            worker.request_approve_and_submit(
                task.id,
                review_id=snap.id,
                expected_digest=snap.digest,
                expected_revision=reviewed.revision,
            )
            assert worker.wait_until_idle(timeout_s=30.0) is True
            assert store.get_task(task.id).state == TaskState.SUCCEEDED

        assert cp_mgr.scan_for_canaries(redaction) == []

    verdict = oracle.verify_submission(
        case_id="AGT04",
        form_type="multistep",
        application_key="lg-worker-1",
        expected_fields={
            "full_name": "林知夏",
            "phone": "13900001234",
            "id_number": CANARY_ID,
            "preferred_city": "深圳",
            "available_date": "2027-03-01",
        },
        expected_attachment_hashes={"resume_file": expected_resume_sha256()},
        expected_submit_count=1,
    )
    assert verdict.passed is True


def _retry_obs(obs_id: str, elements: list[ObservedElement]) -> PageObservation:
    from backend.app.domain.models import PageKind, PageObservation

    return PageObservation(
        observation_id=obs_id,
        page_kind=PageKind.APPLICATION_FORM,
        origin="https://example.com:443",
        url_path="/apply",
        title="在线申请",
        page_fingerprint=f"fp-{obs_id}",
        elements=elements,
    )


def _retry_city_element(*, filled: bool = False, element_id: str = "e1") -> ObservedElement:
    from backend.app.domain.models import ObservedElement

    return ObservedElement(
        element_id=element_id,
        label="意向工作地点",
        role="combobox",
        tag="input",
        input_type="custom_select",
        name_attr="preferred_city",
        required=True,
        filled=filled,
        visible=True,
        dom_uid="aa_city",
    )


def _other_required_element() -> ObservedElement:
    from backend.app.domain.models import ObservedElement

    return ObservedElement(
        element_id="e9",
        label="其他必填项",
        role="combobox",
        tag="input",
        input_type="custom_select",
        name_attr="other_required",
        required=True,
        filled=False,
        visible=True,
        dom_uid="aa_other",
    )


def test_human_answer_clears_failed_field_count_and_retries_with_new_value(
    tmp_path: Path,
) -> None:
    """After a failed dropdown fill, a fresh human answer must be retried (not skipped forever)."""
    from types import SimpleNamespace

    from backend.app.domain.models import ToolResult

    cfg = AppConfig(app_data_dir=tmp_path / "app-data", headless=True)
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url="https://example.com", files_dir=tmp_path / "files"
    )
    resolver.register_field("live:preferred_city", "深圳，广州")
    store = TaskStore(db, redaction=redaction)

    calls: list[str] = []

    class _StubTools:
        def __init__(self) -> None:
            self.observations = [
                _retry_obs("obs_1", [_retry_city_element()]),
                _retry_obs("obs_2", [_retry_city_element()]),
                _retry_obs("obs_3", [_retry_city_element()]),
                _retry_obs(
                    "obs_4",
                    [_retry_city_element(filled=True), _other_required_element()],
                ),
            ]
            self._cursor = 0

        def observe_settled(self, timeout_ms: int = 0) -> PageObservation:
            obs = self.observations[min(self._cursor, len(self.observations) - 1)]
            self._cursor += 1
            return obs

        def fill(self, args):
            calls.append(args.value_ref)
            if len(calls) == 1:
                return ToolResult(
                    status="error",
                    code="VALIDATION_FAILED",
                    observation_id=args.observation_id,
                    safe_message="Custom dropdown has no matching option for '深圳，广州'",
                )
            return ToolResult(
                status="ok",
                code="FIELD_VERIFIED",
                observation_id=args.observation_id,
                evidence_ref="local:ok",
                safe_message="Custom control selected and locally verified",
            )

    tools = _StubTools()
    with LangGraphCheckpointManager(cfg.checkpoints_db_path) as cp_mgr:
        task = store.create_task(
            job_ref="job-retry",
            profile_fixture_ref="fixture:default",
            apply_url_ref="url:retry",
            allowed_origin="https://example.com:443",
            form_type="standard",
            application_key="retry-answer",
        )
        agent = HybridLangGraphAgent(
            store=store,
            tools=tools,  # type: ignore[arg-type]
            resolver=resolver,
            review_manager=SimpleNamespace(),  # type: ignore[arg-type]
            checkpoint_manager=cp_mgr,
            redaction=redaction,
            config=cfg,
            field_map={
                "preferred_city": ("preferred_city", "live:preferred_city"),
                "意向工作地点": ("preferred_city", "live:preferred_city"),
            },
        )
        out1 = agent.run_until_review_or_wait(task.id, navigate_on_start=False)
        assert out1.task.state == TaskState.WAITING_HUMAN
        req1 = store.list_human_requests(task.id, status="pending")[0]
        assert req1.field_key == "preferred_city"
        assert calls == ["live:preferred_city"]

        # User corrects the city; the live value now resolves to a single city option.
        resolver.register_field("live:preferred_city", "深圳")
        store.resolve_human_request(
            task_id=task.id,
            request_id=req1.id,
            answer_ref="live:preferred_city",
            remember_scope="profile",
            expected_task_revision=out1.task.revision,
        )
        out2 = agent.run_until_review_or_wait(task.id, navigate_on_start=False)
        assert out2.task.state == TaskState.WAITING_HUMAN
        # The corrected city was retried and verified instead of looping on the old failure.
        assert calls == ["live:preferred_city", "live:preferred_city"]
        verified = [
            j for j in store.list_journal(task.id) if j.action_key == "fill:preferred_city"
        ]
        assert verified[-1].status == "verified"
        pending = store.list_human_requests(task.id, status="pending")
        assert len(pending) == 1
        assert pending[0].field_key == "other_required"


def test_repeated_missing_field_after_resume_opens_new_pending_request(
    tmp_path: Path,
) -> None:
    """Re-asking the same field after a resume must create a new pending request, never strand RUNNING."""
    from types import SimpleNamespace

    cfg = AppConfig(app_data_dir=tmp_path / "app-data", headless=True)
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url="https://example.com", files_dir=tmp_path / "files"
    )
    store = TaskStore(db, redaction=redaction)

    class _StubTools:
        def __init__(self) -> None:
            self.observations = [
                _retry_obs("obs_1", [_retry_city_element()]),
                _retry_obs("obs_2", [_retry_city_element()]),
            ]
            self._cursor = 0

        def observe_settled(self, timeout_ms: int = 0) -> PageObservation:
            obs = self.observations[min(self._cursor, len(self.observations) - 1)]
            self._cursor += 1
            return obs

        def fill(self, args):  # pragma: no cover - must never be called without a value
            raise AssertionError("fill must not run when no confirmed value exists")

    with LangGraphCheckpointManager(cfg.checkpoints_db_path) as cp_mgr:
        task = store.create_task(
            job_ref="job-reask",
            profile_fixture_ref="fixture:default",
            apply_url_ref="url:reask",
            allowed_origin="https://example.com:443",
            form_type="standard",
            application_key="reask-missing",
        )
        agent = HybridLangGraphAgent(
            store=store,
            tools=_StubTools(),  # type: ignore[arg-type]
            resolver=resolver,
            review_manager=SimpleNamespace(),  # type: ignore[arg-type]
            checkpoint_manager=cp_mgr,
            redaction=redaction,
            config=cfg,
            field_map={
                "preferred_city": ("preferred_city", "live:preferred_city"),
                "意向工作地点": ("preferred_city", "live:preferred_city"),
            },
        )
        out1 = agent.run_until_review_or_wait(task.id, navigate_on_start=False)
        assert out1.task.state == TaskState.WAITING_HUMAN
        req1 = store.list_human_requests(task.id, status="pending")[0]
        assert req1.field_key == "preferred_city"

        # Resolve without a usable value: the page still needs this field after re-observation.
        store.resolve_human_request(
            task_id=task.id,
            request_id=req1.id,
            answer_ref="live:preferred_city",
            remember_scope="profile",
            expected_task_revision=out1.task.revision,
        )
        out2 = agent.run_until_review_or_wait(task.id, navigate_on_start=False)
        assert out2.task.state == TaskState.WAITING_HUMAN
        pending = store.list_human_requests(task.id, status="pending")
        assert len(pending) == 1
        assert pending[0].field_key == "preferred_city"
        assert pending[0].id != req1.id
        assert len(store.list_human_requests(task.id)) == 2


def test_required_native_select_falls_back_to_other_when_value_not_listed(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from backend.app.domain.models import (
        ObservedElement,
        OptionDescriptor,
        PageKind,
        PageObservation,
    )
    from backend.app.providers.schemas import SelectToolCall

    cfg = AppConfig(app_data_dir=tmp_path / "app-data", headless=True)
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url="https://example.com", files_dir=tmp_path / "files"
    )
    resolver.register_field("live:graduation_year", "2028届")
    store = TaskStore(db, redaction=redaction)
    with LangGraphCheckpointManager(cfg.checkpoints_db_path) as cp_mgr:
        task = store.create_task(
            job_ref="job-select",
            profile_fixture_ref="fixture:default",
            apply_url_ref="url:select",
            allowed_origin="https://example.com:443",
            form_type="standard",
            application_key="select-other",
        )
        agent = HybridLangGraphAgent(
            store=store,
            tools=SimpleNamespace(),  # type: ignore[arg-type]
            resolver=resolver,
            review_manager=SimpleNamespace(),  # type: ignore[arg-type]
            checkpoint_manager=cp_mgr,
            redaction=redaction,
            config=cfg,
            field_map={"毕业届别": ("graduation_year", "live:graduation_year")},
        )
        element = ObservedElement(
            element_id="e1",
            label="毕业届别",
            role="combobox",
            tag="select",
            name_attr="graduation_year",
            required=True,
            visible=True,
            dom_uid="aa_g",
            options=[
                OptionDescriptor(option_id="opt_1_1", label="2025届", value_hash="a"),
                OptionDescriptor(option_id="opt_1_2", label="2026届", value_hash="b"),
                OptionDescriptor(option_id="opt_1_3", label="其他", value_hash="c"),
            ],
        )
        obs = PageObservation(
            observation_id="obs_1",
            page_kind=PageKind.APPLICATION_FORM,
            origin="https://example.com:443",
            url_path="/apply",
            title="在线申请",
            page_fingerprint="fp",
            elements=[element],
        )
        plan, _, missing = agent._deterministic_plan(task.id, obs)
        assert isinstance(plan, SelectToolCall)
        assert plan.arguments.option_id == "opt_1_3"
        assert missing is None


def test_llm_option_match_plan_uses_model_choice_for_public_select(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from backend.app.domain.models import (
        ObservedElement,
        PageKind,
        PageObservation,
        SensitivityLevel,
    )
    from backend.app.providers.schemas import FillToolCall

    cfg = AppConfig(app_data_dir=tmp_path / "app-data", headless=True)
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url="https://example.com", files_dir=tmp_path / "files"
    )
    resolver.register_field("live:political_status", "预备党员")
    resolver.register_field(
        "live:id_number", "CANARY-ID-9988776655", sensitivity=SensitivityLevel.SECRET
    )
    store = TaskStore(db, redaction=redaction)
    seen: list[dict[str, object]] = []

    class _OptionProvider:
        provider_name = "offline:option_model"

        def plan_next_action(self, context):  # pragma: no cover - unused here
            raise AssertionError("plan_next_action should not be called")

        def choose_option(self, **kwargs):
            seen.append(kwargs)
            if kwargs.get("field_label") == "证件号码":
                raise AssertionError("private fields must never be sent to the model")
            return {"action": "choose", "option": "中共党员", "reason": "预备党员属于党员类别"}

    with LangGraphCheckpointManager(cfg.checkpoints_db_path) as cp_mgr:
        task = store.create_task(
            job_ref="job-model-option",
            profile_fixture_ref="fixture:default",
            apply_url_ref="url:model-option",
            allowed_origin="https://example.com:443",
            form_type="standard",
            application_key="model-option",
        )
        agent = HybridLangGraphAgent(
            store=store,
            tools=SimpleNamespace(),  # type: ignore[arg-type]
            resolver=resolver,
            review_manager=SimpleNamespace(),  # type: ignore[arg-type]
            checkpoint_manager=cp_mgr,
            redaction=redaction,
            config=cfg,
            provider=_OptionProvider(),  # type: ignore[arg-type]
            field_map={
                "political_status": ("political_status", "live:political_status"),
                "证件号码": ("id_number", "live:id_number"),
            },
        )
        element = ObservedElement(
            element_id="e1",
            label="政治面貌",
            role="combobox",
            tag="input",
            input_type="custom_select",
            name_attr="political_status",
            required=True,
            visible=True,
            dom_uid="aa_p",
        )
        obs = PageObservation(
            observation_id="obs_1",
            page_kind=PageKind.APPLICATION_FORM,
            origin="https://example.com:443",
            url_path="/apply",
            title="在线申请",
            page_fingerprint="fp",
            elements=[element],
        )
        state = {
            "recent_results": [
                {
                    "op": "fill",
                    "field_key": "political_status",
                    "status": "error",
                    "code": "VALIDATION_FAILED",
                    "message": "Custom dropdown has no matching option for '预备党员'（页面可选项：中共党员、共青团员、群众）",
                    "options": "中共党员、共青团员、群众",
                }
            ]
        }
        plan, hint = agent._llm_option_match_plan(  # type: ignore[arg-type]
            task, obs, state, ("political_status", "政治面貌")
        )
        assert isinstance(plan, FillToolCall)
        assert hint is None
        assert plan.arguments.value_ref == "live:political_status"
        assert plan.arguments.option_label == "中共党员"
        assert plan.rationale.startswith("AI匹配选项：中共党员")
        ai_events = [
            e
            for e in store.list_events(task.id)
            if e.payload.get("operation") == "ai_option"
        ]
        assert ai_events and ai_events[-1].payload.get("chosen") == "中共党员"
        assert seen and seen[0]["current_value"] == "预备党员"
        assert seen[0]["options"] == ["中共党员", "共青团员", "群众"]

        # Private/secret facts must never be sent to the model for option matching.
        private_element = ObservedElement(
            element_id="e2",
            label="证件号码",
            role="combobox",
            tag="input",
            input_type="custom_select",
            name_attr="id_number",
            required=True,
            visible=True,
            dom_uid="aa_id",
        )
        private_obs = obs.model_copy(update={"elements": [private_element]})
        private_state = {
            "recent_results": [
                {
                    "op": "fill",
                    "field_key": "id_number",
                    "status": "error",
                    "code": "VALIDATION_FAILED",
                    "message": "no match（页面可选项：A、B）",
                    "options": "A、B",
                }
            ]
        }
        assert agent._llm_option_match_plan(  # type: ignore[arg-type]
            task, private_obs, private_state, ("id_number", "证件号码")
        ) == (None, None)
        # A model-picked option that already failed must fall back to the human (no loop).
        retried_state = {
            "recent_results": [
                {
                    "op": "fill",
                    "field_key": "political_status",
                    "status": "error",
                    "code": "VALIDATION_FAILED",
                    "message": "again",
                    "options": "中共党员、共青团员、群众",
                    "ai_option": "1",
                }
            ]
        }
        assert agent._llm_option_match_plan(  # type: ignore[arg-type]
            task, obs, retried_state, ("political_status", "政治面貌")
        ) == (None, None)


def test_openai_provider_choose_option_validates_against_real_options(tmp_path: Path) -> None:
    import json

    from backend.app.providers.openai_compatible import OpenAICompatibleProvider

    _, redaction = build_synthetic_resolver(
        base_url="https://example.com", files_dir=tmp_path / "files"
    )
    provider = OpenAICompatibleProvider(
        base_url="https://api.deepseek.com/v1",
        api_key="test-key",
        model="deepseek-chat",
        redaction=redaction,
    )
    captured: list[dict[str, object]] = []

    def fake_chat(**kwargs):
        captured.append(kwargs)
        return json.dumps(
            {"action": "choose", "option": "其他", "reason": "2028届不在列表中"},
            ensure_ascii=False,
        )

    provider.chat_completion = fake_chat  # type: ignore[method-assign]
    result = provider.choose_option(
        field_label="毕业届别",
        current_value="2028届",
        options=["2025届", "2026届", "其他"],
        failure_message="no matching option",
    )
    assert result == {"action": "choose", "option": "其他", "reason": "2028届不在列表中"}
    assert captured and "2028届" in str(captured[0]["messages"])

    provider.chat_completion = lambda **kwargs: json.dumps(  # type: ignore[method-assign]
        {"action": "choose", "option": "2099届"}, ensure_ascii=False
    )
    assert (
        provider.choose_option(
            field_label="毕业届别",
            current_value="2028届",
            options=["2025届", "2026届", "其他"],
        )
        is None
    )

    provider.chat_completion = lambda **kwargs: json.dumps(  # type: ignore[method-assign]
        {"question": "请填写你的身高（厘米，例如 175）", "suggested_answer": "", "reason": "资料中没有身高"},
        ensure_ascii=False,
    )
    drafted = provider.suggest_missing_field(
        field_label="身高",
        field_key="height",
        known_facts=["姓名：林知夏", "证件号码：[SENSITIVE_MASKED]"],
    )
    assert drafted == {
        "question": "请填写你的身高（厘米，例如 175）",
        "suggested_answer": "",
        "reason": "资料中没有身高",
    }
    provider.chat_completion = lambda **kwargs: json.dumps(  # type: ignore[method-assign]
        {"question": "", "suggested_answer": "175"}, ensure_ascii=False
    )
    assert provider.suggest_missing_field(field_label="身高", field_key="height") is None


def test_missing_field_uses_model_followup_question_and_grounded_suggestion(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from backend.app.domain.models import ObservedElement, PageKind, PageObservation

    cfg = AppConfig(app_data_dir=tmp_path / "app-data", headless=True)
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url="https://example.com", files_dir=tmp_path / "files"
    )
    resolver.resume_context_facts = lambda limit=12: [  # type: ignore[attr-defined]
        "教育经历1：星海大学｜计算机科学与技术｜硕士｜开始时间 2025-09，结束时间未写明（简历标注至今/在读）",
        "教育经历2：明德大学｜软件工程｜本科｜起止时间 2021-09 至 2025-06",
    ]
    store = TaskStore(db, redaction=redaction)
    seen: list[dict[str, object]] = []

    class _MissingFieldProvider:
        provider_name = "offline:missing_model"

        def plan_next_action(self, context):  # pragma: no cover - should not be needed
            raise AssertionError("general planner should not be called for a known missing field")

        def suggest_missing_field(self, **kwargs):
            seen.append(kwargs)
            if kwargs.get("field_label") == "身高":
                return {
                    "question": "请填写你的身高（厘米，例如 175）",
                    "suggested_answer": "",
                    "reason": "资料中没有身高",
                }
            return {
                "question": "请确认你的户口所在地（省/市，例如 浙江省/杭州市）",
                "suggested_answer": "浙江省/杭州市",
                "reason": "资料籍贯为浙江省杭州市",
            }

    class _StubTools:
        def __init__(self, elements: list[ObservedElement]) -> None:
            self._obs = PageObservation(
                observation_id="obs_1",
                page_kind=PageKind.APPLICATION_FORM,
                origin="https://example.com:443",
                url_path="/apply",
                title="在线申请",
                page_fingerprint="fp-1",
                elements=elements,
            )

        def observe_settled(self, timeout_ms: int = 0) -> PageObservation:
            return self._obs

    with LangGraphCheckpointManager(cfg.checkpoints_db_path) as cp_mgr:
        task = store.create_task(
            job_ref="job-missing-model",
            profile_fixture_ref="fixture:default",
            apply_url_ref="url:missing-model",
            allowed_origin="https://example.com:443",
            form_type="standard",
            application_key="missing-model",
        )
        agent = HybridLangGraphAgent(
            store=store,
            tools=_StubTools(
                [
                    ObservedElement(
                        element_id="e1",
                        label="身高",
                        role="textbox",
                        tag="input",
                        input_type="text",
                        name_attr="height",
                        required=True,
                        visible=True,
                        dom_uid="aa_h",
                    )
                ]
            ),  # type: ignore[arg-type]
            resolver=resolver,
            review_manager=SimpleNamespace(),  # type: ignore[arg-type]
            checkpoint_manager=cp_mgr,
            redaction=redaction,
            config=cfg,
            provider=_MissingFieldProvider(),  # type: ignore[arg-type]
            field_map={
                "身高": ("height", "live:height"),
                "姓名": ("full_name", "fixture:profile:full_name"),
            },
        )
        out = agent.run_until_review_or_wait(task.id, navigate_on_start=False)
        assert out.task.state == TaskState.WAITING_HUMAN
        req = store.list_human_requests(task.id, status="pending")[0]
        assert req.field_key == "height"
        assert req.field_label == "身高"
        assert req.question_schema.get("question") == "请填写你的身高（厘米，例如 175）"
        assert not req.question_schema.get("suggested_answer")
        assert seen and "姓名" in " ".join(seen[0].get("known_facts", []))
        assert "星海大学" in " ".join(seen[0].get("known_facts", []))
        assert "2025-09" in " ".join(seen[0].get("known_facts", []))
        events = [e for e in store.list_events(task.id) if e.payload.get("operation") == "ai_question"]
        assert events and events[-1].payload.get("field_label") == "身高"

        # A model suggestion that is grounded in confirmed facts is stored on the request,
        # never auto-filled: the user still confirms it in the panel.
        applied = agent._llm_missing_field_update(
            task,
            agent._live_obs[task.id],
            ("household_registration", "户口所在地"),
        )
        assert applied is not None
        assert applied["pending_question"] == "请确认你的户口所在地（省/市，例如 浙江省/杭州市）"
        assert applied["pending_suggestion"] == "浙江省/杭州市"


def test_model_ask_about_filled_field_is_redirected_to_actual_missing_field(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from backend.app.domain.models import (
        ObservedElement,
        PageKind,
        PageObservation,
        ToolResult,
    )
    from backend.app.providers.schemas import AskHumanAction

    cfg = AppConfig(app_data_dir=tmp_path / "app-data", headless=True)
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url="https://example.com", files_dir=tmp_path / "files"
    )
    store = TaskStore(db, redaction=redaction)
    seen_missing: list[dict[str, object]] = []

    class _DistractedProvider:
        provider_name = "offline:distracted_model"

        def plan_next_action(self, context):
            return AskHumanAction(
                kind="ask_human",
                field_key="preferred_city",
                field_label="意向工作地点",
                reason_code="CITY_MISMATCH",
                question="表单已填长沙，但意向是深圳，请确认保留长沙还是改为深圳？",
                suggested_answer="深圳",
                request_kind="missing_field",
            )

        def suggest_missing_field(self, **kwargs):
            seen_missing.append(kwargs)
            return {
                "question": "请填写你的英语等级（如 CET-4、CET-6、雅思 6.5）",
                "suggested_answer": "",
                "reason": "资料中没有英语等级",
            }

        def choose_option(self, **kwargs):
            return None

    obs = PageObservation(
        observation_id="obs_1",
        page_kind=PageKind.APPLICATION_FORM,
        origin="https://example.com:443",
        url_path="/apply",
        title="在线申请",
        page_fingerprint="fp-d",
        elements=[
            ObservedElement(
                element_id="e1",
                label="意向工作地点",
                role="combobox",
                tag="input",
                input_type="custom_select",
                name_attr="preferred_city",
                required=True,
                visible=True,
                filled=True,
                dom_uid="aa_city",
            ),
            ObservedElement(
                element_id="e2",
                label="英语等级",
                role="textbox",
                tag="input",
                input_type="text",
                name_attr="english_level_raw",
                required=True,
                visible=True,
                dom_uid="aa_en",
            ),
        ],
    )

    class _StubTools:
        def observe_settled(self, timeout_ms: int = 0) -> PageObservation:
            return obs

        def verify_field(self, args) -> ToolResult:
            return ToolResult(
                status="ok",
                code="FIELD_VERIFIED",
                observation_id=args.observation_id,
                evidence_ref="local:verified",
                safe_message="Field matches expected value_ref",
            )

    with LangGraphCheckpointManager(cfg.checkpoints_db_path) as cp_mgr:
        task = store.create_task(
            job_ref="job-redirect-missing",
            profile_fixture_ref="fixture:default",
            apply_url_ref="url:redirect-missing",
            allowed_origin="https://example.com:443",
            form_type="standard",
            application_key="redirect-missing",
        )
        agent = HybridLangGraphAgent(
            store=store,
            tools=_StubTools(),  # type: ignore[arg-type]
            resolver=resolver,
            review_manager=SimpleNamespace(),  # type: ignore[arg-type]
            checkpoint_manager=cp_mgr,
            redaction=redaction,
            config=cfg,
            provider=_DistractedProvider(),  # type: ignore[arg-type]
            field_map={"意向工作地点": ("preferred_city", "fixture:profile:preferred_city")},
        )
        out = agent.run_until_review_or_wait(task.id, navigate_on_start=False)
        assert out.task.state == TaskState.WAITING_HUMAN
        req = store.list_human_requests(task.id, status="pending")[0]
        assert req.field_label == "英语等级"
        assert "英语等级" in str(req.question_schema.get("question"))
        assert "长沙" not in str(req.question_schema.get("question"))
        assert not req.question_schema.get("suggested_answer")
        assert seen_missing and seen_missing[0]["field_label"] == "英语等级"
