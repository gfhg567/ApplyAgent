"""Step 2: task pool concurrency, queueing, slot release and shared browser tabs."""

from __future__ import annotations

import threading
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.config import AppConfig
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.tasks.executor import ExecutionOutcome
from backend.app.tasks.worker import TaskPoolWorker
from backend.app.vault.keyring_store import InMemoryKeyringStore
from eval.fixtures.synthetic_data import build_synthetic_resolver


def _setup(tmp_path: Path, *, max_concurrent: int = 2):
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
        max_concurrent_tasks=max_concurrent,
    )
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url="http://127.0.0.1:9", files_dir=tmp_path / "files"
    )
    store = TaskStore(db, redaction=redaction)
    return cfg, store, resolver, redaction


def _make_task(
    store: TaskStore,
    *,
    origin: str = "http://127.0.0.1:9",
    application_key: str | None = None,
):
    key = application_key or f"pool-{uuid.uuid4().hex[:8]}"
    return store.create_task(
        job_ref=f"job:{key}",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:standard",
        allowed_origin=origin,
        form_type="standard",
        application_key=key,
    )


def _to_review(store: TaskStore, task_id: str):
    fresh = store.get_task(task_id)
    return store.transition_state(
        fresh.id,
        expected_revision=fresh.revision,
        target_state=TaskState.REVIEW,
        clear_lease=True,
    )


def _to_waiting(store: TaskStore, task_id: str):
    fresh = store.get_task(task_id)
    return store.transition_state(
        fresh.id,
        expected_revision=fresh.revision,
        target_state=TaskState.WAITING_HUMAN,
        clear_lease=True,
    )


def test_pool_runs_two_tasks_in_parallel_in_separate_shared_browser_tabs(
    tmp_path: Path,
) -> None:
    cfg, store, resolver, redaction = _setup(tmp_path, max_concurrent=2)
    t1 = _make_task(store, application_key="parallel-1")
    t2 = _make_task(store, application_key="parallel-2")
    barrier = threading.Barrier(2)
    thread_ids: dict[str, int] = {}
    errors: list[Exception] = []

    def runner(task, ctx, navigate_on_start):
        try:
            ctx.session.page.evaluate(
                "(value) => { window.__aaPoolMarker = value; }", task.id
            )
            thread_ids[task.id] = threading.get_ident()
            # Both tasks must be executing at the same time to pass the barrier.
            barrier.wait(timeout=15)
            marker = ctx.session.page.evaluate("() => window.__aaPoolMarker")
            assert marker == task.id, "task tab content leaked into another task"
            return ExecutionOutcome(task=_to_review(store, task.id))
        except Exception as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)
            raise

    with TaskPoolWorker(
        store=store,
        resolver=resolver,
        redaction=redaction,
        config=cfg,
        custom_runner=runner,
        allow_explicit_loopback=True,
    ) as worker:
        r1 = worker.request_start(t1.id, expected_revision=0)
        r2 = worker.request_start(t2.id, expected_revision=0)
        assert r1.state == TaskState.RUNNING
        assert r2.state == TaskState.RUNNING
        assert worker.wait_until_idle(timeout_s=30.0) is True
        assert worker.pending_task_count == 0
        assert worker.active_task_count == 0

    assert errors == []
    assert thread_ids[t1.id] != thread_ids[t2.id]
    assert store.get_task(t1.id).state == TaskState.REVIEW
    assert store.get_task(t2.id).state == TaskState.REVIEW


