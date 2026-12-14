"""Tenant Telegram webhook ingress.

Only active clinic bots can deliver updates. The handler authenticates Telegram's
secret header, resolves an opaque route to one immutable clinic context, and
persists each update once before acknowledging it. Processing is intentionally
owned by a separate worker stage; this service never calls patient handlers.
"""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
from datetime import datetime

from aiohttp import web
from sqlalchemy.exc import IntegrityError

from bot_registry import decrypt_bot_secret
from database import SessionLocal
from models import Clinic, ClinicBot, TelegramUpdateReceipt
from tenant_update_worker import process_receipt, receipt_recovery_loop

logger = logging.getLogger(__name__)
RECEIPT_RECOVERY_TASK = web.AppKey("receipt_recovery_task", asyncio.Task)


def schedule_receipt_processing(receipt_id):
    """Start best-effort immediate processing after the durable commit."""
    asyncio.create_task(process_receipt(receipt_id))


async def start_receipt_recovery(app):
    app[RECEIPT_RECOVERY_TASK] = asyncio.create_task(receipt_recovery_loop())


async def stop_receipt_recovery(app):
    task = app.get(RECEIPT_RECOVERY_TASK)
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
ROUTE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{24,64}$")
MAX_UPDATE_BYTES = 1024 * 1024


def _safe_route(route_id):
    return isinstance(route_id, str) and ROUTE_PATTERN.fullmatch(route_id) is not None


async def health(_request):
    return web.json_response({"status": "ok", "component": "tenant_webhook_gateway"})


async def receive_update(request):
    route_id = request.match_info.get("route_id", "")
    if not _safe_route(route_id):
        raise web.HTTPNotFound()

    db = SessionLocal()
    try:
        bot = db.query(ClinicBot).join(
            Clinic, Clinic.id == ClinicBot.clinic_id
        ).filter(
            ClinicBot.webhook_route_id == route_id,
            ClinicBot.status == "active",
            Clinic.status == "active",
        ).first()
        if bot is None or not bot.webhook_secret_ciphertext:
            raise web.HTTPNotFound()

        supplied_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        try:
            expected_secret = decrypt_bot_secret(
                bot.webhook_secret_ciphertext, bot.encryption_key_version
            )
        except Exception:
            logger.error("webhook_auth_failed reason=secret_decryption bot_record_id=%s", bot.id)
            raise web.HTTPServiceUnavailable()

        expected_hash = bot.webhook_secret_hash or ""
        supplied_hash = hashlib.sha256(supplied_secret.encode("utf-8")).hexdigest()
        if (
            not supplied_secret
            or not hmac.compare_digest(supplied_secret, expected_secret)
            or (expected_hash and not hmac.compare_digest(supplied_hash, expected_hash))
        ):
            logger.warning("webhook_auth_failed reason=secret_mismatch bot_record_id=%s", bot.id)
            raise web.HTTPForbidden()

        try:
            payload = await request.json()
        except (json.JSONDecodeError, ValueError):
            raise web.HTTPBadRequest(text="Invalid Telegram update")
        if not isinstance(payload, dict):
            raise web.HTTPBadRequest(text="Invalid Telegram update")
        update_id = payload.get("update_id")
        if isinstance(update_id, bool) or not isinstance(update_id, int) or update_id < 0:
            raise web.HTTPBadRequest(text="Invalid Telegram update id")

        receipt = TelegramUpdateReceipt(
            clinic_bot_id=bot.id,
            clinic_id=bot.clinic_id,
            update_id=update_id,
            payload=payload,
            status="pending",
            attempts=0,
            received_at=datetime.utcnow(),
        )
        db.add(receipt)
        try:
            db.commit()
            logger.info(
                "tenant_webhook_update_accepted clinic_id=%s receipt_id=%s update_id=%s",
                bot.clinic_id, receipt.id, update_id,
            )
            schedule_receipt_processing(receipt.id)
            return web.json_response({"ok": True, "accepted": True}, status=200)
        except IntegrityError:
            db.rollback()
            logger.info(
                "tenant_webhook_update_duplicate clinic_id=%s update_id=%s",
                bot.clinic_id, update_id,
            )
            return web.json_response({"ok": True, "duplicate": True}, status=200)
    finally:
        db.close()


def create_app():
    app = web.Application(client_max_size=MAX_UPDATE_BYTES)
    app.router.add_get("/health", health)
    app.router.add_post("/telegram/{route_id}", receive_update)
    app.on_startup.append(start_receipt_recovery)
    app.on_cleanup.append(stop_receipt_recovery)
    return app


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    web.run_app(
        create_app(),
        host=os.getenv("WEBHOOK_HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", os.getenv("WEBHOOK_PORT", "8081"))),
    )
