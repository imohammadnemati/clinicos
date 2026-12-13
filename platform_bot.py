"""Telegram UI handlers for Platform Owner clinic administration."""
import logging
import re

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.ext import CommandHandler, CallbackQueryHandler, ConversationHandler, MessageHandler, filters, ContextTypes

from database import SessionLocal
from models import PlatformUser
from config import WEBAPP_URL, WEBHOOK_BASE_URL
from bot_registry import activate_clinic_bot, suspend_clinic_bot, revoke_clinic_bot, BotRegistryError
from platform_admin import PlatformAuthorizationError, PlatformAdminValidationError, list_clinics, get_clinic_overview, create_clinic, authorize_clinic_bot_management, update_clinic_lifecycle, purge_clinic_data

logger = logging.getLogger(__name__)
PLATFORM_CLINICS_BUTTON = "🏥 مدیریت کلینیک‌ها"
CLINIC_NAME, CLINIC_SLUG, CLINIC_OWNER, PURGE_CLINIC_CONFIRM = range(70, 74)


def _clinic_list_markup(clinics):
    rows = [
        [InlineKeyboardButton(f"{item['name']} · {item['status']} · ربات: {item['bot_status']}", callback_data=f"platform_clinic:{item['clinic_id']}")]
        for item in clinics
    ]
    rows.append([InlineKeyboardButton("➕ افزودن کلینیک", callback_data="platform_add_clinic")])
    return InlineKeyboardMarkup(rows)


async def show_platform_clinics(update: Update, actor_id: int):
    db = SessionLocal()
    try:
        clinics = list_clinics(db, actor_id)
    except PlatformAuthorizationError:
        if update.callback_query:
            await update.callback_query.edit_message_text("⛔ دسترسی مدیر مرکزی Clinicos تأیید نشد.")
        else:
            await update.effective_message.reply_text("⛔ این بخش فقط برای مدیر مرکزی Clinicos فعال است.")
        return
    finally:
        db.close()

    message = "🏥 مدیریت مرکزی کلینیک‌ها\n\n" + f"تعداد کلینیک‌های ثبت‌شده: {len(clinics)}\n" + "برای مشاهده وضعیت و آمار هر کلینیک، آن را انتخاب کن."
    markup = _clinic_list_markup(clinics)
    if update.callback_query:
        await update.callback_query.edit_message_text(message, reply_markup=markup)
    else:
        await update.effective_message.reply_text(message, reply_markup=markup)


async def platform_clinics_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await show_platform_clinics(update, update.effective_user.id)