def test_pool_queues_third_task_and_releases_slot_on_waiting_human_with_tab_reuse(
    tmp_path: Path,
) -> None:
    cfg, store, resolver, redaction = _setup(tmp_path, max_concurrent=2)
    t1 = _make_task(store, application_key="queue-1")
    t2 = _make_task(store, application_key="queue-2")
    t3 = _make_task(store, application_key="queue-3")

    started = {tid: threading.Event() for tid in (t1.id, t2.id, t3.id)}
    release = {tid: threading.Event() for tid in (t1.id, t2.id, t3.id)}
    calls = {tid: 0 for tid in (t1.id, t2.id, t3.id)}
    t1_resume_checks: dict[str, object] = {}
    errors: list[Exception] = []

    def runner(task, ctx, navigate_on_start):
        try:
            calls[task.id] += 1
            call_no = calls[task.id]
            if task.id == t1.id and call_no == 2:
                # Resuming a waiting_human task keeps its tab/page and skips re-navigation.
                t1_resume_checks["navigate_on_start"] = navigate_on_start
                t1_resume_checks["marker"] = ctx.session.page.evaluate(
                    "() => window.__aaPoolMarker"
                )
                return ExecutionOutcome(task=_to_review(store, task.id))

            ctx.session.page.evaluate(
                "(value) => { window.__aaPoolMarker = value; }", task.id
            )
            started[task.id].set()
            assert release[task.id].wait(timeout=15.0), "test did not release runner"
            if task.id == t1.id:
                return ExecutionOutcome(task=_to_waiting(store, task.id))
            return ExecutionOutcome(task=_to_review(store, task.id))
        except Exception as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)
            raise

    with TaskPoolWorker(
        store=store,
        resolver=resolver,
        redaction=redaction,
        config=cfg,
        custom_runner=runner,
        allow_explicit_loopback=True,
    ) as worker:
        assert worker.request_start(t1.id, expected_revision=0).state == TaskState.RUNNING
        assert worker.request_start(t2.id, expected_revision=0).state == TaskState.RUNNING
        queued = worker.request_start(t3.id, expected_revision=0)
        assert queued.state == TaskState.QUEUED
        assert worker.is_waiting_for_slot(t3.id) is True
        assert worker.active_task_count == 2
        assert worker.pending_task_count == 1
        assert started[t1.id].wait(timeout=10.0)
        assert started[t2.id].wait(timeout=10.0)
        assert not started[t3.id].is_set()

        # Task 1 enters waiting_human -> releases its slot -> task 3 starts automatically.
        release[t1.id].set()
        assert started[t3.id].wait(timeout=10.0)
        deadline = threading.Event()
        for _ in range(50):
            if worker.is_waiting_for_slot(t3.id) is False:
                break
            deadline.wait(0.05)
        assert worker.is_waiting_for_slot(t3.id) is False
        assert store.get_task(t1.id).state == TaskState.WAITING_HUMAN
        assert store.get_task(t3.id).state == TaskState.RUNNING
        assert worker.active_task_count == 2

        release[t2.id].set()
        release[t3.id].set()
        assert worker.wait_until_idle(timeout_s=30.0) is True
        assert store.get_task(t2.id).state == TaskState.REVIEW
        assert store.get_task(t3.id).state == TaskState.REVIEW

        # Resume the parked waiting_human task: its original tab is still alive.
        waiting = store.get_task(t1.id)
        requeued = store.transition_state(
            waiting.id,
            expected_revision=waiting.revision,
            target_state=TaskState.QUEUED,
            clear_lease=True,
        )
        assert worker.request_start(t1.id, expected_revision=requeued.revision).state == TaskState.RUNNING
        assert worker.wait_until_idle(timeout_s=30.0) is True
        assert store.get_task(t1.id).state == TaskState.REVIEW

    assert errors == []
    assert t1_resume_checks == {"navigate_on_start": False, "marker": t1.id}


def test_pool_serializes_same_remote_origin_but_parallelizes_different_origins(
    tmp_path: Path,
) -> None:
    cfg, store, resolver, redaction = _setup(tmp_path, max_concurrent=3)
    origin_a = "https://site-a.example:443"
    origin_b = "https://site-b.example:443"
    a1 = _make_task(store, origin=origin_a, application_key="origin-a1")
    a2 = _make_task(store, origin=origin_a, application_key="origin-a2")
    b1 = _make_task(store, origin=origin_b, application_key="origin-b1")

    started = {tid: threading.Event() for tid in (a1.id, a2.id, b1.id)}
    release = {tid: threading.Event() for tid in (a1.id, a2.id, b1.id)}
    errors: list[Exception] = []

    def runner(task, ctx, navigate_on_start):
        try:
            started[task.id].set()
            assert release[task.id].wait(timeout=15.0), "test did not release runner"
            return ExecutionOutcome(task=_to_review(store, task.id))
        except Exception as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)
            raise

    with TaskPoolWorker(
        store=store,
        resolver=resolver,
        redaction=redaction,
        config=cfg,
        custom_runner=runner,
        allow_explicit_loopback=True,
    ) as worker:
        assert worker.request_start(a1.id, expected_revision=0).state == TaskState.RUNNING
        assert started[a1.id].wait(timeout=10.0)
        assert worker.request_start(a2.id, expected_revision=0).state == TaskState.QUEUED
        assert worker.is_waiting_for_slot(a2.id) is True
        # Different remote origin may run in parallel with site A while site A is active.
        assert worker.request_start(b1.id, expected_revision=0).state == TaskState.RUNNING
        assert started[b1.id].wait(timeout=10.0)
        assert worker.active_task_count == 2
        assert not started[a2.id].is_set()

        release[a1.id].set()
        assert started[a2.id].wait(timeout=10.0)
        release[b1.id].set()
        release[a2.id].set()
        assert worker.wait_until_idle(timeout_s=30.0) is True
        assert store.get_task(a1.id).state == TaskState.REVIEW
        assert store.get_task(a2.id).state == TaskState.REVIEW
        assert store.get_task(b1.id).state == TaskState.REVIEW

    assert errors == []


