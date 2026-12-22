"""PrivateVaultService: encrypted secrets, encrypted attachments, and safe temp materialization (S02-02)."""

from __future__ import annotations

import json
import tempfile
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from backend.app.config import AppConfig
from backend.app.domain.exceptions import (
    ApplyAgentError,
    PolicyDeniedError,
    VaultDecryptionError,
)
from backend.app.domain.models import SensitivityLevel
from backend.app.persistence.db import SQLiteDatabase
from backend.app.policy.redaction import RedactionGuard, sha256_bytes
from backend.app.vault.crypto import decrypt_bytes, encrypt_bytes
from backend.app.vault.keyring_store import VaultKeyManager


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _secret_aad(record_id: str, record_key: str, version: int) -> bytes:
    """Bind ciphertext to exact (record_id, record_key, version) via AES-GCM AAD."""
    return f"vault_secret|{record_id}|{record_key}|v{version}".encode("utf-8")


def _attachment_aad(vault_ref: str, sha256_hex: str, mime: str) -> bytes:
    return f"vault_attachment|{vault_ref}|{sha256_hex}|{mime}".encode("utf-8")


@dataclass(frozen=True)
class StoredVaultSecret:
    id: str
    vault_ref: str
    record_key: str
    version: int
    sensitivity: SensitivityLevel
    created_at: str


@dataclass(frozen=True)
class StoredVaultAttachment:
    id: str
    vault_ref: str
    display_name: str
    mime: str
    size_bytes: int
    sha256: str
    purpose: str
    status: str
    created_at: str


