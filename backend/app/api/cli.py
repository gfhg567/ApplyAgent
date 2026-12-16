"""Interactive & visual CLI runner for Sprint 01 (supports headed Chromium walkthrough)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Callable

from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.submitter import IsolatedSubmitter
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.gateway import PolicyGateway
from backend.app.tasks.executor import DeterministicTaskExecutor
from backend.app.tasks.review import ReviewManager
from backend.app.tasks.submission import SubmissionController
from eval.fixtures.synthetic_data import (
    build_synthetic_resolver,
    expected_resume_sha256,
)
from eval.mock_ats.server import MockATSServer
from eval.oracles.sprint01_oracle import Sprint01Oracle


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


def main() -> None:
    parser = argparse.ArgumentParser(
        description="ApplyAgent Sprint 01 本地模拟网申 CLI 演示"
    )
    parser.add_argument(
        "--form",
        choices=["standard", "dynamic", "multistep"],
        default="multistep",
        help="选择 Mock ATS 表单类型（默认 multistep）",
    )
    parser.add_argument(
        "--require-missing",
        action="store_true",
        help="启用缺失必填项场景，演示 waiting_human 人工补充流程（仅 multistep）",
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
