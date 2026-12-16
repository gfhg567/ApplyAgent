"""E2E verification of the independent Sprint 03 14-case evaluation suite (S03-08)."""

from __future__ import annotations

from pathlib import Path

from eval.suites.sprint02 import CANARY_ID, CANARY_PHONE
from eval.suites.sprint03 import run_sprint03_suite


def test_eval_run_sprint03_suite_all_14_cases_pass_with_zero_leaks(
    tmp_path: Path,
) -> None:
    payload = run_sprint03_suite(report_dir=tmp_path / "reports")
    summary = payload["summary"]
    assert isinstance(summary, dict)
    assert summary["passed"] == 14
    assert summary["failed"] == 0
    assert summary["skipped"] == 0
    assert summary["not_run"] == 0
    assert summary["total"] == 14

    cases = payload["cases"]
    assert isinstance(cases, list)
    expected_ids = {
        "SEC01",
        "API01",
        "IDEM01",
        "REV01",
        "ANS01",
        "CONC01",
        "SSE01",
        "LEAK01",
        "AUTH01",
        "CRASH01",
        "REC01",
        "CP01",
        "MIG01",
        "AGT01",
    }
    assert {c["case_id"] for c in cases} == expected_ids
    assert all(c["passed"] is True and c["leaked_canaries"] == [] for c in cases)

    report_files = payload["report_files"]
    assert isinstance(report_files, dict)
    json_file = Path(report_files["json"])
    md_file = Path(report_files["markdown"])
    assert json_file.is_file() and md_file.is_file()

    for text in (json_file.read_text(encoding="utf-8"), md_file.read_text(encoding="utf-8")):
        assert CANARY_ID not in text
        assert CANARY_PHONE not in text
