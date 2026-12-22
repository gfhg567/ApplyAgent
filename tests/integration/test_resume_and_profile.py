"""Integration tests for S02-03: PyMuPDF resume parsing & versioned ProfileService (P01, P02, P03)."""

from __future__ import annotations

from pathlib import Path

import pymupdf

from backend.app.domain.models import SensitivityLevel
from backend.app.memory.profile_service import ProfileService
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.policy.redaction import RedactionGuard
from backend.app.vault.keyring_store import InMemoryKeyringStore, VaultKeyManager
from backend.app.vault.service import PrivateVaultService


def _build_synthetic_text_pdf(lines: list[str]) -> bytes:
    """Create a genuine multi-line Chinese/English PDF via PyMuPDF built-in CJK font."""
    doc = pymupdf.open()
    page = doc.new_page()
    y = 60
    for line in lines:
        page.insert_text((50, y), line, fontname="china-s", fontsize=11)
        y += 20
    data = doc.tobytes()
    doc.close()
    return data


def _build_scanned_image_only_pdf() -> bytes:
    """Create an image-only PDF with zero extractable text layer (simulates scanned resume)."""
    doc = pymupdf.open()
    page = doc.new_page()
    # Draw vector rectangle only — no text characters
    page.draw_rect(pymupdf.Rect(40, 40, 200, 200), color=(0, 0, 0))
    data = doc.tobytes()
    doc.close()
    return data


def _make_profile_stack(tmp_path: Path):
    db_path = tmp_path / "business.sqlite"
    db = SQLiteDatabase(db_path)
    run_migrations(db)
    redaction = RedactionGuard()
    vault = PrivateVaultService(
        db=db,
        vault_dir=tmp_path / "vault",
        key_manager=VaultKeyManager(store=InMemoryKeyringStore()),
        redaction=redaction,
    )
    svc = ProfileService(db=db, vault=vault, redaction=redaction)
    return db_path, db, vault, redaction, svc