async def clinic_selected(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    try:
        clinic_id = int(query.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await query.edit_message_text("شناسه کلینیک معتبر نیست.")
        return
    db = SessionLocal()
    try:
        overview = get_clinic_overview(db, update.effective_user.id, clinic_id)
    except PlatformAuthorizationError:
        await query.edit_message_text("⛔ دسترسی مدیر مرکزی Clinicos تأیید نشد.")
        return
    except PlatformAdminValidationError:
        await query.edit_message_text("کلینیک موردنظر پیدا نشد.")
        return
    finally:
        db.close()

    bot = overview["bot"]
    bot_label = f"@{bot['username']}" if bot.get("username") else "متصل نیست"
    lines = [
        f"🏥 {overview['name']}", "", f"شناسه: {overview['clinic_id']}",
        f"زیردامنه: {overview['subdomain'] or 'تنظیم نشده'}",
        f"وضعیت کلینیک: {overview['status']}",
        f"وضعیت ربات: {bot['status']}", f"نام ربات: {bot_label}", "",
        "📊 آمار عملیاتی", f"کارمندان: {overview['staff_count']}",
        f"بیماران: {overview['patient_count']}", f"لیدها: {overview['lead_count']}",
        f"نوبت‌ها: {overview['appointment_count']}",
        f"درخواست نوبت در انتظار: {overview['pending_appointment_requests']}",
        f"پیگیری‌های در انتظار: {overview['pending_followups']}",
        f"FAQهای در انتظار تأیید: {overview['pending_faqs']}", "",
        "این نما فقط آمار تجمیعی را نمایش می‌دهد؛ دسترسی به پرونده‌های پزشکی نیازمند مجوز جداگانه و ثبت در گزارش ممیزی است.",
    ]
    buttons = []
    if overview["status"] in {"pending", "suspended"}:
        buttons.append([InlineKeyboardButton("▶️ فعال‌سازی کلینیک", callback_data=f"platform_clinic_activate:{clinic_id}")])
    if overview["status"] in {"pending", "active"}:
        buttons.append([InlineKeyboardButton("⏸ تعلیق کلینیک", callback_data=f"platform_clinic_suspend:{clinic_id}")])
    if overview["status"] in {"pending", "active", "suspended"}:
        buttons.append([InlineKeyboardButton("🗑 حذف کلینیک", callback_data=f"platform_clinic_delete_confirm:{clinic_id}")])
    if overview["status"] == "active" and bot["status"] in {"pending", "suspended"}:
        buttons.append([InlineKeyboardButton("▶️ فعال‌سازی ربات", callback_data=f"platform_bot_activate:{clinic_id}")])
    if bot["status"] in {"active", "pending"}:
        buttons.append([InlineKeyboardButton("⏸ تعلیق ربات", callback_data=f"platform_bot_suspend:{clinic_id}")])
    if bot["status"] in {"active", "pending", "suspended"}:
        buttons.append([InlineKeyboardButton("🗑 حذف اتصال ربات", callback_data=f"platform_bot_revoke:{clinic_id}")])
    if WEBAPP_URL and overview["status"] != "deleted":
        connect_url = WEBAPP_URL.rstrip("/") + f"/connect-bot?clinic_id={clinic_id}"
        buttons.append([InlineKeyboardButton("🔗 اتصال ربات اختصاصی", web_app=WebAppInfo(url=connect_url))])
    buttons.append([InlineKeyboardButton("⬅️ بازگشت به فهرست کلینیک‌ها", callback_data="platform_clinics_back")])
    await query.edit_message_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons))


