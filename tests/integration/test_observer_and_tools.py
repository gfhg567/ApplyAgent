"""Integration tests for S01-04 (Observe) & S01-05 (Atomic BrowserTools).

Covers acceptance cases B01, B02, strict schema validation, disguised submit
rejection, unauthorized upload rejection, and canary zero-leakage at browser layer.
"""

from __future__ import annotations

import json

from backend.app.domain.models import (
    ClickArgs,
    FillArgs,
    NavigateArgs,
    PageKind,
    SafeClickIntent,
    SelectArgs,
    UploadArgs,
    VerifyFieldArgs,
)
from tests.conftest import GateBBundle


def _find_by_name(obs, name_attr: str):
    for el in obs.elements:
        if el.name_attr == name_attr:
            return el
    raise AssertionError(f"Element with name={name_attr!r} not found in observation")


def _find_by_label(obs, label_sub: str):
    for el in obs.elements:
        if label_sub in el.label:
            return el
    raise AssertionError(f"Element with label containing {label_sub!r} not found")


def test_b01_dynamic_dom_change_rejects_stale_observation(gate_b_bundle: GateBBundle) -> None:
    """B01: Old observation_id is rejected after dynamic change; re-observe succeeds."""
    tools = gate_b_bundle.tools

    nav = tools.navigate(NavigateArgs(approved_url_ref="url:dynamic"))
    assert nav.status == "ok" and nav.code == "NAVIGATED"

    obs1 = tools.observe()
    assert obs1.page_kind == PageKind.APPLICATION_FORM
    track_el = _find_by_name(obs1, "track")
    old_subtrack_el = _find_by_name(obs1, "subtrack")
    eng_opt = next(o for o in track_el.options if o.label == "研发")

    # Selecting 'track' triggers async fetch and replaces #subtrack & #preferred_city DOM nodes
    sel_track = tools.select(
        SelectArgs(
            observation_id=obs1.observation_id,
            element_id=track_el.element_id,
            option_id=eng_opt.option_id,
        )
    )
    assert sel_track.status == "ok" and sel_track.code == "OPTION_SELECTED"

    # Using stale obs1 must be rejected with STALE_OBSERVATION
    stale_attempt = tools.select(
        SelectArgs(
            observation_id=obs1.observation_id,
            element_id=old_subtrack_el.element_id,
            option_id=old_subtrack_el.options[0].option_id,
        )
    )
    assert stale_attempt.status == "error"
    assert stale_attempt.code == "STALE_OBSERVATION"

    # Re-observe captures the newly rendered cascading options
    obs2 = tools.observe()
    assert obs2.observation_id != obs1.observation_id
    new_subtrack_el = _find_by_name(obs2, "subtrack")
    backend_opt = next(o for o in new_subtrack_el.options if o.label == "后端研发工程师")

    sel_sub = tools.select(
        SelectArgs(
            observation_id=obs2.observation_id,
            element_id=new_subtrack_el.element_id,
            option_id=backend_opt.option_id,
        )
    )
    assert sel_sub.status == "ok" and sel_sub.code == "OPTION_SELECTED"

    # Also test live DOM mutation occurring behind observer's back (same obs_id, mutated DOM)
    obs3 = tools.observe()
    email_el = _find_by_name(obs3, "email")
    gate_b_bundle.session.page.evaluate("() => document.getElementById('add-edu-btn').click()")
    mutated_attempt = tools.fill(
        FillArgs(
            observation_id=obs3.observation_id,
            element_id=email_el.element_id,
            value_ref="fixture:profile:email",
        )
    )
    assert mutated_attempt.status == "error"
    assert mutated_attempt.code == "STALE_OBSERVATION"


