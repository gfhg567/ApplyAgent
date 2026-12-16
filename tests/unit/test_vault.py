"""Tests for S02-02: AES-256-GCM Private Vault, AAD integrity, and OS Keyring (V01, V02)."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from backend.app.domain.exceptions import (
    PolicyDeniedError,
    VaultDecryptionError,
    VaultUnavailableError,
)
from backend.app.domain.models import SensitivityLevel
from backend.app.persistence.db import SQLiteDatabase
from backend.app.persistence.migrator import run_migrations
from backend.app.policy.redaction import RedactionGuard
from backend.app.vault.keyring_store import (
    InMemoryKeyringStore,
    OSKeyringStore,
    UnavailableKeyringStore,
    VaultKeyManager,
)
from backend.app.vault.service import PrivateVaultService
from eval.fixtures.synthetic_data import SYNTHETIC_PDF_BYTES, expected_resume_sha256


def test_v01_aes_gcm_encryption_aad_binding_and_zero_plaintext_on_disk(tmp_path: Path) -> None:
    """V01: Unique random nonces, AAD tamper rejection, attachment encryption, and 0 canary on disk."""
    db_path = tmp_path / "business.sqlite"
    db = SQLiteDatabase(db_path)
    run_migrations(db)

    redaction = RedactionGuard()
    key_mgr = VaultKeyManager(store=InMemoryKeyringStore())
    vault = PrivateVaultService(
        db=db,
        vault_dir=tmp_path / "vault",
        key_manager=key_mgr,
        redaction=redaction,
    )

    canary = "CANARY-ID-9988776655"
    s1 = vault.store_secret(record_key="id_number", plaintext=canary, sensitivity=SensitivityLevel.SECRET)
    s2 = vault.store_secret(record_key="id_number", plaintext=canary, sensitivity=SensitivityLevel.SECRET)
    assert s1.version == 1 and s2.version == 2

    # Distinct random nonces & ciphertexts even for identical plaintext
    with db.read_connection() as con:
        r1 = con.execute("SELECT nonce_b64, ciphertext_b64 FROM vault_secrets WHERE id = ?;", (s1.id,)).fetchone()
        r2 = con.execute("SELECT nonce_b64, ciphertext_b64 FROM vault_secrets WHERE id = ?;", (s2.id,)).fetchone()
        assert r1["nonce_b64"] != r2["nonce_b64"]
        assert r1["ciphertext_b64"] != r2["ciphertext_b64"]

    # Round-trip decryption succeeds
    plain, sens = vault.decrypt_secret(s1.vault_ref)
    assert plain == canary
    assert sens == SensitivityLevel.SECRET

    # Tampering with bound AAD field (version) directly in SQLite MUST fail AES-GCM decryption
    with db.transaction(immediate=True) as con:
        con.execute("UPDATE vault_secrets SET version = 99 WHERE id = ?;", (s1.id,))
    with pytest.raises(VaultDecryptionError):
        vault.decrypt_secret(s1.vault_ref)

    # Encrypted attachment storage & automatic temp cleanup
    att = vault.store_attachment(
        data=SYNTHETIC_PDF_BYTES,
        display_name="synthetic_resume.pdf",
        mime="application/pdf",
    )
    assert att.sha256 == expected_resume_sha256()

    temp_seen: Path | None = None
    with vault.materialize_temp_attachment(att.vault_ref) as tmp_file:
        temp_seen = tmp_file
        assert tmp_file.is_file()
        assert tmp_file.read_bytes() == SYNTHETIC_PDF_BYTES
    assert temp_seen is not None and not temp_seen.exists()

    # Fake PDF magic bytes rejected
    with pytest.raises(PolicyDeniedError):
        vault.store_attachment(data=b"NOT_A_PDF", display_name="bad.pdf", mime="application/pdf")

    # Zero plaintext canary or raw PDF header in SQLite main/WAL/vault .enc files
    for fpath in tmp_path.rglob("*"):
        if fpath.is_file():
            raw = fpath.read_bytes()
            assert canary.encode("utf-8") not in raw, f"Canary leaked in {fpath}"
            if fpath.suffix == ".enc":
                assert b"%PDF-1.4" not in raw, f"Raw PDF header leaked in {fpath}"

    # Delete attachment removes encrypted blob and blocks subsequent access
    assert vault.delete_attachment(att.vault_ref) is True
    assert not (tmp_path / "vault" / f"{att.id}.enc").exists()
    with pytest.raises(PolicyDeniedError):
        vault.get_attachment(att.vault_ref)


def test_v02_unavailable_keyring_forbids_plaintext_downgrade(tmp_path: Path) -> None:
    """V02: Missing/locked keyring raises VAULT_UNAVAILABLE and writes zero plaintext records."""
    db_path = tmp_path / "no_keyring.sqlite"
    db = SQLiteDatabase(db_path)
    run_migrations(db)

    vault = PrivateVaultService(
        db=db,
        vault_dir=tmp_path / "vault",
        key_manager=VaultKeyManager(store=UnavailableKeyringStore()),
        redaction=RedactionGuard(),
    )

    with pytest.raises(VaultUnavailableError) as exc_info:
        vault.store_secret(
            record_key="id_number",
            plaintext="CANARY-ID-9988776655",
            sensitivity=SensitivityLevel.SECRET,
        )
    assert exc_info.value.code == "VAULT_UNAVAILABLE"

    with db.read_connection() as con:
        assert con.execute("SELECT COUNT(*) FROM vault_secrets;").fetchone()[0] == 0
    assert b"CANARY-ID-9988776655" not in db_path.read_bytes()


def test_windows_os_keyring_live_roundtrip() -> None:
    """Verify native Windows Credential Manager roundtrip via OSKeyringStore and clean up."""
    store = OSKeyringStore()
    test_service = "ApplyAgent.TestSuite"
    test_account = f"smoke_{uuid.uuid4().hex[:10]}"
    try:
        store.set_secret(test_service, test_account, "synthetic-keyring-smoke-token")
        assert store.get_secret(test_service, test_account) == "synthetic-keyring-smoke-token"
    finally:
        store.delete_secret(test_service, test_account)
    assert store.get_secret(test_service, test_account) is None
