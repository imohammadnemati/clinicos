"""Secure tenant Telegram bot credential registry.

This module verifies credentials before persistence and never returns plaintext
credentials from registration APIs. Runtime-only decryption is deliberately
kept behind a narrow internal function.
"""
import hashlib
import json
import secrets
from datetime import datetime
from typing import Optional

import httpx
from cryptography.fernet import Fernet, InvalidToken

from config import (
    TELEGRAM_BOT_TOKEN_ENCRYPTION_KEY,
    TELEGRAM_BOT_TOKEN_ENCRYPTION_KEYS,
    TELEGRAM_BOT_TOKEN_ENCRYPTION_KEY_VERSION,
)
from models import Clinic, ClinicBot, PlatformAuditLog


class BotRegistryError(ValueError):
    """Safe, user-displayable bot registry error."""


def _keyring() -> dict[int, bytes]:
    raw = TELEGRAM_BOT_TOKEN_ENCRYPTION_KEYS
    keys = {}
    if raw:
        try:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError
            keys = {int(version): value.encode("ascii") for version, value in parsed.items()}
        except (ValueError, TypeError, AttributeError):
            raise BotRegistryError("Bot credential encryption is misconfigured.") from None
    elif TELEGRAM_BOT_TOKEN_ENCRYPTION_KEY:
        keys[TELEGRAM_BOT_TOKEN_ENCRYPTION_KEY_VERSION] = TELEGRAM_BOT_TOKEN_ENCRYPTION_KEY.encode("ascii")
    if not keys:
        raise BotRegistryError("Bot credential encryption is not configured.")
    for key in keys.values():
        try:
            Fernet(key)
        except (ValueError, TypeError):
            raise BotRegistryError("Bot credential encryption key is invalid.") from None
    return keys


def encrypt_bot_secret(value: str, key_version: Optional[int] = None) -> tuple[str, int]:
    if not isinstance(value, str) or not value:
        raise BotRegistryError("A non-empty bot credential is required.")
    version = TELEGRAM_BOT_TOKEN_ENCRYPTION_KEY_VERSION if key_version is None else int(key_version)
    key = _keyring().get(version)
    if not key:
        raise BotRegistryError("The requested bot credential encryption key is unavailable.")
    return Fernet(key).encrypt(value.encode("utf-8")).decode("ascii"), version


def decrypt_bot_secret(ciphertext: str, key_version: int) -> str:
    key = _keyring().get(int(key_version))
    if not key:
        raise BotRegistryError("The bot credential encryption key is unavailable.")
    try:
        return Fernet(key).decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError):
        raise BotRegistryError("The stored bot credential could not be decrypted.") from None