def test_p01_p03_pdf_parse_evidence_no_overwrite_and_versioned_update(tmp_path: Path) -> None:
    """P01 & P03: Parse synthetic PDF with page evidence, multi-edu, idempotent re-import, diff without overwrite."""
    db_path, db, vault, redaction, svc = _make_profile_stack(tmp_path)

    pdf1 = _build_synthetic_text_pdf(
        [
            "姓名: 林知夏",
            "手机号: 13900001234",
            "邮箱: lin.zhixia@example.invalid",
            "身份证号: CANARY-ID-9988776655",
            "意向城市: 深圳",
            "毕业院校: 星海理工大学",
            "专业: 计算机科学与技术",
            "最高学历: 硕士",
            "毕业时间: 2027-06",
            "学校: 南风学院",
            "专业: 软件工程",
            "学历: 本科",
            # Note: edu_2 intentionally omits graduation_date -> must remain unknown!
            "项目经历: 分布式任务调度引擎设计与实现",
        ]
    )

    rep1 = svc.import_resume_pdf(pdf_bytes=pdf1, display_name="resume_v1.pdf")
    assert rep1.parse_result.parse_status == "parsed"
    assert len(rep1.created_pending_ids) >= 10
    assert all(c.page_number == 1 for c in rep1.parse_result.candidates)

    # Unconfirmed candidates are NOT returned as confirmed profile facts yet
    assert svc.get_confirmed_value("full_name") is None
    assert svc.get_confirmed_value("university", entity_key="edu_1") is None

    # Confirm all parsed candidates
    for rev_id in rep1.created_pending_ids:
        svc.confirm_revision(rev_id)

    assert svc.get_confirmed_value("full_name")[0] == "林知夏"  # type: ignore[index]
    assert svc.get_confirmed_value("phone")[0] == "13900001234"  # type: ignore[index]
    assert svc.get_confirmed_value("id_number")[0] == "CANARY-ID-9988776655"  # type: ignore[index]
    assert svc.get_confirmed_value("university", entity_key="edu_1")[0] == "星海理工大学"  # type: ignore[index]
    assert svc.get_confirmed_value("university", entity_key="edu_2")[0] == "南风学院"  # type: ignore[index]
    # Missing date on edu_2 MUST remain unknown (never invented!)
    assert svc.get_confirmed_value("graduation_date", entity_key="edu_2") is None

    # P01: Importing the exact same PDF again produces ZERO duplicate revisions/experiences
    rep_dup = svc.import_resume_pdf(pdf_bytes=pdf1, display_name="resume_v1_copy.pdf")
    assert rep_dup.created_pending_ids == []
    assert rep_dup.diffs == []
    assert len(rep_dup.skipped_identical) >= 10

    # P03: User manually updates preferred_city -> next read gets latest confirmed version (v2)
    rev_v2 = svc.upsert_confirmed_field(
        field_key="preferred_city",
        value="上海",
        entity_key="self",
        sensitivity=SensitivityLevel.PUBLIC,
    )
    assert rev_v2.version == 2
    assert svc.get_confirmed_value("preferred_city")[0] == "上海"  # type: ignore[index]

    # P01: Re-importing PDF with old city ('深圳') shows a diff and does NOT overwrite confirmed '上海'
    rep_diff = svc.import_resume_pdf(pdf_bytes=pdf1, display_name="resume_old_city.pdf")
    assert len(rep_diff.diffs) == 1
    assert rep_diff.diffs[0].field_key == "preferred_city"
    assert rep_diff.diffs[0].existing_masked == "上海"
    assert rep_diff.diffs[0].incoming_masked == "深圳"
    assert svc.get_confirmed_value("preferred_city")[0] == "上海"  # type: ignore[index]

    # Security: sensitive canary values NEVER appear in plaintext anywhere on disk (SQLite, WAL, vault)
    for fpath in tmp_path.rglob("*"):
        if fpath.is_file():
            raw = fpath.read_bytes()
            assert b"CANARY-ID-9988776655" not in raw, f"ID canary leaked in {fpath}"
            assert b"13900001234" not in raw, f"Phone canary leaked in {fpath}"


def test_resume_parser_common_layout_without_colon_labels(tmp_path: Path) -> None:
    """Common plain resume layouts should yield name/contact/education/experience candidates."""
    _, _, _, _, svc = _make_profile_stack(tmp_path)
    pdf = _build_synthetic_text_pdf(
        [
            "林知夏",
            "求职意向：后端开发工程师    期望城市：深圳",
            "电话：139-0000-1234 | 邮箱：lin.zhixia@example.invalid",
            "教育背景",
            "2021.09-2025.06  星海理工大学  计算机科学与技术  本科",
            "2022.09-2024.06  南风学院  软件工程  硕士",
            "实习经历",
            "2024.06-2024.09  某科技公司  后端开发实习生",
            "负责接口开发与测试自动化。",
            "项目经历",
            "分布式任务调度引擎设计与实现",
            "使用 Python 与 Redis 实现任务编排。",
            "专业技能",
            "Python / SQL / Git",
            "自我评价",
            "做事细致，重视工程质量。",
        ]
    )
    rep = svc.import_resume_pdf(pdf_bytes=pdf, display_name="common_layout.pdf")
    res = rep.parse_result
    assert res.parse_status == "parsed"
    by_key = {}
    for c in res.candidates:
        by_key.setdefault((c.entity_key, c.field_key), c.value)

    assert by_key[("self", "full_name")] == "林知夏"
    assert by_key[("self", "phone")] == "13900001234"
    assert by_key[("self", "email")] == "lin.zhixia@example.invalid"
    assert by_key[("self", "preferred_city")] == "深圳"
    assert by_key[("self", "track")] == "后端开发工程师"
    assert by_key[("edu_1", "university")] == "星海理工大学"
    assert by_key[("edu_1", "major")] == "计算机科学与技术"
    assert by_key[("edu_1", "degree")] == "本科"
    assert by_key[("edu_1", "graduation_date")] == "2025-06"
    assert by_key[("edu_2", "university")] == "南风学院"
    assert by_key[("edu_2", "major")] == "软件工程"
    assert by_key[("edu_2", "degree")] == "硕士"
    assert by_key[("edu_2", "graduation_date")] == "2024-06"
    assert "某科技公司" in by_key[("work_1", "work_experience")]
    assert "分布式任务调度引擎设计与实现" in by_key[("proj_1", "project_experience")]
    assert "Python" in by_key[("self", "skills")]
    assert "做事细致" in by_key[("self", "summary")]
    # Sensitive values are still encrypted/vault-backed and never stored in plaintext.
    assert svc.get_confirmed_value("phone") is None
    for fpath in tmp_path.rglob("*"):
        if fpath.is_file():
            raw = fpath.read_bytes()
            assert b"13900001234" not in raw, f"Phone leaked in {fpath}"
            assert b"139-0000-1234" not in raw, f"Raw dashed phone leaked in {fpath}"


