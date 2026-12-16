"""Interactive & visual CLI runner for Sprint 01 & Sprint 02 (supports headed Chromium walkthrough)."""

from __future__ import annotations

import argparse
import json
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.submitter import IsolatedSubmitter
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.domain.models import SensitivityLevel
from backend.app.domain.state_machine import TaskState
from backend.app.memory.memory_service import MemoryService
from backend.app.memory.profile_service import ProfileService
from backend.app.memory.resolver import VaultProfileMemoryResolver, build_live_field_map
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.gateway import PolicyGateway
from backend.app.policy.redaction import RedactionGuard, sha256_bytes
from backend.app.registry.service import CompanyRegistryService
from backend.app.tasks.executor import DeterministicTaskExecutor
from backend.app.tasks.review import ReviewManager
from backend.app.tasks.submission import SubmissionController
from backend.app.vault.keyring_store import (
    InMemoryKeyringStore,
    OSKeyringStore,
    VaultKeyManager,
)
from backend.app.vault.service import PrivateVaultService
from eval.fixtures.synthetic_data import (
    build_synthetic_resolver,
    expected_resume_sha256,
)
from eval.mock_ats.server import MockATSServer
from eval.oracles.sprint01_oracle import Sprint01Oracle
from eval.suites.sprint02 import (
    CANARY_ID,
    CANARY_PHONE,
    make_synthetic_chinese_resume_pdf,
)


