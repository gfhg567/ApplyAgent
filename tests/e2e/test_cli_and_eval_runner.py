"""E2E tests for interactive CLI walkthrough (with human supplement) and eval.run runner."""

from __future__ import annotations

from pathlib import Path

from backend.app.api.cli import run_cli_demo
from eval.run import run_sprint01_suite


def test_cli_full_multistep_walkthrough_with_human_supplement_and_verification(
    tmp_path: Path,
) -> None:
    """Verify full interactive CLI: open -> fill -> waiting_human -> answer -> review -> submit -> verify."""
    res = run_cli_demo(
        form_type="multistep",
        require_missing=True,
        db_path=tmp_path / "cli_full.sqlite",
        headless=True,
        human_input_fn=lambda field_key, _label: "2027-03-01",
        confirm_fn=lambda _prompt: True,
        verbose=False,
    )
    assert res["state"] == "succeeded"
    assert res["human_answered"] is True
    assert res["applications_page_verified"] is True
    assert res["oracle_passed"] is True
    assert res["submit_count"] == 1
    assert res["leaked_canaries"] == []


def test_eval_run_sprint01_suite_all_12_cases_pass_with_zero_leaks(
    tmp_path: Path,
) -> None:
    payload = run_sprint01_suite(report_dir=tmp_path / "reports")
    summary = payload["summary"]
    assert isinstance(summary, dict)
    assert summary["passed"] == 12
    assert summary["failed"] == 0
    assert summary["skipped"] == 0
    assert summary["not_run"] == 0
    assert summary["total"] == 12

    report_files = payload["report_files"]
    assert isinstance(report_files, dict)
    json_file = Path(report_files["json"])
    md_file = Path(report_files["markdown"])
    assert json_file.is_file() and md_file.is_file()

    # Verify generated report files contain zero canary values
    for text in (json_file.read_text(encoding="utf-8"), md_file.read_text(encoding="utf-8")):
        assert "CANARY-ID-9988776655" not in text
        assert "13900001234" not in text
