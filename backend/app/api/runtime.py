"""Application runtime container wiring persistence, vault, memory, registry, checkpoints & worker."""

from __future__ import annotations

from urllib.parse import urlsplit

from backend.app.api.security import generate_session_token
from backend.app.config import AppConfig
from backend.app.memory.memory_service import MemoryService
from backend.app.memory.profile_service import ProfileService
from backend.app.memory.resolver import VaultProfileMemoryResolver, build_live_field_map
from backend.app.persistence.checkpoints import LangGraphCheckpointManager
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.idempotency import IdempotencyStore
from backend.app.persistence.migrator import run_migrations
from backend.app.persistence.repositories import TaskRecord, TaskStore
from backend.app.policy.redaction import RedactionGuard
from backend.app.registry.service import CompanyRegistryService
from backend.app.tasks.worker import RunnerFn, SingleTaskWorker
from backend.app.vault.keyring_store import KeyringStore, VaultKeyManager
from backend.app.vault.service import PrivateVaultService


class AppRuntime:
    """Owns the full backend service graph for the local FastAPI server."""

    def __init__(
        self,
        *,
        config: AppConfig | None = None,
        keyring_store: KeyringStore | None = None,
        session_token: str | None = None,
        allow_explicit_loopback: bool = False,
        custom_runner: RunnerFn | None = None,
        applications_url_by_origin: dict[str, str] | None = None,
    ) -> None:
        self.config = config or AppConfig()
        self.config.app_data_dir.mkdir(parents=True, exist_ok=True)
        self.allow_explicit_loopback = allow_explicit_loopback
        self.session_token = session_token or generate_session_token()

        self.redaction = RedactionGuard()
        self.redaction.register_sensitive("api_session_token", self.session_token)

        self.db = SQLiteDatabase(self.config.db_path)
        run_migrations(self.db)

        self.checkpoints = LangGraphCheckpointManager(self.config.checkpoints_db_path)
        self.vault = PrivateVaultService(
            db=self.db,
            vault_dir=self.config.app_data_dir / "vault",
            key_manager=VaultKeyManager(store=keyring_store),
            redaction=self.redaction,
            config=self.config,
        )
        self.profile = ProfileService(
            db=self.db, vault=self.vault, redaction=self.redaction
        )
        self.memory = MemoryService(
            db=self.db, vault=self.vault, redaction=self.redaction
        )
        self.registry = CompanyRegistryService(self.db)
        self.store = TaskStore(self.db, redaction=self.redaction)
        self.idempotency = IdempotencyStore(self.db, redaction=self.redaction)
        self.resolver = VaultProfileMemoryResolver(
            vault=self.vault,
            profile=self.profile,
            memory=self.memory,
            redaction=self.redaction,
        )
        self._applications_url_by_origin = dict(applications_url_by_origin or {})

        self.worker = SingleTaskWorker(
            store=self.store,
            resolver=self.resolver,
            redaction=self.redaction,
            config=self.config,
            memory_service=self.memory,
            checkpoint_manager=self.checkpoints,
            field_map_provider=self._build_field_map_for_task,
            custom_runner=custom_runner,
            allow_explicit_loopback=allow_explicit_loopback,
        )

    def _build_field_map_for_task(self, task: TaskRecord) -> dict[str, tuple[str, str]] | None:
        ref = task.profile_fixture_ref or ""
        if ref and not ref.startswith("fixture:") and ref != "live:default":
            try:
                rv = self.profile.get_resume_version(ref)
                return build_live_field_map(str(rv["vault_ref"]))
            except Exception:
                return build_live_field_map("")
        if ref == "live:default":
            return build_live_field_map("")
        return None

    def register_task_urls(self, task_id: str, apply_url: str) -> str:
        """Register the task's approved apply_url and origin /applications check URL in resolver."""
        url_ref = f"url:task:{task_id}"
        self.resolver.register_url(url_ref, apply_url)
        parsed = urlsplit(apply_url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        apps_url = self._applications_url_by_origin.get(origin) or f"{origin}/applications"
        self.resolver.register_url("url:applications", apps_url)
        return url_ref

    def start(self) -> None:
        self.worker.start()

    def stop(self) -> None:
        self.worker.stop()
        self.checkpoints.close()

    def __enter__(self) -> AppRuntime:
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()
