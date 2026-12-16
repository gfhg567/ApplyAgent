"""E2E tests for Sprint 02 interactive CLI demo (PDF -> Vault -> Cross-job Memory Reuse -> Oracle)."""

from __future__ import annotations

from pathlib import Path

from backend.app.api.cli import run_sprint02_cli_demo


def test_sprint02_cli_demo_dual_job_memory_reuse_and_isolation(tmp_path: Path) -> None:
    res = run_sprint02_cli_demo(
        work_dir=tmp_path / "s02_demo_ok",
        headless=True,
        human_input_fn=lambda _k, _lbl: "2027-03-01",
        confirm_fn=lambda _p: True,
        verbose=False,
    )
    assert res["mode"] == "sprint02"
    assert res["job_a_state"] == "succeeded"
    assert res["job_b_state"] == "succeeded"
    assert res["job_a_human_prompts"] == 1
    assert res["job_b_human_prompts"] == 0
    assert res["duplicate_warning_code"] == "DUPLICATE_APPLICATION"
    assert res["oracle_a_passed"] is True
    assert res["oracle_b_passed"] is True
    assert res["submit_count"] == 2
    assert res["leaked_canaries"] == []


def test_sprint02_cli_demo_cancel_second_job_never_submits(tmp_path: Path) -> None:
    decisions = iter([True, False])
    res = run_sprint02_cli_demo(
        work_dir=tmp_path / "s02_demo_cancel",
        headless=True,
        human_input_fn=lambda _k, _lbl: "2027-03-01",
        confirm_fn=lambda _p: next(decisions),
        verbose=False,
    )
    assert res["job_a_state"] == "succeeded"
    assert res["job_b_state"] == "cancelled"
    assert res["job_b_human_prompts"] == 0
    assert res["submit_count"] == 1
    assert res["oracle_a_passed"] is True
    assert res["oracle_b_passed"] is False
    assert res["leaked_canaries"] == []