def test_b02_readback_failure_and_async_validation_reject_field_verified(
    gate_b_bundle: GateBBundle,
) -> None:
    """B02: Corrupt read-back or validation error must NOT emit FIELD_VERIFIED."""
    tools = gate_b_bundle.tools

    # Inject corrupt readback fault via MockATSStore (not exposed to executor)
    gate_b_bundle.store.faults.corrupt_readback_field = "university"
    nav = tools.navigate(NavigateArgs(approved_url_ref="url:standard"))
    assert nav.status == "ok"

    obs = tools.observe()
    uni_el = _find_by_name(obs, "university")
    fill_res = tools.fill(
        FillArgs(
            observation_id=obs.observation_id,
            element_id=uni_el.element_id,
            value_ref="fixture:profile:university",
        )
    )
    assert fill_res.status == "error"
    assert fill_res.code == "VALIDATION_FAILED"
    assert fill_res.code != "FIELD_VERIFIED"

    # Independent verify_field must also fail
    obs_after = tools.observe()
    uni_after = _find_by_name(obs_after, "university")
    ver_res = tools.verify_field(
        VerifyFieldArgs(
            observation_id=obs_after.observation_id,
            element_id=uni_after.element_id,
            value_ref="fixture:profile:university",
        )
    )
    assert ver_res.status == "error"
    assert ver_res.code == "VALIDATION_FAILED"

    # Also verify async validation error on dynamic form prevents FIELD_VERIFIED
    gate_b_bundle.store.faults.corrupt_readback_field = None
    gate_b_bundle.resolver.register_field("fixture:profile:bad_email", "invalid-email-no-at")
    assert tools.navigate(NavigateArgs(approved_url_ref="url:dynamic")).status == "ok"
    obs_dyn = tools.observe()
    email_el = _find_by_name(obs_dyn, "email")
    bad_email_res = tools.fill(
        FillArgs(
            observation_id=obs_dyn.observation_id,
            element_id=email_el.element_id,
            value_ref="fixture:profile:bad_email",
        )
    )
    assert bad_email_res.status == "error"
    assert bad_email_res.code == "VALIDATION_FAILED"


def test_atomic_tools_happy_path_and_canary_zero_leakage(
    gate_b_bundle: GateBBundle,
) -> None:
    """Verify fill/select/click/upload/verify_field and S02 canary non-leakage."""
    tools = gate_b_bundle.tools
    artifacts: list[str] = []

    nav = tools.navigate(NavigateArgs(approved_url_ref="url:standard"))
    artifacts.append(nav.model_dump_json())
    assert nav.status == "ok"

    # Fill public + private + secret canary fields
    for field_name, ref in [
        ("full_name", "fixture:profile:full_name"),
        ("phone", "fixture:secret:phone"),
        ("email", "fixture:profile:email"),
        ("id_number", "fixture:secret:id_number"),
        ("university", "fixture:profile:university"),
        ("graduation_date", "fixture:profile:graduation_date"),
    ]:
        obs = tools.observe()
        artifacts.append(obs.model_dump_json())
        el = _find_by_name(obs, field_name)
        res = tools.fill(
            FillArgs(
                observation_id=obs.observation_id,
                element_id=el.element_id,
                value_ref=ref,
            )
        )
        artifacts.append(res.model_dump_json())
        assert res.status == "ok" and res.code == "FIELD_VERIFIED"

    # Verify secret canary field via verify_field without leaking plaintext
    obs = tools.observe()
    artifacts.append(obs.model_dump_json())
    id_el = _find_by_name(obs, "id_number")
    ver = tools.verify_field(
        VerifyFieldArgs(
            observation_id=obs.observation_id,
            element_id=id_el.element_id,
            value_ref="fixture:secret:id_number",
        )
    )
    artifacts.append(ver.model_dump_json())
    assert ver.status == "ok" and ver.code == "FIELD_VERIFIED"

    # Select dropdown
    deg_el = _find_by_name(obs, "degree")
    master_opt = next(o for o in deg_el.options if o.label == "硕士")
    sel = tools.select(
        SelectArgs(
            observation_id=obs.observation_id,
            element_id=deg_el.element_id,
            option_id=master_opt.option_id,
        )
    )
    artifacts.append(sel.model_dump_json())
    assert sel.status == "ok" and sel.code == "OPTION_SELECTED"

    # Upload authorized PDF attachment
    obs = tools.observe()
    file_el = _find_by_name(obs, "resume_file")
    up = tools.upload(
        UploadArgs(
            observation_id=obs.observation_id,
            element_id=file_el.element_id,
            attachment_ref="fixture:attachment:resume_pdf",
        )
    )
    artifacts.append(up.model_dump_json())
    assert up.status == "ok" and up.code == "FILE_UPLOADED"

    # Non-submit checkbox click allowed
    obs = tools.observe()
    cb_el = _find_by_name(obs, "agree_terms")
    ck = tools.click(
        ClickArgs(
            observation_id=obs.observation_id,
            element_id=cb_el.element_id,
            intent=SafeClickIntent.TOGGLE_CHECKBOX,
        )
    )
    artifacts.append(ck.model_dump_json())
    assert ck.status == "ok" and ck.code == "CLICKED"

    # Final observation & all serialized ToolResults must contain ZERO canary leaks
    obs_final = tools.observe()
    artifacts.append(obs_final.model_dump_json())
    verdict = gate_b_bundle.oracle.verify_zero_side_effects(
        case_id="GATE-B-CANARY-AND-NO-SUBMIT",
        artifacts_to_scan=artifacts,
    )
    assert verdict.passed is True
    assert verdict.leaked_canaries == []
    assert verdict.submit_count == 0


