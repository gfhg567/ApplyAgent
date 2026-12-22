"""Milestone 3 tests: Feishu Hire & Moka ATS adapters, URL auto-probe, and 5 Local Agent tools."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from backend.app.api.runtime import AppRuntime
from backend.app.chat.agent import ChatToolKit
from backend.app.config import AppConfig
from backend.app.discovery.adapters import run_source_adapter
from backend.app.discovery.catalog import DiscoverySource, build_catalog
from backend.app.discovery.service import DiscoveryService
from backend.app.domain.state_machine import TaskState
from backend.app.vault.keyring_store import InMemoryKeyringStore


def test_feishu_hire_and_moka_adapters_and_url_probe(tmp_path: Path) -> None:
    """Universal Feishu Hire & Moka read-only adapters parse public job APIs and auto-probe URLs."""

    def transport_handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path
        # Feishu Hire mock (xiaomi.jobs.feishu.cn)
        if host == "xiaomi.jobs.feishu.cn":
            if request.method == "GET":
                return httpx.Response(
                    200,
                    text="<html></html>",
                    headers={"set-cookie": "atsx-csrf-token=csrf-xyz; Path=/"},
                )
            if request.method == "POST" and path == "/api/v1/search/job/posts":
                assert request.headers.get("x-csrf-token") == "csrf-xyz"
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "count": 2,
                            "job_post_list": [
                                {
                                    "id": "7389001",
                                    "title": "大模型 Agent 算法实习生",
                                    "city_info": {"name": "北京"},
                                    "recruit_type": {"name": "2027实习"},
                                },
                                {
                                    "id": "7389002",
                                    "title": "嵌入式工程师",
                                    "city_info": {"name": "武汉"},
                                    "recruit_type": {"name": "2027校招"},
                                },
                            ],
                        },
                    },
                )
        # Moka mock (app.mokahr.com)
        if host == "app.mokahr.com" and path == "/api/outer/ats-jc-apply/website/jobs":
            body = json.loads(request.content.decode("utf-8"))
            assert body["orgId"] == "zhipu"
            assert str(body["siteId"]) == "40012"
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "total": 1,
                        "jobs": [
                            {
                                "id": "moka-job-901",
                                "title": "多模态 Agent 研发工程师",
                                "locations": [{"city": "北京"}],
                                "commitment": "校招",
                                "orgName": "智谱AI",
                            }
                        ],
                    },
                },
            )
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    transport = httpx.MockTransport(transport_handler)
    by_id = {s.id: s for s in build_catalog(AppConfig())}
    assert "feishu-xiaomi" in by_id and by_id["feishu-xiaomi"].adapter == "feishu_hire"

    # 1. Feishu Hire adapter with city filter ("北京")
    out_feishu = run_source_adapter(
        by_id["feishu-xiaomi"],
        keyword="Agent",
        city="北京",
        limit=10,
        timeout_s=5.0,
        transport=transport,
    )
    assert out_feishu.status == "ok"
    assert len(out_feishu.cards) == 1
    assert out_feishu.cards[0].company_name == "小米"
    assert out_feishu.cards[0].title == "大模型 Agent 算法实习生"
    assert out_feishu.cards[0].apply_url == "https://xiaomi.jobs.feishu.cn/campus/position/7389001/detail"

    # 2. Moka adapter
    moka_src = DiscoverySource(
        id="moka-zhipu-test",
        name="智谱AI（Moka）",
        group="ats",
        access_mode="http",
        login_requirement="none",
        homepage="https://app.mokahr.com/campus-recruitment/zhipu/40012",
        adapter="moka",
        adapter_config=(("tenant_base_url", "https://app.mokahr.com"), ("tenant_name", "智谱AI")),
    )
    out_moka = run_source_adapter(
        moka_src, keyword="Agent", city="北京", limit=10, timeout_s=5.0, transport=transport
    )
    assert out_moka.status == "ok"
    assert len(out_moka.cards) == 1
    assert out_moka.cards[0].company_name == "智谱AI"
    assert out_moka.cards[0].apply_url == "https://app.mokahr.com/campus-recruitment/zhipu/40012#/job/moka-job-901"

    # 3. DiscoveryService.probe_company_career_url auto-detects both Feishu Hire and Moka & imports to registry
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    discovery = DiscoveryService(
        registry=runtime.registry,
        redaction=runtime.redaction,
        config=runtime.config,
        adapter_transport=transport,
    )
    probed_moka = discovery.probe_company_career_url(
        url="https://app.mokahr.com/campus-recruitment/zhipu/40012",
        keyword="Agent",
        city="北京",
        limit=10,
    )
    assert probed_moka["ats_type"] == "moka"
    assert probed_moka["status"] == "ok"
    assert probed_moka["saved_count"] == 1
    assert probed_moka["items"][0]["job_id"].startswith("job-")

    probed_feishu = discovery.probe_company_career_url(
        url="https://xiaomi.jobs.feishu.cn/campus/position",
        keyword="Agent",
        city="北京",
        limit=10,
    )
    assert probed_feishu["ats_type"] == "feishu_hire"
    assert probed_feishu["status"] == "ok"
    assert probed_feishu["saved_count"] == 1
    runtime.checkpoints.close()


def test_local_agent_five_new_tools_end_to_end(tmp_path: Path) -> None:
    """Verify save_user_facts (with auto-resume), import_local_jobs_file, discover_company_jobs,
    and guarded create_batch_application_list via ChatToolKit."""
    cfg = AppConfig(
        app_data_dir=tmp_path / "app-data",
        real_site_pilot=True,
    )
    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )

    class _FakeNarrativeProvider:
        provider_name = "fake-local-agent"

        def extract_facts_from_narrative(self, *, text: str, question: str = "", existing_summary: str = ""):
            return {
                "self_facts": {"accept_city_adjust": "是"},
                "entities": [
                    {
                        "kind": "campus",
                        "fields": {
                            "organization": "机器人实验室",
                            "role": "算法组长",
                            "start_date": "2024-03",
                            "end_date": "2025-05",
                            "duty": "带队参加全国机器人大赛并获得一等奖",
                        },
                    }
                ],
                "summary": "机器人实验室 算法组长（2024-03至2025-05）",
            }

    runtime._planner_provider = _FakeNarrativeProvider()  # type: ignore[assignment]

    # Create a WAITING_HUMAN task to test save_user_facts auto-resume!
    imp = runtime.registry.import_job(
        company_name="星海动力",
        title="AI算法",
        apply_url="https://star.zhiye.com/form?jobAdId=1",
    )
    task = runtime.store.create_task(
        job_ref=imp.job.id,
        profile_fixture_ref="live:default",
        apply_url_ref="url:star",
        allowed_origin="https://star.zhiye.com:443",
        form_type="standard",
        application_key="star-1",
    )
    claimed = runtime.store.claim_task(task.id, lease_owner="w1", expected_revision=task.revision)
    req = runtime.store.create_or_get_human_request(
        task_id=task.id,
        request_key="missing_field:section_batch:校园经历",
        kind="missing_field",
        field_key="section_batch:校园经历",
        field_label="校园经历",
        required=True,
        question_schema={"question": "请补充校园经历", "interaction": "text"},
    )
    runtime.store.transition_state(
        task.id,
        expected_revision=claimed.revision,
        target_state=TaskState.WAITING_HUMAN,
        clear_lease=True,
    )

    # 1. save_user_facts permanently persists campus_1 AND auto-resumes WAITING_HUMAN task!
    toolkit = ChatToolKit(
        store=runtime.store,
        registry=runtime.registry,
        profile=runtime.profile,
        memory=runtime.memory,
        redaction=runtime.redaction,
        worker=runtime.worker,
        task_id=task.id,
        user_content="我2024年3月到2025年5月在机器人实验室当算法组长，带队拿了一等奖，接受城市调剂",
        application_lists=runtime.application_lists,
        discovery=runtime.discovery,
        ingest_narrative_fn=runtime.ingest_narrative_facts,
        answer_panel_fn=runtime.answer_human_from_panel,
        import_doc_url_fn=runtime.import_jobs_from_doc_url,
        import_local_file_fn=runtime.import_jobs_from_local_file,
    )
    assert "save_user_facts" in toolkit.available_tool_names()
    assert "parse_job_doc_url" in toolkit.available_tool_names()
    assert "import_local_jobs_file" in toolkit.available_tool_names()
    assert "discover_company_jobs" in toolkit.available_tool_names()
    assert "create_batch_application_list" in toolkit.available_tool_names()

    res_save = toolkit.run(
        "save_user_facts",
        {"text": "我2024年3月到2025年5月在机器人实验室当算法组长，带队拿了一等奖，接受城市调剂"},
    )
    assert res_save["ok"] is True
    assert res_save["saved_count"] >= 6
    assert runtime.profile.get_confirmed_value("organization", entity_key="campus_1")[0] == "机器人实验室"
    assert res_save["resumed_task"] is not None
    assert res_save["resumed_task"]["request_id"] == req.id
    assert runtime.store.get_task(task.id).state == TaskState.QUEUED

    # 2. import_local_jobs_file imports a local CSV job sheet
    csv_path = tmp_path / "jobs.csv"
    csv_path.write_text(
        "公司,岗位,城市,内推码,投递链接\n"
        "三一集团,Agent开发,长沙,SANY123,https://sany.zhiye.com/campus/detail?jobAdId=11111111-1111-1111-1111-111111111111\n",
        encoding="utf-8",
    )
    res_file = toolkit.run("import_local_jobs_file", {"file_path": str(csv_path)})
    assert res_file["ok"] is True
    assert res_file["newly_imported"] == 1
    job_id = res_file["items"][0]["job_id"]

    # 3. create_batch_application_list rejects when user did NOT ask to batch-create
    res_denied = toolkit.run("create_batch_application_list", {"job_ids": [job_id]})
    assert res_denied["ok"] is False

    # 4. create_batch_application_list succeeds when user explicitly asks to batch-create (with authorized origin)
    runtime.site_auth.authorize("https://sany.zhiye.com:443", source="test")
    toolkit_batch = ChatToolKit(
        store=runtime.store,
        registry=runtime.registry,
        profile=runtime.profile,
        memory=runtime.memory,
        redaction=runtime.redaction,
        worker=runtime.worker,
        task_id=None,
        user_content="把这几个岗位帮我加入投递清单",
        application_lists=runtime.application_lists,
        discovery=runtime.discovery,
        ingest_narrative_fn=runtime.ingest_narrative_facts,
        answer_panel_fn=runtime.answer_human_from_panel,
        import_doc_url_fn=runtime.import_jobs_from_doc_url,
        import_local_file_fn=runtime.import_jobs_from_local_file,
    )
    res_list = toolkit_batch.run(
        "create_batch_application_list",
        {"name": "AI秋招第一批", "job_ids": [job_id], "auto_start": False},
    )
    assert res_list["ok"] is True
    assert res_list["item_count"] == 1
    assert res_list["list_id"].startswith("alist-")
    runtime.checkpoints.close()



def test_signal_vs_noise_distiller_ignores_chitchat_and_extracts_clean_facts_and_edu_correction(
    tmp_path: Path,
) -> None:
    """Verify the conversational Agent cleanly separates noise/chitchat from genuine fillable facts:
    1) Pure chitchat/venting/questions -> 0 profile writes & NEVER falsely resumes a WAITING_HUMAN task.
    2) Mixed chitchat + real facts + education correction -> strips chitchat, targets the right
       edu entity via match_hint, stores clean_answer (no filler!) and resumes task cleanly.
    3) Passive background distiller in chat_with_ai silently captures facts mentioned in passing.
    """
    cfg = AppConfig(app_data_dir=tmp_path / "app-data", real_site_pilot=True)
    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    # Seed two education entities: edu_1 (硕士) and edu_2 (本科 with wrong graduation_date 2028-06)
    runtime.profile.upsert_confirmed_field(field_key="degree", value="硕士", entity_key="edu_1")
    runtime.profile.upsert_confirmed_field(field_key="graduation_date", value="2028-06", entity_key="edu_1")
    runtime.profile.upsert_confirmed_field(field_key="degree", value="本科", entity_key="edu_2")
    runtime.profile.upsert_confirmed_field(field_key="graduation_date", value="2028-06", entity_key="edu_2")

    class _SmartDistillerProvider:
        provider_name = "fake-smart-agent"

        def chat_completion(self, *, system_prompt: str, messages: list[dict[str, str]], max_tokens: int = 1200) -> str:
            return "好的，我明白了，祝你求职顺利！"

        def extract_facts_from_narrative(
            self,
            *,
            text: str,
            question: str = "",
            existing_summary: str = "",
            pending_fields: list[str] | None = None,
        ):
            if "好累" in text and "本科" not in text and "协会" not in text and "身高" not in text:
                return {
                    "has_valid_facts": False,
                    "noise_filtered": True,
                    "self_facts": {},
                    "entities": [],
                    "direct_answers": [],
                    "clean_answer": "",
                    "summary": "",
                }
            if "本科" in text:
                assert "edu_2" in existing_summary and "本科" in existing_summary
                return {
                    "has_valid_facts": True,
                    "noise_filtered": True,
                    "self_facts": {"has_internship": "否"},
                    "entities": [
                        {
                            "kind": "education",
                            "match_hint": "本科",
                            "fields": {"graduation_date": "2025-06"},
                        },
                        {
                            "kind": "campus",
                            "fields": {"organization": "机器人协会", "role": "技术部长"},
                        },
                    ],
                    "direct_answers": [{"field": "本科毕业时间", "value": "2025-06"}],
                    "clean_answer": "本科毕业时间：2025-06；校园经历：机器人协会技术部长；无实习经历",
                    "summary": "本科毕业时间更正为 2025-06；机器人协会技术部长；无实习经历",
                }
            if "身高" in text:
                return {
                    "has_valid_facts": True,
                    "noise_filtered": True,
                    "self_facts": {"height": "178", "weight": "68"},
                    "entities": [],
                    "direct_answers": [],
                    "clean_answer": "身高178，体重68",
                    "summary": "身高 178、体重 68",
                }
            return {"has_valid_facts": False, "self_facts": {}, "entities": [], "direct_answers": [], "clean_answer": "", "summary": ""}

    runtime._planner_provider = _SmartDistillerProvider()  # type: ignore[assignment]

    # Create a WAITING_HUMAN task
    imp = runtime.registry.import_job(
        company_name="星海科技", title="Agent工程师", apply_url="https://star.zhiye.com/form?jobAdId=2"
    )
    task = runtime.store.create_task(
        job_ref=imp.job.id,
        profile_fixture_ref="live:default",
        apply_url_ref="url:star2",
        allowed_origin="https://star.zhiye.com:443",
        form_type="standard",
        application_key="star-2",
    )
    claimed = runtime.store.claim_task(task.id, lease_owner="w1", expected_revision=task.revision)
    req = runtime.store.create_or_get_human_request(
        task_id=task.id,
        request_key="missing_field:page_batch:test",
        kind="missing_field",
        field_key="page_batch:test",
        field_label="本页待补充",
        required=True,
        question_schema={"question": "请确认本科毕业时间与校园经历", "interaction": "text"},
    )
    runtime.store.transition_state(
        task.id,
        expected_revision=claimed.revision,
        target_state=TaskState.WAITING_HUMAN,
        clear_lease=True,
    )

    def _make_kit(user_msg: str) -> ChatToolKit:
        return ChatToolKit(
            store=runtime.store,
            registry=runtime.registry,
            profile=runtime.profile,
            memory=runtime.memory,
            redaction=runtime.redaction,
            worker=runtime.worker,
            task_id=task.id,
            user_content=user_msg,
            application_lists=runtime.application_lists,
            discovery=runtime.discovery,
            ingest_narrative_fn=runtime.ingest_narrative_facts,
            answer_panel_fn=runtime.answer_human_from_panel,
            import_doc_url_fn=runtime.import_jobs_from_doc_url,
            import_local_file_fn=runtime.import_jobs_from_local_file,
        )

    # 1. Pure chitchat / venting / questions -> ignored_noise=True, ZERO writes, task stays WAITING_HUMAN!
    noise_msg = "哎呀秋招好累好卷啊，今天中午吃什么呢？三一面试难不难？"
    res_noise = _make_kit(noise_msg).run("save_user_facts", {"text": noise_msg})
    assert res_noise["ok"] is True
    assert res_noise["saved_count"] == 0
    assert res_noise["ignored_noise"] is True
    assert res_noise["resumed_task"] is None
    assert runtime.store.get_task(task.id).state == TaskState.WAITING_HUMAN

    # 2. Mixed chitchat + real facts + edu correction -> strips chitchat, updates edu_2 only, resumes with clean_answer!
    mixed_msg = "哈哈改简历好烦，今天天气真热啊。其实我本科是2025年6月毕业的，不是2028，大二在机器人协会当过技术部长，然后我没实习过。"
    res_mixed = _make_kit(mixed_msg).run("save_user_facts", {"text": mixed_msg})
    assert res_mixed["ok"] is True
    assert res_mixed["ignored_noise"] is False
    assert res_mixed["saved_count"] >= 4
    # edu_2 (本科) corrected to 2025-06; edu_1 (硕士) untouched at 2028-06!
    assert runtime.profile.get_confirmed_value("graduation_date", entity_key="edu_2")[0] == "2025-06"
    assert runtime.profile.get_confirmed_value("graduation_date", entity_key="edu_1")[0] == "2028-06"
    assert runtime.profile.get_confirmed_value("organization", entity_key="campus_1")[0] == "机器人协会"
    assert runtime.profile.get_confirmed_value("has_internship", entity_key="self")[0] == "否"
    # Task auto-resumed with CLEAN distilled answer (NO chitchat stored in memory!)
    assert res_mixed["resumed_task"] is not None
    assert runtime.store.get_task(task.id).state == TaskState.QUEUED
    stored_ans = runtime.memory.retrieve_exact(req.field_key, task_id=task.id)
    assert stored_ans is not None
    assert "好烦" not in stored_ans[0] and "天气" not in stored_ans[0]
    assert "2025-06" in stored_ans[0]

    # 3. Passive background extraction in chat_with_ai silently captures real facts and ignores pure chitchat!
    chat_noise = runtime.chat_with_ai(content="今天投简历好累啊，帮我加油打气一下")
    assert "learned_facts" not in chat_noise
    assert "已自动过滤闲聊" not in chat_noise["assistant_message"]["content"]

    chat_fact = runtime.chat_with_ai(content="对了顺便说一下我身高178cm体重68kg，晚上吃点啥好呢")
    assert "learned_facts" in chat_fact
    assert runtime.profile.get_confirmed_value("height", entity_key="self")[0] == "178"
    assert runtime.profile.get_confirmed_value("weight", entity_key="self")[0] == "68"
    assert "已自动过滤闲聊并永久记住" in chat_fact["assistant_message"]["content"]
    runtime.checkpoints.close()
