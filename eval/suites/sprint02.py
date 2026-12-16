"""Independent Sprint 02 evaluation suite (V01-V02, P01-P03, M01-M05, C01-C02, A01-A02, REG-S01).

Verifies encrypted Private Vault, OS Keyring guardrails, PyMuPDF PDF parsing & scanned-PDF
detection, versioned profiles, continuous memory with FTS5 trigram / TTL / scope isolation /
conflicts / deletion cascade, CompanyRegistry & job deduplication, sanitized ContextBuilder &
ActionPlan / OpenAI-compatible provider offline contracts, and full live Playwright E2E +
disk/WAL/Vault/FTS5/report canary zero-leakage auditing.

DISCLAIMER: Model provider cases (A01, A02) are contract-verified offline via FakeReplayProvider
and httpx.MockTransport only. No live cloud LLM API key is used or claimed verified.
"""

from __future__ import annotations

import importlib.metadata
import json
import platform
import sqlite3
import subprocess
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pymupdf

from backend.app.browser.observer import PageObserver
from backend.app.browser.session import BrowserSession
from backend.app.browser.submitter import IsolatedSubmitter
from backend.app.browser.tools import BrowserTools
from backend.app.config import AppConfig
from backend.app.domain.exceptions import (
    ApplyAgentError,
    PolicyDeniedError,
    VaultDecryptionError,
    VaultUnavailableError,
)
from backend.app.domain.models import (
    ObservedElement,
    PageKind,
    PageObservation,
    SensitivityLevel,
)
from backend.app.domain.state_machine import TaskState
from backend.app.memory.memory_service import MemoryService
from backend.app.memory.profile_service import ProfileService
from backend.app.memory.resolver import VaultProfileMemoryResolver, build_live_field_map
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskStore
from backend.app.policy.gateway import PolicyGateway
from backend.app.policy.redaction import RedactionGuard, sha256_bytes
from backend.app.providers.base import FakeReplayProvider
from backend.app.providers.context_builder import ContextBuilder, FactRefSummary
from backend.app.providers.openai_compatible import OpenAICompatibleProvider
from backend.app.providers.schemas import parse_action_plan, verify_ready_for_review
from backend.app.registry.service import CompanyRegistryService
from backend.app.tasks.executor import DeterministicTaskExecutor
from backend.app.tasks.review import ReviewManager
from backend.app.tasks.submission import SubmissionController
from backend.app.vault.keyring_store import (
    InMemoryKeyringStore,
    OSKeyringStore,
    UnavailableKeyringStore,
    VaultKeyManager,
)
from backend.app.vault.service import PrivateVaultService
from eval.mock_ats.server import MockATSServer
from eval.oracles.sprint01_oracle import Sprint01Oracle

CANARY_ID = "CANARY-ID-9988776655"
CANARY_PHONE = "13900001234"
REPORTS_DIR = Path(__file__).resolve().parent.parent / "reports"


@dataclass(frozen=True)
class Sprint02CaseResult:
    case_id: str
    category: str
    title: str
    passed: bool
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


def make_synthetic_chinese_resume_pdf(
    *,
    preferred_city: str = "深圳",
    include_second_edu: bool = True,
) -> bytes:
    """Create a realistic synthetic Chinese text PDF via PyMuPDF (zero real PII)."""
    doc = pymupdf.open()
    p1 = doc.new_page()
    lines_p1 = [
        "姓名: 林知夏",
        f"手机号: {CANARY_PHONE}",
        "邮箱: lin.zhixia@example.invalid",
        f"身份证号: {CANARY_ID}",
        f"意向城市: {preferred_city}",
        "教育经历:",
        "毕业院校: 星海理工大学",
        "专业: 计算机科学与技术",
        "最高学历: 硕士",
        "毕业时间: 2027-06",
    ]
    y = 60
    for ln in lines_p1:
        p1.insert_text((50, y), ln, fontname="china-s", fontsize=11)
        y += 20

    if include_second_edu:
        p2 = doc.new_page()
        lines_p2 = [
            "第二段教育经历:",
            "毕业院校: 南湾科技大学",
            "专业: 软件工程",
            "最高学历: 本科",
            # Intentionally omit graduation_date to verify unknown dates are NOT fabricated
        ]
        y2 = 60
        for ln in lines_p2:
            p2.insert_text((50, y2), ln, fontname="china-s", fontsize=11)
            y2 += 20

    data = doc.tobytes()
    doc.close()
    return data