async def clinics_back(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await show_platform_clinics(update, update.effective_user.id)


def _cancel_markup():
    return InlineKeyboardMarkup([[InlineKeyboardButton("لغو", callback_data="platform_cancel_add")]])


async def add_clinic_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    db = SessionLocal()
    try:
        list_clinics(db, update.effective_user.id)
    except PlatformAuthorizationError:
        await query.edit_message_text("⛔ دسترسی مدیر مرکزی Clinicos تأیید نشد.")
        return ConversationHandler.END
    finally:
        db.close()
    context.user_data["platform_new_clinic"] = {}
    await query.edit_message_text("نام کلینیک جدید را وارد کن:", reply_markup=_cancel_markup())
    return CLINIC_NAME


async def add_clinic_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = update.message.text.strip()
    if not 2 <= len(name) <= 200:
        await update.message.reply_text("نام کلینیک باید بین ۲ تا ۲۰۰ کاراکتر باشد.")
        return CLINIC_NAME
    context.user_data.setdefault("platform_new_clinic", {})["name"] = name
    await update.message.reply_text("زیردامنه انگلیسی کلینیک را وارد کن؛ مثال: clinic-a", reply_markup=_cancel_markup())
    return CLINIC_SLUG


async def add_clinic_slug(update: Update, context: ContextTypes.DEFAULT_TYPE):
    slug = update.message.text.strip().lower()
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", slug):
        await update.message.reply_text("زیردامنه معتبر نیست. فقط حروف کوچک انگلیسی، عدد و خط تیره داخلی مجاز است.")
        return CLINIC_SLUG
    context.user_data.setdefault("platform_new_clinic", {})["subdomain"] = slug
    await update.message.reply_text("شناسه عددی تلگرام پزشک مالک کلینیک را وارد کن:", reply_markup=_cancel_markup())
    return CLINIC_OWNER


async def add_clinic_owner(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        owner_id = int(update.message.text.strip())
        if owner_id <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("شناسه تلگرام باید یک عدد مثبت باشد.")
        return CLINIC_OWNER
    values = context.user_data.get("platform_new_clinic") or {}
    db = SessionLocal()
    try:
        result = create_clinic(db, update.effective_user.id, values.get("name", ""), values.get("subdomain", ""), owner_id)
    except PlatformAuthorizationError:
        await update.message.reply_text("⛔ دسترسی مدیر مرکزی Clinicos تأیید نشد.")
        return ConversationHandler.END
    except PlatformAdminValidationError as exc:
        await update.message.reply_text(f"❌ {exc}\nبرای شروع دوباره از /clinics استفاده کن.")
        return ConversationHandler.END
    except Exception:
        logger.exception("Platform clinic creation failed")
        await update.message.reply_text("ثبت کلینیک انجام نشد. لطفاً بعداً دوباره تلاش کن.")
        return ConversationHandler.END
    finally:
        db.close()
    context.user_data.pop("platform_new_clinic", None)
    await update.message.reply_text(
        "✅ کلینیک با موفقیت ثبت شد.\n"
        f"نام: {result['name']}\nشناسه: {result['clinic_id']}\n"
        f"زیردامنه: {result['subdomain']}\nمالک تلگرام: {result['owner_telegram_id']}\n\n"
        "اتصال ربات اختصاصی و فعال‌سازی دسترسی عملیاتی مالک در مرحله بعد انجام می‌شود."
    )
    await show_platform_clinics(update, update.effective_user.id)
    return ConversationHandler.END


async def cancel_add_clinic(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("platform_new_clinic", None)
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text("ثبت کلینیک لغو شد.")
    else:
        await update.effective_message.reply_text("ثبت کلینیک لغو شد.")
    return ConversationHandler.END



async def connect_bot_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Open the secure bot-token form for a clinic owner or Platform Owner."""
    if not context.args or len(context.args) != 1:
        await update.effective_message.reply_text("روش استفاده: /connect_bot شناسه_کلینیک")
        return
    try:
        clinic_id = int(context.args[0])
    except ValueError:
        await update.effective_message.reply_text("شناسه کلینیک معتبر نیست.")
        return
    db = SessionLocal()
    try:
        authorize_clinic_bot_management(db, update.effective_user.id, clinic_id)
    except PlatformAuthorizationError:
        await update.effective_message.reply_text("⛔ فقط مالک همین کلینیک یا مدیر مرکزی می‌تواند ربات آن را متصل کند.")
        return
    finally:
        db.close()
    if not WEBAPP_URL:
        await update.effective_message.reply_text("پنل اتصال ربات هنوز پیکربندی نشده است.")
        return
    url = WEBAPP_URL.rstrip("/") + f"/connect-bot?clinic_id={clinic_id}"
    await update.effective_message.reply_text(
        "برای اتصال ربات اختصاصی، فرم امن زیر را باز کن. توکن فقط در فرم HTTPS دریافت و رمزنگاری می‌شود؛ آن را در پیام چت ارسال نکن.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔐 اتصال امن ربات", web_app=WebAppInfo(url=url))]]),
    )




async def purge_clinic_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    try:
        clinic_id = int(query.data.rsplit(":", 1)[1])
        if clinic_id <= 0:
            raise ValueError
    except (ValueError, IndexError):
        await query.edit_message_text("شناسه کلینیک معتبر نیست.")
        return ConversationHandler.END

    db = SessionLocal()
    try:
        overview = get_clinic_overview(db, update.effective_user.id, clinic_id)
        if overview["status"] != "deleted":
            await query.edit_message_text("برای پاک‌سازی دائمی، ابتدا باید کلینیک را حذف نرم کنید.")
            return ConversationHandler.END
        context.user_data["platform_purge_clinic"] = {
            "clinic_id": clinic_id,
            "name": overview["name"],
        }
    except PlatformAuthorizationError:
        await query.edit_message_text("⛔ فقط مدیر مرکزی مجاز به این عملیات است.")
        return ConversationHandler.END
    except PlatformAdminValidationError:
        await query.edit_message_text("کلینیک موردنظر پیدا نشد.")
        return ConversationHandler.END
    finally:
        db.close()

    await query.edit_message_text(
        "☠️ هشدار: این عملیات برگشت‌ناپذیر است. تمام اطلاعات کلینیک، بیماران، پیام‌ها، حافظه‌ها، "
        "نوبت‌ها، لیدها، دانش اختصاصی، گزارش‌ها، اعضا، Webhook و اطلاعات ثبت‌شده ربات از Clinicos پاک می‌شوند.\n\n"
        "حساب‌های سراسری کاربران پلتفرم حذف نمی‌شوند. برای تأیید، نام دقیق کلینیک را ارسال کن:\n"
        f"«{overview['name']}»\n\n"
        "اگر توکن ربات قبلاً در BotFather صادر شده، پس از پاک‌سازی آن را نیز از BotFather لغو کن.\n"
        "برای انصراف /cancel را بفرست."
    )
    return PURGE_CLINIC_CONFIRM


async def purge_clinic_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pending = context.user_data.get("platform_purge_clinic") or {}
    clinic_id = pending.get("clinic_id")
    clinic_name = pending.get("name")
    typed_name = (update.message.text or "").strip()
    if not clinic_id or typed_name != clinic_name:
        await update.message.reply_text(
            "نام کلینیک دقیقاً مطابقت ندارد؛ عملیات انجام نشد. نام را دقیقاً وارد کن یا /cancel بزن."
        )
        return PURGE_CLINIC_CONFIRM

    db = SessionLocal()
    webhook_removed = True
    try:
        overview = get_clinic_overview(db, update.effective_user.id, clinic_id)
        actor_id = db.query(PlatformUser.id).filter(
            PlatformUser.telegram_id == update.effective_user.id,
            PlatformUser.status == "active",
        ).scalar()
        if actor_id is None:
            raise PlatformAuthorizationError("Platform Owner access is required.")
        bot_status = overview["bot"]["status"]
        if bot_status not in {"revoked", "not_connected"}:
            revoke_result = revoke_clinic_bot(db, clinic_id, actor_id)
            webhook_removed = bool(revoke_result.get("webhook_removed"))
        result = purge_clinic_data(db, update.effective_user.id, clinic_id, typed_name)
    except (PlatformAuthorizationError, PlatformAdminValidationError) as exc:
        await update.message.reply_text(f"❌ {exc}")
        return ConversationHandler.END
    except Exception:
        logger.exception("Permanent clinic purge failed clinic_id=%s", clinic_id)
        await update.message.reply_text(
            "❌ پاک‌سازی کامل نشد. کلینیک همچنان حذف‌شده و از دسترس خارج است؛ برای جلوگیری از حذف ناقص، وضعیت را بررسی می‌کنیم."
        )
        return ConversationHandler.END
    finally:
        db.close()

    context.user_data.pop("platform_purge_clinic", None)
    count = sum(result["removed_record_counts"].values())
    message = (
        "☠️ پاک‌سازی دائمی انجام شد.\n"
        f"تعداد ردیف‌های حذف‌شده: {count}\n"
        "اطلاعات کلینیک و داده‌های وابسته از دیتابیس Clinicos حذف شدند. حساب‌های سراسری کاربران حفظ شدند."
    )
    if not webhook_removed:
        message += (
            "\n⚠️ Webhook تلگرام از راه دور پاک نشد. توکن ذخیره‌شده در Clinicos حذف شده و مسیر محلی بسته است؛ "
            "برای بی‌اعتبارسازی کامل توکن، آن را در BotFather لغو کن."
        )
    await update.message.reply_text(message)
    await show_platform_clinics(update, update.effective_user.id)
    return ConversationHandler.END


async def cancel_purge_clinic(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("platform_purge_clinic", None)
    await update.effective_message.reply_text("پاک‌سازی دائمی لغو شد.")
    return ConversationHandler.END



def register_platform_handlers(app):
    app.add_handler(CommandHandler("clinics", platform_clinics_command))
    app.add_handler(CommandHandler("connect_bot", connect_bot_command))
    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(add_clinic_start, pattern=r"^platform_add_clinic$")],
        states={
            CLINIC_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_clinic_name)],
            CLINIC_SLUG: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_clinic_slug)],
            CLINIC_OWNER: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_clinic_owner)],
        },
        fallbacks=[
            CallbackQueryHandler(cancel_add_clinic, pattern=r"^platform_cancel_add$"),
            CommandHandler("cancel", cancel_add_clinic),
        ],
    ))
    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(purge_clinic_start, pattern=r"^platform_clinic_purge_confirm:\\d+$")],
        states={
            PURGE_CLINIC_CONFIRM: [MessageHandler(filters.TEXT & ~filters.COMMAND, purge_clinic_confirm)],
        },
        fallbacks=[CommandHandler("cancel", cancel_purge_clinic)],
    ))
    app.add_handler(CallbackQueryHandler(clinic_lifecycle_action, pattern=r"^platform_clinic_(?:activate|suspend|delete_confirm|delete):"))
    app.add_handler(CallbackQueryHandler(clinic_bot_lifecycle_action, pattern=r"^platform_bot_(?:activate|suspend|revoke):"))
    app.add_handler(CallbackQueryHandler(clinic_selected, pattern=r"^platform_clinic:"))
    app.add_handler(CallbackQueryHandler(clinics_back, pattern=r"^platform_clinics_back$"))


async def clinic_bot_lifecycle_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Platform Owner controls activation, suspension, and disconnection of a clinic bot."""
    query = update.callback_query
    await query.answer()
    try:
        action, raw_clinic_id = query.data.split(":", 1)
        clinic_id = int(raw_clinic_id)
        if clinic_id <= 0:
            raise ValueError
    except (ValueError, AttributeError):
        await query.edit_message_text("درخواست مدیریت ربات معتبر نیست.")
        return

    db = SessionLocal()
    try:
        # Enforce Platform Owner authority before any lifecycle mutation.
        get_clinic_overview(db, update.effective_user.id, clinic_id)
        actor_platform_user_id = db.query(PlatformUser.id).filter(
            PlatformUser.telegram_id == update.effective_user.id,
            PlatformUser.status == "active",
        ).scalar()
        if actor_platform_user_id is None:
            raise PlatformAuthorizationError("Platform Owner access is required.")
        if action == "platform_bot_activate":
            result = activate_clinic_bot(db, clinic_id, actor_platform_user_id, WEBHOOK_BASE_URL)
            message = f"✅ ربات @{result['username']} فعال شد و Webhook تنظیم شد."
        elif action == "platform_bot_suspend":
            result = suspend_clinic_bot(db, clinic_id, actor_platform_user_id)
            message = (
                f"⏸ ربات @{result['username']} تعلیق شد. اطلاعات کلینیک حفظ شده است."
                if result.get("webhook_removed") else
                f"⏸ ربات @{result['username']} در Clinicos تعلیق شد؛ تلگرام در دسترس نبود و پاک‌سازی Webhook کامل نشد، اما سرور پیام‌های آن را رد می‌کند."
            )
        elif action == "platform_bot_revoke":
            result = revoke_clinic_bot(db, clinic_id, update.effective_user.id)
            message = (
                f"🗑 اتصال ربات @{result['username']} حذف شد؛ سوابق کلینیک باقی مانده‌اند."
                if result.get("webhook_removed") else
                f"🗑 اتصال ربات @{result['username']} در Clinicos حذف شد؛ Webhook تلگرام قابل پاک‌سازی نبود، اما توکن محلی پاک و مسیر غیرفعال شد."
            )
        else:
            await query.edit_message_text("عملیات ناشناخته است.")
            return
    except PlatformAuthorizationError:
        await query.edit_message_text("⛔ فقط مدیر مرکزی مجاز به این عملیات است.")
        return
    except BotRegistryError as exc:
        await query.edit_message_text(f"❌ عملیات انجام نشد: {exc}")
        return
    except Exception:
        logger.exception("Platform clinic bot lifecycle action failed clinic_id=%s", clinic_id)
        await query.edit_message_text("❌ عملیات انجام نشد. وضعیت قبلی حفظ شده است.")
        return
    finally:
        db.close()

    await query.edit_message_text(message)
    await show_platform_clinics(update, update.effective_user.id)


async def clinic_lifecycle_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Platform Owner controls clinic activation, suspension, and soft deletion."""
    query = update.callback_query
    await query.answer()
    try:
        action, raw_clinic_id = query.data.split(":", 1)
        clinic_id = int(raw_clinic_id)
        if clinic_id <= 0:
            raise ValueError
    except (ValueError, AttributeError):
        await query.edit_message_text("درخواست مدیریت کلینیک معتبر نیست.")
        return

    if action == "platform_clinic_delete_confirm":
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("تأیید حذف کلینیک", callback_data=f"platform_clinic_delete:{clinic_id}")],
            [InlineKeyboardButton("انصراف", callback_data=f"platform_clinic:{clinic_id}")],
        ])
        await query.edit_message_text(
            "⚠️ کلینیک از دسترس خارج و به وضعیت حذف‌شده منتقل می‌شود. اتصال ربات نیز لغو خواهد شد؛ "
            "اما پرونده‌ها و سوابق بیماران حذف فیزیکی نمی‌شوند.",
            reply_markup=markup,
        )
        return

    db = SessionLocal()
    try:
        overview = get_clinic_overview(db, update.effective_user.id, clinic_id)
        actor_id = db.query(PlatformUser.id).filter(
            PlatformUser.telegram_id == update.effective_user.id,
            PlatformUser.status == "active",
        ).scalar()
        if actor_id is None:
            raise PlatformAuthorizationError("Platform Owner access is required.")

        if action == "platform_clinic_activate":
            result = update_clinic_lifecycle(db, update.effective_user.id, clinic_id, "activate")
            message = f"✅ کلینیک «{result['name']}» فعال شد. فعال‌سازی ربات مرحله جداگانه‌ای است."
        elif action == "platform_clinic_suspend":
            result = update_clinic_lifecycle(db, update.effective_user.id, clinic_id, "suspend")
            if overview["bot"]["status"] in {"active", "pending"}:
                suspend_clinic_bot(db, clinic_id, actor_id)
            message = f"⏸ کلینیک «{result['name']}» تعلیق شد؛ دسترسی و دریافت پیام متوقف شد."
        elif action == "platform_clinic_delete":
            result = update_clinic_lifecycle(db, update.effective_user.id, clinic_id, "delete")
            if overview["bot"]["status"] != "revoked" and overview["bot"]["status"] != "not_connected":
                revoke_clinic_bot(db, clinic_id, actor_id)
            message = f"🗑 کلینیک «{result['name']}» حذف نرم شد. سوابق و پرونده‌های پزشکی حفظ شده‌اند."
        else:
            await query.edit_message_text("عملیات ناشناخته است.")
            return
    except (PlatformAuthorizationError, PlatformAdminValidationError) as exc:
        await query.edit_message_text(f"❌ {exc}")
        return
    except BotRegistryError as exc:
        # Clinic status is already blocked locally; webhook cleanup may have failed remotely.
        logger.warning("Clinic bot cleanup incomplete clinic_id=%s", clinic_id)
        await query.edit_message_text(f"⚠️ وضعیت کلینیک تغییر کرد، اما پاک‌سازی کامل ربات نیازمند بررسی است: {exc}")
        return
    except Exception:
        logger.exception("Platform clinic lifecycle action failed clinic_id=%s", clinic_id)
        await query.edit_message_text("❌ عملیات انجام نشد یا نیازمند بررسی است.")
        return
    finally:
        db.close()

    await query.edit_message_text(message)
    await show_platform_clinics(update, update.effective_user.id)
