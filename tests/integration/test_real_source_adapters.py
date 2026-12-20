"""Integration tests for verified real-site adapters via DiscoveryService + local registry."""

from __future__ import annotations

from pathlib import Path
import json

import httpx

from backend.app.config import AppConfig
from backend.app.discovery.service import DiscoveryService
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.policy.redaction import RedactionGuard
from backend.app.registry.service import CompanyRegistryService


def _mock_handler(seen: list[tuple[str, str, str]]):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.host, request.url.path))
        if request.url.host == "www.nowcoder.com":
            if request.method == "GET":
                return httpx.Response(200, text="<html></html>")
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "msg": "OK",
                    "data": {
                        "totalCount": 1,
                        "totalPage": 1,
                        "currentPage": 1,
                        "datas": [
                            {
                                "data": {
                                    "id": 7001,
                                    "jobName": "后端开发工程师",
                                    "jobCity": "深圳市",
                                    "jobCityList": ["深圳市"],
                                    "graduationYear": "2027届",
                                    "recruitType": 1,
                                    "recommendInternCompany": {"companyName": "示例科技"},
                                }
                            }
                        ],
                    },
                },
            )
        if request.url.host == "job.ncss.cn":
            return httpx.Response(
                200,
                json={
                    "flag": True,
                    "data": {
                        "list": [
                            {
                                "jobName": "数据分析师",
                                "recName": "示例数据",
                                "areaCodeName": "广东",
                                "jobId": "NCSSJOB001",
                                "degreeName": "本科及以上",
                            }
                        ],
                        "pagenation": {"count": 1, "total": 1, "limit": 20, "offset": 1},
                    },
                },
            )
        if request.url.host == "cmhk.zhiye.com":
            if request.url.path == "/api/Jobad/GetJobAdConditions/":
                return httpx.Response(
                    200,
                    json={
                        "Code": 200,
                        "Data": [
                            {
                                "Value": "LocId",
                                "Data": [{"Text": "深圳市", "Value": 4403, "Children": None}],
                            }
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "Code": 200,
                    "Count": 1,
                    "Data": [
                        {
                            "Id": "11111111-2222-3333-4444-555555555555",
                            "JobAdId": 9001,
                            "JobAdName": "算法工程师（校招）",
                            "Org": "示例集团数科",
                            "ClassificationTwo": "示例集团",
                            "LocNames": ["广东省·深圳市"],
                            "Category": "校园招聘",
                            "CategoryId": "2",
                        }
                    ],
                },
            )
        tenant_seeds = {
            "sany.zhiye.com": (
                "b9c08fd9-dae3-49f3-ab87-a6691c2f34fc",
                "22222222-3333-4444-5555-000000000001",
                9101,
                "软件开发工程师（校招）",
            ),
            "chinacuc.zhiye.com": (
                "d3ed4da7-ac98-4fb0-b9f8-86abd47c7176",
                "22222222-3333-4444-5555-000000000002",
                9102,
                "道路桥梁设计（校招）",
            ),
            "govee.zhiye.com": (
                "db915874-fc5e-45e6-851b-0fd9752c8be4",
                "22222222-3333-4444-5555-000000000003",
                9103,
                "海外 APP 运营（校招）",
            ),
        }
        if request.url.host in tenant_seeds:
            portal_id, item_id, job_ad_id, title = tenant_seeds[request.url.host]
            if request.method == "GET" and request.url.path == "/":
                return httpx.Response(
                    200,
                    text=f'<html><script>var cfg={{"PortalId":"{portal_id}"}};</script></html>',
                )
            if request.url.path == "/api/Jobad/GetJobAdPageList":
                body = json.loads(request.content)
                assert body["PortalId"] == portal_id
                return httpx.Response(
                    200,
                    json={
                        "Code": 200,
                        "Count": 1,
                        "Data": [
                            {
                                "Id": item_id,
                                "JobAdId": job_ad_id,
                                "JobAdName": title,
                                "Org": request.url.host.split(".", 1)[0],
                                "ClassificationTwo": "",
                                "LocNames": ["湖南省·长沙市"],
                                "Category": "校园招聘",
                                "CategoryId": "2",
                            }
                        ],
                    },
                )
        raise AssertionError(f"unexpected host in test: {request.url}")

    return handler


def test_real_adapters_search_save_and_dedupe_local_jobs(tmp_path: Path) -> None:
    db = SQLiteDatabase(tmp_path / "business.sqlite")
    run_migrations(db)
    registry = CompanyRegistryService(db)
    cfg = AppConfig(app_data_dir=tmp_path / "app-data")
    seen: list[tuple[str, str, str]] = []
    service = DiscoveryService(
        registry=registry,
        redaction=RedactionGuard(),
        config=cfg,
        adapter_transport=httpx.MockTransport(_mock_handler(seen)),
    )
    try:
        sources = {s["id"]: s for s in service.list_sources()}
        assert sources["nowcoder"]["verified"] is True
        assert sources["nowcoder"]["default_selected"] is True
        assert sources["ncss"]["verified"] is True
        assert sources["ncss"]["default_selected"] is True
        assert sources["beisen-cmhk"]["verified"] is True
        assert sources["beisen-cmhk"]["default_selected"] is True
        for tenant_id in ("beisen-sany", "beisen-chinacuc", "beisen-govee"):
            assert sources[tenant_id]["verified"] is True
            assert sources[tenant_id]["default_selected"] is True
        assert sources["beisen"]["verified"] is False
        assert sources["beisen"]["default_selected"] is False

        res = service.search(
            keyword="后端",
            city="深圳",
            source_ids=["nowcoder", "ncss", "beisen-cmhk"],
            limit=20,
        )
        assert {s["source_id"]: s["status"] for s in res["sources"]} == {
            "nowcoder": "ok",
            "ncss": "ok",
            "beisen-cmhk": "ok",
        }
        assert res["total"] == 3
        assert res["saved_count"] == 3
        by_title = {item["title"]: item for item in res["items"]}
        nowcoder = by_title["后端开发工程师"]
        assert nowcoder["company_name"] == "示例科技"
        assert nowcoder["source_name"] == "牛客网（校招）"
        assert nowcoder["location"] == "深圳市"
        assert nowcoder["batch_name"] == "2027届"
        assert nowcoder["apply_url"] == "https://www.nowcoder.com:443/jobs/detail/7001"
        assert nowcoder["job_id"].startswith("job-")

        ncss = by_title["数据分析师"]
        assert ncss["company_name"] == "示例数据"
        assert (
            ncss["apply_url"]
            == "https://job.ncss.cn:443/student/jobs/NCSSJOB001/detail.html"
        )

        beisen = by_title["算法工程师（校招）"]
        assert beisen["company_name"] == "示例集团数科"
        assert beisen["apply_url"].startswith("https://cmhk.zhiye.com:443/campus/detail?")
        assert "jobAdId=11111111-2222-3333-4444-555555555555" in beisen["apply_url"]
        assert beisen["job_id"].startswith("job-")

        saved = service.list_saved_jobs(limit=20)
        assert {item["title"] for item in saved} == {
            "后端开发工程师",
            "数据分析师",
            "算法工程师（校招）",
        }
        jobs = registry.list_jobs_by_source_prefix("discovery:", limit=50)
        assert {(j.source, j.title) for j in jobs} == {
            ("discovery:nowcoder", "后端开发工程师"),
            ("discovery:ncss", "数据分析师"),
            ("discovery:beisen-cmhk", "算法工程师（校招）"),
        }

        # Production default search uses exactly the verified real adapters.
        default_res = service.search(keyword="后端", limit=20)
        assert [s["source_id"] for s in default_res["sources"]] == [
            "nowcoder",
            "ncss",
            "beisen-cmhk",
            "beisen-sany",
            "beisen-chinacuc",
            "beisen-govee",
        ]
        assert {item["title"] for item in default_res["items"]} == {
            "后端开发工程师",
            "数据分析师",
            "算法工程师（校招）",
            "软件开发工程师（校招）",
            "道路桥梁设计（校招）",
            "海外 APP 运营（校招）",
        }

        # Repeating the same search dedupes: same local job ids, saved_count == 0.
        again = service.search(
            keyword="后端",
            city="深圳",
            source_ids=["nowcoder", "ncss", "beisen-cmhk"],
            limit=20,
        )
        assert again["saved_count"] == 0
        assert {i["job_id"] for i in again["items"]} == {
            i["job_id"] for i in res["items"]
        }

        # MockTransport guarantees no real site was contacted.
        assert all(
            host
            in (
                "www.nowcoder.com",
                "job.ncss.cn",
                "cmhk.zhiye.com",
                "sany.zhiye.com",
                "chinacuc.zhiye.com",
                "govee.zhiye.com",
            )
            for _, host, _ in seen
        )
    finally:
        service.close()
