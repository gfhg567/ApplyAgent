"""Integration tests for S01-02: Mock ATS (3 form types) and independent oracle."""

from __future__ import annotations

import httpx

from eval.fixtures.synthetic_data import (
    SYNTHETIC_PDF_BYTES,
    build_synthetic_resolver,
    expected_resume_sha256,
)
from eval.mock_ats.server import MockATSServer
from eval.oracles.sprint01_oracle import Sprint01Oracle


def test_mock_ats_three_forms_and_independent_oracle(mock_ats_server: MockATSServer) -> None:
    base = mock_ats_server.base_url
    _, redaction = build_synthetic_resolver(base_url=base)
    oracle = Sprint01Oracle(store=mock_ats_server.store, redaction=redaction)

    with httpx.Client(base_url=base, trust_env=False, follow_redirects=False) as client:
        # 1. Standard HTML form page + submission
        assert client.get("/forms/standard").status_code == 200
        resp = client.post(
            "/forms/standard/submit",
            data={
                "app_key": "std-1",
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
            files={"resume_file": ("synthetic_resume.pdf", SYNTHETIC_PDF_BYTES, "application/pdf")},
        )
        assert resp.status_code == 303
        assert resp.headers["location"].startswith("/receipt/RCPT-")

        verdict = oracle.verify_submission(
            case_id="S01-02-STD",
            form_type="standard",
            application_key="std-1",
            expected_fields={"full_name": "林知夏", "degree": "硕士", "university": "星海理工大学"},
            expected_attachment_hashes={"resume_file": expected_resume_sha256()},
            expected_submit_count=1,
            artifacts_to_scan=["clean report with no secrets"],
        )
        assert verdict.passed is True
        assert verdict.submit_count == 1

        # 2. Dynamic SPA form cascading options + async validation + submit
        assert client.get("/forms/dynamic").status_code == 200
        opts = client.get("/api/mock/options", params={"track": "engineering"}).json()
        assert "后端研发工程师" in opts["subtracks"]
        val_bad = client.post("/api/mock/validate", json={"email": "bad", "graduation_date": "2027"}).json()
        assert val_bad["valid"] is False
        assert "email" in val_bad["errors"]

        dyn_resp = client.post(
            "/forms/dynamic/submit",
            data={
                "app_key": "dyn-1",
                "full_name": "林知夏",
                "track": "engineering",
                "subtrack": "后端研发工程师",
                "preferred_city": "深圳",
            },
            files={"resume_file": ("synthetic_resume.pdf", SYNTHETIC_PDF_BYTES, "application/pdf")},
        )
        assert dyn_resp.status_code == 200
        assert dyn_resp.json()["status"] == "submitted"
        dyn_verdict = oracle.verify_submission(
            case_id="S01-02-DYN",
            form_type="dynamic",
            application_key="dyn-1",
            expected_fields={"track": "engineering", "subtrack": "后端研发工程师"},
            expected_attachment_hashes={"resume_file": expected_resume_sha256()},
            expected_submit_count=1,
        )
        assert dyn_verdict.passed is True

        # 3. Multi-step draft save -> step 2 -> step 3 review -> submit
        r1 = client.post(
            "/forms/multistep/save",
            data={"step": "1", "next_step": "2", "draft_id": "ms-1", "full_name": "林知夏", "degree": "硕士"},
        )
        assert r1.status_code == 303
        r2 = client.post(
            "/forms/multistep/save",
            data={"step": "2", "next_step": "3", "draft_id": "ms-1", "university": "星海理工大学"},
            files={"resume_file": ("synthetic_resume.pdf", SYNTHETIC_PDF_BYTES, "application/pdf")},
        )
        assert r2.status_code == 303
        assert client.get("/forms/multistep", params={"step": "3", "draft_id": "ms-1"}).status_code == 200
        r3 = client.post("/forms/multistep/submit", data={"draft_id": "ms-1"})
        assert r3.status_code == 303

        ms_verdict = oracle.verify_submission(
            case_id="S01-02-MS",
            form_type="multistep",
            application_key="ms-1",
            expected_fields={"full_name": "林知夏", "university": "星海理工大学"},
            expected_attachment_hashes={"resume_file": expected_resume_sha256()},
            expected_submit_count=1,
        )
        assert ms_verdict.passed is True

        # Applications list page reflects all 3 submissions
        apps_html = client.get("/applications").text
        assert "std-1" in apps_html and "dyn-1" in apps_html and "ms-1" in apps_html

        # Oracle independently catches canary leaks & field mismatches
        bad_verdict = oracle.verify_submission(
            case_id="S01-02-NEG",
            form_type="standard",
            application_key="std-1",
            expected_fields={"university": "错误大学"},
            expected_submit_count=1,
            artifacts_to_scan=["leaked CANARY-ID-9988776655"],
        )
        assert bad_verdict.passed is False
        assert "university" in bad_verdict.field_mismatches
        assert "fixture:secret:id_number" in bad_verdict.leaked_canaries