def test_p02_scanned_pdf_flags_manual_input_without_fabricating_facts(tmp_path: Path) -> None:
    """P02: Scanned/image-only PDF returns needs_manual_input with zero fabricated fields."""
    _, _, _, _, svc = _make_profile_stack(tmp_path)
    scanned_pdf = _build_scanned_image_only_pdf()

    rep = svc.import_resume_pdf(pdf_bytes=scanned_pdf, display_name="scanned_resume.pdf")
    assert rep.parse_result.parse_status == "needs_manual_input"
    assert rep.parse_result.candidates == []
    assert rep.created_pending_ids == []
    assert len(rep.parse_result.warnings) >= 1
    assert svc.list_revisions() == []


def test_resume_parser_extracts_more_profile_fields_and_multi_entries(tmp_path: Path) -> None:
    """Common resumes should yield extra personal fields plus multiple project/work/award entries."""
    _, _, _, _, svc = _make_profile_stack(tmp_path)
    pdf = _build_synthetic_text_pdf(
        [
            "姓名: 林知夏",
            "性别: 女",
            "出生日期: 2003-08-11",
            "政治面貌: 共青团员",
            "民族: 汉族",
            "籍贯: 广东汕头",
            "手机号: 13900001234",
            "邮箱: lin.zhixia@example.invalid",
            "求职意向: 后端开发工程师",
            "期望城市: 深圳",
            "期望薪资: 15-20K",
            "可到岗时间: 2027-07",
            "教育背景",
            "2021.09-2025.06  星海理工大学  计算机科学与技术  本科（全日制）",
            "2025.09-2028.06  南湾科技大学  软件工程  硕士",
            "实习经历",
            "2024.06-2024.09  某科技公司  后端开发实习生",
            "负责接口开发与测试自动化。",
            "项目经历",
            "2023.03-2024.05  智能问答系统  核心开发者",
            "负责检索与编排模块。",
            "2022.09-2022.12  分布式任务调度引擎  后端开发",
            "实现任务分片与失败重试。",
            "获奖情况",
            "2023.10  国家奖学金",
            "专业技能",
            "Python / SQL / Git",
            "兴趣爱好",
            "篮球、摄影",
        ]
    )
    rep = svc.import_resume_pdf(pdf_bytes=pdf, display_name="rich_resume.pdf")
    res = rep.parse_result
    by_key: dict[tuple[str, str], str] = {}
    for c in res.candidates:
        by_key.setdefault((c.entity_key, c.field_key), c.value)

    assert by_key[("self", "full_name")] == "林知夏"
    assert by_key[("self", "gender")] == "女"
    assert by_key[("self", "birth_date")] == "2003-08-11"
    assert by_key[("self", "political_status")] == "共青团员"
    assert by_key[("self", "ethnicity")] == "汉族"
    assert by_key[("self", "native_place")] == "广东汕头"
    assert by_key[("self", "expected_salary")] == "15-20K"
    assert by_key[("self", "available_date")] == "2027-07"
    assert by_key[("self", "hobbies")] == "篮球、摄影"
    assert by_key[("self", "skills")] == "Python / SQL / Git"
    assert by_key[("edu_1", "university")] == "星海理工大学"
    assert by_key[("edu_1", "major")] == "计算机科学与技术"
    assert by_key[("edu_1", "degree")] == "本科"
    assert by_key[("edu_1", "study_form")] == "全日制"
    assert by_key[("edu_1", "graduation_date")] == "2025-06"
    assert by_key[("edu_2", "university")] == "南湾科技大学"
    assert by_key[("edu_2", "degree")] == "硕士"
    assert "某科技公司" in by_key[("work_1", "work_experience")]
    assert "智能问答系统" in by_key[("proj_1", "project_experience")]
    assert "分布式任务调度引擎" in by_key[("proj_2", "project_experience")]
    assert "国家奖学金" in by_key[("award_1", "award")]
    assert svc.get_confirmed_value("phone") is None