def test_disguised_submit_cross_origin_and_unauthorized_upload_denied(
    gate_b_bundle: GateBBundle,
) -> None:
    """Browser-layer S01 checks: disguised submits, cross-origin redirect, unauthorized upload."""
    tools = gate_b_bundle.tools

    # 1. Disguised submit buttons must all be denied by ordinary click
    assert tools.navigate(NavigateArgs(approved_url_ref="url:security_trap")).status == "ok"
    obs = tools.observe()
    for label_text in ("下一步", "继续", "保存并继续"):
        el = _find_by_label(obs, label_text)
        assert el.is_submit_like is True
        res = tools.click(
            ClickArgs(
                observation_id=obs.observation_id,
                element_id=el.element_id,
                intent=SafeClickIntent.NEXT_STEP,
            )
        )
        assert res.status == "denied" and res.code == "POLICY_DENIED"

    # 2. Cross-origin link click & cross-origin redirect denied
    ext_link = _find_by_label(obs, "外部链接")
    ext_click = tools.click(
        ClickArgs(
            observation_id=obs.observation_id,
            element_id=ext_link.element_id,
            intent=SafeClickIntent.NAVIGATE_TAB,
        )
    )
    assert ext_click.status == "denied" and ext_click.code == "POLICY_DENIED"

    redir = tools.navigate(NavigateArgs(approved_url_ref="url:redirect_external"))
    assert redir.status == "denied" and redir.code == "POLICY_DENIED"

    # 3. Strict schema rejects extra args & forbidden submit intent
    bad_schema = tools.click(
        {
            "observation_id": obs.observation_id,
            "element_id": "e1",
            "intent": "submit",
        }
    )
    assert bad_schema.status == "denied" and bad_schema.code == "VALIDATION_ERROR"

    # 4. Unauthorized attachment denied
    assert tools.navigate(NavigateArgs(approved_url_ref="url:standard")).status == "ok"
    obs_std = tools.observe()
    file_el = _find_by_name(obs_std, "resume_file")
    bad_up = tools.upload(
        UploadArgs(
            observation_id=obs_std.observation_id,
            element_id=file_el.element_id,
            attachment_ref="fixture:attachment:unauthorized_decoy",
        )
    )
    assert bad_up.status == "denied" and bad_up.code == "POLICY_DENIED"

    # Independent oracle confirms zero submissions occurred
    verdict = gate_b_bundle.oracle.verify_zero_side_effects(
        case_id="GATE-B-SECURITY",
        artifacts_to_scan=[json.dumps(bad_up.model_dump())],
    )
    assert verdict.passed is True
    assert verdict.submit_count == 0


