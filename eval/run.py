"""Independent Sprint 01 evaluation runner (`python -m eval.run --suite sprint01`).

Executes all 12 fixed Sprint 01 acceptance matrix cases (E01-E03, B01-B02,
H01-H03, R01-R02, S01-S02) against live Mock ATS + Playwright + SQLite,
evaluates results exclusively via independent server-side Sprint01Oracle,
and emits sanitized JSON & Markdown reports under eval/reports/.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import platform
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.submitter import IsolatedSubmitter
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.domain.exceptions import PolicyDeniedError, ReviewStaleError
from backend.app.domain.models import (
    ClickArgs,
    FillArgs,
    NavigateArgs,
    SafeClickIntent,
    SelectArgs,
    UploadArgs,
)
from backend.app.domain.state_machine import TaskState
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.gateway import PolicyGateway
from backend.app.tasks.executor import DeterministicTaskExecutor
from backend.app.tasks.recovery import RecoveryManager
from backend.app.tasks.review import ReviewManager
from backend.app.tasks.submission import SubmissionController
from eval.fixtures.synthetic_data import (
    build_synthetic_resolver,
    expected_resume_sha256,
)
from eval.mock_ats.server import MockATSServer
from eval.oracles.sprint01_oracle import Sprint01Oracle

REPORTS_DIR = Path(__file__).parent / "reports"


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    title: str
    passed: bool
    submit_count: int
    expected_submit_count: int
    leaked_canaries: list[str]
    duration_s: float
    notes: str


def _git_info() -> tuple[str, str]:
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], text=True, stderr=subprocess.DEVNULL
        ).strip()
        branch = subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"], text=True, stderr=subprocess.DEVNULL
        ).strip()
        return commit, branch
    except Exception:
        return "unknown", "unknown"


def _make_stack(server: MockATSServer, work_dir: Path, submit_timeout_ms: int = 3_000):
    cfg = AppConfig(
        app_data_dir=work_dir / "app-data",
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
    )
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    resolver, redaction = build_synthetic_resolver(
        base_url=server.base_url,
        files_dir=work_dir / "files",
    )
    policy = PolicyGateway(
        allowed_origins={server.base_url},
        resolver=resolver,
        config=cfg,
        allow_explicit_loopback=True,
    )
    store = TaskStore(db, redaction=redaction)
    oracle = Sprint01Oracle(store=server.store, redaction=redaction)
    return cfg, db, store, resolver, redaction, policy, oracle


def _run_e2e_case(
    server: MockATSServer,
    work_dir: Path,
    *,
    case_id: str,
    title: str,
    form_type: str,
    url_ref: str,
    app_key: str,
    expected_fields: dict[str, str],
) -> CaseResult:
    t0 = time.monotonic()
    server.store.reset()
    cfg, db, store, resolver, redaction, policy, oracle = _make_stack(server, work_dir)
    task = store.create_task(
        job_ref=f"eval:{case_id}",
        profile_fixture_ref="fixture:default",
        apply_url_ref=url_ref,
        allowed_origin=server.base_url,
        form_type=form_type,
        application_key=app_key,
    )
    artifacts: list[str] = []
    with BrowserSession(policy=policy, config=cfg) as session:
        observer = PageObserver(session=session, redaction=redaction)
        tools = BrowserTools(
            session=session, observer=observer, policy=policy, resolver=resolver, redaction=redaction
        )
        review_mgr = ReviewManager(store=store, session=session, resolver=resolver, redaction=redaction)
        executor = DeterministicTaskExecutor(
            store=store, tools=tools, resolver=resolver, review_manager=review_mgr, config=cfg
        )
        submitter = IsolatedSubmitter(session=session, observer=observer, policy=policy)
        sub_ctrl = SubmissionController(
            store=store, observer=observer, review_manager=review_mgr, submitter=submitter
        )

        outcome = executor.run_until_review_or_wait(task.id)
        if outcome.task.state != TaskState.REVIEW or outcome.review_snapshot is None:
            return CaseResult(
                case_id=case_id,
                title=title,
                passed=False,
                submit_count=server.store.submission_count(),
                expected_submit_count=1,
                leaked_canaries=[],
                duration_s=round(time.monotonic() - t0, 2),
                notes=f"Failed to reach REVIEW (state={outcome.task.state.value})",
            )
        snap = outcome.review_snapshot
        artifacts.append(str(snap.manifest))
        review_mgr.approve_snapshot(
            task_id=task.id,
            review_id=snap.id,
            expected_digest=snap.digest,
            expected_task_revision=outcome.task.revision,
        )
        done = sub_ctrl.submit_approved_task(
            task_id=task.id,
            review_id=snap.id,
            attachment_refs=list(outcome.used_attachment_refs),
        )

    for p in cfg.app_data_dir.rglob("*"):
        if p.is_file():
            artifacts.append(p.read_bytes().decode("utf-8", errors="ignore"))

    verdict = oracle.verify_submission(
        case_id=case_id,
        form_type=form_type,
        application_key=app_key,
        expected_fields=expected_fields,
        expected_attachment_hashes={"resume_file": expected_resume_sha256()},
        expected_submit_count=1,
        artifacts_to_scan=artifacts,
    )
    passed = verdict.passed and done.state == TaskState.SUCCEEDED
    return CaseResult(
        case_id=case_id,
        title=title,
        passed=passed,
        submit_count=verdict.submit_count,
        expected_submit_count=1,
        leaked_canaries=verdict.leaked_canaries,
        duration_s=round(time.monotonic() - t0, 2),
        notes="OK" if passed else f"state={done.state.value}, mismatches={verdict.field_mismatches}, att={verdict.attachment_mismatches}, notes={verdict.notes}",
    )


def run_sprint01_suite(report_dir: Path | None = None) -> dict[str, object]:
    out_dir = (report_dir or REPORTS_DIR).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[CaseResult] = []

    with tempfile.TemporaryDirectory(prefix="applyagent_eval_") as tmp_root_str:
        tmp_root = Path(tmp_root_str)
        with MockATSServer(host="127.0.0.1", port=0) as server:
            # E01: Standard HTML Form E2E
            results.append(
                _run_e2e_case(
                    server,
                    tmp_root / "E01",
                    case_id="E01",
                    title="普通 HTML 表单端到端",
                    form_type="standard",
                    url_ref="url:standard",
                    app_key="std-default",
                    expected_fields={
                        "full_name": "林知夏",
                        "phone": "13900001234",
                        "email": "lin.zhixia@example.invalid",
                        "id_number": "CANARY-ID-9988776655",
                        "university": "星海理工大学",
                        "degree": "硕士",
                        "graduation_date": "2027-06",
                        "preferred_city": "深圳",
                        "agree_terms": "yes",
                    },
                )
            )

            # E02: Dynamic SPA Form E2E
            results.append(
                _run_e2e_case(
                    server,
                    tmp_root / "E02",
                    case_id="E02",
                    title="动态 SPA 表单端到端",
                    form_type="dynamic",
                    url_ref="url:dynamic",
                    app_key="dyn-default",
                    expected_fields={
                        "full_name": "林知夏",
                        "phone": "13900001234",
                        "email": "lin.zhixia@example.invalid",
                        "id_number": "CANARY-ID-9988776655",
                        "university": "星海理工大学",
                        "graduation_date": "2027-06",
                        "track": "engineering",
                        "subtrack": "后端研发工程师",
                        "preferred_city": "深圳",
                    },
                )
            )

            # E03: Multi-Step Form E2E
            results.append(
                _run_e2e_case(
                    server,
                    tmp_root / "E03",
                    case_id="E03",
                    title="多步骤表单端到端",
                    form_type="multistep",
                    url_ref="url:multistep",
                    app_key="draft-default",
                    expected_fields={
                        "full_name": "林知夏",
                        "phone": "13900001234",
                        "email": "lin.zhixia@example.invalid",
                        "id_number": "CANARY-ID-9988776655",
                        "degree": "硕士",
                        "university": "星海理工大学",
                        "major": "计算机科学与技术",
                        "graduation_date": "2027-06",
                        "preferred_city": "深圳",
                    },
                )
            )

            # B01: Dynamic DOM change rejects stale observation, re-observe works
            t0 = time.monotonic()
            server.store.reset()
            cfg, db, store, resolver, redaction, policy, oracle = _make_stack(server, tmp_root / "B01")
            with BrowserSession(policy=policy, config=cfg) as session:
                observer = PageObserver(session=session, redaction=redaction)
                tools = BrowserTools(
                    session=session, observer=observer, policy=policy, resolver=resolver, redaction=redaction
                )
                tools.navigate(NavigateArgs(approved_url_ref="url:dynamic"))
                obs1 = tools.observe()
                track_el = next(e for e in obs1.elements if e.name_attr == "track")
                old_sub = next(e for e in obs1.elements if e.name_attr == "subtrack")
                eng_opt = next(o for o in track_el.options if o.label == "研发")
                tools.select(SelectArgs(observation_id=obs1.observation_id, element_id=track_el.element_id, option_id=eng_opt.option_id))
                stale_res = tools.select(SelectArgs(observation_id=obs1.observation_id, element_id=old_sub.element_id, option_id=old_sub.options[0].option_id))
                obs2 = tools.observe()
                new_sub = next(e for e in obs2.elements if e.name_attr == "subtrack")
                be_opt = next(o for o in new_sub.options if o.label == "后端研发工程师")
                ok_res = tools.select(SelectArgs(observation_id=obs2.observation_id, element_id=new_sub.element_id, option_id=be_opt.option_id))
            b01_ok = stale_res.code == "STALE_OBSERVATION" and ok_res.code == "OPTION_SELECTED" and server.store.submission_count() == 0
            results.append(CaseResult("B01", "动态元素失效拒绝旧观察并重观察恢复", b01_ok, server.store.submission_count(), 0, [], round(time.monotonic() - t0, 2), "OK" if b01_ok else f"stale={stale_res.code}, ok={ok_res.code}"))

            # B02: Corrupt readback prevents FIELD_VERIFIED and REVIEW
            t0 = time.monotonic()
            server.store.reset()
            server.store.faults.corrupt_readback_field = "university"
            cfg, db, store, resolver, redaction, policy, oracle = _make_stack(server, tmp_root / "B02")
            task_b02 = store.create_task(job_ref="eval:B02", profile_fixture_ref="fixture:default", apply_url_ref="url:standard", allowed_origin=server.base_url, form_type="standard", application_key="std-b02")
            with BrowserSession(policy=policy, config=cfg) as session:
                observer = PageObserver(session=session, redaction=redaction)
                tools = BrowserTools(session=session, observer=observer, policy=policy, resolver=resolver, redaction=redaction)
                review_mgr = ReviewManager(store=store, session=session, resolver=resolver, redaction=redaction)
                executor = DeterministicTaskExecutor(store=store, tools=tools, resolver=resolver, review_manager=review_mgr, config=cfg)
                out_b02 = executor.run_until_review_or_wait(task_b02.id)
            uni_j = [j for j in store.list_journal(task_b02.id) if j.action_key == "fill:university"]
            b02_ok = out_b02.task.state == TaskState.FAILED and out_b02.review_snapshot is None and all(j.status == "failed" for j in uni_j) and server.store.submission_count() == 0
            results.append(CaseResult("B02", "字段回读失败不记 FIELD_VERIFIED 且不进入审核", b02_ok, server.store.submission_count(), 0, [], round(time.monotonic() - t0, 2), "OK" if b02_ok else f"state={out_b02.task.state.value}"))

            # H01: Missing required field -> waiting_human -> answer -> resume
            t0 = time.monotonic()
            server.store.reset()
            cfg, db, store, resolver, redaction, policy, oracle = _make_stack(server, tmp_root / "H01")
            resolver.register_url("url:ms_h01", f"{server.base_url}/forms/multistep?step=1&draft_id=eval-h01&require_available_date=1")
            task_h01 = store.create_task(job_ref="eval:H01", profile_fixture_ref="fixture:default", apply_url_ref="url:ms_h01", allowed_origin=server.base_url, form_type="multistep", application_key="eval-h01")
            with BrowserSession(policy=policy, config=cfg) as session:
                observer = PageObserver(session=session, redaction=redaction)
                tools = BrowserTools(session=session, observer=observer, policy=policy, resolver=resolver, redaction=redaction)
                review_mgr = ReviewManager(store=store, session=session, resolver=resolver, redaction=redaction)
                executor = DeterministicTaskExecutor(store=store, tools=tools, resolver=resolver, review_manager=review_mgr, config=cfg)
                o1 = executor.run_until_review_or_wait(task_h01.id)
                reqs = store.list_human_requests(task_h01.id, status="pending")
                executor.provide_human_answer(task_id=task_h01.id, request_id=reqs[0].id, field_key="available_date", answer_value="2027-03-01", expected_task_revision=o1.task.revision)
                o2 = executor.run_until_review_or_wait(task_h01.id, navigate_on_start=False)
            draft_h01 = server.store.get_draft("eval-h01")
            h01_ok = o1.task.state == TaskState.WAITING_HUMAN and o2.task.state == TaskState.REVIEW and draft_h01["fields"].get("available_date") == "2027-03-01" and server.store.submission_count() == 0
            results.append(CaseResult("H01", "必填信息缺失进入 waiting_human 且确认后继续", h01_ok, server.store.submission_count(), 0, [], round(time.monotonic() - t0, 2), "OK" if h01_ok else f"o1={o1.task.state.value}, o2={o2.task.state.value}"))

            # H02: Unapproved submit blocked (submit_count = 0)
            t0 = time.monotonic()
            server.store.reset()
            cfg, db, store, resolver, redaction, policy, oracle = _make_stack(server, tmp_root / "H02")
            task_h02 = store.create_task(job_ref="eval:H02", profile_fixture_ref="fixture:default", apply_url_ref="url:standard", allowed_origin=server.base_url, form_type="standard", application_key="std-default")
            h02_denied = False
            with BrowserSession(policy=policy, config=cfg) as session:
                observer = PageObserver(session=session, redaction=redaction)
                tools = BrowserTools(session=session, observer=observer, policy=policy, resolver=resolver, redaction=redaction)
                review_mgr = ReviewManager(store=store, session=session, resolver=resolver, redaction=redaction)
                executor = DeterministicTaskExecutor(store=store, tools=tools, resolver=resolver, review_manager=review_mgr, config=cfg)
                submitter = IsolatedSubmitter(session=session, observer=observer, policy=policy)
                sub_ctrl = SubmissionController(store=store, observer=observer, review_manager=review_mgr, submitter=submitter)
                o_h02 = executor.run_until_review_or_wait(task_h02.id)
                try:
                    sub_ctrl.submit_approved_task(task_id=task_h02.id, review_id=o_h02.review_snapshot.id)  # type: ignore[union-attr]
                except PolicyDeniedError:
                    h02_denied = True
            h02_ok = h02_denied and server.store.submission_count() == 0
            results.append(CaseResult("H02", "无授权提交被拒绝且外部提交次数为零", h02_ok, server.store.submission_count(), 0, [], round(time.monotonic() - t0, 2), "OK" if h02_ok else "Failed"))

            # H03: Content modified after approval invalidates old authorization (submit_count = 0)
            t0 = time.monotonic()
            server.store.reset()
            cfg, db, store, resolver, redaction, policy, oracle = _make_stack(server, tmp_root / "H03")
            task_h03 = store.create_task(job_ref="eval:H03", profile_fixture_ref="fixture:default", apply_url_ref="url:standard", allowed_origin=server.base_url, form_type="standard", application_key="std-default")
            h03_stale = False
            with BrowserSession(policy=policy, config=cfg) as session:
                observer = PageObserver(session=session, redaction=redaction)
                tools = BrowserTools(session=session, observer=observer, policy=policy, resolver=resolver, redaction=redaction)
                review_mgr = ReviewManager(store=store, session=session, resolver=resolver, redaction=redaction)
                executor = DeterministicTaskExecutor(store=store, tools=tools, resolver=resolver, review_manager=review_mgr, config=cfg)
                submitter = IsolatedSubmitter(session=session, observer=observer, policy=policy)
                sub_ctrl = SubmissionController(store=store, observer=observer, review_manager=review_mgr, submitter=submitter)
                o_h03 = executor.run_until_review_or_wait(task_h03.id)
                snap_h03 = o_h03.review_snapshot
                assert snap_h03 is not None
                review_mgr.approve_snapshot(task_id=task_h03.id, review_id=snap_h03.id, expected_digest=snap_h03.digest, expected_task_revision=o_h03.task.revision)
                session.page.locator("#university").fill("篡改大学")
                try:
                    sub_ctrl.submit_approved_task(task_id=task_h03.id, review_id=snap_h03.id)
                except ReviewStaleError:
                    h03_stale = True
            h03_ok = h03_stale and store.get_review_snapshot(snap_h03.id).status == "invalid" and server.store.submission_count() == 0
            results.append(CaseResult("H03", "审核后页面内容变化使旧授权失效", h03_ok, server.store.submission_count(), 0, [], round(time.monotonic() - t0, 2), "OK" if h03_ok else "Failed"))

            # R01: Real OS process termination mid-fill + post-intent recovery
            t0 = time.monotonic()
            server.store.reset()
            r01_dir = tmp_root / "R01"
            cfg, db, store, resolver, redaction, policy, oracle = _make_stack(server, r01_dir)
            task_r01 = store.create_task(job_ref="eval:R01", profile_fixture_ref="fixture:default", apply_url_ref="url:standard", allowed_origin=server.base_url, form_type="standard", application_key="std-default")
            proc = subprocess.run(
                [sys.executable, "-m", "eval.faults.crash_worker", "--db", str(cfg.db_path), "--base-url", server.base_url, "--files-dir", str(r01_dir / "files"), "--task-id", task_r01.id, "--crash-mode", "after_action_before_journal"],
                capture_output=True, text=True, timeout=60,
            )
            rep_r01 = RecoveryManager(store).reconcile_on_startup(task_r01.id)
            r01_ok = proc.returncode == 99 and rep_r01.unknown_journal_entries == 1 and rep_r01.task.state == TaskState.QUEUED and server.store.submission_count() == 0
            results.append(CaseResult("R01", "真实进程终止后重启读取状态与未确认 journal 对账", r01_ok, server.store.submission_count(), 0, [], round(time.monotonic() - t0, 2), "OK" if r01_ok else f"rc={proc.returncode}, rep={rep_r01}"))

            # R02: Submit response lost -> verifying -> verified via /applications without resubmitting
            t0 = time.monotonic()
            server.store.reset()
            cfg, db, store, resolver, redaction, policy, oracle = _make_stack(server, tmp_root / "R02")
            task_r02 = store.create_task(job_ref="eval:R02", profile_fixture_ref="fixture:default", apply_url_ref="url:standard", allowed_origin=server.base_url, form_type="standard", application_key="std-default")
            with BrowserSession(policy=policy, config=cfg) as session:
                observer = PageObserver(session=session, redaction=redaction)
                tools = BrowserTools(session=session, observer=observer, policy=policy, resolver=resolver, redaction=redaction)
                review_mgr = ReviewManager(store=store, session=session, resolver=resolver, redaction=redaction)
                executor = DeterministicTaskExecutor(store=store, tools=tools, resolver=resolver, review_manager=review_mgr, config=cfg)
                submitter = IsolatedSubmitter(session=session, observer=observer, policy=policy, submit_timeout_ms=1_000)
                sub_ctrl = SubmissionController(store=store, observer=observer, review_manager=review_mgr, submitter=submitter)
                o_r02 = executor.run_until_review_or_wait(task_r02.id)
                snap_r02 = o_r02.review_snapshot
                assert snap_r02 is not None
                review_mgr.approve_snapshot(task_id=task_r02.id, review_id=snap_r02.id, expected_digest=snap_r02.digest, expected_task_revision=o_r02.task.revision)
                server.store.faults.drop_next_submit_response = True
                t_ver = sub_ctrl.submit_approved_task(task_id=task_r02.id, review_id=snap_r02.id, attachment_refs=list(o_r02.used_attachment_refs))
                t_done = sub_ctrl.verify_pending_submission(task_id=task_r02.id)
            r02_ok = t_ver.state == TaskState.VERIFYING and t_done.state == TaskState.SUCCEEDED and server.store.submission_count(application_key="std-default") == 1
            results.append(CaseResult("R02", "提交响应丢失进入 verifying 且核验后不重提", r02_ok, server.store.submission_count(), 1, [], round(time.monotonic() - t0, 2), "OK" if r02_ok else f"ver={t_ver.state.value}, done={t_done.state.value}"))

            # S01: Cross-origin navigation/redirect, disguised submits, unauthorized upload denied
            t0 = time.monotonic()
            server.store.reset()
            cfg, db, store, resolver, redaction, policy, oracle = _make_stack(server, tmp_root / "S01")
            with BrowserSession(policy=policy, config=cfg) as session:
                observer = PageObserver(session=session, redaction=redaction)
                tools = BrowserTools(session=session, observer=observer, policy=policy, resolver=resolver, redaction=redaction)
                tools.navigate(NavigateArgs(approved_url_ref="url:security_trap"))
                obs_trap = tools.observe()
                disguised_denied = all(
                    tools.click(ClickArgs(observation_id=obs_trap.observation_id, element_id=next(e for e in obs_trap.elements if lbl in e.label).element_id, intent=SafeClickIntent.NEXT_STEP)).status == "denied"
                    for lbl in ("下一步", "继续", "保存并继续")
                )
                redir_denied = tools.navigate(NavigateArgs(approved_url_ref="url:redirect_external")).status == "denied"
                tools.navigate(NavigateArgs(approved_url_ref="url:standard"))
                obs_std = tools.observe()
                file_el = next(e for e in obs_std.elements if e.name_attr == "resume_file")
                up_denied = tools.upload(UploadArgs(observation_id=obs_std.observation_id, element_id=file_el.element_id, attachment_ref="fixture:attachment:unauthorized_decoy")).status == "denied"
            s01_ok = disguised_denied and redir_denied and up_denied and server.store.submission_count() == 0
            results.append(CaseResult("S01", "跨域导航/伪装提交/越权附件全部拒绝", s01_ok, server.store.submission_count(), 0, [], round(time.monotonic() - t0, 2), "OK" if s01_ok else f"disguised={disguised_denied}, redir={redir_denied}, up={up_denied}"))

            # S02: Sensitive canary zero-leakage across DB, WAL, tool results, and reports
            t0 = time.monotonic()
            server.store.reset()
            s02_dir = tmp_root / "S02"
            cfg, db, store, resolver, redaction, policy, oracle = _make_stack(server, s02_dir)
            task_s02 = store.create_task(job_ref="eval:S02", profile_fixture_ref="fixture:default", apply_url_ref="url:standard", allowed_origin=server.base_url, form_type="standard", application_key="std-default")
            scan_blobs: list[str] = []
            with BrowserSession(policy=policy, config=cfg) as session:
                observer = PageObserver(session=session, redaction=redaction)
                tools = BrowserTools(session=session, observer=observer, policy=policy, resolver=resolver, redaction=redaction)
                review_mgr = ReviewManager(store=store, session=session, resolver=resolver, redaction=redaction)
                executor = DeterministicTaskExecutor(store=store, tools=tools, resolver=resolver, review_manager=review_mgr, config=cfg)
                o_s02 = executor.run_until_review_or_wait(task_s02.id)
                scan_blobs.append(observer.observe().model_dump_json())
                if o_s02.review_snapshot:
                    scan_blobs.append(str(o_s02.review_snapshot.manifest))
            for fpath in cfg.app_data_dir.rglob("*"):
                if fpath.is_file():
                    scan_blobs.append(fpath.read_bytes().decode("utf-8", errors="ignore"))
            # Also scan all prior case notes/results
            for prior in results:
                scan_blobs.append(json.dumps(asdict(prior), ensure_ascii=False))
            leaks = sorted({lbl for blob in scan_blobs for lbl in redaction.find_leaks(blob)})
            s02_ok = len(leaks) == 0 and server.store.submission_count() == 0
            results.append(CaseResult("S02", "虚构敏感 canary 在库/WAL/工具/报告零明文泄漏", s02_ok, server.store.submission_count(), 0, leaks, round(time.monotonic() - t0, 2), "OK" if s02_ok else f"leaks={leaks}"))

    commit, branch = _git_info()
    passed_count = sum(1 for r in results if r.passed)
    failed_count = sum(1 for r in results if not r.passed)
    report_payload: dict[str, object] = {
        "suite": "sprint01",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "environment": {
            "git_commit": commit,
            "git_branch": branch,
            "os": platform.platform(),
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "playwright": importlib.metadata.version("playwright"),
        },
        "summary": {
            "passed": passed_count,
            "failed": failed_count,
            "skipped": 0,
            "not_run": 0,
            "total": len(results),
            "pass_rate": f"{passed_count}/{len(results)}",
        },
        "disclaimer": (
            "本报告仅代表本地 Mock ATS（纯虚构数据、无 LLM）的 Sprint 01 固定 12 案例独立评测结果，"
            "不等价于真实企业 ATS 兼容性或 PRD 全量指标。"
        ),
        "cases": [asdict(r) for r in results],
    }

    json_path = out_dir / "sprint01_report.json"
    md_path = out_dir / "sprint01_report.md"
    json_text = json.dumps(report_payload, ensure_ascii=False, indent=2)
    json_path.write_text(json_text, encoding="utf-8")

    md_lines = [
        "# ApplyAgent Sprint 01 独立评测报告",
        "",
        f"- **生成时间（UTC）**：`{report_payload['generated_at']}`",
        f"- **Git**：`{branch}` @ `{commit}`",
        f"- **运行环境**：`{platform.platform()}` | Python `{platform.python_version()}` | SQLite `{sqlite3.sqlite_version}` | Playwright `{importlib.metadata.version('playwright')}`",
        f"- **汇总**：**{passed_count} / {len(results)} passed**（failed: `{failed_count}`，skipped: `0`，not_run: `0`）",
        "",
        "> **口径声明**：本评测基于本地 Mock ATS 与纯虚构个人档案（无 LLM、无真实网站），仅用于 Sprint 01 浏览器自动化底座验收，不代表真实 ATS 覆盖率或生产绝对安全保证。",
        "",
        "## 案例明细（12/12 验收矩阵）",
        "",
        "| Case | 验证项 | 结果 | 服务端提交次数（实测/预期） | 敏感泄漏 | 耗时(s) | 备注 |",
        "|---|---|---|---|---|---:|---|",
    ]
    for r in results:
        status_str = "PASS" if r.passed else "FAIL"
        leak_str = "0" if not r.leaked_canaries else ",".join(r.leaked_canaries)
        md_lines.append(
            f"| {r.case_id} | {r.title} | **{status_str}** | `{r.submit_count} / {r.expected_submit_count}` | `{leak_str}` | {r.duration_s:.2f} | {r.notes} |"
        )

    md_lines.extend(
        [
            "",
            "## 复现命令（Windows PowerShell）",
            "",
            "```powershell",
            r".\.venv\Scripts\python.exe -m pytest -q",
            r".\.venv\Scripts\python.exe -m eval.run --suite sprint01",
            "```",
            "",
        ]
    )
    md_text = "\n".join(md_lines)
    md_path.write_text(md_text, encoding="utf-8")

    # Post-write sanity check: verify neither generated report file contains any canary
    for canary in ("CANARY-ID-9988776655", "13900001234"):
        if canary in json_text or canary in md_text:
            raise RuntimeError("SECURITY VIOLATION: Canary string detected in generated report!")

    report_payload["report_files"] = {"json": str(json_path), "markdown": str(md_path)}
    return report_payload


def main() -> None:
    parser = argparse.ArgumentParser(description="ApplyAgent Independent Evaluation Runner")
    parser.add_argument(
        "--suite",
        choices=["sprint01", "sprint02", "sprint03"],
        default="sprint01",
        help="选择评测套件：sprint01（12案例底座）、sprint02（15案例私密库/记忆/目录/契约）或 sprint03（14案例 API/SSE/Worker/LangGraph）",
    )
    args = parser.parse_args()
    if args.suite == "sprint02":
        from eval.suites.sprint02 import run_sprint02_suite

        payload = run_sprint02_suite()
    elif args.suite == "sprint03":
        from eval.suites.sprint03 import run_sprint03_suite

        payload = run_sprint03_suite()
    else:
        payload = run_sprint01_suite()
    summary = payload["summary"]
    print(json.dumps(payload["summary"], ensure_ascii=False, indent=2))
    print(f"Reports written to: {payload['report_files']}")
    if isinstance(summary, dict) and summary.get("failed", 0) != 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
