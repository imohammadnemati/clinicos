"""Process durable tenant Telegram webhook receipts with a bounded recovery lease.

Only active clinic bots are eligible. The clinic context comes exclusively from the
server-side receipt/registry, never from Telegram payload fields.
"""
import asyncio
import logging
from datetime import datetime, timedelta

from sqlalchemy import or_
from telegram import Bot, Update, ReplyKeyboardMarkup

from bot_registry import get_bot_runtime_credentials
from database import SessionLocal
from models import Clinic, ClinicBot, TelegramUpdateReceipt, PlatformUser, Staff
from patient_agent import process_patient_message
from utils.role_utils import get_user_role, get_user_clinic_id, get_user_language
from i18n import get_text

logger = logging.getLogger(__name__)
LEASE_TIMEOUT = timedelta(minutes=5)
MAX_BATCH_SIZE = 20
# SessionLocal is thread-scoped; webhook callbacks run as concurrent asyncio tasks
# on one event-loop thread. Serialize receipt processing until sessions are task-scoped.
_RECEIPT_PROCESSING_LOCK = asyncio.Lock()


def _staff_menu_labels(role, lang):
    if role == "owner":
        keys = ("btn_dashboard", "btn_staff", "btn_clinic", "btn_settings", "btn_revenue", "btn_reports")
    elif role == "doctor":
        keys = ("btn_today", "btn_patients", "btn_escalations", "btn_performance")
    elif role == "secretary":
        keys = ("btn_appointments", "btn_patients", "btn_leads", "btn_notifications", "btn_statistics", "btn_handoff")
    else:
        return []
    return [get_text(key, lang) for key in keys]


def _staff_menu_markup(role, lang):
    labels = _staff_menu_labels(role, lang)
    width = 2
    rows = [labels[index:index + width] for index in range(0, len(labels), width)]
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


async def _dispatch_staff_message(update, clinic_id, role):
    """Route clinic staff through the same role-aware menu as the central bot."""
    from bot import main_menu_handler, format_dashboard

    user_id = update.effective_user.id
    lang = get_user_language(user_id) or "fa"
    message = update.effective_message
    text = (message.text or "").strip()

    if text in {"/start", "/menu"}:
        db = SessionLocal()
        try:
            dashboard = format_dashboard(role, clinic_id, db, user_id, lang)
        finally:
            db.close()
        await message.reply_text(
            dashboard + "\n\nاز گزینه‌های مدیریتی زیر استفاده کن:",
            reply_markup=_staff_menu_markup(role, lang),
        )
        return

    if role == "owner" and text == get_text("btn_staff", lang):
        db = SessionLocal()
        try:
            rows = db.query(Staff).filter(Staff.clinic_id == clinic_id).order_by(Staff.id.asc()).all()
            lines = ["👥 کارکنان کلینیک", ""]
            if rows:
                lines.extend(f"• {item.name or 'بدون نام'} — {item.role}" for item in rows)
            else:
                lines.append("هنوز کارمندی ثبت نشده است.")
        finally:
            db.close()
        await message.reply_text("\n".join(lines), reply_markup=_staff_menu_markup(role, lang))
        return

    if text not in _staff_menu_labels(role, lang):
        await message.reply_text("لطفاً از گزینه‌های منوی دسترسی خودت استفاده کن.", reply_markup=_staff_menu_markup(role, lang))
        return

    # Reuse the established clinic-scoped menu handlers for dashboard, clinic,
    # settings, revenue, reports, doctor and secretary workflows.
    await main_menu_handler(update, None)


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


async def _process_receipt_serial(receipt_id):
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
        ):
            _mark_receipt(receipt_id, "ignored")
            return "ignored"

        # Re-check the registry immediately before handling any tenant message.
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

        # Explicit platform identities must resolve to this exact clinic before
        # any staff feature is exposed. Never downgrade an ambiguous staff identity
        # into a patient conversation.
        identity_db = SessionLocal()
        try:
            platform_identity = identity_db.query(PlatformUser).filter(
                PlatformUser.telegram_id == user.id,
                PlatformUser.status == "active",
            ).first()
        finally:
            identity_db.close()

        role = get_user_role(user.id)
        if role in {"owner", "doctor", "secretary"}:
            if get_user_clinic_id(user.id) != clinic_id:
                await message.reply_text("⛔ دسترسی این حساب به این کلینیک تأیید نشد.")
                _mark_receipt(receipt_id, "ignored", error_code="staff_clinic_context_mismatch")
                return "ignored"
            await _dispatch_staff_message(update, clinic_id, role)
            _mark_receipt(receipt_id, "processed")
            return "processed"

        if platform_identity is not None and platform_identity.role != "platform_owner":
            await message.reply_text("⛔ عضویت فعال و یکتای این حساب در کلینیک تأیید نشد.")
            _mark_receipt(receipt_id, "ignored", error_code="ambiguous_staff_identity")
            return "ignored"

        if message.text.strip() in {"/start", "/menu"}:
            await message.reply_text(
                "سلام! به دستیار هوشمند کلینیک خوش آمدی. برای شروع، سوالت را همین‌جا بنویس."
            )
            _mark_receipt(receipt_id, "processed")
            return "processed"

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


async def process_receipt(receipt_id):
    """Serialize tenant updates so thread-scoped SQLAlchemy sessions cannot be shared by concurrent tasks."""
    async with _RECEIPT_PROCESSING_LOCK:
        return await _process_receipt_serial(receipt_id)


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
