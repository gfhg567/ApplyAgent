"""S05-02: login/captcha human takeover full-stack API + worker + LangGraph tests."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.browser.observer import PageObserver
from backend.app.browser.profiles import profile_dir_for
from backend.app.browser.session import BrowserSession
from backend.app.config import AppConfig
from backend.app.domain.models import PageKind
from backend.app.policy.gateway import PolicyGateway
from backend.app.policy.redaction import RedactionGuard, sha256_bytes
from backend.app.vault.keyring_store import InMemoryKeyringStore
from eval.fixtures.synthetic_data import build_synthetic_resolver
from eval.mock_ats.server import MockATSServer
from eval.suites.sprint02 import make_synthetic_chinese_resume_pdf

CANARY_CODE = "CANARY-SMS-CODE-847291"
CANARY_PASSWORD = "CANARY-PASSWORD-992211"


def _headers(runtime: AppRuntime) -> dict[str, str]:
    return {"Authorization": f"Bearer {runtime.session_token}"}


def _upload_and_confirm_resume(client: TestClient, headers: dict[str, str], pdf_bytes: bytes) -> str:
    r_res = client.post(
        "/api/v1/resumes",
        headers=headers,
        files={"file": ("resume.pdf", pdf_bytes, "application/pdf")},
    )
    assert r_res.status_code == 201, r_res.text
    resume_id = r_res.json()["resume_id"]
    for rid in r_res.json()["pending_revision_ids"]:
        rc = client.post(
            "/api/v1/profile/revisions/confirm",
            headers=headers,
            json={"revision_id": rid},
        )
        assert rc.status_code == 200, rc.text
    return resume_id


def _scan_tree_for_secret(root: Path, needles: tuple[str, ...]) -> list[str]:
    hits: list[str] = []
    if not root.exists():
        return hits
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        try:
            data = path.read_bytes().decode("utf-8", errors="ignore")
        except OSError:
            continue
        for needle in needles:
            if needle in data:
                hits.append(f"{path.name}:{needle}")
    return hits


def test_login_then_captcha_takeover_continue_requires_real_page_change(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        persistent_browser_profile="mock-takeover",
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
    headers = _headers(runtime)
    pdf_bytes = make_synthetic_chinese_resume_pdf(preferred_city="深圳", include_second_edu=False)
    apply_url = (
        f"{mock_ats_server.base_url}/forms/standard"
        "?app_key=gate-b-takeover&require_login=1&require_captcha=1"
    )
    observed_responses: list[str] = []

    with TestClient(app) as client:
        resume_id = _upload_and_confirm_resume(client, headers, pdf_bytes)
        r_create = client.post(
            "/api/v1/tasks",
            headers=headers,
            json={
                "apply_url": apply_url,
                "company_name": "星海科技",
                "title": "后端开发",
                "resume_version_id": resume_id,
                "form_type": "standard",
                "application_key": "gate-b-takeover",
            },
        )
        assert r_create.status_code == 201, r_create.text
        task_id = r_create.json()["task_id"]

        r_start = client.post(
            f"/api/v1/tasks/{task_id}/start",
            headers=headers,
            json={"expected_revision": 0},
        )
        assert r_start.status_code == 202, r_start.text
        assert runtime.worker.wait_until_idle(timeout_s=30.0) is True

        t_wait = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()
        observed_responses.append(json.dumps(t_wait))
        assert t_wait["state"] == "waiting_human", t_wait
        assert t_wait["pending_request_count"] == 1
        reqs = client.get(f"/api/v1/tasks/{task_id}/requests", headers=headers).json()["items"]
        login_req = reqs[0]
        assert login_req["kind"] == "login"
        assert login_req["field_key"] == "portal_login"
        assert login_req["status"] == "pending"

        # Answers endpoint must NEVER accept/store login or captcha "answers".
        r_bad_ans = client.post(
            f"/api/v1/tasks/{task_id}/answers",
            headers=headers,
            json={
                "request_id": login_req["request_id"],
                "answer": CANARY_CODE,
                "remember_scope": "profile",
                "sensitivity": "secret",
                "expected_revision": t_wait["revision"],
            },
        )
        assert r_bad_ans.status_code == 409, r_bad_ans.text
        assert r_bad_ans.json()["error"]["code"] == "STATE_CONFLICT"
        mems = client.get("/api/v1/memories", headers=headers).json()["items"]
        assert all(CANARY_CODE not in json.dumps(m) for m in mems)
        observed_responses.append(r_bad_ans.text)

        # Open/focus visible window request is accepted while waiting for takeover.
        r_open = client.post(f"/api/v1/tasks/{task_id}/takeover/open", headers=headers)
        assert r_open.status_code == 202, r_open.text
        assert r_open.json()["open_requested"] is True
        assert runtime.worker.wait_until_idle(timeout_s=15.0) is True
        assert runtime.worker.last_open_result == {"task_id": task_id, "opened": True}
        observed_responses.append(r_open.text)

        # "我已完成" BEFORE the user actually logged in: re-observe still sees login page,
        # task stays waiting_human with a NEW pending login request (old one resolved without value).
        r_cont1 = client.post(
            f"/api/v1/tasks/{task_id}/takeover/continue",
            headers=headers,
            json={"expected_revision": t_wait["revision"]},
        )
        assert r_cont1.status_code == 202, r_cont1.text
        observed_responses.append(r_cont1.text)
        assert runtime.worker.wait_until_idle(timeout_s=30.0) is True
        t_still = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()
        assert t_still["state"] == "waiting_human", t_still
        reqs2 = client.get(
            f"/api/v1/tasks/{task_id}/requests", headers=headers, params={"status": "all"}
        ).json()["items"]
        pending2 = [r for r in reqs2 if r["status"] == "pending"]
        assert len(pending2) == 1
        assert pending2[0]["kind"] == "login"
        assert pending2[0]["request_id"] != login_req["request_id"]
        old = next(r for r in reqs2 if r["request_id"] == login_req["request_id"])
        assert old["status"] == "resolved"

        # User completes login in the page (QR confirmation) -> page polls and moves to captcha.
        mock_ats_server.store.grant_login(True)
        time.sleep(1.0)
        r_cont2 = client.post(
            f"/api/v1/tasks/{task_id}/takeover/continue",
            headers=headers,
            json={"expected_revision": t_still["revision"]},
        )
        assert r_cont2.status_code == 202, r_cont2.text
        assert runtime.worker.wait_until_idle(timeout_s=30.0) is True
        t_captcha = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()
        assert t_captcha["state"] == "waiting_human", t_captcha
        reqs3 = client.get(
            f"/api/v1/tasks/{task_id}/requests", headers=headers, params={"status": "pending"}
        ).json()["items"]
        assert len(reqs3) == 1
        assert reqs3[0]["kind"] == "captcha"
        assert reqs3[0]["field_key"] == "portal_captcha"

        # User completes captcha in the page -> continue resumes and reaches review (no submission!).
        mock_ats_server.store.grant_captcha(True)
        time.sleep(1.0)
        r_cont3 = client.post(
            f"/api/v1/tasks/{task_id}/takeover/continue",
            headers=headers,
            json={"expected_revision": t_captcha["revision"]},
        )
        assert r_cont3.status_code == 202, r_cont3.text
        assert runtime.worker.wait_until_idle(timeout_s=30.0) is True
        t_review = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()
        assert t_review["state"] == "review", t_review
        assert mock_ats_server.store.submission_count() == 0

        # Wrong-state continue is rejected (409).
        r_cont_bad = client.post(
            f"/api/v1/tasks/{task_id}/takeover/continue",
            headers=headers,
            json={"expected_revision": t_review["revision"]},
        )
        assert r_cont_bad.status_code == 409, r_cont_bad.text

        # SSE events for the task must not contain canary values.
        r_sse = client.get(
            f"/api/v1/tasks/{task_id}/events",
            headers=headers,
            params={"follow": "false"},
        )
        assert r_sse.status_code == 200
        observed_responses.append(r_sse.text)

        # Clear isolated browser profile via API (closes matching sessions, deletes cookies).
        profile_dir = profile_dir_for(cfg, "mock-takeover")
        assert profile_dir.is_dir()
        r_clear = client.post(
            "/api/v1/browser-profiles/clear",
            headers=headers,
            json={"profile": "mock-takeover"},
        )
        assert r_clear.status_code == 202, r_clear.text
        assert runtime.worker.wait_until_idle(timeout_s=15.0) is True
        assert runtime.worker.last_clear_result == {
            "profile": "mock-takeover",
            "cleared": True,
        }
        assert not profile_dir.exists()

        r_clear_bad = client.post(
            "/api/v1/browser-profiles/clear",
            headers=headers,
            json={"profile": "../escape"},
        )
        assert r_clear_bad.status_code in (400, 422)

        # Zero canary/token leakage in business DB/WAL, checkpoints, runtime files and responses.
        needles = (CANARY_CODE, CANARY_PASSWORD)
        assert _scan_tree_for_secret(cfg.app_data_dir, needles) == []
        assert all(not any(n in blob for n in needles) for blob in observed_responses)

        # Inspect SQLite directly for human_requests: only takeover marker refs, no raw answer.
        con = sqlite3.connect(cfg.db_path)
        try:
            rows = con.execute(
                "SELECT answer_ref FROM human_requests WHERE task_id = ?", (task_id,)
            ).fetchall()
        finally:
            con.close()
        assert rows
        assert all(
            row[0] is None or row[0].startswith("takeover:portal_") for row in rows
        )
        assert any(row[0] == "takeover:portal_login" for row in rows)


def test_login_page_observer_never_captures_typed_passwords_or_codes(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        headless=True,
        bypass_proxy_for_loopback=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
    )
    resolver, _ = build_synthetic_resolver(
        base_url=mock_ats_server.base_url, files_dir=tmp_path / "fixtures_files"
    )
    policy = PolicyGateway(
        allowed_origins={mock_ats_server.base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    redaction = RedactionGuard()
    with BrowserSession(policy=policy, config=cfg) as session:
        page = session.page
        page.goto(
            f"{mock_ats_server.base_url}/login?next=/forms/standard",
            wait_until="domcontentloaded",
        )
        page.fill("#sms_code", CANARY_CODE)
        page.fill("#password", CANARY_PASSWORD)
        observer = PageObserver(session=session, redaction=redaction)
        obs = observer.observe()
        assert obs.page_kind == PageKind.LOGIN
        by_name = {el.name_attr: el for el in obs.elements}
        for field_name in ("sms_code", "password"):
            el = by_name[field_name]
            assert el.masked_preview is None
            assert el.value_hash is None
        dumped = obs.model_dump_json()
        assert CANARY_CODE not in dumped
        assert CANARY_PASSWORD not in dumped
        # Human-input submit arming toggles only the explicit takeover flag.
        session.set_human_input_armed(True)
        assert page.evaluate("() => window.__applyAgentHumanInput") is True
        assert page.evaluate("() => window.__applyAgentSubmitArmed") is False
        session.set_human_input_armed(False)
        assert page.evaluate("() => window.__applyAgentHumanInput") is False
