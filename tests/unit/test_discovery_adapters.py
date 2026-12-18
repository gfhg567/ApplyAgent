"""Unit tests for verified real-site adapters using synthetic MockTransport responses."""

from __future__ import annotations

import json
from urllib.parse import parse_qs

import httpx

from backend.app.config import AppConfig
from backend.app.discovery.adapters import run_source_adapter
from backend.app.discovery.catalog import DiscoverySource, build_catalog


def _source(source_id: str) -> DiscoverySource:
    return next(s for s in build_catalog(AppConfig()) if s.id == source_id)


# --- 牛客校招 ---


def test_nowcoder_adapter_search_parses_fields_normalizes_city_and_paginates() -> None:
    posts: list[dict[str, list[str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/jobs/school/jobs":
            return httpx.Response(
                200, text="<html></html>", headers={"set-cookie": "csrfToken=test; Path=/"}
            )
        if (
            request.method == "POST"
            and request.url.host == "www.nowcoder.com"
            and request.url.path == "/np-api/u/job/square-search"
        ):
            form = parse_qs(request.content.decode("utf-8"))
            posts.append(form)
            page = int(form["page"][0])
            if page == 1:
                items = [
                    {
                        "data": {
                            "id": 1000 + i,
                            "jobName": f"后端工程师{i}",
                            "jobCity": "深圳市",
                            "jobCityList": ["深圳市"],
                            "graduationYear": "2027届" if i < 20 else "毕业不限",
                            "recruitType": 1,
                            "recommendInternCompany": {"companyName": f"示例公司{i % 2}"},
                        },
                        "rc_type": 3010,
                    }
                    for i in range(20)
                ]
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "msg": "OK",
                        "data": {
                            "totalCount": 30,
                            "totalPage": 2,
                            "currentPage": 1,
                            "datas": items,
                        },
                    },
                )
            items = [
                {
                    "data": {
                        "id": 2000 + i,
                        "jobName": f"实习岗位{i}",
                        "jobCity": "",
                        "jobCityList": ["北京", "上海"],
                        "graduationYear": "毕业不限",
                        "recruitType": 2,
                        "recommendInternCompany": {"companyName": "示例公司A"},
                    }
                }
                for i in range(2)
            ]
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "msg": "OK",
                    "data": {
                        "totalCount": 30,
                        "totalPage": 2,
                        "currentPage": 2,
                        "datas": items,
                    },
                },
            )
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    outcome = run_source_adapter(
        _source("nowcoder"),
        keyword="后端",
        city="深圳市",
        limit=22,
        timeout_s=5.0,
        transport=httpx.MockTransport(handler),
    )
    assert outcome.status == "ok"
    assert len(outcome.cards) == 22
    assert len(posts) == 2
    assert posts[0]["query"] == ["后端"]
    assert posts[0]["jobCity"] == ["深圳"]
    assert posts[0]["recruitType"] == ["1"]
    assert posts[0]["page"] == ["1"]
    assert posts[0]["pageSize"] == ["20"]
    assert posts[1]["page"] == ["2"]

    first = outcome.cards[0]
    assert first.title == "后端工程师0"
    assert first.company_name == "示例公司0"
    assert first.location == "深圳市"
    assert first.batch_name == "2027届"
    assert first.external_id == "1000"
    assert first.apply_url == "https://www.nowcoder.com/jobs/detail/1000"
    intern = outcome.cards[20]
    assert intern.title == "实习岗位0"
    assert intern.location == "北京、上海"
    assert intern.batch_name == "实习"
    assert "共 30 条，展示前 22 条" in outcome.message


def test_nowcoder_adapter_reports_errors_and_invalid_entries() -> None:
    def failed_code(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, text="")
        return httpx.Response(200, json={"code": 1, "msg": "请稍后重试", "data": ""})

    outcome = run_source_adapter(
        _source("nowcoder"),
        keyword="后端",
        city="",
        limit=5,
        timeout_s=5.0,
        transport=httpx.MockTransport(failed_code),
    )
    assert outcome.status == "error"
    assert "请稍后重试" in outcome.message

    def html_response(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, text="")
        return httpx.Response(200, text="<html>blocked</html>")

    outcome = run_source_adapter(
        _source("nowcoder"),
        keyword="后端",
        city="",
        limit=5,
        timeout_s=5.0,
        transport=httpx.MockTransport(html_response),
    )
    assert outcome.status == "error"
    assert outcome.cards == ()


