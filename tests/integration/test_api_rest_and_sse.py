"""Integration tests for S03-04 & S03-05: FastAPI security, /api/v1 REST, idempotency, and SSE."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.config import AppConfig
from backend.app.vault.keyring_store import InMemoryKeyringStore
from eval.mock_ats.server import MockATSServer
from eval.oracles.sprint01_oracle import Sprint01Oracle
from eval.suites.sprint02 import (
    CANARY_ID,
    CANARY_PHONE,
    make_synthetic_chinese_resume_pdf,
)
from backend.app.policy.redaction import sha256_bytes


def _parse_sse_events(raw_text: str) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    cur: dict[str, object] = {}
    for line in raw_text.splitlines():
        if line.startswith(":"):
            continue
        if not line.strip():
            if cur:
                events.append(cur)
                cur = {}
            continue
        if line.startswith("id: "):
            cur["id"] = int(line[4:].strip())
        elif line.startswith("event: "):
            cur["event"] = line[7:].strip()
        elif line.startswith("data: "):
            cur["data"] = json.loads(line[6:])
    if cur:
        events.append(cur)
    return events


def test_api_security_idempotency_validation_and_crud(tmp_path: Path) -> None:
    """Covers API01 (401/403), API02 (Idempotency-Key), API03 (409 rev), API04 (CRUD), API05 (413/415/400)."""
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        max_upload_bytes=128 * 1024,
        sse_heartbeat_seconds=0.1,
        real_site_pilot=True,
        real_site_allowed_origins=("https://careers.xinghai.example",),
    )
    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,  # production URL guardrail active
    )
    app = create_app(runtime, allow_testserver_host=True)
    headers = {"Authorization": f"Bearer {runtime.session_token}"}

    with TestClient(app) as client:
        # API01: Missing token -> 401 AUTH_REQUIRED
        r_no_auth = client.get("/api/v1/health")
        assert r_no_auth.status_code == 401
        assert r_no_auth.json()["error"]["code"] == "AUTH_REQUIRED"

        # API01: Wrong token -> 401
        r_bad_tok = client.get("/api/v1/health", headers={"Authorization": "Bearer wrong"})
        assert r_bad_tok.status_code == 401

        # API01: External Origin -> 403 POLICY_DENIED
        r_bad_origin = client.get(
            "/api/v1/health",
            headers={**headers, "Origin": "https://evil-site.example"},
        )
        assert r_bad_origin.status_code == 403
        assert r_bad_origin.json()["error"]["code"] == "POLICY_DENIED"

        # API01: Null Origin -> 403
        r_null_origin = client.get(
            "/api/v1/health",
            headers={**headers, "Origin": "null"},
        )
        assert r_null_origin.status_code == 403

        # API01: Foreign Host (DNS rebinding) -> 403
        r_bad_host = client.get(
            "/api/v1/health",
            headers={**headers, "Host": "attacker.example:18787"},
        )
        assert r_bad_host.status_code == 403

        # Valid auth passes + OpenAPI schema is valid
        assert client.get("/api/v1/health", headers=headers).status_code == 200
        openapi_resp = client.get("/openapi.json", headers=headers)
        assert openapi_resp.status_code == 200
        assert "/api/v1/tasks/{task_id}/events" in openapi_resp.json()["paths"]

        # API05: Invalid PDF magic -> 415 UNSUPPORTED_FILE
        r_bad_pdf = client.post(
            "/api/v1/resumes",
            headers=headers,
            files={"file": ("fake.pdf", b"not-a-pdf-header", "application/pdf")},
        )
        assert r_bad_pdf.status_code == 415
        assert r_bad_pdf.json()["error"]["code"] == "UNSUPPORTED_FILE"

        # API05: Oversized attachment -> 413 FILE_TOO_LARGE
        r_big = client.post(
            "/api/v1/attachments",
            headers=headers,
            files={"file": ("big.txt", b"A" * (130 * 1024), "text/plain")},
        )
        assert r_big.status_code == 413
        assert r_big.json()["error"]["code"] == "FILE_TOO_LARGE"

        # API05: Loopback apply_url forbidden in production policy -> 400 INVALID_URL
        r_lb_url = client.post(
            "/api/v1/tasks",
            headers=headers,
            json={"apply_url": "http://127.0.0.1:9999/apply", "company_name": "Evil", "title": "Dev"},
        )
        assert r_lb_url.status_code == 400
        assert r_lb_url.json()["error"]["code"] == "INVALID_URL"

        # API04: Valid PDF resume upload + inspect + confirm + profile PATCH + stale revision 409 (API03)
        pdf_bytes = make_synthetic_chinese_resume_pdf()
        r_res = client.post(
            "/api/v1/resumes",
            headers=headers,
            files={"file": ("lin_resume.pdf", pdf_bytes, "application/pdf")},
        )
        assert r_res.status_code == 201
        res_data = r_res.json()
        assert res_data["parse_status"] == "parsed"
        assert CANARY_ID not in r_res.text and CANARY_PHONE not in r_res.text

        r_res_get = client.get(f"/api/v1/resumes/{res_data['resume_id']}", headers=headers)
        assert r_res_get.status_code == 200
        assert CANARY_ID not in r_res_get.text and CANARY_PHONE not in r_res_get.text

        # Sprint 04 desktop bridge helper: sanitized resume version listing
        r_res_list = client.get("/api/v1/resumes", headers=headers)
        assert r_res_list.status_code == 200
        resume_items = r_res_list.json()["items"]
        listed = next(item for item in resume_items if item["resume_id"] == res_data["resume_id"])
        assert listed["display_name"] == "lin_resume.pdf"
        assert listed["parse_status"] == "parsed"
        assert listed["pending_count"] >= 1
        assert CANARY_ID not in r_res_list.text and CANARY_PHONE not in r_res_list.text

        for rev_id in res_data["pending_revision_ids"]:
            rc = client.post(
                "/api/v1/profile/revisions/confirm",
                headers=headers,
                json={"revision_id": rev_id},
            )
            assert rc.status_code == 200

        r_fields = client.get("/api/v1/profile/fields", headers=headers)
        assert r_fields.status_code == 200
        assert CANARY_ID not in r_fields.text and CANARY_PHONE not in r_fields.text
        city_f = next(f for f in r_fields.json()["items"] if f["field_key"] == "preferred_city")
        # API03: Wrong expected_revision -> 409 VERSION_CONFLICT
        r_stale_f = client.patch(
            f"/api/v1/profile/fields/{city_f['field_id']}",
            headers=headers,
            json={"value": "杭州", "expected_revision": city_f["version"] + 5},
        )
        assert r_stale_f.status_code == 409
        assert r_stale_f.json()["error"]["code"] == "VERSION_CONFLICT"

        r_ok_f = client.patch(
            f"/api/v1/profile/fields/{city_f['field_id']}",
            headers=headers,
            json={"value": "上海", "expected_revision": city_f["version"]},
        )
        assert r_ok_f.status_code == 200
        assert r_ok_f.json()["version"] == city_f["version"] + 1

        # API04: Memory CRUD + FTS5 trigram search + stale revision 409 + delete
        r_mem = client.post(
            "/api/v1/memories",
            headers=headers,
            json={
                "mem_key": "self_intro",
                "kind": "semantic",
                "value": "擅长高并发后端服务与分布式系统架构",
            },
        )
        assert r_mem.status_code == 201
        mem_id = r_mem.json()["memory"]["id"]
        r_search = client.get("/api/v1/memories", headers=headers, params={"q": "分布式系统"})
        assert r_search.status_code == 200
        assert len(r_search.json()["items"]) == 1

        r_mem_stale = client.patch(
            f"/api/v1/memories/{mem_id}",
            headers=headers,
            json={"expected_revision": 99, "value": "新描述"},
        )
        assert r_mem_stale.status_code == 409

        # Successful PATCH keeps the resource id stable, bumps version and refreshes FTS5
        r_mem_ok = client.patch(
            f"/api/v1/memories/{mem_id}",
            headers=headers,
            json={"expected_revision": 1, "value": "擅长高并发分布式系统架构"},
        )
        assert r_mem_ok.status_code == 200
        assert r_mem_ok.json()["id"] == mem_id
        assert r_mem_ok.json()["version"] == 2
        assert r_mem_ok.json()["masked_value"] == "擅长高并发分布式系统架构"
        r_search2 = client.get("/api/v1/memories", headers=headers, params={"q": "分布式系统"})
        assert len(r_search2.json()["items"]) == 1
        assert r_search2.json()["items"][0]["id"] == mem_id
        r_mem_old_rev = client.patch(
            f"/api/v1/memories/{mem_id}",
            headers=headers,
            json={"expected_revision": 1, "value": "过期版本覆盖"},
        )
        assert r_mem_old_rev.status_code == 409
        assert r_mem_old_rev.json()["error"]["code"] == "VERSION_CONFLICT"

        r_mem_del = client.delete(f"/api/v1/memories/{mem_id}", headers=headers)
        assert r_mem_del.status_code == 200
        assert client.get("/api/v1/memories", headers=headers, params={"q": "分布式系统"}).json()["items"] == []
        # Deleted memory must stay inaccessible and cannot be resurrected via PATCH
        r_del_get = client.get(f"/api/v1/memories/{mem_id}", headers=headers)
        assert r_del_get.status_code == 404
        r_del_patch = client.patch(
            f"/api/v1/memories/{mem_id}",
            headers=headers,
            json={"expected_revision": 2, "value": "复活已删除记忆"},
        )
        assert r_del_patch.status_code == 404
        assert r_del_patch.json()["error"]["code"] == "RESOURCE_NOT_FOUND"

        # API02: POST /api/v1/tasks with Idempotency-Key replay & 409 conflict + duplicate check
        task_payload = {
            "apply_url": "https://careers.xinghai.example/jobs/101?utm_source=ads",
            "company_name": "星海科技",
            "title": "后端工程师",
            "resume_version_id": res_data["resume_id"],
            "external_id": "101",
        }
        r_t1 = client.post(
            "/api/v1/tasks",
            headers={**headers, "Idempotency-Key": "create-job-101"},
            json=task_payload,
        )
        assert r_t1.status_code == 201
        tid1 = r_t1.json()["task_id"]

        # Exact replay with same Idempotency-Key -> returns same task_id!
        r_t1_replay = client.post(
            "/api/v1/tasks",
            headers={**headers, "Idempotency-Key": "create-job-101"},
            json=task_payload,
        )
        assert r_t1_replay.status_code == 201
        assert r_t1_replay.json()["task_id"] == tid1

        # Same Idempotency-Key with different payload -> 409 IDEMPOTENCY_CONFLICT!
        r_t1_conflict = client.post(
            "/api/v1/tasks",
            headers={**headers, "Idempotency-Key": "create-job-101"},
            json={**task_payload, "title": "算法工程师"},
        )
        assert r_t1_conflict.status_code == 409
        assert r_t1_conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

        # Different Idempotency-Key for same already-active job without confirm_duplicate -> 409 DUPLICATE_APPLICATION
        r_dup = client.post(
            "/api/v1/tasks",
            headers=headers,
            json=task_payload,
        )
        assert r_dup.status_code == 409
        assert r_dup.json()["error"]["code"] == "DUPLICATE_APPLICATION"


def test_api_full_e2e_rest_sse_resume_and_oracle(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    """Covers E2E01 + SSE01 (Last-Event-ID replay + heartbeat) + SSE02 (zero canary across REST/SSE)."""
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
        sse_heartbeat_seconds=0.1,
    )
    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=True,
    )
    app = create_app(runtime, allow_testserver_host=True)
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    oracle = Sprint01Oracle(store=mock_ats_server.store, redaction=runtime.redaction)

    pdf_bytes = make_synthetic_chinese_resume_pdf(preferred_city="深圳", include_second_edu=False)
    pdf_sha = sha256_bytes(pdf_bytes)

    all_http_and_sse_blobs: list[str] = []

    with TestClient(app) as client:
        # 1. Upload synthetic Chinese PDF resume & confirm parsed fields
        r_res = client.post(
            "/api/v1/resumes",
            headers=headers,
            files={"file": ("e2e_resume.pdf", pdf_bytes, "application/pdf")},
        )
        assert r_res.status_code == 201
        all_http_and_sse_blobs.append(r_res.text)
        resume_id = r_res.json()["resume_id"]
        for rid in r_res.json()["pending_revision_ids"]:
            rc = client.post(
                "/api/v1/profile/revisions/confirm",
                headers=headers,
                json={"revision_id": rid},
            )
            assert rc.status_code == 200

        # 2. Create multistep task requiring available_date
        apply_url = f"{mock_ats_server.base_url}/forms/multistep?step=1&draft_id=api-e2e-draft&require_available_date=1"
        r_create = client.post(
            "/api/v1/tasks",
            headers={**headers, "Idempotency-Key": "e2e-create"},
            json={
                "apply_url": apply_url,
                "company_name": "星海科技",
                "title": "后端开发",
                "resume_version_id": resume_id,
                "form_type": "multistep",
                "application_key": "api-e2e-draft",
            },
        )
        assert r_create.status_code == 201
        all_http_and_sse_blobs.append(r_create.text)
        task_id = r_create.json()["task_id"]

        # 3. Start task asynchronously on isolated worker thread -> hits waiting_human
        r_start = client.post(
            f"/api/v1/tasks/{task_id}/start",
            headers=headers,
            json={"expected_revision": 0},
        )
        assert r_start.status_code == 202
        assert runtime.worker.wait_until_idle(timeout_s=25.0) is True

        r_task_wait = client.get(f"/api/v1/tasks/{task_id}", headers=headers)
        assert r_task_wait.status_code == 200
        all_http_and_sse_blobs.append(r_task_wait.text)
        t_wait = r_task_wait.json()
        assert t_wait["state"] == "waiting_human"
        assert t_wait["pending_request_count"] == 1

        # 4. SSE Part 1: stream events up to waiting_human (including heartbeat check on brief follow)
        r_sse_1 = client.get(
            f"/api/v1/tasks/{task_id}/events",
            headers=headers,
            params={"follow": "true", "idle_timeout_s": 0.25},
        )
        assert r_sse_1.status_code == 200
        assert "text/event-stream" in r_sse_1.headers["content-type"]
        assert ": heartbeat" in r_sse_1.text
        all_http_and_sse_blobs.append(r_sse_1.text)
        events_part1 = _parse_sse_events(r_sse_1.text)
        assert len(events_part1) >= 3
        last_seen_id = int(events_part1[-1]["id"])
        assert any(e["event"] == "human.requested" for e in events_part1)

        # 5. Answer human request via POST /answers (test duplicate Idempotency-Key replay too!)
        r_reqs = client.get(f"/api/v1/tasks/{task_id}/requests", headers=headers)
        req_id = r_reqs.json()["items"][0]["request_id"]
        ans_body = {
            "request_id": req_id,
            "answer": "2027-03-01",
            "remember_scope": "profile",
            "expected_revision": t_wait["revision"],
        }
        # Stale revision must 409 BEFORE any memory write or request resolution
        r_ans_stale = client.post(
            f"/api/v1/tasks/{task_id}/answers",
            headers=headers,
            json={**ans_body, "expected_revision": t_wait["revision"] + 5},
        )
        assert r_ans_stale.status_code == 409
        assert r_ans_stale.json()["error"]["code"] == "VERSION_CONFLICT"
        assert (
            len(
                client.get(
                    f"/api/v1/tasks/{task_id}/requests", headers=headers
                ).json()["items"]
            )
            == 1
        )
        mems_after_stale = client.get("/api/v1/memories", headers=headers).json()["items"]
        assert not any(m["mem_key"] == "available_date" for m in mems_after_stale)

        r_ans1 = client.post(
            f"/api/v1/tasks/{task_id}/answers",
            headers={**headers, "Idempotency-Key": "ans-1"},
            json=ans_body,
        )
        assert r_ans1.status_code == 202
        r_ans2 = client.post(
            f"/api/v1/tasks/{task_id}/answers",
            headers={**headers, "Idempotency-Key": "ans-1"},
            json=ans_body,
        )
        assert r_ans2.status_code == 202
        assert r_ans2.json() == r_ans1.json()
        # Duplicate answer without Idempotency-Key: exact same answer -> idempotent 202,
        # a different answer on an already-resolved request -> 409 STATE_CONFLICT.
        r_ans_dup_same = client.post(
            f"/api/v1/tasks/{task_id}/answers",
            headers=headers,
            json=ans_body,
        )
        assert r_ans_dup_same.status_code == 202
        r_ans_dup_diff = client.post(
            f"/api/v1/tasks/{task_id}/answers",
            headers=headers,
            json={**ans_body, "answer": "2028-01-01"},
        )
        assert r_ans_dup_diff.status_code == 409
        assert r_ans_dup_diff.json()["error"]["code"] == "STATE_CONFLICT"
        avail_mems = [
            m
            for m in client.get("/api/v1/memories", headers=headers).json()["items"]
            if m["mem_key"] == "available_date"
        ]
        assert len(avail_mems) == 1

        # 6. Start again -> reaches review
        rev_after_ans = r_ans1.json()["revision"]
        r_start2 = client.post(
            f"/api/v1/tasks/{task_id}/start",
            headers=headers,
            json={"expected_revision": rev_after_ans},
        )
        assert r_start2.status_code == 202
        assert runtime.worker.wait_until_idle(timeout_s=25.0) is True

        r_rev = client.get(f"/api/v1/tasks/{task_id}/review", headers=headers)
        assert r_rev.status_code == 200
        all_http_and_sse_blobs.append(r_rev.text)
        rev_data = r_rev.json()
        t_rev = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()
        assert t_rev["state"] == "review"

        # 7. Approve review & dispatch single isolated submission
        r_app = client.post(
            f"/api/v1/tasks/{task_id}/approve",
            headers={**headers, "Idempotency-Key": "approve-1"},
            json={
                "review_id": rev_data["review_id"],
                "digest": rev_data["digest"],
                "expected_revision": t_rev["revision"],
            },
        )
        assert r_app.status_code == 202
        assert runtime.worker.wait_until_idle(timeout_s=25.0) is True

        t_done = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()
        assert t_done["state"] == "succeeded"

        # 8. SSE Part 2: Reconnect with Last-Event-ID -> catches EVERY remaining event with ZERO duplicates!
        r_sse_2 = client.get(
            f"/api/v1/tasks/{task_id}/events",
            headers={**headers, "Last-Event-ID": str(last_seen_id)},
            params={"follow": "false"},
        )
        assert r_sse_2.status_code == 200
        all_http_and_sse_blobs.append(r_sse_2.text)
        events_part2 = _parse_sse_events(r_sse_2.text)
        assert len(events_part2) >= 4
        ids1 = [int(e["id"]) for e in events_part1]
        ids2 = [int(e["id"]) for e in events_part2]
        assert min(ids2) > max(ids1)
        assert set(ids1).isdisjoint(set(ids2))
        ev2_types = [e["event"] for e in events_part2]
        assert "human.resolved" in ev2_types
        assert "review.ready" in ev2_types
        assert "submission.intent" in ev2_types
        assert "submission.verified" in ev2_types
        # 07_DB §8: every SSE data frame carries the event-time task revision
        all_events = events_part1 + events_part2
        assert all(isinstance(e["data"].get("revision"), int) for e in all_events)
        assert max(int(e["data"]["revision"]) for e in events_part2) == t_done["revision"]

        # 9. Verified application record exposed via GET /api/v1/applications
        r_apps = client.get("/api/v1/applications", headers=headers)
        assert r_apps.status_code == 200
        all_http_and_sse_blobs.append(r_apps.text)
        assert len(r_apps.json()["items"]) == 1
        assert r_apps.json()["items"][0]["task_id"] == task_id

    # Independent Oracle confirms exact submitted values & encrypted PDF SHA-256
    verdict = oracle.verify_submission(
        case_id="API-E2E-01",
        form_type="multistep",
        application_key="api-e2e-draft",
        expected_fields={
            "full_name": "林知夏",
            "phone": CANARY_PHONE,
            "id_number": CANARY_ID,
            "preferred_city": "深圳",
            "available_date": "2027-03-01",
        },
        expected_attachment_hashes={"resume_file": pdf_sha},
        expected_submit_count=1,
    )
    assert verdict.passed is True

    # SSE02: Zero canary or session token leaks across ALL HTTP responses, SSE frames, and disk files!
    for blob in all_http_and_sse_blobs:
        assert CANARY_ID not in blob
        assert CANARY_PHONE not in blob
        assert runtime.session_token not in blob
    for fpath in cfg.app_data_dir.rglob("*"):
        if fpath.is_file():
            raw = fpath.read_bytes()
            assert CANARY_ID.encode("utf-8") not in raw, f"Canary leaked in {fpath}"
            assert CANARY_PHONE.encode("utf-8") not in raw, f"Phone canary leaked in {fpath}"
            assert runtime.session_token.encode("utf-8") not in raw, f"Token leaked in {fpath}"


def test_idempotency_key_concurrent_same_key_creates_exactly_one_task(
    tmp_path: Path, monkeypatch
) -> None:
    """Concurrent same-key POSTs execute the side effect once and replay the same result."""
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        real_site_pilot=True,
        real_site_allowed_origins=("https://careers.example.invalid",),
    )
    runtime = AppRuntime(
        config=cfg, keyring_store=InMemoryKeyringStore(), allow_explicit_loopback=False
    )
    app = create_app(runtime, allow_testserver_host=True)
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    payload = {
        "apply_url": "https://careers.example.invalid/jobs/concurrent-1",
        "company_name": "星海科技",
        "title": "后端工程师",
        "external_id": "concurrent-1",
    }

    # Expand the lookup -> side-effect window so racing requests would duplicate without single-flight.
    original_import = runtime.registry.import_job

    def _slow_import(*args, **kwargs):
        result = original_import(*args, **kwargs)
        time.sleep(0.15)
        return result

    monkeypatch.setattr(runtime.registry, "import_job", _slow_import)
    barrier = threading.Barrier(4)

    with TestClient(app) as client:
        def _post():
            barrier.wait()
            return client.post(
                "/api/v1/tasks",
                headers={**headers, "Idempotency-Key": "race-key-1"},
                json=payload,
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(lambda _: _post(), range(4)))

    assert all(r.status_code == 201 for r in responses)
    assert len({r.json()["task_id"] for r in responses}) == 1
    assert len(runtime.store.list_tasks(limit=100)) == 1


def test_sse_follow_false_drains_all_batches_and_rejects_invalid_cursor(
    tmp_path: Path,
) -> None:
    """follow=false must return ALL historical events (>200 batch) and reject bad Last-Event-ID."""
    cfg = AppConfig(app_data_dir=tmp_path / "app-data", sse_heartbeat_seconds=0.1)
    runtime = AppRuntime(
        config=cfg, keyring_store=InMemoryKeyringStore(), allow_explicit_loopback=False
    )
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    task = runtime.store.create_task(
        job_ref="job:sse-bulk",
        profile_fixture_ref="fixture:default",
        apply_url_ref="url:external",
        allowed_origin="https://careers.example.invalid",
        form_type="standard",
        application_key="sse-bulk",
    )
    for i in range(205):
        runtime.store.append_event(
            task_id=task.id, event_type="action.started", payload={"seq": i}
        )

    with TestClient(create_app(runtime, allow_testserver_host=True)) as client:
        r_bad = client.get(
            f"/api/v1/tasks/{task.id}/events",
            headers={**headers, "Last-Event-ID": "not-a-number"},
            params={"follow": "false"},
        )
        assert r_bad.status_code == 400
        assert r_bad.json()["error"]["code"] == "INVALID_INPUT"

        r_all = client.get(
            f"/api/v1/tasks/{task.id}/events",
            headers=headers,
            params={"follow": "false"},
        )
        assert r_all.status_code == 200
        events = _parse_sse_events(r_all.text)
        assert len(events) == 206  # 1 task.created + 205 appended events
        seqs = [
            e["data"]["payload"]["seq"]
            for e in events
            if e["event"] == "action.started"
        ]
        assert seqs == list(range(205))
        ids = [int(e["id"]) for e in events]
        assert ids == sorted(ids) and len(set(ids)) == len(ids)

        mid_cursor = ids[100]
        r_tail = client.get(
            f"/api/v1/tasks/{task.id}/events",
            headers={**headers, "Last-Event-ID": str(mid_cursor)},
            params={"follow": "false"},
        )
        assert r_tail.status_code == 200
        tail = _parse_sse_events(r_tail.text)
        assert len(tail) == 206 - 101
        assert min(int(e["id"]) for e in tail) > mid_cursor