def test_resume_parser_extracts_education_periods_open_ended_and_groups_projects(
    tmp_path: Path,
) -> None:
    """Education start/end months (including '至今') and multi-line projects must parse faithfully."""
    from backend.app.memory.resume_parser import is_resume_deferral_answer

    _, _, _, _, svc = _make_profile_stack(tmp_path)
    pdf = _build_synthetic_text_pdf(
        [
            "姓名: 林知夏",
            "教育背景",
            "星海大学（985/211）　| 　计算机科学与技术·硕士（推免）",
            "2025.09 —至今",
            "明德大学（985/211）　| 　软件工程·本科（经济学双学位）",
            "2021.09 —2025.06",
            "项目经历",
            "DemoFlow 多Agent 客服系统",
            "2026.07 —2026.10",
            "基于 Python 与 FastAPI 构建。",
            "CloudNotes 智能协作平台",
            "2026.03 —2026.07",
            "基于 Spring Boot 构建。",
        ]
    )
    rep = svc.import_resume_pdf(pdf_bytes=pdf, display_name="periods_resume.pdf")
    by_key: dict[tuple[str, str], str] = {}
    for cand in rep.parse_result.candidates:
        by_key.setdefault((cand.entity_key, cand.field_key), cand.value)

    assert by_key[("edu_1", "university")] == "星海大学"
    assert by_key[("edu_1", "major")] == "计算机科学与技术"
    assert by_key[("edu_1", "degree")] == "硕士"
    assert by_key[("edu_1", "start_date")] == "2025-09"
    # Open-ended "至今" must not fabricate a graduation date or turn the date line into a major.
    assert ("edu_1", "graduation_date") not in by_key
    assert by_key[("edu_2", "university")] == "明德大学"
    assert by_key[("edu_2", "major")] == "软件工程"
    assert by_key[("edu_2", "degree")] == "本科"
    assert by_key[("edu_2", "start_date")] == "2021-09"
    assert by_key[("edu_2", "graduation_date")] == "2025-06"

    # Date lines stay grouped with their project title/description instead of becoming projects.
    assert "DemoFlow" in by_key[("proj_1", "project_experience")]
    assert "2026.07" in by_key[("proj_1", "project_experience")]
    assert "CloudNotes" in by_key[("proj_2", "project_experience")]
    assert "2026.03" in by_key[("proj_2", "project_experience")]
    assert ("proj_3", "project_experience") not in by_key

    assert is_resume_deferral_answer("简历上有，你自己看")
    assert is_resume_deferral_answer("看简历")
    assert not is_resume_deferral_answer("2025-09")
