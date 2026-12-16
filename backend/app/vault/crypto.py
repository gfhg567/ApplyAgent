"""AES-256-GCM authenticated encryption primitives with per-record random nonces and AAD."""

from __future__ import annotations

import base64
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from backend.app.domain.exceptions import VaultDecryptionError

NONCE_SIZE_BYTES = 12  # 96-bit NIST recommended nonce for AES-GCM
KEY_SIZE_BYTES = 32    # 256-bit AES key


def generate_master_key() -> bytes:
    """Generate a cryptographically secure 256-bit AES master key."""
    return os.urandom(KEY_SIZE_BYTES)


def encode_key_b64(key: bytes) -> str:
    if len(key) != KEY_SIZE_BYTES:
        raise ValueError(f"Expected {KEY_SIZE_BYTES}-byte key, got {len(key)}")
    return base64.b64encode(key).decode("ascii")


def decode_key_b64(key_b64: str) -> bytes:
    try:
        raw = base64.b64decode(key_b64.encode("ascii"), validate=True)
    except Exception as exc:
        raise VaultDecryptionError("Invalid master key encoding") from exc
    if len(raw) != KEY_SIZE_BYTES:
        raise VaultDecryptionError("Decoded master key has invalid length")
    return raw


def encrypt_bytes(key: bytes, plaintext: bytes, *, aad: bytes) -> tuple[str, str]:
    """Encrypt bytes with AES-256-GCM, returning (nonce_b64, ciphertext_b64)."""
    if len(key) != KEY_SIZE_BYTES:
        raise ValueError("Invalid AES-256 key length")
    nonce = os.urandom(NONCE_SIZE_BYTES)
    aesgcm = AESGCM(key)
    ciphertext = aesgcm.encrypt(nonce, plaintext, aad)
    return (
        base64.b64encode(nonce).decode("ascii"),
        base64.b64encode(ciphertext).decode("ascii"),
    )


def decrypt_bytes(
    key: bytes, nonce_b64: str, ciphertext_b64: str, *, aad: bytes
) -> bytes:
    """Decrypt AES-256-GCM ciphertext verifying AAD integrity; never leaks plaintext on error."""
    try:
        nonce = base64.b64decode(nonce_b64.encode("ascii"), validate=True)
        ciphertext = base64.b64decode(ciphertext_b64.encode("ascii"), validate=True)
        if len(nonce) != NONCE_SIZE_BYTES:
            raise VaultDecryptionError("Invalid nonce length")
        aesgcm = AESGCM(key)
        return aesgcm.decrypt(nonce, ciphertext, aad)
    except VaultDecryptionError:
        raise
    except (InvalidTag, ValueError) as exc:
        raise VaultDecryptionError(
            "AES-GCM authentication failed (tampered ciphertext or AAD mismatch)"
        ) from exc
