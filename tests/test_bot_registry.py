"""Tests for encrypted tenant bot credential registration primitives."""
import json

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import bot_registry
from models import Base, Clinic, ClinicBot, PlatformUser


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.add(Clinic(id=1, name="Test Clinic", subdomain="test-clinic"))
    session.commit()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _configure_key(monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(bot_registry, "TELEGRAM_BOT_TOKEN_ENCRYPTION_KEYS", json.dumps({"1": key}))
    monkeypatch.setattr(bot_registry, "TELEGRAM_BOT_TOKEN_ENCRYPTION_KEY", "")
    monkeypatch.setattr(bot_registry, "TELEGRAM_BOT_TOKEN_ENCRYPTION_KEY_VERSION", 1)
    return key


def test_bot_secret_round_trip_and_wrong_key_version_fails_closed(monkeypatch):
    _configure_key(monkeypatch)
    ciphertext, version = bot_registry.encrypt_bot_secret("123456:example-token")
    assert ciphertext != "123456:example-token"
    assert "example-token" not in ciphertext
    assert bot_registry.decrypt_bot_secret(ciphertext, version) == "123456:example-token"
    with pytest.raises(bot_registry.BotRegistryError):
        bot_registry.decrypt_bot_secret(ciphertext, 2)


def test_missing_encryption_key_fails_closed(monkeypatch):
    monkeypatch.setattr(bot_registry, "TELEGRAM_BOT_TOKEN_ENCRYPTION_KEYS", "")
    monkeypatch.setattr(bot_registry, "TELEGRAM_BOT_TOKEN_ENCRYPTION_KEY", "")
    with pytest.raises(bot_registry.BotRegistryError, match="not configured"):
        bot_registry.encrypt_bot_secret("123456:example-token")


def test_verify_telegram_bot_token_returns_only_verified_identity(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None
        def json(self):
            return {"ok": True, "result": {"id": 987654321, "is_bot": True, "username": "ClinicTestBot", "first_name": "Clinic Test"}}
    monkeypatch.setattr(bot_registry.httpx, "get", lambda *args, **kwargs: Response())
    assert bot_registry.verify_telegram_bot_token("987654321:valid-test-token") == {
        "telegram_bot_id": 987654321,
        "username": "ClinicTestBot",
        "display_name": "Clinic Test",
    }


def test_invalid_telegram_token_does_not_expose_secret(monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("request failed")
    monkeypatch.setattr(bot_registry.httpx, "get", fail)
    with pytest.raises(bot_registry.BotRegistryError) as error:
        bot_registry.verify_telegram_bot_token("123456789:super-secret-token")
    assert "super-secret-token" not in str(error.value)


def test_register_clinic_bot_encrypts_token_and_returns_no_secret(db_session, monkeypatch):
    _configure_key(monkeypatch)
    monkeypatch.setattr(bot_registry, "verify_telegram_bot_token", lambda token: {
        "telegram_bot_id": 123456789, "username": "ClinicTestBot", "display_name": "Clinic Test"
    })
    result = bot_registry.register_clinic_bot(db_session, 1, "123456789:super-secret-token")
    stored = db_session.query(ClinicBot).one()
    assert result["status"] == "pending"
    assert result["username"] == "ClinicTestBot"
    assert "token" not in result
    assert "super-secret-token" not in stored.token_ciphertext
    assert db_session.query(PlatformUser).count() == 0