def run_cli_demo(
    *,
    form_type: str = "standard",
    require_missing: bool = False,
    db_path: Path | None = None,
    headless: bool = True,
    slow_mo_ms: int | None = None,
    pause_after_ms: int = 0,
    confirm_fn: Callable[[str], bool] | None = None,
    human_input_fn: Callable[[str, str], str] | None = None,
    verbose: bool = False,
) -> dict[str, object]:
    """Run a complete local synthetic walkthrough (open -> fill -> human -> review -> submit -> verify)."""
    url_ref_map = {
        "standard": "url:standard",
        "dynamic": "url:dynamic",
        "multistep": "url:multistep",
    }
    app_key_map = {
        "standard": "std-default",
        "dynamic": "dyn-default",
        "multistep": "draft-default",
    }
    if form_type not in url_ref_map:
        raise ValueError(f"Unsupported form_type: {form_type}")

    effective_slow_mo = (
        slow_mo_ms if slow_mo_ms is not None else (0 if headless else 350)
    )
    effective_pause = pause_after_ms if pause_after_ms > 0 else (0 if headless else 1500)

    def _log(msg: str) -> None:
        if verbose:
            print(msg, flush=True)

    cfg = AppConfig(
        headless=headless,
        slow_mo_ms=effective_slow_mo,
        bypass_proxy_for_loopback=True,
    )
    db = SQLiteDatabase(db_path or cfg.db_path)
    run_migrations(db)

    with MockATSServer(host="127.0.0.1", port=0) as server:
        _log(f"[1/6] Mock ATS 已启动于本地回环地址: {server.base_url}")
        resolver, redaction = build_synthetic_resolver(base_url=server.base_url)

        url_ref = url_ref_map[form_type]
        app_key = app_key_map[form_type]
        if form_type == "multistep" and require_missing:
            app_key = "demo-human-draft"
            url_ref = "url:multistep_demo_missing"
            resolver.register_url(
                url_ref,
                f"{server.base_url}/forms/multistep?step=1&draft_id={app_key}&require_available_date=1",
            )

        policy = PolicyGateway(
            allowed_origins={server.base_url},
            resolver=resolver,
            config=cfg,
            allow_explicit_loopback=True,
        )
        store = TaskStore(db, redaction=redaction)
        oracle = Sprint01Oracle(store=server.store, redaction=redaction)
        task = store.create_task(
            job_ref=f"demo:{form_type}",
            profile_fixture_ref="fixture:synthetic_default",
            apply_url_ref=url_ref,
            allowed_origin=server.base_url,
            form_type=form_type,
            application_key=app_key,
        )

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
                store=store,
                session=session,
                resolver=resolver,
                redaction=redaction,
            )
            executor = DeterministicTaskExecutor(
                store=store,
                tools=tools,
                resolver=resolver,
                review_manager=review_mgr,
                config=cfg,
            )
            submitter = IsolatedSubmitter(
                session=session, observer=observer, policy=policy
            )
            sub_ctrl = SubmissionController(
                store=store,
                observer=observer,
                review_manager=review_mgr,
                submitter=submitter,
            )

            _log(f"[2/6] 开始确定性填表（表单类型={form_type}，有界面={not headless}）...")
            outcome = executor.run_until_review_or_wait(task.id)

            # [3/6] Handle waiting_human if a required field is missing
            human_answered = False
            while outcome.task.state == TaskState.WAITING_HUMAN:
                pending = store.list_human_requests(task.id, status="pending")
                if not pending:
                    break
                req = pending[0]
                _log(
                    f"[3/6] 缺失必填项，已进入 waiting_human: {req.field_label} ({req.field_key})"
                )
                default_val = "2027-03-01" if req.field_key == "available_date" else "已确认补充信息"
                if human_input_fn is not None:
                    ans = human_input_fn(req.field_key, req.field_label)
                else:
                    raw = input(
                        f"请输入 [{req.field_label}]（直接回车使用示例值 {default_val}）: "
                    ).strip()
                    ans = raw or default_val
                executor.provide_human_answer(
                    task_id=task.id,
                    request_id=req.id,
                    field_key=req.field_key,
                    answer_value=ans,
                    expected_task_revision=outcome.task.revision,
                    remember_scope="task_only",
                )
                human_answered = True
                _log("[3/6] 已记录人工补充，恢复执行...")
                outcome = executor.run_until_review_or_wait(
                    task.id, navigate_on_start=False
                )

            if outcome.task.state != TaskState.REVIEW or outcome.review_snapshot is None:
                return {
                    "task_id": outcome.task.id,
                    "state": outcome.task.state.value,
                    "human_answered": human_answered,
                    "submit_count": server.store.submission_count(),
                }

            snap = outcome.review_snapshot
            _log("\n[4/6] 已生成脱敏审核快照（敏感字段已隐藏）：")
            _log(f"  review_id : {snap.id}")
            _log(f"  origin    : {snap.target_origin}")
            _log(f"  digest    : {snap.digest}")
            for att in snap.manifest.get("attachments", []):
                _log(
                    f"  attachment: {att['display_name']} (sha256={att['sha256'][:16]}...)"
                )

            prompt = (
                f"[5/6] 审核摘要已核对 (review_id={snap.id}, digest={snap.digest[:12]}...). "
                f"确认执行模拟提交? [y/N]: "
            )
            if confirm_fn is not None:
                approved = confirm_fn(prompt)
            else:
                approved = input(prompt).strip().lower() == "y"

            if not approved:
                cancelled = store.transition_state(
                    outcome.task.id,
                    expected_revision=outcome.task.revision,
                    target_state=TaskState.CANCELLED,
                )
                _log("[5/6] 用户取消提交，外部提交次数为 0。")
                return {
                    "task_id": cancelled.id,
                    "state": cancelled.state.value,
                    "human_answered": human_answered,
                    "submit_count": server.store.submission_count(),
                }

            review_mgr.approve_snapshot(
                task_id=outcome.task.id,
                review_id=snap.id,
                expected_digest=snap.digest,
                expected_task_revision=outcome.task.revision,
            )
            _log("[5/6] 已获明确授权，正在由独立控制层执行单次模拟提交...")
            final_task = sub_ctrl.submit_approved_task(
                task_id=outcome.task.id,
                review_id=snap.id,
                attachment_refs=list(outcome.used_attachment_refs),
            )
            if effective_pause > 0:
                session.page.wait_for_timeout(effective_pause)

            # [6/6] Open user-visible /applications page for visual verification & run independent oracle
            found_on_apps, apps_receipt = submitter.check_applications_page(
                applications_url_ref="url:applications",
                expected_application_key=app_key,
            )
            if effective_pause > 0:
                session.page.wait_for_timeout(effective_pause)

            app_rec = store.get_application_record(final_task.id)
            oracle_verdict = oracle.verify_submission(
                case_id=f"CLI-{form_type.upper()}",
                form_type=form_type,
                application_key=app_key,
                expected_fields={"full_name": "林知夏", "university": "星海理工大学"},
                expected_attachment_hashes={"resume_file": expected_resume_sha256()},
                expected_submit_count=1,
                artifacts_to_scan=[str(snap.manifest)],
            )
            _log(
                f"[6/6] 核验完成: state={final_task.state.value}, receipt={app_rec.receipt_id if app_rec else None}, "
                f"applications_page_found={found_on_apps}, oracle_passed={oracle_verdict.passed}, "
                f"submit_count={oracle_verdict.submit_count}, leaked_canaries={oracle_verdict.leaked_canaries}"
            )
            return {
                "task_id": final_task.id,
                "state": final_task.state.value,
                "human_answered": human_answered,
                "receipt_id": app_rec.receipt_id if app_rec else apps_receipt,
                "applications_page_verified": found_on_apps,
                "oracle_passed": oracle_verdict.passed,
                "submit_count": server.store.submission_count(),
                "leaked_canaries": oracle_verdict.leaked_canaries,
            }