# --- 24365 / NCSS ---


def test_ncss_adapter_maps_city_code_and_paginates() -> None:
    calls: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "job.ncss.cn"
        assert request.url.path == "/student/jobs/jobslist/ajax/"
        query = dict(request.url.params)
        calls.append(query)
        page = int(query["offset"])
        limit = int(query["limit"])

        def item(index: int) -> dict[str, object]:
            return {
                "jobName": f"后端开发{index}",
                "recName": f"示例企业{index}",
                "areaCodeName": "广东",
                "jobId": f"JOBID{index:05d}",
                "degreeName": "本科及以上",
                "recruitType": "0",
            }

        items = [item(i) for i in range(20)] if page == 1 else [item(20 + i) for i in range(2)]
        return httpx.Response(
            200,
            json={
                "flag": True,
                "global": [],
                "errors": [],
                "data": {
                    "list": items,
                    "pagenation": {
                        "count": 100,
                        "total": len(items),
                        "limit": limit,
                        "offset": page,
                    },
                },
            },
        )

    outcome = run_source_adapter(
        _source("ncss"),
        keyword="后端",
        city="深圳市",
        limit=22,
        timeout_s=5.0,
        transport=httpx.MockTransport(handler),
    )
    assert outcome.status == "ok"
    assert len(outcome.cards) == 22
    assert calls[0]["jobName"] == "后端"
    assert calls[0]["areaCode"] == "440300"
    assert calls[0]["limit"] == "20"
    assert calls[0]["offset"] == "1"
    assert calls[1]["offset"] == "2"
    first = outcome.cards[0]
    assert first.company_name == "示例企业0"
    assert first.title == "后端开发0"
    assert first.location == "广东"
    assert first.external_id == "JOBID00000"
    assert (
        first.apply_url
        == "https://job.ncss.cn/student/jobs/JOBID00000/detail.html"
    )


