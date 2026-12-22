"""Integration tests for read-only job discovery (找工作 / 网申岗位)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.config import AppConfig
from backend.app.vault.keyring_store import InMemoryKeyringStore
from eval.mock_ats.server import MockATSServer


def _make_runtime(
    tmp_path: Path, mock_ats_server: MockATSServer | None
) -> AppRuntime:
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        discovery_mock_base_url=mock_ats_server.base_url if mock_ats_server else None,
        discovery_browser_headless=True,
        discovery_browser_wait_ms=250,
        discovery_min_interval_seconds=0.0,
        discovery_http_timeout_seconds=5.0,
        headless=True,
    )
    return AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=mock_ats_server is not None,
    )


def _auth(runtime: AppRuntime) -> dict[str, str]:
    return {"Authorization": f"Bearer {runtime.session_token}"}


def test_discovery_sources_api_lists_catalog_with_mock_mode(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    runtime = _make_runtime(tmp_path, mock_ats_server)
    app = create_app(runtime, allow_testserver_host=True)
    with TestClient(app) as client:
        resp = client.get("/api/v1/discovery/sources", headers=_auth(runtime))
        assert resp.status_code == 200
        items = resp.json()["items"]
        by_id = {item["id"]: item for item in items}
        assert by_id["boss"]["group"] == "login"
        assert by_id["boss"]["access_mode"] == "browser"
        assert by_id["boss"]["login_requirement"] == "required"
        assert by_id["boss"]["verified"] is False
        assert by_id["boss"]["default_selected"] is False
        assert by_id["mock-ats"]["verified"] is True
        assert by_id["mock-ats"]["default_selected"] is True
        assert by_id["mock-ats-login"]["login_requirement"] == "required"
        assert by_id["mock-ats-login"]["default_selected"] is False
        assert by_id["beisen"]["searchable"] is False
        assert by_id["beisen"]["group"] == "ats"


def test_discovery_search_public_mock_dedupes_and_saves_jobs(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    runtime = _make_runtime(tmp_path, mock_ats_server)
    app = create_app(runtime, allow_testserver_host=True)
    headers = _auth(runtime)
    with TestClient(app) as client:
        # Keyword search with explicit mock source.
        resp = client.post(
            "/api/v1/discovery/search",
            json={"keyword": "后端", "source_ids": ["mock-ats"], "limit": 10},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["total"] == 1
        assert body["saved_count"] == 1
        card = body["items"][0]
        assert card["company_name"] == "星海科技"
        assert card["title"] == "后端开发工程师"
        assert card["location"] == "深圳"
        assert card["batch_name"] == "2027 校招"
        assert card["source_id"] == "mock-ats"
        assert card["source_name"] == "本地模拟招聘站（免登录）"
        assert card["apply_url"] == f"{mock_ats_server.base_url}/discovery/jobs/mock-backend"
        assert card["job_id"] and card["job_id"].startswith("job-")
        assert body["sources"] == [
            {
                "source_id": "mock-ats",
                "source_name": "本地模拟招聘站（免登录）",
                "group": "public",
                "status": "ok",
                "message": "找到 1 条岗位",
                "count": 1,
            }
        ]

        # Saved jobs are persisted in the local registry and surfaced in the library feed.
        saved = client.get("/api/v1/discovery/jobs", headers=headers)
        assert saved.status_code == 200
        saved_items = saved.json()["items"]
        assert [item["title"] for item in saved_items] == ["后端开发工程师"]
        assert saved_items[0]["job_id"] == card["job_id"]
        assert saved_items[0]["source_name"] == "本地模拟招聘站（免登录）"

        # Repeating the same search dedupes: same local job id, saved_count == 0, no duplicate rows.
        again = client.post(
            "/api/v1/discovery/search",
            json={"keyword": "后端", "source_ids": ["mock-ats"], "limit": 10},
            headers=headers,
        )
        assert again.status_code == 200
        again_body = again.json()
        assert again_body["saved_count"] == 0
        assert again_body["items"][0]["job_id"] == card["job_id"]
        jobs = runtime.registry.list_jobs_by_source_prefix("discovery:", limit=50)
        assert len(jobs) == 1
        assert jobs[0].source == "discovery:mock-ats"

        # City-only search returns all Shenzhen mock jobs.
        city_resp = client.post(
            "/api/v1/discovery/search",
            json={"city": "深圳", "source_ids": ["mock-ats"], "limit": 20},
            headers=headers,
        )
        assert city_resp.status_code == 200
        city_body = city_resp.json()
        assert {item["title"] for item in city_body["items"]} == {
            "后端开发工程师",
            "前端开发工程师",
            "嵌入式软件工程师",
        }
        assert {item["company_name"] for item in city_body["items"]} == {"星海科技", "远山智能"}

        # Default source selection in mock mode only uses the verified public mock source.
        default_resp = client.post(
            "/api/v1/discovery/search",
            json={"keyword": "产品经理"},
            headers=headers,
        )
        assert default_resp.status_code == 200
        default_body = default_resp.json()
        assert [s["source_id"] for s in default_body["sources"]] == ["mock-ats"]
        assert default_body["items"][0]["title"] == "产品经理"

        # Discovery is read-only: no application form was ever submitted.
        assert mock_ats_server.store.list_submissions() == []


def test_discovery_search_validation_and_manual_ats_sources(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    runtime = _make_runtime(tmp_path, mock_ats_server)
    app = create_app(runtime, allow_testserver_host=True)
    headers = _auth(runtime)
    with TestClient(app) as client:
        empty = client.post("/api/v1/discovery/search", json={}, headers=headers)
        assert empty.status_code == 400
        assert empty.json()["error"]["code"] == "INVALID_INPUT"

        unknown = client.post(
            "/api/v1/discovery/search",
            json={"keyword": "后端", "source_ids": ["../evil"]},
            headers=headers,
        )
        assert unknown.status_code == 400
        assert unknown.json()["error"]["code"] == "INVALID_INPUT"

        too_long_kw = client.post(
            "/api/v1/discovery/search", json={"keyword": "x" * 61}, headers=headers
        )
        assert too_long_kw.status_code == 422

        too_big_limit = client.post(
            "/api/v1/discovery/search",
            json={"keyword": "后端", "source_ids": ["mock-ats"], "limit": 201},
            headers=headers,
        )
        assert too_big_limit.status_code == 422

        manual = client.post(
            "/api/v1/discovery/search",
            json={"keyword": "后端", "source_ids": ["beisen"]},
            headers=headers,
        )
        assert manual.status_code == 200
        manual_body = manual.json()
        assert manual_body["total"] == 0
        assert manual_body["sources"][0]["status"] == "manual"
        assert "暂无统一搜索入口" in manual_body["sources"][0]["message"]


def test_discovery_login_source_requires_manual_login_then_reuses_visible_session(
    mock_ats_server: MockATSServer, tmp_path: Path
) -> None:
    runtime = _make_runtime(tmp_path, mock_ats_server)
    app = create_app(runtime, allow_testserver_host=True)
    headers = _auth(runtime)
    with TestClient(app) as client:
        first = client.post(
            "/api/v1/discovery/search",
            json={"keyword": "后端", "source_ids": ["mock-ats-login"], "limit": 10},
            headers=headers,
        )
        assert first.status_code == 200, first.text
        first_body = first.json()
        assert first_body["total"] == 0
        src = first_body["sources"][0]
        assert src["source_id"] == "mock-ats-login"
        assert src["status"] == "login_required"
        assert "本人完成登录" in src["message"]

        # Retrying before the user logs in still reports login_required; nothing is auto-filled.
        second = client.post(
            "/api/v1/discovery/search",
            json={"keyword": "后端", "source_ids": ["mock-ats-login"], "limit": 10},
            headers=headers,
        )
        assert second.status_code == 200
        assert second.json()["sources"][0]["status"] == "login_required"
        assert mock_ats_server.store.list_submissions() == []

        # Simulate the user completing login personally in the visible window.
        mock_ats_server.store.grant_login(True)

        third = client.post(
            "/api/v1/discovery/search",
            json={"keyword": "后端", "source_ids": ["mock-ats-login"], "limit": 10},
            headers=headers,
        )
        assert third.status_code == 200, third.text
        third_body = third.json()
        assert third_body["total"] == 1
        card = third_body["items"][0]
        assert card["title"] == "后端开发工程师"
        assert card["company_name"] == "星海科技"
        assert card["login_required"] is True
        assert card["source_id"] == "mock-ats-login"
        assert card["job_id"] is not None
        assert third_body["sources"][0]["status"] == "ok"

        # Login flow is strictly read-only: never clicked submit/apply, never created an application.
        assert mock_ats_server.store.list_submissions() == []
        saved = client.get("/api/v1/discovery/jobs", headers=headers)
        assert saved.status_code == 200
        assert [item["title"] for item in saved.json()["items"]] == ["后端开发工程师"]
