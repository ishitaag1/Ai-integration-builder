from __future__ import annotations

import logging

import pytest
from cryptography.fernet import Fernet

from app.models import AuditLog
from app.security.audit import AuditLogImmutableError, record_audit
from app.security.crypto import (
    CredentialDecryptionError,
    CredentialEncryptionNotConfigured,
    decrypt_secret,
    encrypt_secret,
    last4,
)
from app.security.redaction import (
    REDACTED,
    RedactingFilter,
    forget_secret,
    is_sensitive_key,
    redact_data,
    redact_text,
    register_secret,
)

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"


@pytest.mark.parametrize(
    "text",
    [
        f"Authorization: Bearer {JWT}",
        "Authorization: Bearer abcdef1234567890",
        "key=sk-ant-api03-abcdefghijklmnopqrstu",
        "OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwxyz123",
        f"token was {JWT} ok",
        'client_secret="supersecretvalue"',
        "password: hunter22",
        "https://x.test/cb?access_token=abc123def456&x=1",
    ],
)
def test_redact_text_removes_secrets(text):
    out = redact_text(text)
    assert REDACTED in out
    for secret in (
        "abcdef1234567890",
        "sk-ant-api03",
        "sk-proj-",
        "supersecretvalue",
        "hunter22",
        "abc123def456",
        JWT,
    ):
        assert secret not in out


def test_redact_text_keeps_normal_text():
    text = "GET https://api.calendly.com/users/me returned 200 in 120ms"
    assert redact_text(text) == text


def test_known_secret_registry():
    value = "plain-looking-value-42"
    register_secret(value)
    try:
        assert redact_text(f"value={value}!").count(REDACTED) >= 1
        assert value not in redact_text(f"sent {value} upstream")
    finally:
        forget_secret(value)


def test_redact_data_nested():
    data = {
        "name": "Calendly",
        "headers": {"Authorization": "Bearer xyz", "Accept": "application/json"},
        "items": [{"api_key": "k-123"}, {"note": f"jwt {JWT}"}],
        "empty_token": None,
    }
    out = redact_data(data)
    assert out["name"] == "Calendly"
    assert out["headers"]["Authorization"] == REDACTED
    assert out["headers"]["Accept"] == "application/json"
    assert out["items"][0]["api_key"] == REDACTED
    assert JWT not in out["items"][1]["note"]
    assert out["empty_token"] is None


@pytest.mark.parametrize(
    "key",
    [
        "password",
        "Password",
        "x-api-key",
        "api_key",
        "apiKey",
        "accessToken",
        "client_secret",
        "Authorization",
        "sessionid",
        "Cookie",
        "refresh_token",
        "PRIVATE_KEY",
        "CALENDLY_ACCESS_TOKEN",
        "db_passwd",
        "X-Auth-Token",
        "credentials",
    ],
)
def test_sensitive_keys_are_detected(key):
    assert is_sensitive_key(key)


@pytest.mark.parametrize("key", ["passed", "author", "input_tokens", "bypass", "compass", "name"])
def test_harmless_keys_keep_their_values(key):
    assert not is_sensitive_key(key)
    assert redact_data({key: True}) == {key: True}


def test_logging_filter_redacts_formatted_args(caplog):
    logger = logging.getLogger("test.redaction")
    handler_filter = RedactingFilter()
    logger.addFilter(handler_filter)
    try:
        with caplog.at_level(logging.INFO, logger="test.redaction"):
            logger.info("calling with header %s", f"Bearer {JWT}")
        assert JWT not in caplog.text
        assert REDACTED in caplog.text
    finally:
        logger.removeFilter(handler_filter)


def test_encrypt_roundtrip_and_tamper_detection():
    key = Fernet.generate_key().decode()
    token = encrypt_secret("my-calendly-pat-value", key=key)
    assert b"my-calendly-pat-value" not in token
    assert decrypt_secret(token, key=key) == "my-calendly-pat-value"
    with pytest.raises(CredentialDecryptionError):
        decrypt_secret(token[:-4] + b"AAAA", key=key)
    with pytest.raises(CredentialDecryptionError):
        decrypt_secret(token, key=Fernet.generate_key().decode())
    forget_secret("my-calendly-pat-value")


def test_encrypt_requires_configured_key(monkeypatch):
    from app.config import get_settings

    monkeypatch.delenv("CREDENTIAL_ENCRYPTION_KEY", raising=False)
    get_settings.cache_clear()
    try:
        with pytest.raises(CredentialEncryptionNotConfigured):
            encrypt_secret("value-123456")
    finally:
        get_settings.cache_clear()


def test_last4():
    assert last4("abcdefgh1234") == "1234"
    assert last4("short") == "****"


def test_audit_entries_are_redacted_and_immutable(session):
    entry = record_audit(
        session,
        actor="alice",
        action="credential.added",
        entity_type="credential",
        entity_id="c1",
        metadata={"token": "should-not-be-stored", "label": "Calendly PAT"},
    )
    session.commit()

    stored = session.get(AuditLog, entry.id)
    assert stored.metadata_json["token"] == REDACTED
    assert stored.metadata_json["label"] == "Calendly PAT"

    stored.action = "tampered"
    with pytest.raises(AuditLogImmutableError):
        session.commit()
    session.rollback()

    session.delete(session.get(AuditLog, entry.id))
    with pytest.raises(AuditLogImmutableError):
        session.commit()
    session.rollback()


def test_blank_keys_from_env_file_count_as_unset(tmp_path):
    """`KEY=` lines copied from .env.example must read as "not set", not as empty secrets."""
    from app.config import Settings

    env = tmp_path / ".env"
    env.write_text(
        "CREDENTIAL_ENCRYPTION_KEY=\nANTHROPIC_API_KEY=  \nOPENAI_API_KEY=\nOPENAI_MODEL=\n",
        encoding="utf-8",
    )
    s = Settings(_env_file=env)
    assert s.credential_encryption_key is None
    assert s.anthropic_api_key is None
    assert s.openai_api_key is None
    assert s.openai_model is None


def test_encrypt_with_blank_key_reports_not_configured(monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEY", "")
    get_settings.cache_clear()
    try:
        with pytest.raises(CredentialEncryptionNotConfigured):
            encrypt_secret("value-123456")
    finally:
        get_settings.cache_clear()
