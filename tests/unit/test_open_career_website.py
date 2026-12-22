"""Tests for official career site directory, Feishu Hire CSRF/path recovery,
and the AI Chat `open_career_website` tool.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from backend.app.api.runtime import AppRuntime
from backend.app.chat.agent import ChatToolKit
from backend.app.config import AppConfig
from backend.app.discovery.adapters import probe_company_career_url
from backend.app.discovery.career_sites import lookup_company_career_site
from backend.app.vault.keyring_store import InMemoryKeyringStore


def test_career_sites_lookup_matches_full_and_short_names() -> None:
    nio = lookup_company_career_site("上海蔚来汽车有限公司")
    assert nio is not None
    assert nio.company == "蔚来"
    assert nio.url == "https://nio.jobs.feishu.cn/campus"

    assert lookup_company_career_site("蔚来") == nio
    assert lookup_company_career_site("NIO") == nio

    bd = lookup_company_career_site("字节跳动")
    assert bd is not None and "bytedance" in bd.url

    mhy = lookup_company_career_site("上海米哈游网络科技股份有限公司")
    assert mhy is not None and "mihoyo" in mhy.url

    ds = lookup_company_career_site("DeepSeek")
    assert ds is not None and "deepseek.jobs.feishu.cn" in ds.url


def test_feishu_hire_adapter_recovers_via_csrf_token_and_index_fallback() -> None:
    seen_csrf: list[str] = []
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/csrf/token":
            return httpx.Response(
                200,
                headers={"Set-Cookie": "atsx-csrf-token=abc%3D123; Path=/"},
                json={"code": 0, "data": {"token": "abc=123"}},
            )
        if request.url.path.endswith("/position"):
            return httpx.Response(200, text="<html></html>")
        if request.url.path == "/api/v1/search/job/posts":
            wpath = request.headers.get("website-path", "")
            seen_paths.append(wpath)
            seen_csrf.append(request.headers.get("x-csrf-token", ""))
            if wpath == "campus":
                return httpx.Response(405, text="Method Not Allowed")
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "count": 1,
                        "job_post_list": [
                            {
                                "id": "A168671B",
                                "title": "Java后端/AIAgent开发实习生",
                                "city_info": {"name": "上海"},
                                "recruit_type": {"name": "实习"},
                            }
                        ],
                    },
                },
            )
        return httpx.Response(404)

    ats, outcome = probe_company_career_url(
        "https://nio.jobs.feishu.cn/campus",
        keyword="Agent",
        limit=10,
        timeout_s=5.0,
        transport=httpx.MockTransport(handler),
    )
    assert ats == "feishu_hire"
    assert outcome.status == "ok"
    assert len(outcome.cards) == 1
    assert outcome.cards[0].title == "Java后端/AIAgent开发实习生"
    assert outcome.cards[0].apply_url == "https://nio.jobs.feishu.cn/index/position/A168671B/detail"
    assert "campus" in seen_paths and "index" in seen_paths
    assert any(tok == "abc=123" for tok in seen_csrf)


def test_chat_open_career_website_guard_and_runtime_creation(tmp_path: Path) -> None:
    cfg = AppConfig(app_data_dir=tmp_path, real_site_pilot=True, headless=True)
    runtime = AppRuntime(config=cfg, keyring_store=InMemoryKeyringStore())
    try:
        # Polite question-form request like the user's screenshot MUST be allowed.
        kit = ChatToolKit(
            store=runtime.store,
            registry=runtime.registry,
            profile=runtime.profile,
            memory=runtime.memory,
            redaction=runtime.redaction,
            worker=runtime.worker,
            user_content="不能直接帮我打开蔚来的投递网站吗？",
            open_career_website_fn=runtime.open_career_website_from_chat,
        )
        assert "open_career_website" in kit.available_tool_names()
        res = kit.run("open_career_website", {"company_name": "蔚来"})
        assert res["ok"] is True
        assert res["url"] == "https://nio.jobs.feishu.cn:443/campus"
        assert res["task_id"].startswith("task-")
        assert runtime.site_auth.is_authorized("https://nio.jobs.feishu.cn:443") is True
        assert kit.command_result is not None
        assert kit.command_result["action"] == "open_website"
        assert kit.command_result["task_id"] == res["task_id"]

        # Natural apply wording ("投递这个..." / "确认投递这个") MUST also be accepted.
        kit_apply = ChatToolKit(
            store=runtime.store,
            registry=runtime.registry,
            profile=runtime.profile,
            memory=runtime.memory,
            redaction=runtime.redaction,
            worker=runtime.worker,
            user_content="确认投递这个",
            open_career_website_fn=runtime.open_career_website_from_chat,
        )
        res_apply = kit_apply.run("open_career_website", {"job_id": res["job_id"]})
        assert res_apply["ok"] is True
        assert res_apply["url"] == "https://nio.jobs.feishu.cn:443/campus"

        # Multi-turn short confirmation ("确认" / "好的") following an apply discussion MUST succeed!
        kit_confirm = ChatToolKit(
            store=runtime.store,
            registry=runtime.registry,
            profile=runtime.profile,
            memory=runtime.memory,
            redaction=runtime.redaction,
            worker=runtime.worker,
            user_content="确认",
            recent_messages=[
                {"role": "user", "content": "我要投递蔚来这个岗位"},
                {"role": "assistant", "content": "确认后我立刻为你打开蔚来官网并开始填表，确认吗？"},
            ],
            open_career_website_fn=runtime.open_career_website_from_chat,
        )
        res_confirm = kit_confirm.run(
            "open_career_website",
            {"url": "https://nio.jobs.feishu.cn/campus/position/7719482604194416923/detail"},
        )
        assert res_confirm["ok"] is True
        assert res_confirm["company_name"] == "蔚来"

        # Negation MUST be blocked.
        kit_neg = ChatToolKit(
            store=runtime.store,
            registry=runtime.registry,
            profile=runtime.profile,
            memory=runtime.memory,
            redaction=runtime.redaction,
            worker=runtime.worker,
            user_content="先别打开蔚来官网，我再想想",
            open_career_website_fn=runtime.open_career_website_from_chat,
        )
        res_neg = kit_neg.run("open_career_website", {"company_name": "蔚来"})
        assert res_neg["ok"] is False

        # Unrelated chitchat MUST be blocked.
        kit_chat = ChatToolKit(
            store=runtime.store,
            registry=runtime.registry,
            profile=runtime.profile,
            memory=runtime.memory,
            redaction=runtime.redaction,
            worker=runtime.worker,
            user_content="蔚来这家公司面试难不难？",
            open_career_website_fn=runtime.open_career_website_from_chat,
        )
        res_chat = kit_chat.run("open_career_website", {"company_name": "蔚来"})
        assert res_chat["ok"] is False

        # Disallowed scheme/private IP MUST be rejected by policy.
        kit_bad = ChatToolKit(
            store=runtime.store,
            registry=runtime.registry,
            profile=runtime.profile,
            memory=runtime.memory,
            redaction=runtime.redaction,
            worker=runtime.worker,
            user_content="帮我打开 http://127.0.0.1:8080",
            open_career_website_fn=runtime.open_career_website_from_chat,
        )
        res_bad = kit_bad.run("open_career_website", {"url": "http://127.0.0.1:8080/admin"})
        assert res_bad["ok"] is False
    finally:
        runtime.stop()
