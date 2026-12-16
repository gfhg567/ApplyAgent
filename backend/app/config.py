"""Runtime configuration for ApplyAgent Sprint 01."""

from __future__ import annotations

import re
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field, field_validator

PROFILE_NAME_PATTERN = r"^[a-z0-9][a-z0-9-]{0,31}$"
_PROFILE_NAME_RE = re.compile(PROFILE_NAME_PATTERN)


class AppConfig(BaseModel):
    """Strict runtime configuration with loopback-only & proxy-bypass defaults."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    app_data_dir: Path = Field(default=Path("app-data"))
    db_filename: str = Field(default="business.sqlite")
    checkpoints_db_filename: str = Field(default="checkpoints.sqlite")

    # Localhost service binding (AGENTS.md §3 / ADR-006: loopback only)
    mock_ats_host: str = Field(default="127.0.0.1")
    mock_ats_port: int = Field(default=18080, ge=0, le=65535)
    api_host: str = Field(default="127.0.0.1")
    api_port: int = Field(default=18787, ge=0, le=65535)
    sse_heartbeat_seconds: float = Field(default=15.0, ge=0.1, le=120.0)

    # Browser settings
    headless: bool = Field(default=True)
    slow_mo_ms: int = Field(default=0, ge=0, le=5_000)
    browser_timeout_ms: int = Field(default=10_000, ge=500, le=120_000)
    navigation_timeout_ms: int = Field(default=15_000, ge=500, le=120_000)
    bypass_proxy_for_loopback: bool = Field(default=True)

    # Sprint 05: optional isolated persistent Chromium profile under
    # `app-data/browser-profiles/<name>` (never inside git/eval/logs).
    # None keeps the default ephemeral context used by Mock ATS and tests.
    persistent_browser_profile: str | None = Field(default=None)
    browser_profiles_dirname: str = Field(default="browser-profiles", min_length=1, max_length=64)

    @field_validator("persistent_browser_profile")
    @classmethod
    def _validate_profile_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _PROFILE_NAME_RE.fullmatch(value):
            raise ValueError(
                f"Invalid browser profile name '{value}': use lowercase letters, digits or '-' (max 32 chars)"
            )
        return value

    # Action budgets (06_TDD §4 / 08_Agent §10)
    max_actions_per_page: int = Field(default=30, ge=1, le=200)
    max_same_failure_retries: int = Field(default=2, ge=0, le=10)
    max_no_progress_steps: int = Field(default=3, ge=1, le=20)

    # Upload guardrails
    max_upload_bytes: int = Field(default=5 * 1024 * 1024, ge=1024)
    allowed_upload_mimes: tuple[str, ...] = Field(
        default=(
            "application/pdf",
            "text/plain",
            "image/png",
            "image/jpeg",
        )
    )

    @property
    def db_path(self) -> Path:
        return self.app_data_dir / self.db_filename

    @property
    def checkpoints_db_path(self) -> Path:
        return self.app_data_dir / self.checkpoints_db_filename

    @property
    def browser_profiles_dir(self) -> Path:
        return self.app_data_dir / self.browser_profiles_dirname
