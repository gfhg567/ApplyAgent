"""PyMuPDF-based PDF resume parser with page evidence and scanned-PDF detection (S02-03)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

import pymupdf

from backend.app.domain.models import SensitivityLevel

_MIN_EXTRACTABLE_CHARS = 15

_SIMPLE_LINE_PATTERNS: list[tuple[str, re.Pattern[str], SensitivityLevel]] = [
    ("full_name", re.compile(r"^(?:姓名|Name)\s*[:：]\s*(.+)$", re.IGNORECASE), SensitivityLevel.PUBLIC),
    ("phone", re.compile(r"^(?:手机号|手机|电话|Phone|Tel)\s*[:：]\s*(.+)$", re.IGNORECASE), SensitivityLevel.PRIVATE),
    ("email", re.compile(r"^(?:邮箱|电子邮箱|Email)\s*[:：]\s*(.+)$", re.IGNORECASE), SensitivityLevel.PUBLIC),
    ("id_number", re.compile(r"^(?:身份证号|身份证|ID\s*Number)\s*[:：]\s*(.+)$", re.IGNORECASE), SensitivityLevel.SECRET),
    ("preferred_city", re.compile(r"^(?:意向城市|期望城市|Preferred\s*City)\s*[:：]\s*(.+)$", re.IGNORECASE), SensitivityLevel.PUBLIC),
    ("summary", re.compile(r"^(?:自我评价|个人简介|Summary)\s*[:：]\s*(.+)$", re.IGNORECASE), SensitivityLevel.PUBLIC),
]

_EDU_FIELD_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("university", re.compile(r"^(?:毕业院校|学校|院校|University)\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("major", re.compile(r"^(?:专业|Major)\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("degree", re.compile(r"^(?:最高学历|学历|Degree)\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("graduation_date", re.compile(r"^(?:毕业时间|毕业年月|Graduation\s*Date)\s*[:：]\s*(.+)$", re.IGNORECASE)),
]

_EXP_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("work_experience", re.compile(r"^(?:实习经历|工作经历|Work\s*Experience)\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("project_experience", re.compile(r"^(?:项目经历|科研经历|Project\s*Experience)\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("award", re.compile(r"^(?:获奖情况|奖项|Award)\s*[:：]\s*(.+)$", re.IGNORECASE)),
]

_EMAIL_FALLBACK_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_FALLBACK_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")


@dataclass(frozen=True)
class ExtractedCandidateField:
    field_key: str
    entity_key: str
    value: str
    sensitivity: SensitivityLevel
    page_number: int
    evidence_snippet: str


@dataclass(frozen=True)
class ResumeParseResult:
    parse_status: Literal["parsed", "needs_manual_input", "failed"]
    page_count: int
    total_chars: int
    candidates: list[ExtractedCandidateField] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def parse_pdf_resume(pdf_bytes: bytes) -> ResumeParseResult:
    """Extract text and structured candidates from a PDF resume with page-level evidence.

    Guarantees:
    - Image-only/scanned PDFs return parse_status='needs_manual_input' with zero fabricated fields.
    - Missing dates remain omitted (never inferred or guessed).
    - Multiple education/work/project entries receive distinct entity_keys (edu_1, edu_2, ...).
    """
    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:
        return ResumeParseResult(
            parse_status="failed",
            page_count=0,
            total_chars=0,
            warnings=[f"Failed to open PDF: {type(exc).__name__}"],
        )

    try:
        page_count = len(doc)
        pages_lines: list[tuple[int, list[str]]] = []
        total_printable = 0

        for idx in range(page_count):
            text = doc[idx].get_text("text") or ""
            stripped_chars = re.sub(r"\s+", "", text)
            total_printable += len(stripped_chars)
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            pages_lines.append((idx + 1, lines))
    finally:
        doc.close()

    if total_printable < _MIN_EXTRACTABLE_CHARS:
        return ResumeParseResult(
            parse_status="needs_manual_input",
            page_count=page_count,
            total_chars=total_printable,
            candidates=[],
            warnings=[
                "PDF contains no reliable extractable text (likely scanned image); manual input required"
            ],
        )

    candidates: list[ExtractedCandidateField] = []
    seen_self_keys: set[str] = set()
    edu_idx = 0
    current_edu_fields: set[str] = set()
    exp_counters: dict[str, int] = {"work_experience": 0, "project_experience": 0, "award": 0}

    for page_no, lines in pages_lines:
        for line in lines:
            matched_any = False

            # 1. Self-level simple fields
            for field_key, pat, sens in _SIMPLE_LINE_PATTERNS:
                m = pat.match(line)
                if m:
                    val = m.group(1).strip()
                    if val and field_key not in seen_self_keys:
                        seen_self_keys.add(field_key)
                        candidates.append(
                            ExtractedCandidateField(
                                field_key=field_key,
                                entity_key="self",
                                value=val,
                                sensitivity=sens,
                                page_number=page_no,
                                evidence_snippet=line[:120],
                            )
                        )
                    matched_any = True
                    break
            if matched_any:
                continue

            # 2. Education fields (supports multiple education blocks -> edu_1, edu_2, ...)
            for field_key, pat in _EDU_FIELD_PATTERNS:
                m = pat.match(line)
                if m:
                    val = m.group(1).strip()
                    if val:
                        if edu_idx == 0 or field_key in current_edu_fields:
                            edu_idx += 1
                            current_edu_fields = set()
                        current_edu_fields.add(field_key)
                        candidates.append(
                            ExtractedCandidateField(
                                field_key=field_key,
                                entity_key=f"edu_{edu_idx}",
                                value=val,
                                sensitivity=SensitivityLevel.PUBLIC,
                                page_number=page_no,
                                evidence_snippet=line[:120],
                            )
                        )
                    matched_any = True
                    break
            if matched_any:
                continue

            # 3. Repeatable work/project/award entries
            for field_key, pat in _EXP_PATTERNS:
                m = pat.match(line)
                if m:
                    val = m.group(1).strip()
                    if val:
                        exp_counters[field_key] += 1
                        prefix = {
                            "work_experience": "work",
                            "project_experience": "proj",
                            "award": "award",
                        }[field_key]
                        candidates.append(
                            ExtractedCandidateField(
                                field_key=field_key,
                                entity_key=f"{prefix}_{exp_counters[field_key]}",
                                value=val,
                                sensitivity=SensitivityLevel.PUBLIC,
                                page_number=page_no,
                                evidence_snippet=line[:120],
                            )
                        )
                    matched_any = True
                    break
            if matched_any:
                continue

            # 4. Fallback pattern extraction for unlabeled email / phone
            if "email" not in seen_self_keys:
                em = _EMAIL_FALLBACK_RE.search(line)
                if em:
                    seen_self_keys.add("email")
                    candidates.append(
                        ExtractedCandidateField(
                            field_key="email",
                            entity_key="self",
                            value=em.group(0),
                            sensitivity=SensitivityLevel.PUBLIC,
                            page_number=page_no,
                            evidence_snippet=line[:120],
                        )
                    )
            if "phone" not in seen_self_keys:
                pm = _PHONE_FALLBACK_RE.search(line)
                if pm:
                    seen_self_keys.add("phone")
                    candidates.append(
                        ExtractedCandidateField(
                            field_key="phone",
                            entity_key="self",
                            value=pm.group(1),
                            sensitivity=SensitivityLevel.PRIVATE,
                            page_number=page_no,
                            evidence_snippet=line[:120],
                        )
                    )

    return ResumeParseResult(
        parse_status="parsed",
        page_count=page_count,
        total_chars=total_printable,
        candidates=candidates,
        warnings=[],
    )