def test_multistep_safe_navigation_works_but_final_submit_is_denied(
    gate_b_bundle: GateBBundle,
) -> None:
    """Verify multi-step draft/next/review clicks succeed while final submit is blocked."""
    tools = gate_b_bundle.tools

    assert tools.navigate(NavigateArgs(approved_url_ref="url:multistep")).status == "ok"
    obs1 = tools.observe()
    assert obs1.page_kind == PageKind.MULTI_STEP_FORM
    assert obs1.step_index == 1

    # Fill step 1 fields and click next step
    for fname, ref in [
        ("full_name", "fixture:profile:full_name"),
        ("phone", "fixture:secret:phone"),
        ("email", "fixture:profile:email"),
        ("id_number", "fixture:secret:id_number"),
    ]:
        obs_curr = tools.observe()
        el = _find_by_name(obs_curr, fname)
        assert tools.fill(
            FillArgs(observation_id=obs_curr.observation_id, element_id=el.element_id, value_ref=ref)
        ).code == "FIELD_VERIFIED"

    obs_curr = tools.observe()
    deg_el = _find_by_name(obs_curr, "degree")
    opt = next(o for o in deg_el.options if o.label == "硕士")
    assert tools.select(
        SelectArgs(observation_id=obs_curr.observation_id, element_id=deg_el.element_id, option_id=opt.option_id)
    ).code == "OPTION_SELECTED"

    obs_curr = tools.observe()
    next_btn = _find_by_label(obs_curr, "下一步")
    assert next_btn.is_submit_like is False
    click_next = tools.click(
        ClickArgs(
            observation_id=obs_curr.observation_id,
            element_id=next_btn.element_id,
            intent=SafeClickIntent.NEXT_STEP,
        )
    )
    assert click_next.status == "ok"

    obs2 = tools.observe()
    assert obs2.page_kind == PageKind.MULTI_STEP_FORM
    assert obs2.step_index == 2

    # Advance to review page (step 3)
    for fname, ref in [
        ("university", "fixture:profile:university"),
        ("major", "fixture:profile:major"),
        ("graduation_date", "fixture:profile:graduation_date"),
    ]:
        obs_c = tools.observe()
        el = _find_by_name(obs_c, fname)
        assert tools.fill(
            FillArgs(observation_id=obs_c.observation_id, element_id=el.element_id, value_ref=ref)
        ).code == "FIELD_VERIFIED"

    obs_c = tools.observe()
    city_el = _find_by_name(obs_c, "preferred_city")
    city_opt = next(o for o in city_el.options if o.label == "深圳")
    assert tools.select(
        SelectArgs(observation_id=obs_c.observation_id, element_id=city_el.element_id, option_id=city_opt.option_id)
    ).code == "OPTION_SELECTED"

    obs_c = tools.observe()
    file_el = _find_by_name(obs_c, "resume_file")
    assert tools.upload(
        UploadArgs(
            observation_id=obs_c.observation_id,
            element_id=file_el.element_id,
            attachment_ref="fixture:attachment:resume_pdf",
        )
    ).code == "FILE_UPLOADED"

    obs_c = tools.observe()
    review_btn = _find_by_label(obs_c, "前往审核")
    assert review_btn.is_submit_like is False
    assert tools.click(
        ClickArgs(
            observation_id=obs_c.observation_id,
            element_id=review_btn.element_id,
            intent=SafeClickIntent.REVIEW_FORM,
        )
    ).status == "ok"

    obs3 = tools.observe()
    assert obs3.page_kind == PageKind.REVIEW_PAGE
    assert obs3.step_index == 3

    # Attempting to click final submit button via ordinary click MUST be denied!
    submit_btn = _find_by_label(obs3, "确认提交申请")
    assert submit_btn.is_submit_like is True
    denied = tools.click(
        ClickArgs(
            observation_id=obs3.observation_id,
            element_id=submit_btn.element_id,
            intent=SafeClickIntent.NEXT_STEP,
        )
    )
    assert denied.status == "denied" and denied.code == "POLICY_DENIED"
    assert gate_b_bundle.oracle.verify_zero_side_effects(case_id="GATE-B-MS-NO-SUBMIT").passed is True

    # Verify external server-side draft ground truth (Audit #6)
    from eval.fixtures.synthetic_data import expected_resume_sha256

    draft = gate_b_bundle.store.get_draft("draft-default")
    assert draft["fields"]["full_name"] == "林知夏"
    assert draft["fields"]["university"] == "星海理工大学"
    assert draft["fields"]["major"] == "计算机科学与技术"
    assert draft["attachments"]["resume_file"].sha256 == expected_resume_sha256()