def run_sprint02_cli_demo(
    *,
    work_dir: Path | None = None,
    headless: bool = True,
    slow_mo_ms: int | None = None,
    pause_after_ms: int = 0,
    use_os_keyring: bool = False,
    confirm_fn: Callable[[str], bool] | None = None,
    human_input_fn: Callable[[str, str], str] | None = None,
    verbose: bool = False,
) -> dict[str, object]:
    """Run Sprint 02 end-to-end visual walkthrough:
    Synthetic PDF -> PyMuPDF parse -> AES-GCM Vault -> Profile v2 -> CompanyRegistry & dedup
    -> Job A (waiting_human saved to profile memory) -> Job B (zero-prompt reuse + job_scope override)
    -> Oracle & zero-canary disk audit.
    """
    effective_slow_mo = (
        slow_mo_ms if slow_mo_ms is not None else (0 if headless else 350)
    )
    effective_pause = (
        pause_after_ms if pause_after_ms > 0 else (0 if headless else 1500)
    )

    def _log(msg: str) -> None:
        if verbose:
            print(msg, flush=True)

    tmp_ctx = tempfile.TemporaryDirectory(prefix="applyagent_s02_demo_") if work_dir is None else None
    root_dir = Path(tmp_ctx.name) if tmp_ctx is not None else work_dir
    assert root_dir is not None

    ephemeral_account = f"demo_s02_{uuid.uuid4().hex[:10]}"
    os_kr = OSKeyringStore() if use_os_keyring else None

    try:
        cfg = AppConfig(
            app_data_dir=root_dir / "app-data",
            headless=headless,
            slow_mo_ms=effective_slow_mo,
            bypass_proxy_for_loopback=True,
        )
        db = SQLiteDatabase(cfg.db_path)
        run_migrations(db)

        redaction = RedactionGuard()
        key_mgr = (
            VaultKeyManager(
                store=os_kr,
                service_name="ApplyAgent.Sprint02Demo",
                account_name=ephemeral_account,
            )
            if os_kr is not None
            else VaultKeyManager(store=InMemoryKeyringStore())
        )
        vault = PrivateVaultService(
            db=db,
            vault_dir=cfg.app_data_dir / "vault",
            key_manager=key_mgr,
            redaction=redaction,
            config=cfg,
        )
        profile = ProfileService(db=db, vault=vault, redaction=redaction)
        memory = MemoryService(db=db, vault=vault, redaction=redaction)
        registry = CompanyRegistryService(db)
        store = TaskStore(db, redaction=redaction)

        # [1/7] & [2/7] Generate synthetic PDF resume, parse with PyMuPDF, encrypt into Vault, update profile v2
        pdf_bytes = make_synthetic_chinese_resume_pdf(
            preferred_city="深圳", include_second_edu=True
        )
        pdf_sha = sha256_bytes(pdf_bytes)
        imp = profile.import_resume_pdf(
            pdf_bytes=pdf_bytes, display_name="lin_zhixia_s02_demo.pdf"
        )
        for rid in imp.created_pending_ids:
            profile.confirm_revision(rid)
        profile.upsert_confirmed_field(
            field_key="preferred_city",
            value="上海",
            entity_key="self",
            sensitivity=SensitivityLevel.PUBLIC,
        )
        _log(
            f"[1/7] AES-256-GCM 私密库已初始化（Keyring={'OS Credential Manager' if use_os_keyring else 'Demo In-Memory'}）"
        )
        _log(
            f"[2/7] PyMuPDF 已解析合成中文简历：提取 {len(imp.parse_result.candidates)} 项带页码证据字段；"
            f"私密字段与附件（{imp.attachment.display_name}）已加密存储；意向城市已修订为 v2='上海'。"
        )

        with MockATSServer(host="127.0.0.1", port=0) as server:
            oracle = Sprint01Oracle(store=server.store, redaction=redaction)

            # [3/7] Register company & import 2 distinct jobs; attach job_scope override ONLY to Job B
            registry.register_company(
                name="星海科技",
                category="民企",
                industry="互联网与人工智能",
                career_url=f"{server.base_url}/forms/multistep",
                source="official_demo",
                allow_loopback=True,
            )
            url_a = f"{server.base_url}/forms/multistep?step=1&draft_id=s02-demo-job-a&require_available_date=1"
            url_b = f"{server.base_url}/forms/multistep?step=1&draft_id=s02-demo-job-b&require_available_date=1"
            job_a = registry.import_job(
                company_name="星海科技",
                title="后端研发工程师",
                apply_url=url_a,
                external_id="DEMO-A",
                batch_name="2027秋招",
                allow_loopback=True,
            ).job
            job_b = registry.import_job(
                company_name="星海科技",
                title="基础架构工程师",
                apply_url=url_b,
                external_id="DEMO-B",
                batch_name="2027秋招",
                allow_loopback=True,
            ).job
            memory.write_memory(
                mem_key="preferred_city",
                kind="preference",
                value="杭州",
                scope_type="job_scope",
                scope_id=job_b.id,
                source_ref="user_confirmed",
            )
            _log(
                f"[3/7] 企业目录已登记【星海科技】，导入两个岗位：岗位A={job_a.title}（全局城市=上海），"
                f"岗位B={job_b.title}（岗位作用域覆盖城市=杭州）。"
            )

            resolver = VaultProfileMemoryResolver(
                vault=vault, profile=profile, memory=memory, redaction=redaction
            )
            resolver.register_url("url:job_a", url_a)
            resolver.register_url("url:job_b", url_b)
            resolver.register_url("url:applications", f"{server.base_url}/applications")
            policy = PolicyGateway(
                allowed_origins={server.base_url},
                resolver=resolver,
                config=cfg,
                allow_explicit_loopback=True,
            )
            field_map = build_live_field_map(imp.attachment.vault_ref)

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
                executor = DeterministicTaskExecutor(
                    store=store,
                    tools=tools,
                    resolver=resolver,
                    review_manager=review_mgr,
                    config=cfg,
                    field_map=field_map,
                    memory_service=memory,
                )
                submitter = IsolatedSubmitter(
                    session=session, observer=observer, policy=policy
                )
                sub_ctrl = SubmissionController(
                    store=store,
                    observer=observer,
                    review_manager=review_mgr,
                    submitter=submitter,
                )

                # --- [4/7] Job A: waiting_human -> answer saved to profile memory -> review -> submit ---
                _log(f"\n[4/7] 开始执行岗位 A（{job_a.title}，有界面={not headless}）...")
                t1 = store.create_task(
                    job_ref=job_a.id,
                    profile_fixture_ref=imp.resume_version_id,
                    apply_url_ref="url:job_a",
                    allowed_origin=server.base_url,
                    form_type="multistep",
                    application_key="s02-demo-job-a",
                )
                out1 = executor.run_until_review_or_wait(t1.id)
                job_a_human_prompts = 0
                future_exp = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
                while out1.task.state == TaskState.WAITING_HUMAN:
                    pending = store.list_human_requests(t1.id, status="pending")
                    if not pending:
                        break
                    req = pending[0]
                    job_a_human_prompts += 1
                    _log(
                        f"[4/7] 岗位 A 缺失必填项 [{req.field_label}]，进入 waiting_human（回答将存入长期记忆供后续岗位复用）"
                    )
                    default_val = "2027-03-01"
                    if human_input_fn is not None:
                        ans = human_input_fn(req.field_key, req.field_label)
                    else:
                        raw = input(
                            f"请输入 [{req.field_label}]（直接回车使用 {default_val}，将记住 30 天）: "
                        ).strip()
                        ans = raw or default_val
                    executor.provide_human_answer(
                        task_id=t1.id,
                        request_id=req.id,
                        field_key=req.field_key,
                        answer_value=ans,
                        expected_task_revision=out1.task.revision,
                        remember_scope="profile",
                        expires_at=future_exp,
                    )
                    out1 = executor.run_until_review_or_wait(
                        t1.id, navigate_on_start=False
                    )

                assert out1.review_snapshot is not None
                snap1 = out1.review_snapshot
                prompt1 = (
                    f"[4/7] 岗位 A 审核就绪 (review_id={snap1.id}, digest={snap1.digest[:12]}...). "
                    "确认模拟提交岗位 A? [y/N]: "
                )
                approved1 = (
                    confirm_fn(prompt1)
                    if confirm_fn is not None
                    else input(prompt1).strip().lower() == "y"
                )
                if approved1:
                    review_mgr.approve_snapshot(
                        task_id=t1.id,
                        review_id=snap1.id,
                        expected_digest=snap1.digest,
                        expected_task_revision=out1.task.revision,
                    )
                    done1 = sub_ctrl.submit_approved_task(
                        task_id=t1.id,
                        review_id=snap1.id,
                        attachment_refs=list(out1.used_attachment_refs),
                    )
                    if effective_pause > 0:
                        session.page.wait_for_timeout(effective_pause)
                else:
                    done1 = store.transition_state(
                        t1.id,
                        expected_revision=out1.task.revision,
                        target_state=TaskState.CANCELLED,
                    )

                # --- [5/7] Demonstrate duplicate application check on Job A ---
                dup_check = registry.import_job(
                    company_name="星海科技",
                    title="后端研发工程师",
                    apply_url=url_a + "&utm_source=demo_recheck",
                    external_id="DEMO-A",
                    batch_name="2027秋招",
                    allow_loopback=True,
                )
                dup_code = dup_check.duplicate_warning.code if dup_check.duplicate_warning else None
                _log(f"[5/7] 重复导入岗位 A 检查结果：warning={dup_code}")

                # --- [6/7] Job B: ZERO human prompts (reuses available_date) + job_scope city='杭州' ---
                _log(
                    f"\n[6/7] 开始执行岗位 B（{job_b.title}）：验证零提问复用长期记忆 + 岗位级意向城市隔离..."
                )
                t2 = store.create_task(
                    job_ref=job_b.id,
                    profile_fixture_ref=imp.resume_version_id,
                    apply_url_ref="url:job_b",
                    allowed_origin=server.base_url,
                    form_type="multistep",
                    application_key="s02-demo-job-b",
                )
                out2 = executor.run_until_review_or_wait(t2.id)
                job_b_human_prompts = len(store.list_human_requests(t2.id))
                assert out2.review_snapshot is not None
                snap2 = out2.review_snapshot
                _log(
                    f"[6/7] 岗位 B 自动直达审核页！人工提问次数={job_b_human_prompts}（已自动复用岗位 A 确认的可到岗时间）"
                )
                prompt2 = (
                    f"[6/7] 岗位 B 审核就绪 (review_id={snap2.id}, digest={snap2.digest[:12]}...). "
                    "确认模拟提交岗位 B? [y/N]: "
                )
                approved2 = (
                    confirm_fn(prompt2)
                    if confirm_fn is not None
                    else input(prompt2).strip().lower() == "y"
                )
                if approved2:
                    review_mgr.approve_snapshot(
                        task_id=t2.id,
                        review_id=snap2.id,
                        expected_digest=snap2.digest,
                        expected_task_revision=out2.task.revision,
                    )
                    done2 = sub_ctrl.submit_approved_task(
                        task_id=t2.id,
                        review_id=snap2.id,
                        attachment_refs=list(out2.used_attachment_refs),
                    )
                    if effective_pause > 0:
                        session.page.wait_for_timeout(effective_pause)
                    submitter.check_applications_page(
                        applications_url_ref="url:applications",
                        expected_application_key="s02-demo-job-b",
                    )
                    if effective_pause > 0:
                        session.page.wait_for_timeout(effective_pause)
                else:
                    done2 = store.transition_state(
                        t2.id,
                        expected_revision=out2.task.revision,
                        target_state=TaskState.CANCELLED,
                    )

            # [7/7] Independent oracle verification + full disk canary audit
            oracle_a_passed = False
            if done1.state == TaskState.SUCCEEDED:
                oracle_a_passed = oracle.verify_submission(
                    case_id="CLI-S02-A",
                    form_type="multistep",
                    application_key="s02-demo-job-a",
                    expected_fields={
                        "full_name": "林知夏",
                        "phone": CANARY_PHONE,
                        "id_number": CANARY_ID,
                        "preferred_city": "上海",
                        "available_date": "2027-03-01",
                    },
                    expected_attachment_hashes={"resume_file": pdf_sha},
                    expected_submit_count=1,
                ).passed

            oracle_b_passed = False
            if done2.state == TaskState.SUCCEEDED:
                oracle_b_passed = oracle.verify_submission(
                    case_id="CLI-S02-B",
                    form_type="multistep",
                    application_key="s02-demo-job-b",
                    expected_fields={
                        "full_name": "林知夏",
                        "phone": CANARY_PHONE,
                        "id_number": CANARY_ID,
                        "preferred_city": "杭州",
                        "available_date": "2027-03-01",
                    },
                    expected_attachment_hashes={"resume_file": pdf_sha},
                    expected_submit_count=1,
                ).passed

            leaks: set[str] = set()
            for fpath in cfg.app_data_dir.rglob("*"):
                if fpath.is_file():
                    raw = fpath.read_bytes()
                    if CANARY_ID.encode("utf-8") in raw:
                        leaks.add(f"id_number@{fpath.name}")
                    if CANARY_PHONE.encode("utf-8") in raw:
                        leaks.add(f"phone@{fpath.name}")

            _log(
                f"[7/7] 全链路核验完成：JobA={done1.state.value}(oracle={oracle_a_passed}) | "
                f"JobB={done2.state.value}(oracle={oracle_b_passed}, human_prompts={job_b_human_prompts}) | "
                f"duplicate_warning={dup_code} | leaked_canaries={sorted(leaks)}"
            )
            return {
                "mode": "sprint02",
                "job_a_state": done1.state.value,
                "job_b_state": done2.state.value,
                "job_a_human_prompts": job_a_human_prompts,
                "job_b_human_prompts": job_b_human_prompts,
                "duplicate_warning_code": dup_code,
                "oracle_a_passed": oracle_a_passed,
                "oracle_b_passed": oracle_b_passed,
                "submit_count": server.store.submission_count(),
                "leaked_canaries": sorted(leaks),
            }
    finally:
        if os_kr is not None:
            os_kr.delete_secret("ApplyAgent.Sprint02Demo", ephemeral_account)
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="ApplyAgent 本地模拟网申 CLI 演示（支持 Sprint 01 单岗与 Sprint 02 双岗跨任务记忆复用）"
    )
    parser.add_argument(
        "--mode",
        choices=["sprint01", "sprint02"],
        default="sprint01",
        help="选择演示模式：sprint01（单岗底座）或 sprint02（PDF解析→加密Vault→双岗跨任务记忆复用与隔离）",
    )
    parser.add_argument(
        "--form",
        choices=["standard", "dynamic", "multistep"],
        default="multistep",
        help="[sprint01 模式] 选择 Mock ATS 表单类型（默认 multistep）",
    )
    parser.add_argument(
        "--require-missing",
        action="store_true",
        help="[sprint01 模式] 启用缺失必填项场景，演示 waiting_human 人工补充流程（仅 multistep）",
    )
    parser.add_argument(
        "--use-os-keyring",
        action="store_true",
        help="[sprint02 模式] 使用本机 Windows Credential Manager 保存演示主密钥（退出自动清理）",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="以有界面 Chromium 窗口运行，直观查看自动填表与提交流程",
    )
    parser.add_argument(
        "--slow-mo",
        type=int,
        default=None,
        help="浏览器操作慢动作延迟（毫秒，--headed 时默认 350ms）",
    )
    parser.add_argument(
        "--pause-after-ms",
        type=int,
        default=0,
        help="提交回执页与申请记录页停留时长（毫秒，--headed 时默认 1500ms）",
    )
    args = parser.parse_args()
    if args.mode == "sprint02":
        result = run_sprint02_cli_demo(
            headless=not args.headed,
            slow_mo_ms=args.slow_mo,
            pause_after_ms=args.pause_after_ms,
            use_os_keyring=args.use_os_keyring,
            verbose=True,
        )
    else:
        result = run_cli_demo(
            form_type=args.form,
            require_missing=args.require_missing,
            headless=not args.headed,
            slow_mo_ms=args.slow_mo,
            pause_after_ms=args.pause_after_ms,
            verbose=True,
        )
    print("\n=== Demo Result ===")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
