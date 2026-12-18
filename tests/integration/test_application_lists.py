"""Integration tests for application lists (投递清单): batch import, scheduling and controls."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.config import AppConfig
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.repositories import TaskStore
from backend.app.tasks.executor import ExecutionOutcome
from backend.app.vault.keyring_store import InMemoryKeyringStore

_BASE = "http://127.0.0.1:9"
_DETAIL_KEYS = {
    "list_id",
    "name",
    "status",
    "revision",
    "total_count",
    "succeeded_count",
    "active_count",
    "waiting_count",
    "failed_count",
    "created_at",
    "updated_at",
    "items",
}
_ITEM_KEYS = {
    "item_id",
    "position",
    "apply_url",
    "company_name",
    "title",
    "resume_version_id",
    "job_ref",
    "task_id",
    "state",
    "blocked_reason",
    "error_code",
    "error_message",
}


def _headers(runtime: AppRuntime) -> dict[str, str]:
    return {"Authorization": f"Bearer {runtime.session_token}"}


def _make_runtime(
    tmp_path: Path,
    runner,
    *,
    max_concurrent: int = 2,
    real_site_pilot: bool = False,
    allow_loopback: bool = True,
) -> AppRuntime:
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
        max_concurrent_tasks=max_concurrent,
        real_site_pilot=real_site_pilot,
        real_site_allowed_origins=(),
    )
    return AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=allow_loopback,
        custom_runner=runner,
    )


def _wait_for(predicate, *, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def _to_state(
    store: TaskStore,
    task_id: str,
    target: TaskState,
    *,
    error_code: str | None = None,
):
    fresh = store.get_task(task_id)
    return store.transition_state(
        fresh.id,
        expected_revision=fresh.revision,
        target_state=target,
        error_code=error_code,
        clear_lease=True,
    )


def _waiting_with_request(
    store: TaskStore,
    task_id: str,
    *,
    kind: str,
    interaction: str | None = None,
    field_key: str | None = None,
):
    key = field_key or kind
    store.create_or_get_human_request(
        task_id=task_id,
        request_key=f"{kind}:{key}:{task_id}",
        kind=kind,
        field_key=key,
        field_label=key,
        required=True,
        question_schema={"interaction": interaction} if interaction else {},
    )
    return _to_state(store, task_id, TaskState.WAITING_HUMAN)


def _items_for_urls(urls: list[str]) -> list[dict[str, object]]:
    return [
        {
            "apply_url": f"{_BASE}/apply/{idx}",
            "company_name": "星海科技",
            "title": f"后端工程师 {idx}",
        }
        for idx in range(1, len(urls) + 1)
    ]


def test_create_list_keeps_invalid_and_duplicate_items(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path, None, allow_loopback=True)
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        headers = _headers(runtime)
        url1 = f"{_BASE}/apply/1"
        url2 = f"{_BASE}/apply/2"
        res = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={
                "name": "秋招投递",
                "items": [
                    {"apply_url": url1, "company_name": "星海科技", "title": "后端工程师"},
                    {"apply_url": "   ", "company_name": "空白公司", "title": "空链接"},
                    {"apply_url": "not a url", "company_name": "坏链接", "title": "岗位"},
                    {"apply_url": "ftp://example.com/apply/1"},
                    {"apply_url": url1, "company_name": "星海科技", "title": "后端工程师"},
                    {
                        "apply_url": url1,
                        "company_name": "星海科技",
                        "title": "后端工程师",
                        "confirm_duplicate": True,
                    },
                    {
                        "apply_url": url2,
                        "company_name": "星海科技",
                        "title": "前端工程师",
                        "resume_version_id": "resume-missing",
                    },
                    {"apply_url": url2, "company_name": "星海科技", "title": "测试工程师"},
                ],
            },
        )
        assert res.status_code == 201, res.text
        detail = res.json()
        assert set(detail.keys()) == _DETAIL_KEYS
        assert detail["name"] == "秋招投递"
        assert detail["status"] == "draft"
        assert detail["revision"] == 0
        assert detail["total_count"] == 8
        assert [it["position"] for it in detail["items"]] == list(range(1, 9))
        assert all(set(it.keys()) == _ITEM_KEYS for it in detail["items"])

        by_pos = {it["position"]: it for it in detail["items"]}
        # 1: valid
        assert by_pos[1]["state"] == "queued"
        assert by_pos[1]["task_id"] is not None
        assert by_pos[1]["job_ref"] is not None
        assert by_pos[1]["blocked_reason"] is None
        assert by_pos[1]["error_code"] is None
        assert by_pos[1]["error_message"] is None
        task = runtime.store.get_task(by_pos[1]["task_id"])
        assert task.state == TaskState.QUEUED
        assert task.profile_fixture_ref == "live:default"
        # 2: empty URL
        assert by_pos[2]["state"] == "invalid"
        assert by_pos[2]["task_id"] is None
        assert by_pos[2]["error_code"] == "INVALID_URL"
        assert "链接" in by_pos[2]["error_message"]
        # 3: malformed URL
        assert by_pos[3]["state"] == "invalid"
        assert by_pos[3]["error_code"] == "INVALID_URL"
        assert "链接" in by_pos[3]["error_message"]
        # 4: unsupported scheme
        assert by_pos[4]["state"] == "invalid"
        assert "http" in by_pos[4]["error_message"]
        # 5: duplicate without confirmation
        assert by_pos[5]["state"] == "invalid"
        assert by_pos[5]["error_code"] == "DUPLICATE_APPLICATION"
        assert by_pos[5]["task_id"] is None
        assert by_pos[5]["job_ref"] == by_pos[1]["job_ref"]
        assert "重复" in by_pos[5]["error_message"]
        # 6: duplicate explicitly confirmed -> task created
        assert by_pos[6]["state"] == "queued"
        assert by_pos[6]["task_id"] is not None
        # 7: unknown resume version -> invalid item, not whole batch failure
        assert by_pos[7]["state"] == "invalid"
        assert by_pos[7]["error_code"] == "INVALID_RESUME"
        # 8: valid
        assert by_pos[8]["state"] == "queued"
        assert by_pos[8]["task_id"] is not None

        assert detail["succeeded_count"] == 0
        assert detail["active_count"] == 3
        assert detail["waiting_count"] == 0
        assert detail["failed_count"] == 5

        # Default list name
        default_name = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={"items": [{"apply_url": f"{_BASE}/apply/9"}]},
        )
        assert default_name.status_code == 201, default_name.text
        assert default_name.json()["name"] == "投递清单"

        # Desktop client sends name=null when the user leaves the name blank.
        null_name = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={
                "name": None,
                "items": [{"apply_url": f"{_BASE}/apply/10"}],
            },
        )
        assert null_name.status_code == 201, null_name.text
        assert null_name.json()["name"] == "投递清单"

        # Summary list omits items and matches detail fields.
        listed = client.get("/api/v1/application-lists", headers=headers)
        assert listed.status_code == 200
        summaries = listed.json()["items"]
        summary = next(s for s in summaries if s["list_id"] == detail["list_id"])
        assert set(summary.keys()) == _DETAIL_KEYS - {"items"}
        assert summary["total_count"] == detail["total_count"]
        assert summary["failed_count"] == detail["failed_count"]

        fetched = client.get(
            f"/api/v1/application-lists/{detail['list_id']}", headers=headers
        )
        assert fetched.status_code == 200
        assert fetched.json() == detail

        # Request validation: 0 items and >100 items are rejected.
        empty = client.post(
            "/api/v1/application-lists", headers=headers, json={"items": []}
        )
        assert empty.status_code == 422
        too_many = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={"items": [{"apply_url": f"{_BASE}/apply/{i}"} for i in range(101)]},
        )
        assert too_many.status_code == 422


def test_create_list_enforces_remote_site_authorization(tmp_path: Path) -> None:
    runtime = _make_runtime(
        tmp_path,
        None,
        real_site_pilot=True,
        allow_loopback=False,
    )
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        headers = _headers(runtime)
        denied = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={
                "items": [
                    {"apply_url": "https://careers.example.com/apply/1"},
                ]
            },
        )
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "POLICY_DENIED"
        assert client.get("/api/v1/application-lists", headers=headers).json()["items"] == []

        insecure = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={
                "site_authorized": True,
                "items": [{"apply_url": "http://careers.example.com/apply/1"}],
            },
        )
        assert insecure.status_code == 403
        assert insecure.json()["error"]["code"] == "POLICY_DENIED"

        created = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={
                "site_authorized": True,
                "items": [
                    {"apply_url": "https://careers.example.com/apply/1"},
                    {"apply_url": "bad-url"},
                    {"apply_url": "https://jobs.example.org/apply/2"},
                ],
            },
        )
        assert created.status_code == 201, created.text
        detail = created.json()
        assert detail["total_count"] == 3
        assert [it["state"] for it in detail["items"]] == ["queued", "invalid", "queued"]
        assert detail["active_count"] == 2
        assert detail["failed_count"] == 1

        sites = client.get("/api/v1/sites/authorized", headers=headers)
        assert sites.status_code == 200
        origins = {item["origin"] for item in sites.json()["items"]}
        assert origins == {
            "https://careers.example.com:443",
            "https://jobs.example.org:443",
        }

        # Persisted authorization applies to later lists without re-confirmation.
        again = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={"items": [{"apply_url": "https://careers.example.com/apply/3"}]},
        )
        assert again.status_code == 201, again.text
        assert again.json()["items"][0]["state"] == "queued"

    # Real-site mode OFF rejects remote links even with explicit authorization.
    runtime_off = _make_runtime(
        tmp_path / "off", None, real_site_pilot=False, allow_loopback=False
    )
    with TestClient(create_app(runtime_off, allow_testserver_host=True)) as client:
        res = client.post(
            "/api/v1/application-lists",
            headers=_headers(runtime_off),
            json={
                "site_authorized": True,
                "items": [{"apply_url": "https://careers.example.com/apply/1"}],
            },
        )
        assert res.status_code == 403
        assert res.json()["error"]["code"] == "POLICY_DENIED"


def test_list_start_dispatches_in_order_and_waiting_human_releases_slot(
    tmp_path: Path,
) -> None:
    holder: dict[str, AppRuntime] = {}
    started_order: list[str] = []
    order_lock = threading.Lock()
    started: dict[str, threading.Event] = {}
    gate: dict[str, threading.Event] = {}
    task_ids: list[str] = []
    errors: list[Exception] = []

    def runner(task, ctx, navigate_on_start):
        try:
            with order_lock:
                started_order.append(task.id)
            started[task.id].set()
            assert gate[task.id].wait(timeout=20.0), "test did not release runner"
            store = holder["rt"].store
            idx = task_ids.index(task.id)
            if idx == 0:
                return ExecutionOutcome(
                    task=_waiting_with_request(
                        store, task.id, kind="login", field_key="login"
                    )
                )
            return ExecutionOutcome(task=_to_state(store, task.id, TaskState.REVIEW))
        except Exception as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)
            raise

    runtime = _make_runtime(tmp_path, runner, max_concurrent=1)
    holder["rt"] = runtime
    app = create_app(runtime, allow_testserver_host=True)
    headers = _headers(runtime)
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={"items": _items_for_urls(["1", "2", "3"])},
        )
        assert created.status_code == 201, created.text
        list_id = created.json()["list_id"]
        task_ids.extend(it["task_id"] for it in created.json()["items"])
        for tid in task_ids:
            started[tid] = threading.Event()
            gate[tid] = threading.Event()

        started_res = client.post(
            f"/api/v1/application-lists/{list_id}/start",
            headers=headers,
            json={"expected_revision": 0},
        )
        assert started_res.status_code == 202, started_res.text
        detail = started_res.json()
        assert detail["status"] == "running"
        assert detail["revision"] == 1
        assert [it["state"] for it in detail["items"]] == [
            "running",
            "queued",
            "queued",
        ]
        assert detail["active_count"] == 3

        assert started[task_ids[0]].wait(timeout=10.0)
        assert not started[task_ids[1]].wait(timeout=0.3)
        # The first task enters waiting_human -> releases its slot -> next item starts.
        gate[task_ids[0]].set()
        assert started[task_ids[1]].wait(timeout=10.0)
        assert _wait_for(
            lambda: client.get(
                f"/api/v1/application-lists/{list_id}", headers=headers
            ).json()["items"][1]["state"]
            == "running"
        )
        detail = client.get(
            f"/api/v1/application-lists/{list_id}", headers=headers
        ).json()
        assert [it["state"] for it in detail["items"]] == [
            "waiting_human",
            "running",
            "queued",
        ]
        assert detail["items"][0]["blocked_reason"] == "需要你完成登录"
        assert detail["items"][1]["blocked_reason"] is None
        assert detail["waiting_count"] == 1
        assert detail["active_count"] == 2
        assert detail["succeeded_count"] == 0

        gate[task_ids[1]].set()
        assert started[task_ids[2]].wait(timeout=10.0)
        assert _wait_for(
            lambda: client.get(
                f"/api/v1/application-lists/{list_id}", headers=headers
            ).json()["items"][1]["state"]
            == "review"
        )
        detail = client.get(
            f"/api/v1/application-lists/{list_id}", headers=headers
        ).json()
        assert [it["state"] for it in detail["items"]] == [
            "waiting_human",
            "review",
            "running",
        ]
        assert detail["items"][1]["blocked_reason"] == "等待你审核确认"
        assert detail["waiting_count"] == 2
        assert detail["active_count"] == 1

        gate[task_ids[2]].set()
        assert runtime.worker.wait_until_idle(timeout_s=20.0) is True
        detail = client.get(
            f"/api/v1/application-lists/{list_id}", headers=headers
        ).json()
        # waiting_human/review are not terminal: list stays running.
        assert detail["status"] == "running"
        assert [it["state"] for it in detail["items"]] == [
            "waiting_human",
            "review",
            "review",
        ]
        assert detail["waiting_count"] == 3
        assert started_order == task_ids
    assert errors == []


def test_blocked_reason_mapping_and_parallel_waiting_dispatch(tmp_path: Path) -> None:
    holder: dict[str, AppRuntime] = {}
    behaviors: dict[str, tuple[str, str | None]] = {}
    task_ids: list[str] = []
    errors: list[Exception] = []

    def runner(task, ctx, navigate_on_start):
        try:
            store = holder["rt"].store
            kind, interaction = behaviors[task.id]
            field_key = f"{kind}_field"
            return ExecutionOutcome(
                task=_waiting_with_request(
                    store,
                    task.id,
                    kind=kind,
                    interaction=interaction,
                    field_key=field_key,
                )
            )
        except Exception as exc:  # pragma: no cover
            errors.append(exc)
            raise

    runtime = _make_runtime(tmp_path, runner, max_concurrent=4)
    holder["rt"] = runtime
    headers = _headers(runtime)
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        created = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={"items": _items_for_urls(["1", "2", "3", "4"])},
        )
        assert created.status_code == 201, created.text
        list_id = created.json()["list_id"]
        task_ids.extend(it["task_id"] for it in created.json()["items"])
        behaviors.update(
            {
                task_ids[0]: ("login", None),
                task_ids[1]: ("captcha", "sms_code"),
                task_ids[2]: ("captcha", "image"),
                task_ids[3]: ("missing_field", None),
            }
        )

        started = client.post(
            f"/api/v1/application-lists/{list_id}/start",
            headers=headers,
            json={"expected_revision": 0},
        )
        assert started.status_code == 202, started.text
        assert runtime.worker.wait_until_idle(timeout_s=20.0) is True

        detail = client.get(
            f"/api/v1/application-lists/{list_id}", headers=headers
        ).json()
        assert [it["state"] for it in detail["items"]] == ["waiting_human"] * 4
        assert [it["blocked_reason"] for it in detail["items"]] == [
            "需要你完成登录",
            "需要短信验证码",
            "需要完成安全验证",
            "需要你补充信息",
        ]
        assert detail["waiting_count"] == 4
        assert detail["active_count"] == 0
        assert detail["status"] == "running"
    assert errors == []


def test_pause_stops_dispatch_and_start_resumes(tmp_path: Path) -> None:
    holder: dict[str, AppRuntime] = {}
    started: dict[str, threading.Event] = {}
    release: dict[str, threading.Event] = {}
    calls: dict[str, int] = {}
    started_order: list[str] = []
    lock = threading.Lock()
    task_ids: list[str] = []
    errors: list[Exception] = []

    def runner(task, ctx, navigate_on_start):
        try:
            store = holder["rt"].store
            with lock:
                calls[task.id] = calls.get(task.id, 0) + 1
                started_order.append(task.id)
            started[task.id].set()
            assert release[task.id].wait(timeout=20.0), "test did not release runner"
            fresh = store.get_task(task.id)
            if fresh.control_request == "pause":
                return ExecutionOutcome(
                    task=store.transition_state(
                        fresh.id,
                        expected_revision=fresh.revision,
                        target_state=TaskState.PAUSED,
                        clear_lease=True,
                    )
                )
            return ExecutionOutcome(task=_to_state(store, task.id, TaskState.REVIEW))
        except Exception as exc:  # pragma: no cover
            errors.append(exc)
            raise

    runtime = _make_runtime(tmp_path, runner, max_concurrent=1)
    holder["rt"] = runtime
    app = create_app(runtime, allow_testserver_host=True)
    headers = _headers(runtime)
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={"items": _items_for_urls(["1", "2", "3"])},
        )
        assert created.status_code == 201, created.text
        list_id = created.json()["list_id"]
        task_ids.extend(it["task_id"] for it in created.json()["items"])
        for tid in task_ids:
            started[tid] = threading.Event()
            release[tid] = threading.Event()

        started_res = client.post(
            f"/api/v1/application-lists/{list_id}/start",
            headers=headers,
            json={"expected_revision": 0},
        )
        assert started_res.status_code == 202
        assert started[task_ids[0]].wait(timeout=10.0)
        assert not started[task_ids[1]].wait(timeout=0.2)

        paused_res = client.post(
            f"/api/v1/application-lists/{list_id}/pause",
            headers=headers,
            json={"expected_revision": 1},
        )
        assert paused_res.status_code == 202, paused_res.text
        paused_detail = paused_res.json()
        assert paused_detail["status"] == "paused"
        assert paused_detail["revision"] == 2
        # Queued items were removed from the worker pending queue.
        assert runtime.worker.is_waiting_for_slot(task_ids[1]) is False
        assert runtime.worker.is_waiting_for_slot(task_ids[2]) is False
        assert paused_detail["items"][0]["state"] == "running"

        release[task_ids[0]].set()
        assert runtime.worker.wait_until_idle(timeout_s=20.0) is True
        detail = client.get(
            f"/api/v1/application-lists/{list_id}", headers=headers
        ).json()
        assert detail["status"] == "paused"
        assert [it["state"] for it in detail["items"]] == [
            "paused",
            "queued",
            "queued",
        ]
        assert detail["items"][0]["blocked_reason"] is None
        assert calls.get(task_ids[0]) == 1
        assert task_ids[1] not in calls and task_ids[2] not in calls

        # Resume the list: paused task is resumed and queued items are dispatched again.
        resumed = client.post(
            f"/api/v1/application-lists/{list_id}/start",
            headers=headers,
            json={"expected_revision": 2},
        )
        assert resumed.status_code == 202, resumed.text
        assert resumed.json()["status"] == "running"
        assert resumed.json()["revision"] == 3
        assert _wait_for(lambda: calls.get(task_ids[0], 0) == 2)
        assert _wait_for(lambda: calls.get(task_ids[1], 0) == 1)
        assert calls.get(task_ids[2], 0) == 0

        # Starting an already running list is idempotent (no revision bump).
        idempotent = client.post(
            f"/api/v1/application-lists/{list_id}/start",
            headers=headers,
            json={"expected_revision": 3},
        )
        assert idempotent.status_code == 202
        assert idempotent.json()["revision"] == 3

        release[task_ids[1]].set()
        assert _wait_for(lambda: calls.get(task_ids[2], 0) == 1)
        release[task_ids[2]].set()
        assert runtime.worker.wait_until_idle(timeout_s=20.0) is True
        detail = client.get(
            f"/api/v1/application-lists/{list_id}", headers=headers
        ).json()
        assert [it["state"] for it in detail["items"]] == ["review"] * 3
        assert detail["waiting_count"] == 3
        assert started_order == [
            task_ids[0],
            task_ids[0],
            task_ids[1],
            task_ids[2],
        ]
    assert errors == []


def test_skip_retry_and_automatic_completion(tmp_path: Path) -> None:
    holder: dict[str, AppRuntime] = {}
    behaviors: dict[str, str] = {}
    calls: dict[str, int] = {}
    lock = threading.Lock()
    task_ids: list[str] = []
    item_ids: list[str] = []
    errors: list[Exception] = []

    def runner(task, ctx, navigate_on_start):
        try:
            store = holder["rt"].store
            with lock:
                call_no = calls.get(task.id, 0)
                calls[task.id] = call_no + 1
            behavior = behaviors.get(task.id, "review")
            if call_no == 0 and behavior == "waiting_login":
                return ExecutionOutcome(
                    task=_waiting_with_request(
                        store, task.id, kind="login", field_key="login"
                    )
                )
            if call_no == 0 and behavior == "failed":
                return ExecutionOutcome(
                    task=_to_state(
                        store, task.id, TaskState.FAILED, error_code="STEP_FAILED"
                    )
                )
            return ExecutionOutcome(task=_to_state(store, task.id, TaskState.REVIEW))
        except Exception as exc:  # pragma: no cover
            errors.append(exc)
            raise

    runtime = _make_runtime(tmp_path, runner, max_concurrent=3)
    holder["rt"] = runtime
    app = create_app(runtime, allow_testserver_host=True)
    headers = _headers(runtime)
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={
                "items": [
                    {"apply_url": f"{_BASE}/apply/1", "title": "岗位一"},
                    {"apply_url": f"{_BASE}/apply/2", "title": "岗位二"},
                    {"apply_url": f"{_BASE}/apply/3", "title": "岗位三"},
                    {"apply_url": "not a url", "title": "无效岗位"},
                ]
            },
        )
        assert created.status_code == 201, created.text
        detail = created.json()
        list_id = detail["list_id"]
        item_ids.extend(it["item_id"] for it in detail["items"])
        task_ids.extend(
            [detail["items"][0]["task_id"], detail["items"][1]["task_id"], detail["items"][2]["task_id"]]
        )
        assert detail["items"][3]["task_id"] is None
        behaviors.update(
            {
                task_ids[0]: "waiting_login",
                task_ids[1]: "review",
                task_ids[2]: "failed",
            }
        )

        started = client.post(
            f"/api/v1/application-lists/{list_id}/start",
            headers=headers,
            json={"expected_revision": 0},
        )
        assert started.status_code == 202, started.text
        assert runtime.worker.wait_until_idle(timeout_s=20.0) is True
        detail = client.get(
            f"/api/v1/application-lists/{list_id}", headers=headers
        ).json()
        assert [it["state"] for it in detail["items"]] == [
            "waiting_human",
            "review",
            "failed",
            "invalid",
        ]
        assert detail["items"][2]["error_code"] == "STEP_FAILED"
        assert detail["failed_count"] == 2  # failed + invalid
        assert detail["waiting_count"] == 2
        assert detail["status"] == "running"
        assert detail["revision"] == 1

        # Skipping an invalid item is idempotent: no revision bump, state stays invalid.
        skipped_invalid = client.post(
            f"/api/v1/application-lists/{list_id}/items/{item_ids[3]}/skip",
            headers=headers,
            json={"expected_revision": 1},
        )
        assert skipped_invalid.status_code == 202
        assert skipped_invalid.json()["revision"] == 1
        assert skipped_invalid.json()["items"][3]["state"] == "invalid"

        # Skip waiting_human item -> task cancelled.
        res = client.post(
            f"/api/v1/application-lists/{list_id}/items/{item_ids[0]}/skip",
            headers=headers,
            json={"expected_revision": 1},
        )
        assert res.status_code == 202, res.text
        assert res.json()["revision"] == 2
        assert res.json()["items"][0]["state"] == "cancelled"
        assert runtime.store.get_task(task_ids[0]).state == TaskState.CANCELLED

        # Skip review item -> all items terminal/invalid -> list auto-completes.
        res = client.post(
            f"/api/v1/application-lists/{list_id}/items/{item_ids[1]}/skip",
            headers=headers,
            json={"expected_revision": 2},
        )
        assert res.status_code == 202, res.text
        assert res.json()["items"][1]["state"] == "cancelled"
        # The final state change also triggered automatic completion (revision bump).
        assert res.json()["status"] == "completed"
        assert res.json()["revision"] == 4
        detail = res.json()
        assert detail["failed_count"] == 4
        assert detail["waiting_count"] == 0
        assert detail["active_count"] == 0

        # Starting a completed list is rejected; retrying an invalid item is rejected.
        start_completed = client.post(
            f"/api/v1/application-lists/{list_id}/start",
            headers=headers,
            json={"expected_revision": 4},
        )
        assert start_completed.status_code == 409
        assert start_completed.json()["error"]["code"] == "STATE_CONFLICT"
        retry_invalid = client.post(
            f"/api/v1/application-lists/{list_id}/items/{item_ids[3]}/retry",
            headers=headers,
            json={"expected_revision": 4},
        )
        assert retry_invalid.status_code == 409

        # Retry the failed item: re-queued, re-scheduled, and list reopens as running.
        retried = client.post(
            f"/api/v1/application-lists/{list_id}/items/{item_ids[2]}/retry",
            headers=headers,
            json={"expected_revision": 4},
        )
        assert retried.status_code == 202, retried.text
        assert retried.json()["status"] == "running"
        assert retried.json()["revision"] == 5
        assert runtime.worker.wait_until_idle(timeout_s=20.0) is True
        assert calls[task_ids[2]] == 2
        detail = client.get(
            f"/api/v1/application-lists/{list_id}", headers=headers
        ).json()
        assert detail["status"] == "running"
        assert detail["items"][2]["state"] == "review"
        assert detail["items"][2]["error_code"] is None

        # Retry on a non-failed/cancelled item is rejected.
        retry_review = client.post(
            f"/api/v1/application-lists/{list_id}/items/{item_ids[2]}/retry",
            headers=headers,
            json={"expected_revision": 5},
        )
        assert retry_review.status_code == 409
        assert retry_review.json()["error"]["code"] == "STATE_CONFLICT"

        # Skip the review item -> completed again.
        res = client.post(
            f"/api/v1/application-lists/{list_id}/items/{item_ids[2]}/skip",
            headers=headers,
            json={"expected_revision": 5},
        )
        assert res.status_code == 202, res.text
        assert res.json()["status"] == "completed"
        completed_rev = res.json()["revision"]

        # Retry a cancelled (skipped) item: allowed, re-queued and scheduled.
        reopened = client.post(
            f"/api/v1/application-lists/{list_id}/items/{item_ids[0]}/retry",
            headers=headers,
            json={"expected_revision": completed_rev},
        )
        assert reopened.status_code == 202, reopened.text
        assert reopened.json()["status"] == "running"
        assert runtime.worker.wait_until_idle(timeout_s=20.0) is True
        assert calls[task_ids[0]] == 2
        detail = client.get(
            f"/api/v1/application-lists/{list_id}", headers=headers
        ).json()
        assert detail["items"][0]["state"] == "review"
        assert detail["status"] == "running"

        # Unknown item / list ids are 404.
        not_found_item = client.post(
            f"/api/v1/application-lists/{list_id}/items/aitem-doesnotexist/skip",
            headers=headers,
            json={"expected_revision": detail["revision"]},
        )
        assert not_found_item.status_code == 404
        assert not_found_item.json()["error"]["code"] == "RESOURCE_NOT_FOUND"
        not_found_list = client.get(
            "/api/v1/application-lists/alist-doesnotexist", headers=headers
        )
        assert not_found_list.status_code == 404
    assert errors == []


def test_reorder_items_validation_and_running_dispatch_order(tmp_path: Path) -> None:
    holder: dict[str, AppRuntime] = {}
    started: dict[str, threading.Event] = {}
    release: dict[str, threading.Event] = {}
    started_order: list[str] = []
    lock = threading.Lock()
    errors: list[Exception] = []

    def runner(task, ctx, navigate_on_start):
        try:
            store = holder["rt"].store
            with lock:
                started_order.append(task.id)
            started[task.id].set()
            assert release[task.id].wait(timeout=20.0), "test did not release runner"
            return ExecutionOutcome(task=_to_state(store, task.id, TaskState.REVIEW))
        except Exception as exc:  # pragma: no cover
            errors.append(exc)
            raise

    runtime = _make_runtime(tmp_path, runner, max_concurrent=1)
    holder["rt"] = runtime
    app = create_app(runtime, allow_testserver_host=True)
    headers = _headers(runtime)
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={"items": _items_for_urls(["1", "2", "3"])},
        )
        assert created.status_code == 201, created.text
        detail = created.json()
        list_id = detail["list_id"]
        items = detail["items"]
        item_ids = [it["item_id"] for it in items]
        task_by_item = {it["item_id"]: it["task_id"] for it in items}
        for tid in task_by_item.values():
            started[tid] = threading.Event()
            release[tid] = threading.Event()

        # Validation errors: missing/extra/duplicate item ids -> 400 INVALID_INPUT.
        bad = client.patch(
            f"/api/v1/application-lists/{list_id}/items/reorder",
            headers=headers,
            json={"expected_revision": 0, "item_ids": item_ids[:2]},
        )
        assert bad.status_code == 400
        assert bad.json()["error"]["code"] == "INVALID_INPUT"
        dup = client.patch(
            f"/api/v1/application-lists/{list_id}/items/reorder",
            headers=headers,
            json={"expected_revision": 0, "item_ids": [item_ids[0], item_ids[0], item_ids[1]]},
        )
        assert dup.status_code == 400
        extra = client.patch(
            f"/api/v1/application-lists/{list_id}/items/reorder",
            headers=headers,
            json={
                "expected_revision": 0,
                "item_ids": item_ids + ["aitem-unknown"],
            },
        )
        assert extra.status_code == 400
        stale = client.patch(
            f"/api/v1/application-lists/{list_id}/items/reorder",
            headers=headers,
            json={"expected_revision": 9, "item_ids": item_ids},
        )
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "VERSION_CONFLICT"

        # Valid reorder updates positions and bumps revision.
        reordered = client.patch(
            f"/api/v1/application-lists/{list_id}/items/reorder",
            headers=headers,
            json={
                "expected_revision": 0,
                "item_ids": [item_ids[2], item_ids[0], item_ids[1]],
            },
        )
        assert reordered.status_code == 200, reordered.text
        body = reordered.json()
        assert body["revision"] == 1
        assert [it["item_id"] for it in body["items"]] == [
            item_ids[2],
            item_ids[0],
            item_ids[1],
        ]
        assert [it["position"] for it in body["items"]] == [1, 2, 3]

        # Restore original order and start; max_concurrent=1 queues remaining items.
        restored = client.patch(
            f"/api/v1/application-lists/{list_id}/items/reorder",
            headers=headers,
            json={"expected_revision": 1, "item_ids": item_ids},
        )
        assert restored.status_code == 200
        assert restored.json()["revision"] == 2

        started_res = client.post(
            f"/api/v1/application-lists/{list_id}/start",
            headers=headers,
            json={"expected_revision": 2},
        )
        assert started_res.status_code == 202, started_res.text
        first_task = task_by_item[item_ids[0]]
        second_task = task_by_item[item_ids[1]]
        third_task = task_by_item[item_ids[2]]
        assert started[first_task].wait(timeout=10.0)
        assert not started[second_task].wait(timeout=0.2)

        # Reorder while running: pending starts follow the new order (item3 then item2).
        reorder_running = client.patch(
            f"/api/v1/application-lists/{list_id}/items/reorder",
            headers=headers,
            json={
                "expected_revision": 3,
                "item_ids": [item_ids[0], item_ids[2], item_ids[1]],
            },
        )
        assert reorder_running.status_code == 200, reorder_running.text
        assert reorder_running.json()["revision"] == 4

        release[first_task].set()
        assert started[third_task].wait(timeout=10.0)
        assert not started[second_task].is_set()
        release[third_task].set()
        assert started[second_task].wait(timeout=10.0)
        release[second_task].set()
        assert runtime.worker.wait_until_idle(timeout_s=20.0) is True
        assert started_order == [first_task, third_task, second_task]
        detail = client.get(
            f"/api/v1/application-lists/{list_id}", headers=headers
        ).json()
        assert [it["state"] for it in detail["items"]] == ["review"] * 3
    assert errors == []


def test_create_list_auto_start_and_completion(tmp_path: Path) -> None:
    holder: dict[str, AppRuntime] = {}
    release = threading.Event()
    errors: list[Exception] = []

    def runner(task, ctx, navigate_on_start):
        try:
            store = holder["rt"].store
            assert release.wait(timeout=20.0), "test did not release runner"
            return ExecutionOutcome(
                task=_to_state(store, task.id, TaskState.FAILED, error_code="E_TEST")
            )
        except Exception as exc:  # pragma: no cover
            errors.append(exc)
            raise

    runtime = _make_runtime(tmp_path, runner, max_concurrent=2)
    holder["rt"] = runtime
    app = create_app(runtime, allow_testserver_host=True)
    headers = _headers(runtime)
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={
                "auto_start": True,
                "items": _items_for_urls(["1", "2"]),
            },
        )
        assert created.status_code == 201, created.text
        detail = created.json()
        list_id = detail["list_id"]
        assert detail["status"] == "running"
        assert detail["revision"] == 1
        assert [it["state"] for it in detail["items"]] == ["running", "running"]
        assert detail["active_count"] == 2

        release.set()
        assert runtime.worker.wait_until_idle(timeout_s=20.0) is True
        # Reading detail reconciles all-terminal items into completed.
        completed = client.get(
            f"/api/v1/application-lists/{list_id}", headers=headers
        ).json()
        assert completed["status"] == "completed"
        assert completed["revision"] == 2
        assert completed["failed_count"] == 2
        assert completed["active_count"] == 0
        assert [it["state"] for it in completed["items"]] == ["failed", "failed"]

        start_completed = client.post(
            f"/api/v1/application-lists/{list_id}/start",
            headers=headers,
            json={"expected_revision": 2},
        )
        assert start_completed.status_code == 409
        assert start_completed.json()["error"]["code"] == "STATE_CONFLICT"
    assert errors == []


def test_list_control_revision_conflicts_and_not_found(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path, None, allow_loopback=True)
    app = create_app(runtime, allow_testserver_host=True)
    headers = _headers(runtime)
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={"items": _items_for_urls(["1"])},
        )
        assert created.status_code == 201
        list_id = created.json()["list_id"]
        item_id = created.json()["items"][0]["item_id"]

        other = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={"items": _items_for_urls(["2"])},
        )
        other_item_id = other.json()["items"][0]["item_id"]

        for method, path, payload in [
            ("get", "/api/v1/application-lists/alist-missing", None),
            (
                "post",
                "/api/v1/application-lists/alist-missing/start",
                {"expected_revision": 0},
            ),
            (
                "post",
                "/api/v1/application-lists/alist-missing/pause",
                {"expected_revision": 0},
            ),
            (
                "patch",
                "/api/v1/application-lists/alist-missing/items/reorder",
                {"expected_revision": 0, "item_ids": ["x"]},
            ),
            (
                "post",
                "/api/v1/application-lists/alist-missing/items/aitem-x/skip",
                {"expected_revision": 0},
            ),
            (
                "post",
                "/api/v1/application-lists/alist-missing/items/aitem-x/retry",
                {"expected_revision": 0},
            ),
        ]:
            if method == "get":
                resp = client.get(path, headers=headers)
            else:
                resp = getattr(client, method)(path, headers=headers, json=payload)
            assert resp.status_code == 404, (path, resp.text)
            assert resp.json()["error"]["code"] == "RESOURCE_NOT_FOUND"

        # Optimistic revision checks on control operations.
        stale_start = client.post(
            f"/api/v1/application-lists/{list_id}/start",
            headers=headers,
            json={"expected_revision": 5},
        )
        assert stale_start.status_code == 409
        assert stale_start.json()["error"]["code"] == "VERSION_CONFLICT"
        stale_pause = client.post(
            f"/api/v1/application-lists/{list_id}/pause",
            headers=headers,
            json={"expected_revision": 5},
        )
        assert stale_pause.status_code == 409

        paused = client.post(
            f"/api/v1/application-lists/{list_id}/pause",
            headers=headers,
            json={"expected_revision": 0},
        )
        assert paused.status_code == 202
        assert paused.json()["status"] == "paused"
        assert paused.json()["revision"] == 1
        stale_skip = client.post(
            f"/api/v1/application-lists/{list_id}/items/{item_id}/skip",
            headers=headers,
            json={"expected_revision": 0},
        )
        assert stale_skip.status_code == 409

        # Item from another list is treated as not found.
        foreign_skip = client.post(
            f"/api/v1/application-lists/{list_id}/items/{other_item_id}/skip",
            headers=headers,
            json={"expected_revision": 1},
        )
        assert foreign_skip.status_code == 404
        assert foreign_skip.json()["error"]["code"] == "RESOURCE_NOT_FOUND"


def test_append_items_from_discovery_preserves_order_and_checks_revision(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path, None, allow_loopback=True)
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        headers = _headers(runtime)
        created = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={"name": "校招清单", "items": _items_for_urls(["1"])},
        )
        assert created.status_code == 201
        list_id = created.json()["list_id"]
        assert created.json()["revision"] == 0

        appended = client.post(
            f"/api/v1/application-lists/{list_id}/items",
            headers=headers,
            json={
                "expected_revision": 0,
                "site_authorized": False,
                "auto_start": False,
                "items": [
                    {
                        "apply_url": f"{_BASE}/apply/2",
                        "company_name": "星海科技",
                        "title": "前端工程师",
                        "batch_name": "2027 春招",
                        "external_id": "job-2",
                    },
                    {
                        "apply_url": f"{_BASE}/apply/3",
                        "company_name": "星海科技",
                        "title": "测试工程师",
                    },
                ],
            },
        )
        assert appended.status_code == 201, appended.text
        detail = appended.json()
        assert detail["total_count"] == 3
        assert detail["revision"] == 1
        assert [it["position"] for it in detail["items"]] == [1, 2, 3]
        assert [it["title"] for it in detail["items"]] == [
            "后端工程师 1",
            "前端工程师",
            "测试工程师",
        ]
        assert detail["items"][1]["task_id"] is not None
        assert detail["items"][2]["task_id"] is not None

        stale = client.post(
            f"/api/v1/application-lists/{list_id}/items",
            headers=headers,
            json={
                "expected_revision": 0,
                "site_authorized": False,
                "auto_start": False,
                "items": [{"apply_url": f"{_BASE}/apply/4", "title": "算法工程师"}],
            },
        )
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "VERSION_CONFLICT"

        runtime.list_store.update_list(
            list_id, expected_revision=1, status="completed"
        )
        completed = client.post(
            f"/api/v1/application-lists/{list_id}/items",
            headers=headers,
            json={
                "expected_revision": 2,
                "site_authorized": False,
                "auto_start": False,
                "items": [{"apply_url": f"{_BASE}/apply/4", "title": "算法工程师"}],
            },
        )
        assert completed.status_code == 409
        assert completed.json()["error"]["code"] == "STATE_CONFLICT"


def test_append_items_requires_site_authorization_for_remote_origin(tmp_path: Path) -> None:
    runtime = _make_runtime(
        tmp_path, None, real_site_pilot=True, allow_loopback=False
    )
    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        headers = _headers(runtime)
        created = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={"items": [{"apply_url": "https://jobs.example.com/apply/1"}]},
        )
        assert created.status_code == 403
        assert created.json()["error"]["code"] == "POLICY_DENIED"

        # Authorized creation then unauthorized append of a new origin is rejected.
        first = client.post(
            "/api/v1/application-lists",
            headers=headers,
            json={
                "site_authorized": True,
                "items": [{"apply_url": "https://jobs.example.com/apply/1"}],
            },
        )
        assert first.status_code == 201, first.text
        list_id = first.json()["list_id"]
        denied = client.post(
            f"/api/v1/application-lists/{list_id}/items",
            headers=headers,
            json={
                "expected_revision": 0,
                "site_authorized": False,
                "auto_start": False,
                "items": [{"apply_url": "https://other.example.com/apply/2"}],
            },
        )
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "POLICY_DENIED"
        approved = client.post(
            f"/api/v1/application-lists/{list_id}/items",
            headers=headers,
            json={
                "expected_revision": 0,
                "site_authorized": True,
                "auto_start": False,
                "items": [{"apply_url": "https://other.example.com/apply/2"}],
            },
        )
        assert approved.status_code == 201, approved.text
        assert approved.json()["total_count"] == 2
