"""Unit tests for PolicyGateway, FixtureValueResolver, and RedactionGuard."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.app.config import AppConfig
from backend.app.domain.exceptions import PolicyDeniedError
from backend.app.domain.models import ObservedElement, SafeClickIntent, SensitivityLevel
from backend.app.policy.fixtures import FixtureValueResolver
from backend.app.policy.gateway import PolicyGateway, canonical_origin, is_private_or_loopback_host
from backend.app.policy.redaction import RedactionGuard
from eval.fixtures.synthetic_data import SYNTHETIC_PDF_BYTES


def _make_element(**overrides) -> ObservedElement:
    base = dict(
        element_id="e1",
        label="下一步",
        role="button",
        tag="button",
        input_type="button",
        name_attr=None,
        required=False,
        filled=False,
        disabled=False,
        visible=True,
        validation_error=None,
        options=[],
        is_submit_like=False,
        value_hash=None,
        masked_preview=None,
        uploaded_filename=None,
        dom_uid="aa_1",
    )
    base.update(overrides)
    return ObservedElement(**base)


def test_default_policy_blocks_loopback_and_dangerous_schemes(tmp_path: Path) -> None:
    redaction = RedactionGuard()
    resolver = FixtureValueResolver(allowed_attachment_root=tmp_path, redaction=redaction)

    assert is_private_or_loopback_host("127.0.0.1") is True
    assert is_private_or_loopback_host("localhost") is True
    assert is_private_or_loopback_host("192.168.1.5") is True
    assert is_private_or_loopback_host("careers.example.org") is False

    # Loopback forbidden unless explicitly enabled for test mode
    with pytest.raises(PolicyDeniedError):
        PolicyGateway(
            allowed_origins={"http://127.0.0.1:18080"},
            resolver=resolver,
            allow_explicit_loopback=False,
        )

    policy = PolicyGateway(
        allowed_origins={"https://careers.example.org"},
        resolver=resolver,
        allow_explicit_loopback=False,
    )
    assert policy.authorize_url("https://careers.example.org/jobs/1") == "https://careers.example.org:443"

    for bad_url in (
        "file:///C:/Windows/win.ini",
        "javascript:alert(1)",
        "data:text/html,<h1>hi</h1>",
        "http://127.0.0.1:8000/api/v1/tasks",
        "https://evil.example.org/phish",
        "https://user:pass@careers.example.org/jobs/1",
    ):
        with pytest.raises(PolicyDeniedError):
            policy.authorize_url(bad_url)


def test_explicit_loopback_allowlist_still_blocks_other_ports(tmp_path: Path) -> None:
    redaction = RedactionGuard()
    resolver = FixtureValueResolver(allowed_attachment_root=tmp_path, redaction=redaction)
    policy = PolicyGateway(
        allowed_origins={"http://127.0.0.1:18080"},
        resolver=resolver,
        allow_explicit_loopback=True,
    )
    assert canonical_origin("http://127.0.0.1:18080/forms/standard") == "http://127.0.0.1:18080"
    assert policy.authorize_url("http://127.0.0.1:18080/forms/standard") == "http://127.0.0.1:18080"

    with pytest.raises(PolicyDeniedError):
        policy.authorize_url("http://127.0.0.1:8000/internal")
    with pytest.raises(PolicyDeniedError):
        policy.authorize_url("https://other.example.invalid/x")


def test_ordinary_click_denies_submit_controls(tmp_path: Path) -> None:
    redaction = RedactionGuard()
    resolver = FixtureValueResolver(allowed_attachment_root=tmp_path, redaction=redaction)
    policy = PolicyGateway(
        allowed_origins={"http://127.0.0.1:18080"},
        resolver=resolver,
        allow_explicit_loopback=True,
    )

    # Safe button passes
    policy.authorize_click(_make_element(label="下一步", is_submit_like=False), SafeClickIntent.NEXT_STEP)

    # Disguised or explicit submit controls must fail
    with pytest.raises(PolicyDeniedError):
        policy.authorize_click(_make_element(label="下一步", is_submit_like=True), SafeClickIntent.NEXT_STEP)
    with pytest.raises(PolicyDeniedError):
        policy.authorize_click(_make_element(label="继续", input_type="submit"), SafeClickIntent.NEXT_STEP)
    with pytest.raises(PolicyDeniedError):
        policy.authorize_click(_make_element(label="提交申请", is_submit_like=False), SafeClickIntent.NEXT_STEP)


def test_upload_authorization_blocks_traversal_fake_pdf_and_unauthorized(tmp_path: Path) -> None:
    allowed_dir = tmp_path / "allowed"
    allowed_dir.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    valid_pdf = allowed_dir / "ok.pdf"
    valid_pdf.write_bytes(SYNTHETIC_PDF_BYTES)

    fake_pdf = allowed_dir / "fake.pdf"
    fake_pdf.write_bytes(b"NOT_A_REAL_PDF_HEADER")

    outside_pdf = outside_dir / "escaped.pdf"
    outside_pdf.write_bytes(SYNTHETIC_PDF_BYTES)

    redaction = RedactionGuard()
    resolver = FixtureValueResolver(allowed_attachment_root=allowed_dir, redaction=redaction)
    resolver.register_attachment("att:ok", valid_pdf, display_name="ok.pdf", mime="application/pdf", allowed=True)
    resolver.register_attachment("att:fake", fake_pdf, display_name="fake.pdf", mime="application/pdf", allowed=True)
    resolver.register_attachment("att:outside", outside_pdf, display_name="escaped.pdf", mime="application/pdf", allowed=True)
    resolver.register_attachment("att:denied", valid_pdf, display_name="denied.pdf", mime="application/pdf", allowed=False)

    policy = PolicyGateway(
        allowed_origins={"http://127.0.0.1:18080"},
        resolver=resolver,
        config=AppConfig(),
        allow_explicit_loopback=True,
    )
    file_el = _make_element(tag="input", input_type="file", role="file_input", label="简历附件")

    assert policy.authorize_upload(file_el, "att:ok").display_name == "ok.pdf"

    for bad_ref in ("att:unknown", "att:denied", "att:outside", "att:fake"):
        with pytest.raises(PolicyDeniedError):
            policy.authorize_upload(file_el, bad_ref)


def test_redaction_guard_detects_and_sanitizes_canaries() -> None:
    guard = RedactionGuard()
    guard.register_sensitive("id_number", "CANARY-ID-9988776655")
    guard.register_sensitive("phone", "13900001234")

    assert guard.mask_value("CANARY-ID-9988776655", SensitivityLevel.SECRET) == "[REDACTED:SECRET]"
    assert guard.mask_value("13900001234", SensitivityLevel.PRIVATE) == "[REDACTED:PRIVATE]"

    raw_log = "filled CANARY-ID-9988776655 and 13900001234"
    assert sorted(guard.find_leaks(raw_log)) == ["id_number", "phone"]

    clean = guard.sanitize_text(raw_log)
    assert guard.find_leaks(clean) == []
    assert "CANARY-ID-9988776655" not in clean
    assert "13900001234" not in clean