class PrivateVaultService:
    """Local encrypted store for sensitive values and attachments (06_TDD §8 / 07_DB §10)."""

    def __init__(
        self,
        *,
        db: SQLiteDatabase,
        vault_dir: Path,
        key_manager: VaultKeyManager,
        redaction: RedactionGuard,
        config: AppConfig | None = None,
    ) -> None:
        self._db = db
        self._vault_dir = vault_dir.resolve()
        self._vault_dir.mkdir(parents=True, exist_ok=True)
        self._key_manager = key_manager
        self._redaction = redaction
        self._config = config or AppConfig()

    @property
    def vault_dir(self) -> Path:
        return self._vault_dir

    # --- Encrypted Private/Secret Field Values ---

    def store_secret(
        self,
        *,
        record_key: str,
        plaintext: str,
        sensitivity: SensitivityLevel = SensitivityLevel.SECRET,
    ) -> StoredVaultSecret:
        if sensitivity not in (SensitivityLevel.PRIVATE, SensitivityLevel.SECRET):
            raise PolicyDeniedError(
                "Vault secret storage is reserved for private/secret sensitivity levels"
            )
        if not plaintext:
            raise PolicyDeniedError("Cannot store an empty secret in vault")

        key = self._key_manager.get_or_create_master_key()
        # Internal vault references (e.g. photo -> vault:attachment:...) are not secrets themselves.
        if not plaintext.startswith(("vault:attachment:", "vault:secret:")):
            self._redaction.register_sensitive(f"vault:{record_key}", plaintext)

        now = _iso_now()
        secret_id = f"sec-{uuid.uuid4().hex[:12]}"

        with self._db.transaction(immediate=True) as con:
            row = con.execute(
                "SELECT COALESCE(MAX(version), 0) AS m FROM vault_secrets WHERE record_key = ?;",
                (record_key,),
            ).fetchone()
            version = int(row["m"]) + 1
            aad = _secret_aad(secret_id, record_key, version)
            nonce_b64, ct_b64 = encrypt_bytes(key, plaintext.encode("utf-8"), aad=aad)
            con.execute(
                """
                INSERT INTO vault_secrets (
                    id, record_key, version, sensitivity, nonce_b64, ciphertext_b64, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (secret_id, record_key, version, sensitivity.value, nonce_b64, ct_b64, now),
            )

        return StoredVaultSecret(
            id=secret_id,
            vault_ref=f"vault:secret:{secret_id}",
            record_key=record_key,
            version=version,
            sensitivity=sensitivity,
            created_at=now,
        )

    def decrypt_secret(self, vault_ref: str) -> tuple[str, SensitivityLevel]:
        """Locally decrypt a vault_ref after verifying AES-GCM AAD binding."""
        if not vault_ref.startswith("vault:secret:"):
            raise PolicyDeniedError(f"Invalid vault secret ref: {vault_ref}")
        secret_id = vault_ref.removeprefix("vault:secret:")
        key = self._key_manager.get_existing_master_key()

        with self._db.read_connection() as con:
            row = con.execute(
                "SELECT * FROM vault_secrets WHERE id = ?;", (secret_id,)
            ).fetchone()
        if row is None:
            raise ApplyAgentError(
                code="RESOURCE_NOT_FOUND",
                safe_message=f"Vault secret '{vault_ref}' not found",
            )

        aad = _secret_aad(row["id"], row["record_key"], int(row["version"]))
        plaintext_bytes = decrypt_bytes(
            key, row["nonce_b64"], row["ciphertext_b64"], aad=aad
        )
        plaintext = plaintext_bytes.decode("utf-8")
        sens = SensitivityLevel(row["sensitivity"])
        if not plaintext.startswith(("vault:attachment:", "vault:secret:")):
            self._redaction.register_sensitive(vault_ref, plaintext)
        return plaintext, sens

    def delete_secret(self, vault_ref: str) -> bool:
        if not vault_ref.startswith("vault:secret:"):
            return False
        secret_id = vault_ref.removeprefix("vault:secret:")
        with self._db.transaction(immediate=True) as con:
            cur = con.execute("DELETE FROM vault_secrets WHERE id = ?;", (secret_id,))
            return cur.rowcount > 0

    # --- Encrypted Attachments ---

    def store_attachment(
        self,
        *,
        data: bytes,
        display_name: str,
        mime: str,
        purpose: str = "resume",
    ) -> StoredVaultAttachment:
        if len(data) == 0 or len(data) > self._config.max_upload_bytes:
            raise PolicyDeniedError(
                "Attachment size out of allowed bounds", code="FILE_TOO_LARGE"
            )
        if mime not in self._config.allowed_upload_mimes:
            raise PolicyDeniedError(
                f"Unsupported attachment MIME: {mime}", code="UNSUPPORTED_FILE"
            )
        if mime == "application/pdf" and not data.startswith(b"%PDF-"):
            raise PolicyDeniedError(
                "Attachment payload does not match PDF magic bytes",
                code="UNSUPPORTED_FILE",
            )

        key = self._key_manager.get_or_create_master_key()
        att_id = f"att-{uuid.uuid4().hex[:12]}"
        vault_ref = f"vault:attachment:{att_id}"
        digest = sha256_bytes(data)
        aad = _attachment_aad(vault_ref, digest, mime)
        nonce_b64, ct_b64 = encrypt_bytes(key, data, aad=aad)

        blob_path = self._vault_dir / f"{att_id}.enc"
        envelope = {
            "vault_ref": vault_ref,
            "sha256": digest,
            "mime": mime,
            "nonce_b64": nonce_b64,
            "ciphertext_b64": ct_b64,
        }
        blob_path.write_text(json.dumps(envelope, sort_keys=True), encoding="utf-8")

        now = _iso_now()
        safe_name = Path(display_name).name
        with self._db.transaction(immediate=True) as con:
            con.execute(
                """
                INSERT INTO attachments (
                    id, vault_ref, display_name, mime, size_bytes, sha256, purpose, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?);
                """,
                (att_id, vault_ref, safe_name, mime, len(data), digest, purpose, now),
            )

        return StoredVaultAttachment(
            id=att_id,
            vault_ref=vault_ref,
            display_name=safe_name,
            mime=mime,
            size_bytes=len(data),
            sha256=digest,
            purpose=purpose,
            status="active",
            created_at=now,
        )

    def get_attachment(self, vault_ref_or_id: str) -> StoredVaultAttachment:
        with self._db.read_connection() as con:
            row = con.execute(
                "SELECT * FROM attachments WHERE vault_ref = ? OR id = ?;",
                (vault_ref_or_id, vault_ref_or_id),
            ).fetchone()
        if row is None or row["status"] != "active":
            raise PolicyDeniedError(
                f"Attachment '{vault_ref_or_id}' is not active or not authorized"
            )
        return StoredVaultAttachment(
            id=row["id"],
            vault_ref=row["vault_ref"],
            display_name=row["display_name"],
            mime=row["mime"],
            size_bytes=int(row["size_bytes"]),
            sha256=row["sha256"],
            purpose=row["purpose"],
            status=row["status"],
            created_at=row["created_at"],
        )

    def list_attachments(self, *, purpose_prefix: str | None = None) -> list[StoredVaultAttachment]:
        """List active attachments, optionally narrowed by purpose prefix (never returns bytes/plaintext)."""
        clauses = ["status = 'active'"]
        params: list[object] = []
        if purpose_prefix:
            clauses.append("purpose LIKE ?")
            params.append(f"{purpose_prefix}%")
        with self._db.read_connection() as con:
            rows = con.execute(
                f"""
                SELECT * FROM attachments
                WHERE {' AND '.join(clauses)}
                ORDER BY created_at DESC, id DESC;
                """,
                params,
            ).fetchall()
        return [
            StoredVaultAttachment(
                id=row["id"],
                vault_ref=row["vault_ref"],
                display_name=row["display_name"],
                mime=row["mime"],
                size_bytes=int(row["size_bytes"]),
                sha256=row["sha256"],
                purpose=row["purpose"],
                status=row["status"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def decrypt_attachment_bytes(self, vault_ref: str) -> tuple[StoredVaultAttachment, bytes]:
        att = self.get_attachment(vault_ref)
        blob_path = (self._vault_dir / f"{att.id}.enc").resolve()
        try:
            blob_path.relative_to(self._vault_dir)
        except ValueError as exc:
            raise PolicyDeniedError("Vault attachment path traversal blocked") from exc
        if not blob_path.is_file():
            raise VaultDecryptionError(f"Encrypted blob missing for {att.vault_ref}")

        key = self._key_manager.get_existing_master_key()
        envelope = json.loads(blob_path.read_text(encoding="utf-8"))
        aad = _attachment_aad(att.vault_ref, att.sha256, att.mime)
        plaintext = decrypt_bytes(
            key, envelope["nonce_b64"], envelope["ciphertext_b64"], aad=aad
        )
        if sha256_bytes(plaintext) != att.sha256:
            raise VaultDecryptionError("Decrypted attachment SHA-256 mismatch")
        return att, plaintext

    @contextmanager
    def materialize_temp_attachment(self, vault_ref: str) -> Iterator[Path]:
        """Decrypt attachment to an ephemeral temp file and guarantee cleanup after upload."""
        att, data = self.decrypt_attachment_bytes(vault_ref)
        with tempfile.TemporaryDirectory(prefix="applyagent_att_") as tmp_dir:
            temp_path = Path(tmp_dir) / att.display_name
            temp_path.write_bytes(data)
            try:
                yield temp_path
            finally:
                try:
                    if temp_path.exists():
                        temp_path.unlink()
                except OSError:
                    pass

    def delete_attachment(self, vault_ref_or_id: str) -> bool:
        with self._db.transaction(immediate=True) as con:
            row = con.execute(
                "SELECT id FROM attachments WHERE vault_ref = ? OR id = ?;",
                (vault_ref_or_id, vault_ref_or_id),
            ).fetchone()
            if row is None:
                return False
            att_id = row["id"]
            con.execute(
                "UPDATE attachments SET status = 'deleted' WHERE id = ?;", (att_id,)
            )
        blob_path = self._vault_dir / f"{att_id}.enc"
        if blob_path.exists():
            blob_path.unlink()
        return True
