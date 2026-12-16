"""OS Keyring abstraction forbidding silent plaintext downgrade (06_TDD §8 / V02)."""

from __future__ import annotations

from typing import Protocol

import keyring
from keyring.backends import fail as fail_backend

from backend.app.domain.exceptions import VaultUnavailableError
from backend.app.vault.crypto import decode_key_b64, encode_key_b64, generate_master_key

DEFAULT_SERVICE_NAME = "ApplyAgent.LocalVault"
DEFAULT_KEY_ACCOUNT = "master_key_v1"


class KeyringStore(Protocol):
    """Minimal key storage contract for OS keyring or isolated test backends."""

    def get_secret(self, service: str, account: str) -> str | None: ...
    def set_secret(self, service: str, account: str, value: str) -> None: ...
    def delete_secret(self, service: str, account: str) -> None: ...


class OSKeyringStore:
    """Production keyring adapter backed by Windows Credential Manager / OS Keychain."""

    def _ensure_usable(self) -> None:
        try:
            kr = keyring.get_keyring()
        except Exception as exc:
            raise VaultUnavailableError(
                "OS keyring backend could not be initialized"
            ) from exc
        if isinstance(kr, fail_backend.Keyring):
            raise VaultUnavailableError(
                "No secure OS keyring backend available; refusing plaintext downgrade"
            )

    def get_secret(self, service: str, account: str) -> str | None:
        self._ensure_usable()
        try:
            return keyring.get_password(service, account)
        except Exception as exc:
            raise VaultUnavailableError(
                f"Failed to read master key from OS keyring: {type(exc).__name__}"
            ) from exc

    def set_secret(self, service: str, account: str, value: str) -> None:
        self._ensure_usable()
        try:
            keyring.set_password(service, account, value)
        except Exception as exc:
            raise VaultUnavailableError(
                f"Failed to store master key in OS keyring: {type(exc).__name__}"
            ) from exc

    def delete_secret(self, service: str, account: str) -> None:
        self._ensure_usable()
        try:
            keyring.delete_password(service, account)
        except keyring.errors.PasswordDeleteError:
            return
        except Exception as exc:
            raise VaultUnavailableError(
                f"Failed to delete key from OS keyring: {type(exc).__name__}"
            ) from exc


class InMemoryKeyringStore:
    """Isolated in-memory keyring for deterministic automated tests (never writes to disk)."""

    def __init__(self) -> None:
        self._data: dict[tuple[str, str], str] = {}

    def get_secret(self, service: str, account: str) -> str | None:
        return self._data.get((service, account))

    def set_secret(self, service: str, account: str, value: str) -> None:
        self._data[(service, account)] = value

    def delete_secret(self, service: str, account: str) -> None:
        self._data.pop((service, account), None)


class UnavailableKeyringStore:
    """Simulates a locked/missing OS keyring to verify strict VAULT_UNAVAILABLE refusal (V02)."""

    def get_secret(self, service: str, account: str) -> str | None:
        raise VaultUnavailableError("OS keyring unavailable; plaintext fallback forbidden")

    def set_secret(self, service: str, account: str, value: str) -> None:
        raise VaultUnavailableError("OS keyring unavailable; plaintext fallback forbidden")

    def delete_secret(self, service: str, account: str) -> None:
        raise VaultUnavailableError("OS keyring unavailable; plaintext fallback forbidden")


class VaultKeyManager:
    """Manages master AES-256 key lifecycle strictly via the configured KeyringStore."""

    def __init__(
        self,
        *,
        store: KeyringStore | None = None,
        service_name: str = DEFAULT_SERVICE_NAME,
        account_name: str = DEFAULT_KEY_ACCOUNT,
    ) -> None:
        self._store = store or OSKeyringStore()
        self._service = service_name
        self._account = account_name

    def get_or_create_master_key(self) -> bytes:
        existing = self._store.get_secret(self._service, self._account)
        if existing:
            return decode_key_b64(existing)
        key = generate_master_key()
        self._store.set_secret(self._service, self._account, encode_key_b64(key))
        return key

    def get_existing_master_key(self) -> bytes:
        existing = self._store.get_secret(self._service, self._account)
        if not existing:
            raise VaultUnavailableError("Vault master key not found in keyring")
        return decode_key_b64(existing)