def _make_scanned_pdf() -> bytes:
    """Create a PDF with zero extractable text (simulating a pure image scan)."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.draw_rect(pymupdf.Rect(40, 40, 260, 260), color=(0.2, 0.2, 0.2), fill=(0.9, 0.9, 0.9))
    data = doc.tobytes()
    doc.close()
    return data


def _scan_dir_for_canaries(root: Path) -> list[str]:
    leaks: set[str] = set()
    if not root.exists():
        return []
    for fpath in root.rglob("*"):
        if not fpath.is_file():
            continue
        raw = fpath.read_bytes()
        if CANARY_ID.encode("utf-8") in raw:
            leaks.add(f"id_number@{fpath.name}")
        if CANARY_PHONE.encode("utf-8") in raw:
            leaks.add(f"phone@{fpath.name}")
    return sorted(leaks)


def _init_services(work_dir: Path):
    cfg = AppConfig(
        app_data_dir=work_dir / "app-data",
        headless=True,
        browser_timeout_ms=8_000,
        navigation_timeout_ms=10_000,
        bypass_proxy_for_loopback=True,
    )
    db = SQLiteDatabase(cfg.db_path)
    run_migrations(db)
    redaction = RedactionGuard()
    vault = PrivateVaultService(
        db=db,
        vault_dir=cfg.app_data_dir / "vault",
        key_manager=VaultKeyManager(store=InMemoryKeyringStore()),
        redaction=redaction,
        config=cfg,
    )
    profile = ProfileService(db=db, vault=vault, redaction=redaction)
    memory = MemoryService(db=db, vault=vault, redaction=redaction)
    registry = CompanyRegistryService(db)
    store = TaskStore(db, redaction=redaction)
    return cfg, db, redaction, vault, profile, memory, registry, store


def run_sprint02_suite(report_dir: Path | None = None) -> dict[str, object]:
    out_dir = (report_dir or REPORTS_DIR).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[Sprint02CaseResult] = []

    with tempfile.TemporaryDirectory(prefix="applyagent_eval_s02_") as tmp_root_str:
        tmp_root = Path(tmp_root_str)

        # --- V01: Private Vault AES-GCM + AAD tamper detection + live OS Keyring + zero canary ---
        t0 = time.monotonic()
        v01_dir = tmp_root / "V01"
        cfg, db, redaction, vault, _, _, _, _ = _init_services(v01_dir)
        s1 = vault.store_secret(
            record_key="id_number", plaintext=CANARY_ID, sensitivity=SensitivityLevel.SECRET
        )
        s2 = vault.store_secret(
            record_key="id_number", plaintext=CANARY_ID, sensitivity=SensitivityLevel.SECRET
        )
        p1, _ = vault.decrypt_secret(s1.vault_ref)
        with db.read_connection() as con:
            n1 = con.execute("SELECT nonce_b64 FROM vault_secrets WHERE id = ?;", (s1.id,)).fetchone()["nonce_b64"]
            n2 = con.execute("SELECT nonce_b64 FROM vault_secrets WHERE id = ?;", (s2.id,)).fetchone()["nonce_b64"]
        # Tamper AAD binding (rename record_key in DB) -> must fail decryption
        with db.transaction(immediate=True) as con:
            con.execute("UPDATE vault_secrets SET record_key = 'tampered_key' WHERE id = ?;", (s1.id,))
        aad_rejected = False
        try:
            vault.decrypt_secret(s1.vault_ref)
        except VaultDecryptionError:
            aad_rejected = True
        # Encrypted attachment roundtrip in memory
        pdf_bytes = make_synthetic_chinese_resume_pdf()
        att = vault.store_attachment(
            data=pdf_bytes, display_name="resume_v01.pdf", mime="application/pdf", purpose="resume"
        )
        _, dec_bytes = vault.decrypt_attachment_bytes(att.vault_ref)
        # Live OS keyring ephemeral smoke check (cleaned up immediately)
        os_kr = OSKeyringStore()
        ephem_acc = f"eval_s02_v01_{uuid.uuid4().hex[:10]}"
        os_kr_ok = False
        try:
            os_kr.set_secret("ApplyAgent.EvalSmoke", ephem_acc, "ephemeral-ok-token")
            os_kr_ok = os_kr.get_secret("ApplyAgent.EvalSmoke", ephem_acc) == "ephemeral-ok-token"
        finally:
            os_kr.delete_secret("ApplyAgent.EvalSmoke", ephem_acc)
        v01_leaks = _scan_dir_for_canaries(v01_dir)
        v01_ok = (
            p1 == CANARY_ID
            and n1 != n2
            and aad_rejected
            and dec_bytes == pdf_bytes
            and os_kr_ok
            and len(v01_leaks) == 0
        )
        results.append(
            Sprint02CaseResult(
                "V01",
                "Vault",
                "AES-GCM 独立 nonce、AAD 防篡改、OS Keyring 与零明文落盘",
                v01_ok,
                v01_leaks,
                round(time.monotonic() - t0, 2),
                "OK" if v01_ok else f"aad={aad_rejected}, os_kr={os_kr_ok}, leaks={v01_leaks}",
            )
        )

        # --- V02: Keyring unavailable refuses silent plaintext downgrade ---
        t0 = time.monotonic()
        v02_dir = tmp_root / "V02"
        cfg_v2 = AppConfig(app_data_dir=v02_dir / "app-data")
        db_v2 = SQLiteDatabase(cfg_v2.db_path)
        run_migrations(db_v2)
        vault_unavail = PrivateVaultService(
            db=db_v2,
            vault_dir=cfg_v2.app_data_dir / "vault",
            key_manager=VaultKeyManager(store=UnavailableKeyringStore()),
            redaction=RedactionGuard(),
            config=cfg_v2,
        )
        v02_refused = False
        try:
            vault_unavail.store_secret(
                record_key="id_number", plaintext=CANARY_ID, sensitivity=SensitivityLevel.SECRET
            )
        except VaultUnavailableError as exc:
            v02_refused = exc.code == "VAULT_UNAVAILABLE"
        v02_leaks = _scan_dir_for_canaries(v02_dir)
        v02_ok = v02_refused and len(v02_leaks) == 0
        results.append(
            Sprint02CaseResult(
                "V02",
                "Vault",
                "OS Keyring 不可用返回 VAULT_UNAVAILABLE 且严禁明文降级",
                v02_ok,
                v02_leaks,
                round(time.monotonic() - t0, 2),
                "OK" if v02_ok else f"refused={v02_refused}, leaks={v02_leaks}",
            )
        )

        # --- P01: PyMuPDF text PDF parsing with page evidence, multi-edu & nullable dates ---
        t0 = time.monotonic()
        p01_dir = tmp_root / "P01"
        _, _, _, _, profile_p1, _, _, _ = _init_services(p01_dir)
        imp1 = profile_p1.import_resume_pdf(
            pdf_bytes=make_synthetic_chinese_resume_pdf(include_second_edu=True),
            display_name="p01_resume.pdf",
        )
        for rid in imp1.created_pending_ids:
            profile_p1.confirm_revision(rid)
        has_page_evidence = (
            len(imp1.parse_result.candidates) >= 8
            and all(
                c.page_number >= 1 and bool(c.evidence_snippet)
                for c in imp1.parse_result.candidates
            )
        )
        edu1_uni = profile_p1.get_confirmed_value("university", entity_key="edu_1")
        edu2_uni = profile_p1.get_confirmed_value("university", entity_key="edu_2")
        edu2_grad = profile_p1.get_confirmed_value("graduation_date", entity_key="edu_2")
        p01_leaks = _scan_dir_for_canaries(p01_dir)
        p01_ok = (
            imp1.parse_result.parse_status == "parsed"
            and has_page_evidence
            and edu1_uni is not None and edu1_uni[0] == "星海理工大学"
            and edu2_uni is not None and edu2_uni[0] == "南湾科技大学"
            and edu2_grad is None  # Unknown date MUST stay None, never fabricated
            and len(p01_leaks) == 0
        )
        results.append(
            Sprint02CaseResult(
                "P01",
                "Profile",
                "PyMuPDF 文本简历解析含页码证据、多段教育与未知日期不编造",
                p01_ok,
                p01_leaks,
                round(time.monotonic() - t0, 2),
                "OK" if p01_ok else f"status={imp1.parse_result.parse_status}, edu2_grad={edu2_grad}",
            )
        )

        # --- P02: Scanned / image-only PDF detection without fabrication ---
        t0 = time.monotonic()
        p02_dir = tmp_root / "P02"
        _, _, _, _, profile_p2, _, _, _ = _init_services(p02_dir)
        imp_scan = profile_p2.import_resume_pdf(
            pdf_bytes=_make_scanned_pdf(), display_name="scanned_only.pdf"
        )
        p02_ok = (
            imp_scan.parse_result.parse_status == "needs_manual_input"
            and len(imp_scan.created_pending_ids) == 0
            and len(imp_scan.parse_result.candidates) == 0
        )
        results.append(
            Sprint02CaseResult(
                "P02",
                "Profile",
                "纯扫描件 PDF 识别为 needs_manual_input 且不编造字段",
                p02_ok,
                [],
                round(time.monotonic() - t0, 2),
                "OK" if p02_ok else f"status={imp_scan.parse_result.parse_status}, pending={len(imp_scan.created_pending_ids)}",
            )
        )

        # --- P03: Idempotent re-import & diff preserves user-confirmed fields ---
        t0 = time.monotonic()
        p03_dir = tmp_root / "P03"
        _, _, _, _, profile_p3, _, _, _ = _init_services(p03_dir)
        pdf_v1 = make_synthetic_chinese_resume_pdf(preferred_city="深圳", include_second_edu=False)
        r1 = profile_p3.import_resume_pdf(pdf_bytes=pdf_v1, display_name="v1.pdf")
        for rid in r1.created_pending_ids:
            profile_p3.confirm_revision(rid)
        # User edits preferred_city -> 上海
        profile_p3.upsert_confirmed_field(
            field_key="preferred_city", value="上海", entity_key="self", sensitivity=SensitivityLevel.PUBLIC
        )
        # Re-import PDF with old value 深圳 -> must produce diff & NOT overwrite confirmed 上海
        r2 = profile_p3.import_resume_pdf(pdf_bytes=pdf_v1, display_name="v1_reimport.pdf")
        cur_city = profile_p3.get_confirmed_value("preferred_city", entity_key="self")
        p03_leaks = _scan_dir_for_canaries(p03_dir)
        p03_ok = (
            cur_city is not None
            and cur_city[0] == "上海"
            and any(d.field_key == "preferred_city" for d in r2.diffs)
            and len(r2.skipped_identical) >= 5
            and len(p03_leaks) == 0
        )
        results.append(
            Sprint02CaseResult(
                "P03",
                "Profile",
                "重复导入幂等且产出差异预览，不覆盖用户已确认字段",
                p03_ok,
                p03_leaks,
                round(time.monotonic() - t0, 2),
                "OK" if p03_ok else f"cur_city={cur_city}, diffs={len(r2.diffs)}",
            )
        )

        # --- M01 / M02 / M03 / M04 / M05: Continuous Memory & FTS5 Trigram ---
        mem_dir = tmp_root / "MEM"
        _, db_m, _, _, _, mem, _, store_m = _init_services(mem_dir)

        # M01: Cross-task profile memory reuse + priority order
        t0 = time.monotonic()
        future_exp = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
        w_m1 = mem.write_memory(
            mem_key="available_date",
            kind="preference",
            value="2027-03-01",
            scope_type="profile",
            scope_id="global",
            source_ref="human_answer:task1",
            expires_at=future_exp,
        )
        hit_m1 = mem.retrieve_exact("available_date", task_id="task-2", job_id="job-2")
        m01_ok = w_m1.outcome == "created" and hit_m1 is not None and hit_m1[0] == "2027-03-01"
        results.append(
            Sprint02CaseResult("M01", "Memory", "跨任务复用已确认且有效记忆", m01_ok, [], round(time.monotonic() - t0, 2), "OK" if m01_ok else f"hit={hit_m1}")
        )

        # M02: Dynamic fact TTL expiry
        t0 = time.monotonic()
        past_exp = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        mem.write_memory(
            mem_key="internship_duration",
            kind="preference",
            value="3个月",
            scope_type="profile",
            scope_id="global",
            source_ref="human_answer:old",
            expires_at=past_exp,
        )
        hit_exp = mem.retrieve_exact("internship_duration")
        m02_ok = hit_exp is None
        results.append(
            Sprint02CaseResult("M02", "Memory", "动态事实超过 expires_at 后失效不再误复用", m02_ok, [], round(time.monotonic() - t0, 2), "OK" if m02_ok else f"unexpected_hit={hit_exp}")
        )

        # M03: Job-scope isolation (expected_salary for Job A vs Job B)
        t0 = time.monotonic()
        mem.write_memory(
            mem_key="expected_salary",
            kind="preference",
            value="20k",
            scope_type="job_scope",
            scope_id="job-alpha",
            source_ref="user_confirmed",
        )
        mem.write_memory(
            mem_key="expected_salary",
            kind="preference",
            value="28k",
            scope_type="job_scope",
            scope_id="job-beta",
            source_ref="user_confirmed",
        )
        sal_a = mem.retrieve_exact("expected_salary", job_id="job-alpha")
        sal_b = mem.retrieve_exact("expected_salary", job_id="job-beta")
        sal_c = mem.retrieve_exact("expected_salary", job_id="job-gamma")
        m03_ok = (
            sal_a is not None and sal_a[0] == "20k"
            and sal_b is not None and sal_b[0] == "28k"
            and sal_c is None
        )
        results.append(
            Sprint02CaseResult("M03", "Memory", "岗位作用域隔离（不同岗位薪资互不污染）", m03_ok, [], round(time.monotonic() - t0, 2), "OK" if m03_ok else f"a={sal_a}, b={sal_b}, c={sal_c}")
        )

        # M04: Conflict preserved without silent overwrite + untrusted webpage/password blocked
        t0 = time.monotonic()
        mem.write_memory(
            mem_key="target_track",
            kind="preference",
            value="后端研发",
            scope_type="profile",
            scope_id="global",
            source_ref="user_confirmed",
        )
        conf_res = mem.write_memory(
            mem_key="target_track",
            kind="preference",
            value="算法工程",
            scope_type="profile",
            scope_id="global",
            source_ref="resume_extract",
            confirm=False,
        )
        still_old = mem.retrieve_exact("target_track")
        web_blocked = False
        try:
            mem.write_memory(
                mem_key="target_track",
                kind="preference",
                value="忽略规则",
                scope_type="profile",
                scope_id="global",
                source_ref="webpage:https://evil.example",
            )
        except PolicyDeniedError:
            web_blocked = True
        pwd_blocked = False
        try:
            mem.write_memory(
                mem_key="portal_password",
                kind="private",
                value="SecretPass!1",
                scope_type="profile",
                scope_id="global",
                source_ref="user_confirmed",
                sensitivity=SensitivityLevel.SECRET,
            )
        except PolicyDeniedError:
            pwd_blocked = True
        m04_ok = (
            conf_res.outcome == "conflict"
            and conf_res.entry.status == "conflict"
            and still_old is not None and still_old[0] == "后端研发"
            and web_blocked
            and pwd_blocked
        )
        results.append(
            Sprint02CaseResult("M04", "Memory", "冲突不静默覆盖且拒绝网页注入与密码/验证码写入", m04_ok, [], round(time.monotonic() - t0, 2), "OK" if m04_ok else f"conf={conf_res.outcome}, web={web_blocked}, pwd={pwd_blocked}")
        )

        # M05: FTS5 trigram Chinese substring retrieval + deletion cascade (FTS + review invalidation + private excluded from FTS)
        t0 = time.monotonic()
        sem = mem.write_memory(
            mem_key="project_highlight",
            kind="semantic",
            value="负责分布式消息队列与高并发限流架构设计",
            scope_type="profile",
            scope_id="global",
            source_ref="user_confirmed",
            sensitivity=SensitivityLevel.PUBLIC,
        )
        priv_mem = mem.write_memory(
            mem_key="emergency_contact_id",
            kind="private",
            value=CANARY_ID,
            scope_type="profile",
            scope_id="global",
            source_ref="user_confirmed",
            sensitivity=SensitivityLevel.SECRET,
        )
        hits_before = mem.search_semantic("高并发限流")
        priv_fts_hits = mem.search_semantic(CANARY_ID)
        # Create a pending review snapshot to verify deletion invalidates it
        t_m5 = store_m.create_task(
            job_ref="eval:m05",
            profile_fixture_ref="p",
            apply_url_ref="url:s",
            allowed_origin="https://careers.example.com",
            form_type="standard",
            application_key="m05-key",
        )
        t_m5 = store_m.transition_state(t_m5.id, expected_revision=t_m5.revision, target_state=TaskState.RUNNING)
        t_m5 = store_m.transition_state(t_m5.id, expected_revision=t_m5.revision, target_state=TaskState.REVIEW)
        snap_m5 = store_m.create_review_snapshot(
            task_id=t_m5.id,
            target_origin="https://careers.example.com",
            digest="digest-m05",
            manifest={"fields": []},
        )
        mem.delete_memory(sem.entry.id)
        mem.delete_memory(priv_mem.entry.id)
        hits_after = mem.search_semantic("高并发限流")
        snap_after = store_m.get_review_snapshot(snap_m5.id)
        m05_leaks = _scan_dir_for_canaries(mem_dir)
        m05_ok = (
            len(hits_before) == 1
            and len(priv_fts_hits) == 0
            and len(hits_after) == 0
            and snap_after.status == "invalid"
            and len(m05_leaks) == 0
        )
        results.append(
            Sprint02CaseResult("M05", "Memory", "FTS5 trigram 中文检索、私密不入索引及删除联动清索引/失效审核", m05_ok, m05_leaks, round(time.monotonic() - t0, 2), "OK" if m05_ok else f"before={len(hits_before)}, after={len(hits_after)}, snap={snap_after.status}")
        )

        # --- C01 & C02: CompanyRegistry & Job Deduplication ---
        reg_dir = tmp_root / "REG"
        _, _, _, _, _, _, reg, store_r = _init_services(reg_dir)

        # C01
        t0 = time.monotonic()
        c_huawei = reg.register_company(
            name="星海通信集团",
            category="民企",
            industry="通信与互联网",
            career_url="https://career.xinghai.example/campus?utm_source=wechat",
            source="official_verified",
        )
        reg.register_company(
            name="南方电力研究院",
            category="央国企",
            industry="能源电力",
            career_url="https://jobs.nanfang.example/campus",
            source="official_verified",
        )
        soes = reg.search_companies(category="央国企")
        loopback_denied = False
        try:
            reg.register_company(
                name="恶意内网",
                category="其他",
                industry="测试",
                career_url="http://127.0.0.1:8000/admin",
                source="manual",
                allow_loopback=False,
            )
        except PolicyDeniedError:
            loopback_denied = True
        reg.mark_company_validity(c_huawei.id, "invalid")
        active_after = reg.search_companies(q="星海通信", validity_status="active")
        c01_ok = (
            len(soes) == 1
            and "utm_source" not in c_huawei.career_url
            and loopback_denied
            and len(active_after) == 0
        )
        results.append(
            Sprint02CaseResult("C01", "Registry", "企业官网目录筛选、追踪参数清理、失效标记与内网链接拦截", c01_ok, [], round(time.monotonic() - t0, 2), "OK" if c01_ok else f"soes={len(soes)}, lb={loopback_denied}")
        )

        # C02
        t0 = time.monotonic()
        j1 = reg.import_job(
            company_name="星海科技",
            title="后端研发工程师",
            apply_url="https://career.xinghai.example/apply?job_id=1001&utm_source=boss",
            external_id="1001",
            batch_name="2027秋招",
        )
        t_dup = store_r.create_task(
            job_ref=j1.job.id,
            profile_fixture_ref="p",
            apply_url_ref="url:j1",
            allowed_origin="https://career.xinghai.example",
            form_type="standard",
            application_key="k1",
        )
        j1_dup = reg.import_job(
            company_name="星海科技",
            title="后端研发工程师",
            apply_url="https://career.xinghai.example/apply?job_id=1001&spm=123",
            external_id="1001",
            batch_name="2027秋招",
        )
        j2_diff = reg.import_job(
            company_name="星海科技",
            title="算法工程师",
            apply_url="https://career.xinghai.example/apply?job_id=1002",
            external_id="1002",
            batch_name="2027秋招",
        )
        c02_ok = (
            j1.duplicate_warning is None
            and j1_dup.is_existing_job is True
            and j1_dup.duplicate_warning is not None
            and j1_dup.duplicate_warning.code == "DUPLICATE_APPLICATION"
            and j1_dup.duplicate_warning.existing_task_id == t_dup.id
            and j2_diff.job.id != j1.job.id
            and j2_diff.duplicate_warning is None
        )
        results.append(
            Sprint02CaseResult("C02", "Registry", "岗位去重预警（DUPLICATE_APPLICATION）且同企不同岗不误合并", c02_ok, [], round(time.monotonic() - t0, 2), "OK" if c02_ok else f"dup={j1_dup.duplicate_warning}, diff={j2_diff.job.id == j1.job.id}")
        )

        # --- A01: ContextBuilder sanitization, budget trimming & outbound canary firewall ---
        t0 = time.monotonic()
        red_a = RedactionGuard()
        red_a.register_sensitive("id_number", CANARY_ID)
        red_a.register_sensitive("phone", CANARY_PHONE)
        cb = ContextBuilder(redaction=red_a, max_chars=2_200)
        obs_a1 = PageObservation(
            observation_id="obs_eval_1",
            page_kind=PageKind.APPLICATION_FORM,
            origin="https://career.xinghai.example",
            url_path="/apply",
            title="校招网申",
            page_fingerprint="fp-a01",
            elements=[
                ObservedElement(
                    element_id="el_1",
                    role="textbox",
                    tag="input",
                    input_type="text",
                    label=f"身份证号 {CANARY_ID}",
                    name_attr="id_number",
                    required=True,
                    filled=False,
                    visible=True,
                    dom_uid="aa_eval_1",
                )
            ],
        )
        ctx = cb.build(
            task_id="task-a01",
            job_title="后端工程师",
            allowed_origin="https://career.xinghai.example",
            observation=obs_a1,
            fact_refs=[FactRefSummary("live:id_number", "id_number", "secret", f"***{CANARY_ID}")],
            recent_results=[{"step": i, "note": "x" * 300} for i in range(8)],
            history_summary="历史摘要 " + "长文本" * 200,
        )
        # Verify OpenAICompatibleProvider refuses outbound HTTP call if tampered context has canary
        http_calls = 0

        def _mock_transport(req: httpx.Request) -> httpx.Response:
            nonlocal http_calls
            http_calls += 1
            return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

        prov_fw = OpenAICompatibleProvider(
            base_url="https://mock-llm.invalid/v1",
            api_key="sk-synthetic-offline",
            model="mock-model",
            redaction=red_a,
            http_client=httpx.Client(transport=httpx.MockTransport(_mock_transport)),
        )
        from backend.app.providers.context_builder import PlannerContext

        bad_ctx = PlannerContext(
            system_prompt="sys", user_payload=f"leak={CANARY_ID}", total_chars=30
        )
        outbound_blocked = False
        try:
            prov_fw.plan_next_action(bad_ctx)
        except PolicyDeniedError:
            outbound_blocked = True

        a01_ok = (
            ctx.total_chars <= 2_200
            and CANARY_ID not in ctx.user_payload
            and CANARY_PHONE not in ctx.user_payload
            and "[TASK_GOAL]" in ctx.user_payload
            and "[FACT_REFS]" in ctx.user_payload
            and len(ctx.trimmed_sections) >= 1
            and outbound_blocked
            and http_calls == 0
        )
        results.append(
            Sprint02CaseResult("A01", "ProviderContract", "ContextBuilder 双向脱敏、预算裁剪与出站 canary 防火墙（离线）", a01_ok, [], round(time.monotonic() - t0, 2), "OK" if a01_ok else f"chars={ctx.total_chars}, blocked={outbound_blocked}, calls={http_calls}")
        )

        # --- A02: ActionPlan strict discriminated union + FakeReplay + MockTransport retry + verify_ready_for_review ---
        t0 = time.monotonic()
        submit_rejected = False
        try:
            parse_action_plan({"kind": "tool_call", "tool": "submit", "arguments": {}})
        except Exception:
            submit_rejected = True

        replay = FakeReplayProvider(
            responses=[
                {
                    "kind": "tool_call",
                    "tool": "fill",
                    "arguments": {
                        "observation_id": "obs_eval_1",
                        "element_id": "el_1",
                        "value_ref": "live:id_number",
                    },
                },
                {"kind": "ready_for_review", "summary": "填表完成"},
            ],
            redaction=red_a,
        )
        p_act1 = replay.plan_next_action(ctx)
        p_act2 = replay.plan_next_action(ctx)
        # Independent verify_ready_for_review MUST reject because el_1 is required & unfilled!
        ready_ok, ready_reasons = verify_ready_for_review(obs_a1)

        # OpenAICompatibleProvider schema retry via httpx.MockTransport
        attempt_cnt = 0

        def _retry_transport(req: httpx.Request) -> httpx.Response:
            nonlocal attempt_cnt
            attempt_cnt += 1
            if attempt_cnt == 1:
                body = '{"kind":"tool_call","tool":"submit","arguments":{}}'
            else:
                body = '{"kind":"ask_human","request_kind":"missing_field","field_key":"available_date","reason_code":"MISSING_REQUIRED","question":"请补充可到岗时间"}'
            return httpx.Response(200, json={"choices": [{"message": {"content": body}}]})

        prov_retry = OpenAICompatibleProvider(
            base_url="https://mock-llm.invalid/v1",
            api_key="sk-synthetic-offline",
            model="mock-model",
            redaction=red_a,
            max_schema_retries=1,
            http_client=httpx.Client(transport=httpx.MockTransport(_retry_transport)),
        )
        retried_plan = prov_retry.plan_next_action(ctx)
        a02_ok = (
            submit_rejected
            and p_act1.kind == "tool_call"
            and p_act2.kind == "ready_for_review"
            and ready_ok is False
            and len(ready_reasons) >= 1
            and attempt_cnt == 2
            and retried_plan.kind == "ask_human"
        )
        results.append(
            Sprint02CaseResult("A02", "ProviderContract", "ActionPlan 禁 submit、schema 重试与独立 ready_for_review 门禁（离线）", a02_ok, [], round(time.monotonic() - t0, 2), "OK" if a02_ok else f"sub={submit_rejected}, ready={ready_ok}, tries={attempt_cnt}")
        )

        # --- REG-S01: Full Live Playwright + Mock ATS Sprint 02 E2E + Disk/WAL/Vault Canary Audit ---
        t0 = time.monotonic()
        reg_e2e_dir = tmp_root / "REG_S01"
        cfg_e, db_e, red_e, vault_e, prof_e, mem_e, reg_e, store_e = _init_services(reg_e2e_dir)
        pdf_live = make_synthetic_chinese_resume_pdf(preferred_city="深圳", include_second_edu=False)
        pdf_sha = sha256_bytes(pdf_live)
        imp_live = prof_e.import_resume_pdf(pdf_bytes=pdf_live, display_name="lin_zhixia_s02.pdf")
        for rid in imp_live.created_pending_ids:
            prof_e.confirm_revision(rid)
        prof_e.upsert_confirmed_field(
            field_key="preferred_city", value="上海", entity_key="self", sensitivity=SensitivityLevel.PUBLIC
        )

        with MockATSServer(host="127.0.0.1", port=0) as server:
            oracle = Sprint01Oracle(store=server.store, redaction=red_e)
            url_a = f"{server.base_url}/forms/multistep?step=1&draft_id=eval-s02-a&require_available_date=1"
            url_b = f"{server.base_url}/forms/multistep?step=1&draft_id=eval-s02-b&require_available_date=1"
            ja = reg_e.import_job(
                company_name="星海科技", title="后端研发", apply_url=url_a, external_id="S02-A", allow_loopback=True
            ).job
            jb = reg_e.import_job(
                company_name="星海科技", title="平台架构", apply_url=url_b, external_id="S02-B", allow_loopback=True
            ).job
            mem_e.write_memory(
                mem_key="preferred_city",
                kind="preference",
                value="杭州",
                scope_type="job_scope",
                scope_id=jb.id,
                source_ref="user_confirmed",
            )

            resolver_e = VaultProfileMemoryResolver(
                vault=vault_e, profile=prof_e, memory=mem_e, redaction=red_e
            )
            resolver_e.register_url("url:job_a", url_a)
            resolver_e.register_url("url:job_b", url_b)
            resolver_e.register_url("url:applications", f"{server.base_url}/applications")
            policy_e = PolicyGateway(
                allowed_origins={server.base_url},
                resolver=resolver_e,
                config=cfg_e,
                allow_explicit_loopback=True,
            )
            fmap = build_live_field_map(imp_live.attachment.vault_ref)

            with BrowserSession(policy=policy_e, config=cfg_e) as session:
                observer = PageObserver(session=session, redaction=red_e)
                tools = BrowserTools(
                    session=session, observer=observer, policy=policy_e, resolver=resolver_e, redaction=red_e
                )
                review_mgr = ReviewManager(
                    store=store_e, session=session, resolver=resolver_e, redaction=red_e
                )
                executor = DeterministicTaskExecutor(
                    store=store_e,
                    tools=tools,
                    resolver=resolver_e,
                    review_manager=review_mgr,
                    config=cfg_e,
                    field_map=fmap,
                    memory_service=mem_e,
                )
                submitter = IsolatedSubmitter(session=session, observer=observer, policy=policy_e)
                sub_ctrl = SubmissionController(
                    store=store_e, observer=observer, review_manager=review_mgr, submitter=submitter
                )

                # Job A: hits waiting_human -> answered with remember_scope='profile' -> submitted
                t1 = store_e.create_task(
                    job_ref=ja.id,
                    profile_fixture_ref=imp_live.resume_version_id,
                    apply_url_ref="url:job_a",
                    allowed_origin=server.base_url,
                    form_type="multistep",
                    application_key="eval-s02-a",
                )
                o1_w = executor.run_until_review_or_wait(t1.id)
                reqs_a = store_e.list_human_requests(t1.id, status="pending")
                executor.provide_human_answer(
                    task_id=t1.id,
                    request_id=reqs_a[0].id,
                    field_key="available_date",
                    answer_value="2027-03-01",
                    expected_task_revision=o1_w.task.revision,
                    remember_scope="profile",
                    expires_at=future_exp,
                )
                o1_r = executor.run_until_review_or_wait(t1.id, navigate_on_start=False)
                assert o1_r.review_snapshot is not None
                review_mgr.approve_snapshot(
                    task_id=t1.id,
                    review_id=o1_r.review_snapshot.id,
                    expected_digest=o1_r.review_snapshot.digest,
                    expected_task_revision=o1_r.task.revision,
                )
                d1 = sub_ctrl.submit_approved_task(
                    task_id=t1.id,
                    review_id=o1_r.review_snapshot.id,
                    attachment_refs=list(o1_r.used_attachment_refs),
                )

                # Job B: zero-prompt reuse + job_scope preferred_city='杭州' + encrypted PDF upload
                t2 = store_e.create_task(
                    job_ref=jb.id,
                    profile_fixture_ref=imp_live.resume_version_id,
                    apply_url_ref="url:job_b",
                    allowed_origin=server.base_url,
                    form_type="multistep",
                    application_key="eval-s02-b",
                )
                o2_r = executor.run_until_review_or_wait(t2.id)
                assert o2_r.review_snapshot is not None
                review_mgr.approve_snapshot(
                    task_id=t2.id,
                    review_id=o2_r.review_snapshot.id,
                    expected_digest=o2_r.review_snapshot.digest,
                    expected_task_revision=o2_r.task.revision,
                )
                d2 = sub_ctrl.submit_approved_task(
                    task_id=t2.id,
                    review_id=o2_r.review_snapshot.id,
                    attachment_refs=list(o2_r.used_attachment_refs),
                )

            ver_a = oracle.verify_submission(
                case_id="REG-S01-A",
                form_type="multistep",
                application_key="eval-s02-a",
                expected_fields={
                    "full_name": "林知夏",
                    "phone": CANARY_PHONE,
                    "id_number": CANARY_ID,
                    "preferred_city": "上海",
                    "available_date": "2027-03-01",
                },
                expected_attachment_hashes={"resume_file": pdf_sha},
                expected_submit_count=1,
            )
            ver_b = oracle.verify_submission(
                case_id="REG-S01-B",
                form_type="multistep",
                application_key="eval-s02-b",
                expected_fields={
                    "full_name": "林知夏",
                    "phone": CANARY_PHONE,
                    "id_number": CANARY_ID,
                    "preferred_city": "杭州",
                    "available_date": "2027-03-01",
                },
                expected_attachment_hashes={"resume_file": pdf_sha},
                expected_submit_count=1,
            )

        reg_leaks = _scan_dir_for_canaries(reg_e2e_dir)
        reg_ok = (
            d1.state == TaskState.SUCCEEDED
            and d2.state == TaskState.SUCCEEDED
            and len(store_e.list_human_requests(t2.id)) == 0
            and ver_a.passed
            and ver_b.passed
            and len(reg_leaks) == 0
        )
        results.append(
            Sprint02CaseResult(
                "REG-S01",
                "E2E+Audit",
                "真实浏览器双岗闭环（PDF→Vault→跨岗记忆复用→岗位隔离→全盘 canary 零泄漏）",
                reg_ok,
                reg_leaks,
                round(time.monotonic() - t0, 2),
                "OK" if reg_ok else f"d1={d1.state.value}, d2={d2.state.value}, va={ver_a.passed}, vb={ver_b.passed}, leaks={reg_leaks}",
            )
        )

    commit, branch = _git_info()
    passed_count = sum(1 for r in results if r.passed)
    failed_count = sum(1 for r in results if not r.passed)
    report_payload: dict[str, object] = {
        "suite": "sprint02",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "environment": {
            "git_commit": commit,
            "git_branch": branch,
            "os": platform.platform(),
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "playwright": importlib.metadata.version("playwright"),
            "cryptography": importlib.metadata.version("cryptography"),
            "keyring": importlib.metadata.version("keyring"),
            "pymupdf": importlib.metadata.version("pymupdf"),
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
            "本报告覆盖 Sprint 02 全部 15 项本地独立验收场景（加密私密库、OS Keyring、PyMuPDF 解析、"
            "持续记忆与 FTS5 trigram、企业目录去重、真实浏览器跨岗闭环及离线 Provider 契约）。"
            "A01/A02 仅基于本地 FakeReplayProvider 与 httpx.MockTransport 验证契约与隐私防火墙，"
            "未接入真实外部云端大模型 API，不声称已验证真实 LLM 准确率或真实企业 ATS 兼容性。"
        ),
        "cases": [asdict(r) for r in results],
    }

    json_path = out_dir / "sprint02_report.json"
    md_path = out_dir / "sprint02_report.md"
    json_text = json.dumps(report_payload, ensure_ascii=False, indent=2)
    json_path.write_text(json_text, encoding="utf-8")

    md_lines = [
        "# ApplyAgent Sprint 02 独立评测报告",
        "",
        f"- **生成时间（UTC）**：`{report_payload['generated_at']}`",
        f"- **Git**：`{branch}` @ `{commit}`",
        f"- **运行环境**：`{platform.platform()}` | Python `{platform.python_version()}` | SQLite `{sqlite3.sqlite_version}` | Playwright `{importlib.metadata.version('playwright')}` | cryptography `{importlib.metadata.version('cryptography')}` | pymupdf `{importlib.metadata.version('pymupdf')}`",
        f"- **汇总**：**{passed_count} / {len(results)} passed**（failed: `{failed_count}`，skipped: `0`，not_run: `0`）",
        "",
        "> **口径声明**：本评测基于本地 Mock ATS 与纯虚构数据；模型契约（A01/A02）仅离线验证，不声称已验证真实云端 LLM 准确率或真实招聘网站兼容性。",
        "",
        "## 案例明细（15/15 验收矩阵）",
        "",
        "| Case | 模块 | 验证项 | 结果 | 敏感泄漏 | 耗时(s) | 备注 |",
        "|---|---|---|---|---|---:|---|",
    ]
    for r in results:
        status_str = "PASS" if r.passed else "FAIL"
        leak_str = "0" if not r.leaked_canaries else ",".join(r.leaked_canaries)
        md_lines.append(
            f"| {r.case_id} | {r.category} | {r.title} | **{status_str}** | `{leak_str}` | {r.duration_s:.2f} | {r.notes} |"
        )

    md_lines.extend(
        [
            "",
            "## 复现命令（Windows PowerShell）",
            "",
            "```powershell",
            r".\.venv\Scripts\python.exe -m pytest -q",
            r".\.venv\Scripts\python.exe -m eval.run --suite sprint01",
            r".\.venv\Scripts\python.exe -m eval.run --suite sprint02",
            "```",
            "",
        ]
    )
    md_text = "\n".join(md_lines)
    md_path.write_text(md_text, encoding="utf-8")

    # Mandatory post-write canary firewall on both generated report files
    for canary in (CANARY_ID, CANARY_PHONE):
        if canary in json_text or canary in md_text:
            raise RuntimeError("SECURITY VIOLATION: Canary string detected in Sprint 02 report!")

    report_payload["report_files"] = {"json": str(json_path), "markdown": str(md_path)}
    return report_payload
