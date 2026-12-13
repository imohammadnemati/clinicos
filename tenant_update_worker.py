"""Process durable tenant Telegram webhook receipts with a bounded recovery lease.

Only active clinic bots are eligible. The clinic context comes exclusively from the
server-side receipt/registry, never from Telegram payload fields.
"""
import asyncio
import logging
from datetime import datetime, timedelta

from sqlalchemy import or_
from telegram import Bot, Update

from bot_registry import get_bot_runtime_credentials
from database import SessionLocal
from models import Clinic, ClinicBot, TelegramUpdateReceipt
from patient_agent import process_patient_message

logger = logging.getLogger(__name__)
LEASE_TIMEOUT = timedelta(minutes=5)
MAX_BATCH_SIZE = 20


def _mark_receipt(receipt_id, status, error_code=None):
    db = SessionLocal()
    try:
        receipt = db.query(TelegramUpdateReceipt).filter(
            TelegramUpdateReceipt.id == receipt_id
        ).first()
        if receipt is None:
            return
        receipt.status = status
        receipt.last_error_code = error_code
        receipt.processing_started_at = None
        receipt.processed_at = datetime.utcnow()
        db.commit()
    except Exception:
        db.rollback()
        logger.error("tenant_update_receipt_finalize_failed receipt_id=%s", receipt_id)
    finally:
        db.close()


async def process_receipt(receipt_id):
    """Claim and process one receipt; failures are explicit and require review."""
    db = SessionLocal()
    try:
        now = datetime.utcnow()
        receipt = (
            db.query(TelegramUpdateReceipt)
            .filter(TelegramUpdateReceipt.id == receipt_id)
            .with_for_update(skip_locked=True)
            .first()
        )
        if receipt is None:
            return "missing"
        stale_before = now - LEASE_TIMEOUT
        eligible = receipt.status == "pending" or (
            receipt.status == "processing"
            and receipt.processing_started_at is not None
            and receipt.processing_started_at < stale_before
        )
        if not eligible:
            return "not_eligible"

        clinic_bot = db.query(ClinicBot).join(
            Clinic, Clinic.id == ClinicBot.clinic_id
        ).filter(
            ClinicBot.id == receipt.clinic_bot_id,
            ClinicBot.clinic_id == receipt.clinic_id,
            ClinicBot.status == "active",
            Clinic.status == "active",
        ).first()
        if clinic_bot is None:
            receipt.status = "failed"
            receipt.last_error_code = "clinic_bot_not_active"
            receipt.processing_started_at = None
            receipt.processed_at = now
            db.commit()
            return "failed"

        credentials = get_bot_runtime_credentials(db, clinic_bot.id)
        payload = receipt.payload
        clinic_id = receipt.clinic_id
        receipt.status = "processing"
        receipt.attempts = (receipt.attempts or 0) + 1
        receipt.processing_started_at = now
        receipt.last_error_code = None
        db.commit()
    except Exception:
        db.rollback()
        logger.error("tenant_update_receipt_claim_failed receipt_id=%s", receipt_id)
        return "failed"
    finally:
        db.close()

    receipt_bot_id = None
    status_db = SessionLocal()
    try:
        row = status_db.query(TelegramUpdateReceipt.clinic_bot_id).filter(TelegramUpdateReceipt.id == receipt_id).first()
        receipt_bot_id = row[0] if row else None
    finally:
        status_db.close()
    if receipt_bot_id is None:
        _mark_receipt(receipt_id, "ignored", error_code="clinic_bot_missing")
        return "ignored"

    bot = Bot(token=credentials["token"])
    try:
        await bot.initialize()
        update = Update.de_json(payload, bot)
        message = update.message
        user = update.effective_user
        if (
            message is None
            or user is None
            or user.is_bot
            or message.chat is None
            or message.chat.type != "private"
            or not message.text
            or (message.text.startswith("/") and not message.text.startswith("/start"))
        ):
            _mark_receipt(receipt_id, "ignored")
            return "ignored"

        # Re-check the registry immediately before handing content to the patient agent.
        check_db = SessionLocal()
        try:
            still_active = check_db.query(ClinicBot.id).join(
                Clinic, Clinic.id == ClinicBot.clinic_id
            ).filter(
                ClinicBot.id == receipt_bot_id,
                ClinicBot.status == "active",
                Clinic.status == "active",
            ).first() is not None
        finally:
            check_db.close()
        if not still_active:
            _mark_receipt(receipt_id, "ignored", error_code="clinic_bot_not_active")
            return "ignored"

        await process_patient_message(
            update,
            None,
            clinic_id,
            "telegram",
            str(user.id),
            message.text,
            db=None,
        )
        _mark_receipt(receipt_id, "processed")
        return "processed"
    except Exception:
        # Never log exception text: Telegram SDK errors can contain credential URLs.
        _mark_receipt(receipt_id, "failed", error_code="tenant_message_processing_failed")
        logger.error("tenant_update_receipt_processing_failed receipt_id=%s clinic_id=%s", receipt_id, clinic_id)
        return "failed"
    finally:
        try:
            await bot.shutdown()
        except Exception:
            pass


async def process_pending_receipts(limit=MAX_BATCH_SIZE):
    """Recover pending or expired-lease receipts after process restarts."""
    db = SessionLocal()
    try:
        stale_before = datetime.utcnow() - LEASE_TIMEOUT
        receipt_ids = [
            row[0] for row in (
                db.query(TelegramUpdateReceipt.id)
                .filter(
                    or_(
                        TelegramUpdateReceipt.status == "pending",
                        (
                            (TelegramUpdateReceipt.status == "processing")
                            & (TelegramUpdateReceipt.processing_started_at < stale_before)
                        ),
                    )
                )
                .order_by(TelegramUpdateReceipt.received_at.asc())
                .limit(max(1, min(int(limit), MAX_BATCH_SIZE)))
                .all()
            )
        ]
    finally:
        db.close()

    result = {"processed": 0, "ignored": 0, "failed": 0, "skipped": 0}
    for receipt_id in receipt_ids:
        status = await process_receipt(receipt_id)
        if status in result:
            result[status] += 1
        else:
            result["skipped"] += 1
    return result


async def receipt_recovery_loop():
    """Low-frequency recovery; ingress schedules immediate processing after commit."""
    while True:
        await asyncio.sleep(600)
        try:
            result = await process_pending_receipts()
            logger.info("tenant_webhook_receipt_recovery %s", result)
        except Exception:
            logger.error("tenant_webhook_receipt_recovery_failed")