def test_ncss_adapter_handles_unknown_city_and_upstream_errors() -> None:
    calls: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        query = dict(request.url.params)
        calls.append(query)
        return httpx.Response(
            200,
            json={
                "flag": True,
                "data": {
                    "list": [
                        {
                            "jobName": "全栈工程师",
                            "recName": "示例企业",
                            "areaCodeName": "北京",
                            "jobId": "JOBID99999",
                        }
                    ],
                    "pagenation": {"count": 1, "total": 1, "limit": 20, "offset": 1},
                },
            },
        )

    outcome = run_source_adapter(
        _source("ncss"),
        keyword="后端",
        city="不存在的城市",
        limit=5,
        timeout_s=5.0,
        transport=httpx.MockTransport(handler),
    )
    assert outcome.status == "ok"
    assert calls[0]["areaCode"] == ""
    assert calls[0]["jobName"] == "后端"
    assert "未识别城市" in outcome.message

    # City-only unknown city: no request is sent, explicit guidance instead.
    calls.clear()
    outcome_empty = run_source_adapter(
        _source("ncss"),
        keyword="",
        city="不存在的城市",
        limit=5,
        timeout_s=5.0,
        transport=httpx.MockTransport(handler),
    )
    assert outcome_empty.status == "empty"
    assert calls == []
    assert "暂不支持城市" in outcome_empty.message

    def failed(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    outcome_error = run_source_adapter(
        _source("ncss"),
        keyword="后端",
        city="",
        limit=5,
        timeout_s=5.0,
        transport=httpx.MockTransport(failed),
    )
    assert outcome_error.status == "error"
    assert "HTTP 503" in outcome_error.message


# --- 北森 zhiye 企业租户 ---


def test_beisen_zhiye_adapter_resolves_city_and_builds_detail_links() -> None:
    list_calls: list[dict[str, object]] = []
    cond_calls: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "cmhk.zhiye.com"
        if request.url.path == "/api/Jobad/GetJobAdConditions/":
            body = json.loads(request.content)
            cond_calls.append(body)
            return httpx.Response(
                200,
                json={
                    "Code": 200,
                    "Data": [
                        {
                            "Value": "LocId",
                            "Data": [
                                {"Text": "全国", "Value": 1, "Children": None},
                                {"Text": "深圳市", "Value": 4403, "Children": None},
                                {
                                    "Text": "北京市",
                                    "Value": 1100,
                                    "Children": None,
                                },
                            ],
                        }
                    ],
                },
            )
        if request.url.path == "/api/Jobad/GetJobAdPageList":
            body = json.loads(request.content)
            list_calls.append(body)
            assert body["PortalId"] == "7dfc16d8-3645-4b4a-ab75-eb3575bbb1fa"
            assert body["Category"] == [2]
            assert body["PageSize"] == 10
            return httpx.Response(
                200,
                json={
                    "Code": 200,
                    "Count": 5,
                    "Data": [
                        {
                            "Id": "11111111-2222-3333-4444-555555555555",
                            "JobAdId": 123456,
                            "JobAdName": "后端开发工程师（校招）",
                            "Org": "示例子公司",
                            "ClassificationTwo": "示例集团",
                            "LocNames": ["广东省·深圳市"],
                            "Category": "校园招聘",
                            "CategoryId": "2",
                        },
                        {
                            "Id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                            "JobAdId": 123457,
                            "JobAdName": "测试开发工程师",
                            "Org": "",
                            "ClassificationTwo": "示例数科",
                            "LocNames": ["北京市"],
                            "Category": "校园招聘",
                            "CategoryId": "2",
                        },
                    ],
                },
            )
        raise AssertionError(f"unexpected request {request.url}")

    outcome = run_source_adapter(
        _source("beisen-cmhk"),
        keyword="后端",
        city="深圳",
        limit=10,
        timeout_s=5.0,
        transport=httpx.MockTransport(handler),
    )
    assert outcome.status == "ok"
    assert len(outcome.cards) == 2
    assert len(cond_calls) == 1
    assert cond_calls[0]["Category"] == [2]
    assert list_calls[0]["KeyWords"] == "后端"
    assert list_calls[0]["LocId"] == ["4403"]
    assert list_calls[0]["PageIndex"] == 0

    first = outcome.cards[0]
    assert first.company_name == "示例子公司"
    assert first.title == "后端开发工程师（校招）"
    assert first.location == "广东省·深圳市"
    assert first.batch_name == "校园招聘"
    assert first.external_id == "123456"
    assert first.apply_url.startswith("https://cmhk.zhiye.com/custom/xq?")
    assert "jobAdId=11111111-2222-3333-4444-555555555555" in first.apply_url
    assert "jc=2" in first.apply_url
    second = outcome.cards[1]
    assert second.company_name == "示例数科"
    assert "共 5 条，展示前 2 条" in outcome.message


def test_beisen_zhiye_adapter_handles_unmatched_city_errors_and_pagination() -> None:
    list_calls: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/Jobad/GetJobAdConditions/":
            return httpx.Response(
                200,
                json={
                    "Code": 200,
                    "Data": [
                        {
                            "Value": "LocId",
                            "Data": [{"Text": "深圳市", "Value": 4403}],
                        }
                    ],
                },
            )
        if request.url.path == "/api/Jobad/GetJobAdPageList":
            body = json.loads(request.content)
            list_calls.append(body)
            if body.get("KeyWords") == "错误":
                return httpx.Response(200, json={"Code": 500, "Data": None})
            page = int(body["PageIndex"])
            start = page * 30
            items = [
                {
                    "Id": f"00000000-0000-0000-0000-{start + i:012d}",
                    "JobAdId": 200000 + start + i,
                    "JobAdName": f"示例岗位{start + i}",
                    "Org": "示例单位",
                    "ClassificationTwo": "示例集团",
                    "LocNames": ["广东省·深圳市"],
                    "Category": "校园招聘",
                    "CategoryId": "2",
                }
                for i in range(30 if page == 0 else 2)
            ]
            return httpx.Response(200, json={"Code": 200, "Count": 32, "Data": items})
        raise AssertionError(f"unexpected request {request.url}")

    transport = httpx.MockTransport(handler)

    # Unmatched city + keyword: still searches across all cities and notes the fallback.
    outcome = run_source_adapter(
        _source("beisen-cmhk"),
        keyword="开发",
        city="不存在",
        limit=32,
        timeout_s=5.0,
        transport=transport,
    )
    assert outcome.status == "ok"
    assert len(outcome.cards) == 32
    assert len(list_calls) == 2
    assert "LocId" not in list_calls[0]
    assert list_calls[0]["KeyWords"] == "开发"
    assert list_calls[0]["PageSize"] == 30
    assert list_calls[1]["PageIndex"] == 1
    assert "未匹配城市" in outcome.message

    # Unmatched city without keyword: no list request, explicit guidance.
    list_calls.clear()
    empty = run_source_adapter(
        _source("beisen-cmhk"),
        keyword="",
        city="不存在",
        limit=10,
        timeout_s=5.0,
        transport=transport,
    )
    assert empty.status == "empty"
    assert list_calls == []
    assert "未找到城市" in empty.message

    # Upstream Code != 200 becomes a safe error message.
    error = run_source_adapter(
        _source("beisen-cmhk"),
        keyword="错误",
        city="",
        limit=10,
        timeout_s=5.0,
        transport=transport,
    )
    assert error.status == "error"
    assert "Code=500" in error.message


def test_beisen_zhiye_adapter_auto_discovers_portal_id_from_portal_page() -> None:
    home_calls: list[str] = []
    list_calls: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "sany.zhiye.com"
        if request.method == "GET" and request.url.path == "/":
            home_calls.append(request.url.path)
            return httpx.Response(
                200,
                text='<html><script>window.__INIT__={"PortalId":"b9c08fd9-dae3-49f3-ab87-a6691c2f34fc"}</script></html>',
            )
        if request.url.path == "/api/Jobad/GetJobAdPageList":
            body = json.loads(request.content)
            list_calls.append(body)
            assert body["PortalId"] == "b9c08fd9-dae3-49f3-ab87-a6691c2f34fc"
            assert body["Category"] == [2, 3]
            return httpx.Response(
                200,
                json={
                    "Code": 200,
                    "Count": 1,
                    "Data": [
                        {
                            "Id": "99999999-2222-3333-4444-555555555555",
                            "JobAdId": 8888,
                            "JobAdName": "训练系统开发实习生",
                            "Org": "",
                            "ClassificationTwo": "",
                            "LocNames": ["湖南省·长沙市"],
                            "Category": "实习生招聘",
                            "CategoryId": "3",
                        }
                    ],
                },
            )
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    outcome = run_source_adapter(
        _source("beisen-sany"),
        keyword="开发",
        city="",
        limit=10,
        timeout_s=5.0,
        transport=httpx.MockTransport(handler),
    )
    assert home_calls == ["/"]
    assert len(list_calls) == 1
    assert list_calls[0]["KeyWords"] == "开发"
    assert list_calls[0]["Category"] == [2, 3]
    assert outcome.status == "ok"
    assert len(outcome.cards) == 1
    card = outcome.cards[0]
    assert card.title == "训练系统开发实习生"
    # Empty Org/Classification falls back to the configured tenant name.
    assert card.company_name == "三一集团"
    assert card.batch_name == "实习生招聘"
    assert "jc=3" in card.apply_url
    assert card.apply_url.startswith("https://sany.zhiye.com/custom/xq?")


def test_beisen_zhiye_adapter_reports_missing_portal_configuration() -> None:
    list_called = False

    def no_portal(request: httpx.Request) -> httpx.Response:
        nonlocal list_called
        if request.method == "GET" and request.url.path == "/":
            return httpx.Response(200, text="<html>维护中</html>")
        list_called = True
        return httpx.Response(200, json={"Code": 200, "Data": []})

    outcome = run_source_adapter(
        _source("beisen-govee"),
        keyword="运营",
        city="",
        limit=5,
        timeout_s=5.0,
        transport=httpx.MockTransport(no_portal),
    )
    assert outcome.status == "error"
    assert outcome.cards == ()
    assert "无法识别该企业招聘门户配置" in outcome.message
    assert list_called is False

    def home_failed(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    outcome_failed = run_source_adapter(
        _source("beisen-govee"),
        keyword="运营",
        city="",
        limit=5,
        timeout_s=5.0,
        transport=httpx.MockTransport(home_failed),
    )
    assert outcome_failed.status == "error"
    assert "无法识别该企业招聘门户配置" in outcome_failed.message