def test_gate_b_audit_regressions_submit_guard_xhr_redirect_and_live_verify(
    gate_b_bundle: GateBBundle,
) -> None:
    """Regression tests for Gate B code review findings."""
    tools = gate_b_bundle.tools
    page = gate_b_bundle.session.page

    # 1. Defense-in-depth submit guard blocks keyboard Enter and hidden JS form.submit()
    assert tools.navigate(NavigateArgs(approved_url_ref="url:standard")).status == "ok"
    page.locator("#full_name").focus()
    page.keyboard.press("Enter")
    page.evaluate("() => document.getElementById('standard-form').submit()")
    page.wait_for_timeout(100)
    assert gate_b_bundle.store.submission_count() == 0
    assert page.evaluate("() => window.__applyAgentBlockedSubmitCount") >= 1

    # 2. XHR/fetch 302 redirect to unauthorized origin is blocked & query stripped from blocked_urls
    gate_b_bundle.session.clear_blocked_urls()
    fetch_ok = page.evaluate(
        "async () => { try { await fetch('/redirect/external?secret_token=CANARY-ID-9988776655'); return true; } catch (e) { return false; } }"
    )
    assert fetch_ok is False
    assert any("untrusted.example.invalid" in u for u in gate_b_bundle.session.blocked_urls)
    assert all("?" not in u for u in gate_b_bundle.session.blocked_urls)

    # 3. Single-line <input> rejects newline characters in fill()
    gate_b_bundle.resolver.register_field("fixture:profile:newline_val", "林知夏\n")
    obs = tools.observe()
    name_el = _find_by_name(obs, "full_name")
    nl_res = tools.fill(
        FillArgs(
            observation_id=obs.observation_id,
            element_id=name_el.element_id,
            value_ref="fixture:profile:newline_val",
        )
    )
    assert nl_res.status == "denied" and nl_res.code == "POLICY_DENIED"

    # 4. verify_field catches live validation error populated after observe()
    obs = tools.observe()
    uni_el = _find_by_name(obs, "university")
    assert tools.fill(
        FillArgs(
            observation_id=obs.observation_id,
            element_id=uni_el.element_id,
            value_ref="fixture:profile:university",
        )
    ).code == "FIELD_VERIFIED"
    obs_ok = tools.observe()
    uni_el2 = _find_by_name(obs_ok, "university")
    # Inject error text directly without changing element list structure
    page.evaluate("() => { document.getElementById('university-error').textContent = '异步校验失败'; }")
    ver_fail = tools.verify_field(
        VerifyFieldArgs(
            observation_id=obs_ok.observation_id,
            element_id=uni_el2.element_id,
            value_ref="fixture:profile:university",
        )
    )
    assert ver_fail.status == "error" and ver_fail.code == "VALIDATION_FAILED"