def verify_telegram_bot_token(token: str) -> dict:
    """Verify token through getMe; exceptions never include the token-bearing URL."""
    if not isinstance(token, str) or len(token) < 20 or len(token) > 256 or ":" not in token:
        raise BotRegistryError("Telegram bot token format is invalid.")
    try:
        response = httpx.get(
            "https://api.telegram.org/bot" + token + "/getMe",
            timeout=httpx.Timeout(8.0, connect=4.0),
            follow_redirects=False,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception:
        raise BotRegistryError("Telegram could not verify this bot token. Check it in BotFather and try again.") from None
    result = payload.get("result") if isinstance(payload, dict) else None
    if not isinstance(payload, dict) or payload.get("ok") is not True or not isinstance(result, dict):
        raise BotRegistryError("Telegram rejected this bot token.")
    bot_id = result.get("id")
    username = result.get("username")
    if result.get("is_bot") is not True or not isinstance(bot_id, int) or bot_id <= 0:
        raise BotRegistryError("Telegram returned an invalid bot identity.")
    if not isinstance(username, str) or not username:
        raise BotRegistryError("The Telegram bot must have a public username.")
    return {"telegram_bot_id": bot_id, "username": username, "display_name": result.get("first_name") or username}


def register_clinic_bot(db, clinic_id: int, token: str, actor_platform_user_id: Optional[int] = None) -> dict:
    """Verify and securely stage a clinic bot; webhook activation is a later stage."""
    clinic = db.query(Clinic).filter(Clinic.id == clinic_id).first()
    if not clinic:
        raise BotRegistryError("Clinic was not found.")
    if clinic.status == "deleted":
        raise BotRegistryError("A deleted clinic cannot connect a bot.")
    identity = verify_telegram_bot_token(token)
    existing_bot = db.query(ClinicBot).filter(
        ClinicBot.telegram_bot_id == identity["telegram_bot_id"]
    ).first()
    if existing_bot and existing_bot.clinic_id != clinic_id:
        raise BotRegistryError("This Telegram bot is already connected to another clinic.")
    clinic_bot = db.query(ClinicBot).filter(ClinicBot.clinic_id == clinic_id).first()
    if clinic_bot and clinic_bot.telegram_bot_id != identity["telegram_bot_id"]:
        raise BotRegistryError("This clinic already has a different bot connected. Revoke it before replacing.")
    encrypted_token, key_version = encrypt_bot_secret(token)
    webhook_secret = secrets.token_urlsafe(32)
    webhook_route_id = secrets.token_urlsafe(24)
    encrypted_webhook_secret, _ = encrypt_bot_secret(webhook_secret, key_version)
    now = datetime.utcnow()
    if clinic_bot is None:
        clinic_bot = ClinicBot(
            clinic_id=clinic_id,
            telegram_bot_id=identity["telegram_bot_id"],
            username=identity["username"],
            display_name=identity["display_name"],
            token_ciphertext=encrypted_token,
            webhook_secret_ciphertext=encrypted_webhook_secret,
            webhook_secret_hash=hashlib.sha256(webhook_secret.encode("utf-8")).hexdigest(),
            webhook_route_id=webhook_route_id,
            encryption_key_version=key_version,
            status="pending",
            last_verified_at=now,
            created_by_platform_user_id=actor_platform_user_id,
            created_at=now,
            updated_at=now,
        )
        db.add(clinic_bot)
    else:
        clinic_bot.username = identity["username"]
        clinic_bot.display_name = identity["display_name"]
        clinic_bot.token_ciphertext = encrypted_token
        clinic_bot.webhook_secret_ciphertext = encrypted_webhook_secret
        clinic_bot.webhook_secret_hash = hashlib.sha256(webhook_secret.encode("utf-8")).hexdigest()
        clinic_bot.webhook_route_id = clinic_bot.webhook_route_id or webhook_route_id
        clinic_bot.encryption_key_version = key_version
        clinic_bot.status = "pending"
        clinic_bot.last_verified_at = now
        clinic_bot.last_error_code = None
        clinic_bot.updated_at = now
    db.flush()
    db.add(PlatformAuditLog(
        actor_platform_user_id=actor_platform_user_id,
        clinic_id=clinic_id,
        action="clinic_bot.credential_verified",
        target_type="clinic_bot",
        target_id=str(clinic_bot.id),
        metadata_json={"telegram_bot_id": identity["telegram_bot_id"], "username": identity["username"]},
        created_at=now,
    ))
    db.commit()
    return {
        "clinic_bot_id": clinic_bot.id,
        "clinic_id": clinic_id,
        "telegram_bot_id": identity["telegram_bot_id"],
        "username": identity["username"],
        "status": clinic_bot.status,
        "last_verified_at": now.isoformat() + "Z",
    }


def get_bot_runtime_credentials(db, clinic_bot_id: int) -> dict:
    """Internal runtime-only credential access; callers must never log this result."""
    record = db.query(ClinicBot).filter(
        ClinicBot.id == clinic_bot_id,
        ClinicBot.status.in_(("pending", "active", "suspended")),
    ).first()
    if not record:
        raise BotRegistryError("Active clinic bot credential was not found.")
    token = decrypt_bot_secret(record.token_ciphertext, record.encryption_key_version)
    webhook_secret = decrypt_bot_secret(record.webhook_secret_ciphertext, record.encryption_key_version)
    return {"token": token, "webhook_secret": webhook_secret, "clinic_id": record.clinic_id}


def _telegram_webhook_request(token: str, method: str, payload: dict) -> dict:
    """Call a Telegram webhook lifecycle method without leaking token-bearing URLs."""
    if method not in {"setWebhook", "deleteWebhook"}:
        raise BotRegistryError("Unsupported Telegram webhook operation.")
    try:
        response = httpx.post(
            "https://api.telegram.org/bot" + token + "/" + method,
            json=payload,
            timeout=httpx.Timeout(12.0, connect=5.0),
            follow_redirects=False,
        )
        response.raise_for_status()
        result = response.json()
    except Exception:
        raise BotRegistryError("Telegram webhook operation failed. The clinic bot status was not changed.") from None
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise BotRegistryError("Telegram rejected the webhook operation. The clinic bot status was not changed.")
    return result


def activate_clinic_bot(db, clinic_id: int, actor_platform_user_id: int, webhook_base_url: str) -> dict:
    """Install the tenant webhook first, then atomically mark the bot active."""
    from models import TelegramUpdateReceipt

    base_url = (webhook_base_url or "").strip().rstrip("/")
    if not base_url.startswith("https://"):
        raise BotRegistryError("A public HTTPS webhook base URL is not configured.")
    clinic = db.query(Clinic).filter(Clinic.id == clinic_id).first()
    if not clinic or clinic.status != "active":
        raise BotRegistryError("Activate the clinic before activating its bot.")
    bot = db.query(ClinicBot).filter(ClinicBot.clinic_id == clinic_id).with_for_update().first()
    if not bot or bot.status not in {"pending", "suspended"}:
        raise BotRegistryError("Only a pending or suspended clinic bot can be activated.")
    credentials = get_bot_runtime_credentials(db, bot.id)
    if not bot.webhook_route_id or not credentials.get("webhook_secret"):
        raise BotRegistryError("The clinic bot webhook credentials are incomplete.")
    webhook_url = base_url + "/telegram/" + bot.webhook_route_id
    _telegram_webhook_request(credentials["token"], "setWebhook", {
        "url": webhook_url,
        "secret_token": credentials["webhook_secret"],
        "allowed_updates": ["message"],
        "drop_pending_updates": False,
    })
    now = datetime.utcnow()
    bot.status = "active"
    bot.last_error_code = None
    bot.updated_at = now
    db.add(PlatformAuditLog(
        actor_platform_user_id=actor_platform_user_id,
        clinic_id=clinic_id,
        action="clinic_bot.activated",
        target_type="clinic_bot",
        target_id=str(bot.id),
        metadata_json={"webhook_configured": True},
        created_at=now,
    ))
    db.commit()
    return {"clinic_id": clinic_id, "status": "active", "username": bot.username}


def suspend_clinic_bot(db, clinic_id: int, actor_platform_user_id: int) -> dict:
    """Stop Telegram delivery before changing status; retain encrypted credentials."""
    bot = db.query(ClinicBot).filter(ClinicBot.clinic_id == clinic_id).with_for_update().first()
    if not bot or bot.status not in {"pending", "active"}:
        raise BotRegistryError("Only a pending or active clinic bot can be suspended.")
    webhook_removed = True
    try:
        credentials = get_bot_runtime_credentials(db, bot.id)
        _telegram_webhook_request(credentials["token"], "deleteWebhook", {
            "drop_pending_updates": True,
        })
    except BotRegistryError:
        # Local suspension is the safety boundary even when credentials/Telegram fail.
        webhook_removed = False
    now = datetime.utcnow()
    bot.status = "suspended"
    bot.last_error_code = None if webhook_removed else "telegram_webhook_cleanup_failed"
    bot.updated_at = now
    db.add(PlatformAuditLog(
        actor_platform_user_id=actor_platform_user_id,
        clinic_id=clinic_id,
        action="clinic_bot.suspended",
        target_type="clinic_bot",
        target_id=str(bot.id),
        metadata_json={"webhook_removed": webhook_removed, "pending_telegram_updates_dropped": webhook_removed},
        created_at=now,
    ))
    db.commit()
    return {"clinic_id": clinic_id, "status": "suspended", "username": bot.username, "webhook_removed": webhook_removed}


def revoke_clinic_bot(db, clinic_id: int, actor_platform_user_id: int) -> dict:
    """Disconnect a bot without deleting clinic/patient records or audit history."""
    from models import TelegramUpdateReceipt

    bot = db.query(ClinicBot).filter(ClinicBot.clinic_id == clinic_id).with_for_update().first()
    if not bot or bot.status == "revoked":
        raise BotRegistryError("This clinic has no connected bot to delete.")
    webhook_removed = True
    try:
        credentials = get_bot_runtime_credentials(db, bot.id)
        _telegram_webhook_request(credentials["token"], "deleteWebhook", {
            "drop_pending_updates": True,
        })
    except BotRegistryError:
        # Revoke locally regardless; the gateway will reject any stale Telegram delivery.
        webhook_removed = False
    now = datetime.utcnow()
    db.query(TelegramUpdateReceipt).filter(
        TelegramUpdateReceipt.clinic_bot_id == bot.id,
        TelegramUpdateReceipt.status.in_(("pending", "processing")),
    ).update({
        TelegramUpdateReceipt.status: "ignored",
        TelegramUpdateReceipt.last_error_code: "clinic_bot_revoked",
        TelegramUpdateReceipt.processing_started_at: None,
        TelegramUpdateReceipt.processed_at: now,
    }, synchronize_session=False)
    bot.status = "revoked"
    bot.token_ciphertext = ""
    bot.webhook_secret_ciphertext = None
    bot.webhook_secret_hash = None
    bot.webhook_route_id = None
    bot.last_error_code = None if webhook_removed else "telegram_webhook_cleanup_failed"
    bot.updated_at = now
    db.add(PlatformAuditLog(
        actor_platform_user_id=actor_platform_user_id,
        clinic_id=clinic_id,
        action="clinic_bot.revoked",
        target_type="clinic_bot",
        target_id=str(bot.id),
        metadata_json={"credentials_cleared": True, "clinic_data_preserved": True, "webhook_removed": webhook_removed},
        created_at=now,
    ))
    db.commit()
    return {"clinic_id": clinic_id, "status": "revoked", "username": bot.username, "webhook_removed": webhook_removed}