def test_api_pool_health_queue_visibility_and_human_inbox(
    mock_ats_server, tmp_path: Path
) -> None:
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
        max_concurrent_tasks=2,
    )
    release_all = threading.Event()
    runtime_holder: dict[str, AppRuntime] = {}

    def runner(task, ctx, navigate_on_start):
        release_all.wait(timeout=20.0)
        store = runtime_holder["rt"].store
        return ExecutionOutcome(task=_to_review(store, task.id))

    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=True,
        custom_runner=runner,
    )
    runtime_holder["rt"] = runtime
    app = create_app(runtime, allow_testserver_host=True)
    headers = {"Authorization": f"Bearer {runtime.session_token}"}

    with TestClient(app) as client:
        health = client.get("/api/v1/health", headers=headers).json()
        assert health["max_concurrent_tasks"] == 2
        assert health["worker_running"] is True
        assert health["active_task_count"] == 0
        assert health["pending_task_count"] == 0

        task_ids: list[str] = []
        for idx in range(3):
            res = client.post(
                "/api/v1/tasks",
                headers=headers,
                json={
                    "apply_url": f"{mock_ats_server.base_url}/forms/standard?app_key=pool-api-{idx}",
                    "company_name": "星海科技",
                    "title": f"并发岗位 {idx}",
                    "form_type": "standard",
                    "application_key": f"pool-api-{idx}",
                },
            )
            assert res.status_code == 201, res.text
            task_ids.append(res.json()["task_id"])

        started_states: list[str] = []
        for task_id in task_ids:
            res = client.post(
                f"/api/v1/tasks/{task_id}/start",
                headers=headers,
                json={"expected_revision": 0},
            )
            assert res.status_code == 202, res.text
            started_states.append(res.json()["state"])
        assert started_states == ["running", "running", "queued"]

        health = client.get("/api/v1/health", headers=headers).json()
        assert health["active_task_count"] == 2
        assert health["pending_task_count"] == 1
        assert len(health["active_tasks"]) == 2

        queued_task = client.get(f"/api/v1/tasks/{task_ids[2]}", headers=headers).json()
        assert queued_task["state"] == "queued"
        assert queued_task["waiting_for_slot"] is True

        release_all.set()
        assert runtime.worker.wait_until_idle(timeout_s=30.0) is True
        for task_id in task_ids:
            detail = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()
            assert detail["state"] == "review"
            assert detail["waiting_for_slot"] is False

        inbox = client.get("/api/v1/human-inbox", headers=headers).json()
        assert inbox["total_pending_requests"] == 0
        assert {item["task_id"] for item in inbox["items"]} == set(task_ids)
        assert all(item["state"] == "review" for item in inbox["items"])


def test_human_inbox_lists_pending_requests_across_tasks(tmp_path: Path) -> None:
    cfg = AppConfig(app_data_dir=tmp_path / "app-data", headless=True)
    runtime = AppRuntime(
        config=cfg, keyring_store=InMemoryKeyringStore(), allow_explicit_loopback=True
    )
    app = create_app(runtime, allow_testserver_host=True)
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    with TestClient(app) as client:
        # Create two tasks directly in the store (no browser work needed for inbox aggregation).
        waiting = runtime.store.create_task(
            job_ref="job:inbox-waiting",
            profile_fixture_ref="live:default",
            apply_url_ref="url:inbox-waiting",
            allowed_origin="https://cmhk.zhiye.com:443",
            form_type="standard",
            application_key="inbox-waiting",
        )
        req = runtime.store.create_or_get_human_request(
            task_id=waiting.id,
            request_key="missing:emergency_contact_name",
            kind="missing_field",
            field_key="emergency_contact_name",
            field_label="紧急联系人",
            required=True,
        )
        running_waiting = runtime.store.transition_state(
            waiting.id,
            expected_revision=waiting.revision,
            target_state=TaskState.RUNNING,
            clear_lease=True,
        )
        runtime.store.transition_state(
            running_waiting.id,
            expected_revision=running_waiting.revision,
            target_state=TaskState.WAITING_HUMAN,
            clear_lease=True,
        )
        review = runtime.store.create_task(
            job_ref="job:inbox-review",
            profile_fixture_ref="live:default",
            apply_url_ref="url:inbox-review",
            allowed_origin="https://cmhk.zhiye.com:443",
            form_type="standard",
            application_key="inbox-review",
        )
        runtime.store.transition_state(
            review.id,
            expected_revision=review.revision,
            target_state=TaskState.RUNNING,
            clear_lease=False,
        )
        running = runtime.store.get_task(review.id)
        runtime.store.create_review_snapshot(
            task_id=review.id,
            target_origin=review.allowed_origin,
            digest="inbox-digest-123456",
            manifest={"fields": []},
        )
        runtime.store.transition_state(
            running.id,
            expected_revision=running.revision,
            target_state=TaskState.REVIEW,
            clear_lease=True,
        )

        res = client.get("/api/v1/human-inbox", headers=headers)
        assert res.status_code == 200, res.text
        payload = res.json()
        assert payload["total_pending_requests"] == 1
        by_id = {item["task_id"]: item for item in payload["items"]}
        assert set(by_id) == {waiting.id, review.id}
        waiting_item = by_id[waiting.id]
        assert waiting_item["state"] == "waiting_human"
        assert waiting_item["pending_request_count"] == 1
        assert waiting_item["pending_requests"][0]["request_id"] == req.id
        assert waiting_item["pending_requests"][0]["field_label"] == "紧急联系人"
        review_item = by_id[review.id]
        assert review_item["state"] == "review"
        assert review_item["pending_requests"] == []
        assert review_item["latest_review_status"] == "pending"
