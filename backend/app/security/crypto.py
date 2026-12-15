"""Symmetric encryption for stored credentials (Fernet: AES-128-CBC + HMAC-SHA256)."""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings
from app.security.redaction import register_secret


class CredentialEncryptionNotConfigured(RuntimeError):
    pass


class CredentialDecryptionError(RuntimeError):
    pass


def _fernet(key: str | None = None) -> Fernet:
    if key is None:
        secret = get_settings().credential_encryption_key
        if secret is None:
            raise CredentialEncryptionNotConfigured(
                "CREDENTIAL_ENCRYPTION_KEY is not set. Generate one with: python -c "
                '"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
            )
        key = secret.get_secret_value()
    return Fernet(key.encode())


def encrypt_secret(plaintext: str, *, key: str | None = None) -> bytes:
    if not plaintext:
        raise ValueError("Refusing to store an empty credential")
    register_secret(plaintext)
    return _fernet(key).encrypt(plaintext.encode())


def decrypt_secret(token: bytes, *, key: str | None = None) -> str:
    try:
        value = _fernet(key).decrypt(token).decode()
    except InvalidToken as exc:
        raise CredentialDecryptionError("Stored credential could not be decrypted") from exc
    register_secret(value)
    return value


def last4(plaintext: str) -> str:
    return plaintext[-4:] if len(plaintext) >= 8 else "****"
