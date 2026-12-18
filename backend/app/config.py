"""Runtime configuration for ApplyAgent Sprint 01."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

PROFILE_NAME_PATTERN = r"^[a-z0-9][a-z0-9-]{0,31}$"
_PROFILE_NAME_RE = re.compile(PROFILE_NAME_PATTERN)


def _canonical_https_origin(value: str) -> str:
    parsed = urlsplit(value.strip())
    if (
        parsed.scheme.lower() != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
    ):
        raise ValueError(f"Real-site pilot origin must be a bare https origin: {value!r}")
    port = parsed.port or 443
    return f"https://{parsed.hostname.lower()}:{port}"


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
    # Optional Playwright browser channel override ('msedge' / 'chrome'); None auto-detects
    # Playwright Chromium first, then system Edge/Chrome.
    browser_channel: str | None = Field(default=None)

    # Sprint 05 real-site pilot: default OFF; exact https origin allowlist for chosen targets.
    real_site_pilot: bool = Field(default=False)
    real_site_allowed_origins: tuple[str, ...] = Field(
        default=(
            "https://aihuanxin.cn:443",
            "https://cmhk.zhiye.com:443",
        ),
        max_length=20,
    )
    # Static/API support origins needed by allowlisted target pages (never valid as job URLs).
    real_site_resource_origins: tuple[str, ...] = Field(
        default=(
            "https://acdn.bstatics.com:443",
            "https://portal-oss.zhiye.com:443",
            "https://stcms.beisen.com:443",
            "https://tara-frontend.italent.cn:443",
            "https://const.italent.cn:443",
            "https://tcdn.bstatics.com:443",
            "https://clouddfiles2.italent.cn:443",
        ),
        max_length=30,
    )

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

    @field_validator("browser_channel")
    @classmethod
    def _validate_browser_channel(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if value not in ("msedge", "chrome"):
            raise ValueError("browser_channel must be 'msedge' or 'chrome'")
        return value

    @field_validator("discovery_profile_name")
    @classmethod
    def _validate_discovery_profile_name(cls, value: str) -> str:
        if not _PROFILE_NAME_RE.fullmatch(value):
            raise ValueError(
                f"Invalid browser profile name '{value}': use lowercase letters, digits or '-' (max 32 chars)"
            )
        return value

    @field_validator("discovery_mock_base_url")
    @classmethod
    def _validate_discovery_mock_base_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        parsed = urlsplit(value.strip())
        host = (parsed.hostname or "").lower()
        if (
            parsed.scheme.lower() not in ("http", "https")
            or host not in ("127.0.0.1", "localhost", "::1")
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path not in ("", "/")
        ):
            raise ValueError("discovery_mock_base_url must be a loopback http(s) origin")
        return value.strip().rstrip("/")

    @field_validator("real_site_allowed_origins")
    @classmethod
    def _validate_real_site_origins(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(_canonical_https_origin(v) for v in values))

    @field_validator("real_site_resource_origins")
    @classmethod
    def _validate_real_site_resource_origins(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(_canonical_https_origin(v) for v in values))

    @property
    def real_site_worker_origins(self) -> frozenset[str]:
        """Exact browser-session whitelist used only while the real-site pilot is enabled."""
        return frozenset(self.real_site_allowed_origins) | frozenset(self.real_site_resource_origins)

    # Step 2 task pool: concurrent tasks sharing one visible browser window (tabs).
    max_concurrent_tasks: int = Field(default=2, ge=1, le=8)

    # Job discovery (找工作): read-only multi-source job search.
    # Mock sources are injected only in local-mock/demo mode and restricted to loopback.
    discovery_mock_base_url: str | None = Field(default=None)
    discovery_http_timeout_seconds: float = Field(default=8.0, ge=1.0, le=30.0)
    discovery_browser_wait_ms: int = Field(default=1500, ge=0, le=15000)
    discovery_browser_headless: bool = Field(default=False)
    discovery_min_interval_seconds: float = Field(default=1.0, ge=0.0, le=30.0)
    discovery_profile_name: str = Field(default="job-discovery")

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
