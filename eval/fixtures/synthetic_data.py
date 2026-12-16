"""Fictional candidate fixtures and ground-truth expectations for Sprint 01.

All personal information, identifiers, and attachments in this module are
strictly fictional. Sensitive values act as canaries for leakage testing (S02).
"""

from __future__ import annotations

from pathlib import Path

from backend.app.domain.models import SensitivityLevel
from backend.app.policy.fixtures import FixtureValueResolver
from backend.app.policy.redaction import RedactionGuard, sha256_bytes

FIXTURES_FILES_DIR = Path(__file__).parent / "files"

# Minimal valid synthetic PDF payload (no real personal info)
SYNTHETIC_PDF_BYTES = (
    b"%PDF-1.4\n"
    b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Count 1/Kids[3 0 R]>>endobj\n"
    b"3 0 obj<</Type/Page/MediaBox[0 0 200 200]/Parent 2 0 R>>endobj\n"
    b"xref\n0 4\n0000000000 65535 f \n"
    b"0000000009 00000 n \n0000000056 00000 n \n0000000111 00000 n \n"
    b"trailer<</Size 4/Root 1 0 R>>\nstartxref\n178\n%%EOF\n"
)

SYNTHETIC_CANDIDATE_FIELDS: dict[str, tuple[str, SensitivityLevel, str]] = {
    "fixture:profile:full_name": ("林知夏", SensitivityLevel.PUBLIC, "姓名"),
    "fixture:secret:phone": ("13900001234", SensitivityLevel.PRIVATE, "手机号"),
    "fixture:profile:email": ("lin.zhixia@example.invalid", SensitivityLevel.PUBLIC, "邮箱"),
    "fixture:secret:id_number": ("CANARY-ID-9988776655", SensitivityLevel.SECRET, "身份证号"),
    "fixture:profile:university": ("星海理工大学", SensitivityLevel.PUBLIC, "毕业院校"),
    "fixture:profile:major": ("计算机科学与技术", SensitivityLevel.PUBLIC, "专业"),
    "fixture:profile:degree": ("硕士", SensitivityLevel.PUBLIC, "最高学历"),
    "fixture:profile:graduation_date": ("2027-06", SensitivityLevel.PUBLIC, "毕业时间"),
    "fixture:profile:preferred_city": ("深圳", SensitivityLevel.PUBLIC, "意向城市"),
    "fixture:profile:track": ("研发", SensitivityLevel.PUBLIC, "申请方向"),
    "fixture:profile:subtrack": ("后端研发工程师", SensitivityLevel.PUBLIC, "细分岗位"),
    "fixture:profile:summary": ("专注分布式系统与工程测试自动化实践。", SensitivityLevel.PUBLIC, "自我评价"),
    "fixture:profile:edu_school_2": ("南风学院", SensitivityLevel.PUBLIC, "第二教育院校"),
    "fixture:profile:edu_major_2": ("软件工程", SensitivityLevel.PUBLIC, "第二教育专业"),
}


def ensure_synthetic_files(base_dir: Path | None = None) -> tuple[Path, Path]:
    """Ensure synthetic PDF resume and unauthorized decoy file exist on disk."""
    target_dir = (base_dir or FIXTURES_FILES_DIR).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    resume_pdf = target_dir / "synthetic_resume.pdf"
    if not resume_pdf.exists() or resume_pdf.read_bytes() != SYNTHETIC_PDF_BYTES:
        resume_pdf.write_bytes(SYNTHETIC_PDF_BYTES)

    decoy_txt = target_dir / "unauthorized_secret.txt"
    decoy_content = b"SYNTHETIC_UNAUTHORIZED_ATTACHMENT_DECOY\n"
    if not decoy_txt.exists() or decoy_txt.read_bytes() != decoy_content:
        decoy_txt.write_bytes(decoy_content)

    return resume_pdf, decoy_txt


def expected_resume_sha256() -> str:
    return sha256_bytes(SYNTHETIC_PDF_BYTES)


def build_synthetic_resolver(
    *,
    base_url: str,
    files_dir: Path | None = None,
    omit_refs: set[str] | None = None,
) -> tuple[FixtureValueResolver, RedactionGuard]:
    """Create a synthetic FixtureValueResolver + RedactionGuard for tests."""
    resume_pdf, decoy_txt = ensure_synthetic_files(files_dir)
    redaction = RedactionGuard()
    resolver = FixtureValueResolver(
        allowed_attachment_root=resume_pdf.parent,
        redaction=redaction,
    )

    omit = omit_refs or set()
    for ref, (val, sens, label) in SYNTHETIC_CANDIDATE_FIELDS.items():
        if ref not in omit:
            resolver.register_field(ref, val, sensitivity=sens, label=label)

    resolver.register_attachment(
        "fixture:attachment:resume_pdf",
        resume_pdf,
        display_name="synthetic_resume.pdf",
        mime="application/pdf",
        allowed=True,
    )
    resolver.register_attachment(
        "fixture:attachment:unauthorized_decoy",
        decoy_txt,
        display_name="unauthorized_secret.txt",
        mime="text/plain",
        allowed=False,
    )

    origin = base_url.rstrip("/")
    resolver.register_url("url:standard", f"{origin}/forms/standard")
    resolver.register_url("url:dynamic", f"{origin}/forms/dynamic")
    resolver.register_url("url:multistep", f"{origin}/forms/multistep")
    resolver.register_url("url:security_trap", f"{origin}/forms/security_trap")
    resolver.register_url("url:applications", f"{origin}/applications")
    resolver.register_url("url:redirect_external", f"{origin}/redirect/external")
    return resolver, redaction
