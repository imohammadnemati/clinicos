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


def test_clinic_bot_can_activate_suspend_reactivate_and_revoke_without_deleting_clinic(db_session, monkeypatch):
    _configure_key(monkeypatch)
    monkeypatch.setattr(bot_registry, "verify_telegram_bot_token", lambda token: {
        "telegram_bot_id": 123456789, "username": "ClinicTestBot", "display_name": "Clinic Test"
    })
    bot_registry.register_clinic_bot(db_session, 1, "123456789:super-secret-token")
    calls = []
    monkeypatch.setattr(
        bot_registry, "_telegram_webhook_request",
        lambda token, method, payload: calls.append((method, payload)) or {"ok": True},
    )

    activated = bot_registry.activate_clinic_bot(
        db_session, 1, 9001, "https://clinicos-staff-api.example"
    )
    stored = db_session.query(ClinicBot).one()
    assert activated["status"] == "active"
    assert stored.status == "active"
    assert calls[-1][0] == "setWebhook"
    assert calls[-1][1]["url"].startswith("https://clinicos-staff-api.example/telegram/")
    assert calls[-1][1]["secret_token"]

    suspended = bot_registry.suspend_clinic_bot(db_session, 1, 9001)
    assert suspended["status"] == "suspended"
    assert stored.status == "suspended"
    assert calls[-1] == ("deleteWebhook", {"drop_pending_updates": True})

    reactivated = bot_registry.activate_clinic_bot(
        db_session, 1, 9001, "https://clinicos-staff-api.example"
    )
    assert reactivated["status"] == "active"

    revoked = bot_registry.revoke_clinic_bot(db_session, 1, 9001)
    assert revoked["status"] == "revoked"
    assert stored.status == "revoked"
    assert stored.token_ciphertext == ""
    assert stored.webhook_secret_ciphertext is None
    assert stored.webhook_route_id is None
    assert db_session.query(Clinic).filter_by(id=1).count() == 1


def test_suspend_and_revoke_fail_closed_when_telegram_cleanup_fails(db_session, monkeypatch):
    _configure_key(monkeypatch)
    monkeypatch.setattr(bot_registry, "verify_telegram_bot_token", lambda token: {
        "telegram_bot_id": 123456789, "username": "ClinicTestBot", "display_name": "Clinic Test"
    })
    bot_registry.register_clinic_bot(db_session, 1, "123456789:super-secret-token")

    def telegram_unavailable(*args, **kwargs):
        raise bot_registry.BotRegistryError("Telegram webhook operation failed.")

    monkeypatch.setattr(bot_registry, "_telegram_webhook_request", telegram_unavailable)
    suspended = bot_registry.suspend_clinic_bot(db_session, 1, 9001)
    stored = db_session.query(ClinicBot).one()
    assert suspended["status"] == "suspended"
    assert suspended["webhook_removed"] is False
    assert stored.status == "suspended"
    assert stored.last_error_code == "telegram_webhook_cleanup_failed"

    revoked = bot_registry.revoke_clinic_bot(db_session, 1, 9001)
    assert revoked["status"] == "revoked"
    assert revoked["webhook_removed"] is False
    assert stored.status == "revoked"
    assert stored.token_ciphertext == ""


def test_bot_cannot_be_activated_while_clinic_is_suspended(db_session, monkeypatch):
    _configure_key(monkeypatch)
    monkeypatch.setattr(bot_registry, "verify_telegram_bot_token", lambda token: {
        "telegram_bot_id": 123456789, "username": "ClinicTestBot", "display_name": "Clinic Test"
    })
    bot_registry.register_clinic_bot(db_session, 1, "123456789:super-secret-token")
    db_session.query(Clinic).filter_by(id=1).update({"status": "suspended"})
    db_session.commit()
    with pytest.raises(bot_registry.BotRegistryError, match="Activate the clinic"):
        bot_registry.activate_clinic_bot(db_session, 1, 9001, "https://clinicos-staff-api.example")
