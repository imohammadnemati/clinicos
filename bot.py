"""\nClinicOS Telegram Bot – Final Production Version
Supports: language selection, role‑based menus, appointment wizard,
staff management, leads, escalations, Gemini-only AI orchestration,
and AI Facial Analysis & Aesthetic Recommendation System.
Fully internationalized (i18n) – UI texts in Fa, En, Az, Ar, Tr.
Includes a "Change Language" button in the main menu.

Note: Voice, Photo (for general use) and STT features are completely removed.
Google Gemini is the sole runtime AI provider; no alternate provider or fallback is configured.
"""

import logging
import time
import asyncio
import requests
from datetime import datetime, timedelta
from typing import Optional

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, WebAppInfo
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler,
    ConversationHandler, filters, ContextTypes
)
from config import BOT_TOKEN, OWNER_TELEGRAM_ID, GEMINI_API_KEY, WEBAPP_URL
from database import SessionLocal, init_db
from models import (
    Clinic, Staff, Patient, PatientAlias, Lead, Appointment, PlatformUser,
    AppointmentRequest, PipelineHistory, EscalationLog, RawMessage,
    ClinicPersona, ClinicWorkingHours, FollowupWindow, ServicePrice
)
from patient_agent import process_patient_message, shutdown_llm_provider
from appointment_engine import create_appointment_request, confirm_appointment, cancel_appointment, reschedule_appointment
from kpi_engine import get_kpi_summary
from scheduler import start_scheduler
from followup_engine import list_followups, cancel_followup
from faq_engine import list_faq_items, approve_faq, reject_faq
from secretary_copilot import get_secretary_briefing
from weekly_report import build_weekly_report
from platform_bot import PLATFORM_CLINICS_BUTTON, platform_clinics_command, register_platform_handlers
from i18n import get_text

# Import role utilities
from utils.role_utils import get_user_role, get_user_language, get_user_clinic_id

# Import facial analysis handler
from handlers.facial_analysis import (
    facial_start, facial_instructions_callback, facial_gender_callback,
    facial_age, facial_front_photo, facial_right_photo, facial_left_photo,
    FACIAL_START, FACIAL_INSTRUCTIONS, FACIAL_GENDER, FACIAL_AGE,
    FACIAL_FRONT_PHOTO, FACIAL_FRONT_CHECK, FACIAL_RIGHT_PHOTO,
    FACIAL_RIGHT_CHECK, FACIAL_LEFT_PHOTO, FACIAL_LEFT_CHECK,
    FACIAL_ANALYZING, FACIAL_RESULT
)

logging.basicConfig(level=logging.INFO)
# HTTPX logs request URLs containing the Telegram bot token. Never emit them.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("urllib3").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# ========== Conversation States ==========
LANG_SELECT = 1
APPT_SERVICE, APPT_DATE, APPT_TIME, APPT_CONFIRM = range(10, 14)
STAFF_ID, STAFF_CONFIRM = range(20, 22)

# ========== Helper Functions ==========
def get_patient_by_telegram_id(
    telegram_id: int, db, clinic_id: Optional[int] = None
) -> Optional[Patient]:
    """Return only the patient belonging to the trusted clinic context."""
    if clinic_id is None:
        clinic_id = get_user_clinic_id(telegram_id)
    if clinic_id is None:
        return None

    return (
        db.query(Patient)
        .join(PatientAlias, PatientAlias.patient_id == Patient.id)
        .filter(
            PatientAlias.platform == "telegram",
            PatientAlias.external_user_id == str(telegram_id),
            Patient.clinic_id == clinic_id,
        )
        .first()
    )


def get_or_create_patient_by_telegram(
    telegram_id: int, name: str, db, clinic_id: Optional[int] = None
) -> Patient:
    """Create a patient only when a trusted tenant is available."""
    if clinic_id is None:
        clinic_id = get_user_clinic_id(telegram_id)
    if clinic_id is None:
        raise ValueError("Trusted clinic context is required to create a patient.")

    patient = get_patient_by_telegram_id(telegram_id, db, clinic_id=clinic_id)
    if patient:
        return patient

    patient = Patient(
        clinic_id=clinic_id,
        name=name,
        first_seen=datetime.utcnow(),
        last_seen=datetime.utcnow(),
    )
    db.add(patient)
    db.flush()
    alias = PatientAlias(
        patient_id=patient.id,
        platform="telegram",
        external_user_id=str(telegram_id),
        confidence=0.9,
    )
    db.add(alias)
    db.commit()
    return patient

def set_user_language(user_id: int, lang: str, db, clinic_id: Optional[int] = None):
    """Update language only inside the user's trusted clinic."""
    if clinic_id is None:
        clinic_id = get_user_clinic_id(user_id)
    if clinic_id is None:
        return False

    staff = db.query(Staff).filter(
        Staff.telegram_id == user_id,
        Staff.clinic_id == clinic_id,
    ).first()
    if staff:
        staff.language = lang
        db.commit()
        return True

    patient = get_patient_by_telegram_id(user_id, db, clinic_id=clinic_id)
    if patient:
        patient.preferred_language = lang
        db.commit()
        return True

    return False


def _is_active_platform_owner(db, user_id: int) -> bool:
    """Platform owners are platform-scoped identities and must not require a clinic."""
    return db.query(PlatformUser).filter(
        PlatformUser.telegram_id == user_id,
        PlatformUser.role == "platform_owner",
        PlatformUser.status == "active",
    ).first() is not None

def get_main_keyboard(role: str, lang: str = "fa", platform_owner: bool = False):
    """Return dynamic keyboard with translated labels, including language change button."""
    if role == 'owner':
        buttons = [
            [get_text("btn_dashboard", lang), get_text("btn_staff", lang)],
            [get_text("btn_clinic", lang), get_text("btn_settings", lang)],
            [get_text("btn_revenue", lang), get_text("btn_reports", lang)]
        ]
    elif role == 'doctor':
        buttons = [
            [get_text("btn_today", lang), get_text("btn_patients", lang)],
            [get_text("btn_escalations", lang), get_text("btn_performance", lang)]
        ]
    elif role == 'secretary':
        buttons = [
            [get_text("btn_appointments", lang), get_text("btn_patients", lang)],
            [get_text("btn_leads", lang), get_text("btn_notifications", lang)],
            [get_text("btn_statistics", lang), get_text("btn_handoff", lang)]
        ]
    else:  # patient
        buttons = [
            [get_text("btn_home", lang), get_text("btn_book_appointment", lang)],
            [get_text("btn_ask_clinic", lang), get_text("btn_services", lang)],
            [get_text("btn_human_receptionist", lang), get_text("btn_my_appointments", lang)]
        ]
    
    if platform_owner:
        buttons.append([PLATFORM_CLINICS_BUTTON])

    # Add Facial Analysis button for all roles (with role-appropriate label)
    buttons.append([get_text("btn_facial_analysis", lang)])
    
    # Language change button at the bottom
    buttons.append([get_text("btn_change_language", lang)])
    return ReplyKeyboardMarkup(buttons, resize_keyboard=True)

def format_dashboard(role: str, clinic_id: int, db, user_id: int, lang: str = "fa") -> str:
    """Return dashboard text based on role, with i18n."""
    if role == 'owner':
        summary = get_kpi_summary(clinic_id)
        today = summary['today']
        return get_text("dashboard_owner", lang).format(
            leads=today['leads'],
            booked=today['booked'],
            revenue=today['revenue']
        )
    elif role == 'secretary':
        today = datetime.utcnow().date()
        start = datetime(today.year, today.month, today.day)
        messages = db.query(RawMessage).filter(RawMessage.clinic_id == clinic_id, RawMessage.created_at >= start).count()
        leads = db.query(Lead).filter(Lead.clinic_id == clinic_id, Lead.created_at >= start).count()
        appts = db.query(Appointment).filter(Appointment.clinic_id == clinic_id, Appointment.appointment_date >= start).count()
        esc = db.query(EscalationLog).filter(EscalationLog.clinic_id == clinic_id, EscalationLog.created_at >= start).count()
        return get_text("dashboard_secretary", lang).format(
            messages=messages,
            leads=leads,
            appts=appts,
            esc=esc
        )
    elif role == 'doctor':
        today_start = datetime.utcnow().replace(hour=0, minute=0, second=0)
        pending = db.query(EscalationLog).filter(
            EscalationLog.clinic_id == clinic_id,
            EscalationLog.created_at >= today_start,
            EscalationLog.escalated_to == 'doctor'
        ).count()
        return get_text("dashboard_doctor", lang).format(pending=pending)
    else:
        patient = get_patient_by_telegram_id(user_id, db, clinic_id=clinic_id)
        name = patient.name if patient else "عزیز"
        return get_text("welcome_patient", lang).format(name=name)

# ========== Language Change Function ==========
async def change_language(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show language selection inline keyboard."""
    keyboard = [
        [InlineKeyboardButton(get_text("lang_fa", "fa"), callback_data="lang_fa")],
        [InlineKeyboardButton(get_text("lang_en", "fa"), callback_data="lang_en")],
        [InlineKeyboardButton(get_text("lang_az", "fa"), callback_data="lang_az")],
        [InlineKeyboardButton(get_text("lang_ar", "fa"), callback_data="lang_ar")],
        [InlineKeyboardButton(get_text("lang_tr", "fa"), callback_data="lang_tr")]
    ]
    await update.message.reply_text(
        get_text("lang_select_title", "fa"),
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

# ========== Conversation Handlers ==========
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Always show language selection menu first."""
    user_id = update.effective_user.id
    db = SessionLocal()
    try:
        lang = get_user_language(user_id)  # not used, but we could log
    finally:
        db.close()

    keyboard = [
        [InlineKeyboardButton(get_text("lang_fa", "fa"), callback_data="lang_fa")],
        [InlineKeyboardButton(get_text("lang_en", "fa"), callback_data="lang_en")],
        [InlineKeyboardButton(get_text("lang_az", "fa"), callback_data="lang_az")],
        [InlineKeyboardButton(get_text("lang_ar", "fa"), callback_data="lang_ar")],
        [InlineKeyboardButton(get_text("lang_tr", "fa"), callback_data="lang_tr")]
    ]
    await update.message.reply_text(
        get_text("lang_select_title", "fa"),
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return LANG_SELECT

async def language_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    lang_code = query.data.split('_')[1]
    user_id = update.effective_user.id
    db = SessionLocal()
    try:
        # Platform owners are authorized at platform scope, not through a clinic.
        if _is_active_platform_owner(db, user_id):
            context.user_data["platform_language"] = lang_code
            welcome = get_text("lang_selected", lang_code)
            await query.edit_message_text(welcome)
            # Preserve the complete owner dashboard; platform administration is
            # an additional entry, not a replacement for the existing menu.
            keyboard = get_main_keyboard("owner", lang_code, platform_owner=True)
            await update.effective_message.reply_text(
                "🏥 به پنل مدیریت مرکزی Clinicos خوش آمدید.",
                reply_markup=keyboard,
            )
            return ConversationHandler.END

        clinic_id = get_user_clinic_id(user_id)
        if clinic_id is None:
            await query.edit_message_text(
                "Clinic context could not be verified. Please register through your clinic link first."
            )
            return ConversationHandler.END
        set_user_language(user_id, lang_code, db, clinic_id=clinic_id)
        role = get_user_role(user_id)
        welcome = get_text("lang_selected", lang_code)
        await query.edit_message_text(welcome)
        await send_main_menu(update, context, role, clinic_id, db, user_id, lang_code)
    finally:
        db.close()
    return ConversationHandler.END

async def send_main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE,
                         role: str, clinic_id: int, db, user_id: int, lang: str = "fa"):
    text = format_dashboard(role, clinic_id, db, user_id, lang)
    is_platform_owner = db.query(PlatformUser).filter(
        PlatformUser.telegram_id == user_id,
        PlatformUser.role == "platform_owner",
        PlatformUser.status == "active",
    ).first() is not None
    keyboard = get_main_keyboard(role, lang, platform_owner=is_platform_owner)
    await update.effective_message.reply_text(
        text, parse_mode='Markdown', reply_markup=keyboard
    )


async def show_owner_clinic(update: Update, clinic_id: int, lang: str = "fa"):
    db = SessionLocal()
    try:
        clinic = db.query(Clinic).filter(Clinic.id == clinic_id).first()
        if not clinic:
            await update.effective_message.reply_text("اطلاعات کلینیک پیدا نشد.")
            return
        staff_count = db.query(Staff).filter(Staff.clinic_id == clinic_id).count()
        patient_count = db.query(Patient).filter(Patient.clinic_id == clinic_id).count()
        await update.effective_message.reply_text(
            "🏥 اطلاعات کلینیک\n\n"
            f"نام: {clinic.name or 'ثبت نشده'}\n"
            f"شناسه داخلی: {clinic.id}\n"
            f"زیردامنه: {clinic.subdomain or 'تنظیم نشده'}\n"
            f"کارمندان ثبت‌شده: {staff_count}\n"
            f"بیماران ثبت‌شده: {patient_count}"
        )
    finally:
        db.close()


async def show_owner_settings(update: Update, clinic_id: int):
    db = SessionLocal()
    try:
        persona = db.query(ClinicPersona).filter(
            ClinicPersona.clinic_id == clinic_id
        ).first()
        hours = db.query(ClinicWorkingHours).filter(
            ClinicWorkingHours.clinic_id == clinic_id
        ).order_by(ClinicWorkingHours.id).all()
        followups = db.query(FollowupWindow).filter(
            FollowupWindow.clinic_id == clinic_id
        ).order_by(FollowupWindow.days_after).all()
        prices = db.query(ServicePrice).filter(
            ServicePrice.clinic_id == clinic_id,
            ServicePrice.effective_date <= datetime.utcnow(),
        ).all()
        now = datetime.utcnow()
        prices = [p for p in prices if p.expires_at is None or p.expires_at > now]

        lines = [
            "⚙️ تنظیمات فعلی کلینیک",
            "",
            f"نام پاسخ‌گوی مجازی: {persona.receptionist_name if persona else 'سارا (پیش‌فرض)'}",
            f"لحن پاسخ‌گویی: {persona.tone if persona else 'friendly (پیش‌فرض)'}",
            f"رسمیت پاسخ‌گویی: {persona.formality if persona else 'semi-formal (پیش‌فرض)'}",
            "",
            "🕒 ساعات کاری:",
        ]
        if hours:
            lines.extend(
                f"• {h.start_time.strftime('%H:%M') if h.start_time else '--:--'} تا "
                f"{h.end_time.strftime('%H:%M') if h.end_time else '--:--'}"
                for h in hours
            )
        else:
            lines.append("• ساعات کاری اختصاصی ثبت نشده است.")
        lines.append("")
        lines.append("🔁 قوانین پیگیری:")
        lines.extend(
            f"• {item.service or 'همه خدمات'}: {item.days_after} روز بعد"
            for item in followups
        ) if followups else lines.append("• هنوز قانونی ثبت نشده است.")
        lines.append("")
        lines.append(f"💵 قیمت‌های فعال ثبت‌شده: {len(prices)}")
        lines.append("")
        lines.append("این صفحه فعلاً وضعیت تنظیمات را نمایش می‌دهد؛ ویرایش تنظیمات از داخل ربات هنوز فعال نشده است.")
        await update.effective_message.reply_text("\n".join(lines))
    finally:
        db.close()


async def show_owner_revenue(update: Update, clinic_id: int):
    now = datetime.utcnow()
    month_start = datetime(now.year, now.month, 1)
    db = SessionLocal()
    try:
        appointments = db.query(Appointment).filter(
            Appointment.clinic_id == clinic_id,
            Appointment.revenue.isnot(None),
        ).all()
        all_revenue = sum(float(a.revenue or 0) for a in appointments)
        month_revenue = sum(
            float(a.revenue or 0) for a in appointments
            if a.appointment_date and a.appointment_date >= month_start
        )
        lines = [
            "💰 گزارش درآمد ثبت‌شده",
            "",
            f"درآمد این ماه: {month_revenue:,.0f}",
            f"درآمد کل ثبت‌شده: {all_revenue:,.0f}",
            f"تعداد نوبت‌های دارای مبلغ: {len(appointments)}",
            "",
            "توجه: این ارقام فقط از مبالغ ثبت‌شده در نوبت‌ها محاسبه شده‌اند؛ داده ثبت‌نشده درآمد صفر محسوب نمی‌شود."
        ]
        await update.effective_message.reply_text("\n".join(lines))
    finally:
        db.close()


async def show_owner_reports(update: Update, clinic_id: int):
    db = SessionLocal()
    try:
        report = build_weekly_report(db, clinic_id)
        current, trends = report["current"], report["trends"]
        def trend(value):
            return "بدون مبنای مقایسه" if value is None else f"{value:+.1f}%"
        lines = [
            "📈 گزارش هفتگی کلینیک",
            f"بازه: {report['period_start']} تا {report['period_end']}",
            f"روزهای دارای داده: {current['days_with_data']} از ۷",
            f"پیام‌ها: {current['messages']}",
            f"لیدهای جدید: {current['leads']} ({trend(trends['leads_percent'])})",
            f"نوبت‌های ثبت‌شده: {current['booked']} ({trend(trends['booked_percent'])})",
            f"نرخ تبدیل: {current['conversion_rate']}%",
            f"ویزیت تکمیل‌شده: {current['completed']}",
            f"عدم مراجعه: {current['no_shows']}",
            f"درآمد ثبت‌شده: {current['revenue']:,.0f} ({trend(trends['revenue_percent'])})",
        ]
        await update.effective_message.reply_text("\n".join(lines))
    finally:
        db.close()


async def main_menu_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    user_id = update.effective_user.id
    db = SessionLocal()
    try:
        lang = get_user_language(user_id)
        if not lang:
            await start(update, context)
            return

        platform_owner = _is_active_platform_owner(db, user_id)
        lang = context.user_data.get("platform_language", lang)
        btn_change = get_text("btn_change_language", lang)
        if platform_owner:
            if text == PLATFORM_CLINICS_BUTTON:
                await platform_clinics_command(update, context)
            elif text == btn_change:
                await change_language(update, context)
            elif text == get_text("btn_facial_analysis", lang):
                await facial_start(update, context)
            else:
                # Keep the full owner menu visible. Tenant-scoped operations
                # must be entered from a selected clinic, never guessed globally.
                keyboard = get_main_keyboard("owner", lang, platform_owner=True)
                await update.message.reply_text(
                    "🏥 پنل مدیریت مرکزی Clinicos\n"
                    "برای عملیات اختصاصی هر کلینیک، ابتدا آن را از «مدیریت کلینیک‌ها» انتخاب کن.",
                    reply_markup=keyboard,
                )
            return

        role = get_user_role(user_id)
        clinic_id = get_user_clinic_id(user_id)
        if clinic_id is None:
            await update.message.reply_text(
                "Clinic context could not be verified. Please register through your clinic link first."
            )
            return

        if text == btn_change:
            await change_language(update, context)
            return

        btn_home = get_text("btn_home", lang)
        btn_dashboard = get_text("btn_dashboard", lang)
        btn_book = get_text("btn_book_appointment", lang)
        btn_human = get_text("btn_human_receptionist", lang)
        btn_handoff = get_text("btn_handoff", lang)
        btn_staff = get_text("btn_staff", lang)
        btn_clinic = get_text("btn_clinic", lang)
        btn_settings = get_text("btn_settings", lang)
        btn_revenue = get_text("btn_revenue", lang)
        btn_reports = get_text("btn_reports", lang)
        btn_leads = get_text("btn_leads", lang)
        btn_today = get_text("btn_today", lang)
        btn_escalations = get_text("btn_escalations", lang)
        btn_statistics = get_text("btn_statistics", lang)
        btn_appointments = get_text("btn_appointments", lang)
        btn_my_appointments = get_text("btn_my_appointments", lang)
        btn_ask = get_text("btn_ask_clinic", lang)
        btn_facial = get_text("btn_facial_analysis", lang)

        if text == PLATFORM_CLINICS_BUTTON:
            await platform_clinics_command(update, context)
        elif text in (btn_dashboard, btn_home):
            await send_main_menu(update, context, role, clinic_id, db, user_id, lang)
        elif text == btn_book:
            await start_appointment_booking(update, context, clinic_id, lang)
        elif text in (btn_human, btn_handoff):
            await human_handoff(update, context, clinic_id, lang)
        elif text == btn_staff and role == 'owner':
            await show_staff_menu(update, context, clinic_id, lang)
        elif text == btn_clinic and role == 'owner':
            await show_owner_clinic(update, clinic_id, lang)
        elif text == btn_settings and role == 'owner':
            await show_owner_settings(update, clinic_id)
        elif text == btn_revenue and role == 'owner':
            await show_owner_revenue(update, clinic_id)
        elif text == btn_reports and role == 'owner':
            await show_owner_reports(update, clinic_id)
        elif text == btn_leads and role in ('secretary', 'owner'):
            await show_leads(update, context, clinic_id, lang)
        elif text == btn_today and role == 'doctor':
            await show_doctor_today(update, context, clinic_id, lang)
        elif text == btn_escalations and role == 'doctor':
            await show_doctor_escalations(update, context, clinic_id, lang)
        elif text == btn_statistics and role == 'secretary':
            await show_secretary_stats(update, context, clinic_id, lang)
        elif text == btn_appointments and role in ('secretary', 'doctor'):
            await show_appointments(update, context, clinic_id, role, lang)
        elif text == btn_my_appointments and role == 'patient':
            await show_patient_appointments(update, context, lang)
        elif text == btn_ask and role == 'patient':
            await process_patient_message(update, None, clinic_id, "telegram", str(user_id), text, db=db, lang=lang)
        elif text == btn_facial:
            # Start facial analysis flow
            await facial_start(update, context)
        else:
            await process_patient_message(update, None, clinic_id, "telegram", str(user_id), text, db=db, lang=lang)
    finally:
        db.close()

# ========== Appointment Wizard ==========
async def start_appointment_booking(update: Update, context: ContextTypes.DEFAULT_TYPE,
                                    clinic_id: int, lang: str = "fa"):
    keyboard = [
        [InlineKeyboardButton(get_text("appt_service_botox", lang), callback_data="appt_service_botox")],
        [InlineKeyboardButton(get_text("appt_service_filler", lang), callback_data="appt_service_filler")],
        [InlineKeyboardButton(get_text("appt_service_laser", lang), callback_data="appt_service_laser")],
        [InlineKeyboardButton(get_text("appt_service_mesotherapy", lang), callback_data="appt_service_mesotherapy")],
        [InlineKeyboardButton(get_text("appt_service_surgery", lang), callback_data="appt_service_surgery")],
        [InlineKeyboardButton(get_text("appt_cancel", lang), callback_data="appt_cancel")]
    ]
    await update.message.reply_text(
        get_text("appt_select_service", lang),
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return APPT_SERVICE

async def appointment_service_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    user_id = update.effective_user.id
    db = SessionLocal()
    try:
        lang = get_user_language(user_id) or "fa"
    finally:
        db.close()

    if data == "appt_cancel":
        await query.edit_message_text(get_text("appt_cancelled", lang))
        return ConversationHandler.END
    service = data.split('_')[-1]
    context.user_data['booking_service'] = service
    await query.edit_message_text(get_text("appt_enter_date", lang))
    return APPT_DATE

async def appointment_date(update: Update, context: ContextTypes.DEFAULT_TYPE):
    date_str = update.message.text.strip()
    user_id = update.effective_user.id
    db = SessionLocal()
    try:
        lang = get_user_language(user_id) or "fa"
    finally:
        db.close()

    try:
        datetime.strptime(date_str, "%Y-%m-%d")
        context.user_data['booking_date'] = date_str
        await update.message.reply_text(get_text("appt_enter_time", lang))
        return APPT_TIME
    except ValueError:
        await update.message.reply_text(get_text("error_invalid_date", lang))
        return APPT_DATE

async def appointment_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    time_str = update.message.text.strip()
    user_id = update.effective_user.id
    db = SessionLocal()
    try:
        lang = get_user_language(user_id) or "fa"
    finally:
        db.close()

    import re
    if not re.match(r'^([0-1]?[0-9]|2[0-3]):[0-5][0-9]$', time_str):
        await update.message.reply_text(get_text("error_invalid_time", lang))
        return APPT_TIME
    context.user_data['booking_time'] = time_str
    service = context.user_data['booking_service']
    date = context.user_data['booking_date']
    confirm_text = get_text("appt_confirm", lang).format(
        service=service, date=date, time=time_str
    )
    keyboard = [
        [InlineKeyboardButton(get_text("appt_confirm_yes", lang), callback_data="appt_confirm_yes")],
        [InlineKeyboardButton(get_text("appt_confirm_no", lang), callback_data="appt_confirm_no")]
    ]
    await update.message.reply_text(confirm_text, reply_markup=InlineKeyboardMarkup(keyboard))
    return APPT_CONFIRM

async def appointment_confirm_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = update.effective_user.id
    db = SessionLocal()
    try:
        lang = get_user_language(user_id) or "fa"
    finally:
        db.close()

    if query.data == "appt_confirm_no":
        await query.edit_message_text(get_text("appt_cancelled", lang))
        return ConversationHandler.END

    db = SessionLocal()
    try:
        # The booking wizard is patient-facing. Never trust the menu state or
        # callback payload as authorization; re-check the caller's role here.
        if get_user_role(user_id) != "patient":
            await query.edit_message_text(
                "Only registered patients can request an appointment through this flow."
            )
            return ConversationHandler.END

        clinic_id = get_user_clinic_id(user_id)
        if clinic_id is None:
            await query.edit_message_text(
                "Clinic context could not be verified. Please register through your clinic link first."
            )
            return ConversationHandler.END
        patient = get_patient_by_telegram_id(user_id, db, clinic_id=clinic_id)
        if not patient:
            patient = get_or_create_patient_by_telegram(
                user_id, update.effective_user.full_name, db, clinic_id=clinic_id
            )
        service = context.user_data['booking_service']
        date_str = context.user_data['booking_date']
        time_str = context.user_data['booking_time']
        suggested_datetime = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
        lead = db.query(Lead).filter_by(
            clinic_id=clinic_id, patient_id=patient.id, pipeline_stage='new'
        ).first()
        if not lead:
            lead = Lead(clinic_id=clinic_id, patient_id=patient.id, service=service, lead_score=5.0, pipeline_stage='new')
            db.add(lead)
            db.commit()
        request_id = create_appointment_request(lead.id, suggested_datetime)
        if request_id is None:
            await query.edit_message_text(get_text("appt_booking_error", lang))
            return ConversationHandler.END

        await query.edit_message_text(
            get_text("appt_booking_success", lang).format(request_id=request_id)
        )
    except Exception as e:
        logger.error(f"Booking error: {e}")
        await query.edit_message_text(get_text("appt_booking_error", lang))
    finally:
        db.close()
    return ConversationHandler.END

# ========== Human Handoff ==========
async def human_handoff(update: Update, context: ContextTypes.DEFAULT_TYPE,
                         clinic_id: int, lang: str = "fa"):
    user_id = update.effective_user.id
    db = SessionLocal()
    try:
        patient = get_patient_by_telegram_id(user_id, db, clinic_id=clinic_id)
        if not patient:
            await update.message.reply_text(get_text("human_handoff_register_first", lang))
            return
        escalation = EscalationLog(
            clinic_id=clinic_id, patient_id=patient.id, reason="human_request",
            trigger="button", escalated_to="secretary", created_at=datetime.utcnow()
        )
        db.add(escalation)
        db.commit()
        secretaries = db.query(Staff).filter_by(clinic_id=clinic_id, role='secretary').all()
        for sec in secretaries:
            await context.bot.send_message(
                chat_id=sec.telegram_id,
                text=get_text("human_handoff_alert", lang).format(patient_name=patient.name or patient.id)
            )
        await update.message.reply_text(get_text("human_handoff_sent", lang))
    finally:
        db.close()

# ========== Staff Management ==========
def staff_menu_markup(lang: str = "fa"):
    keyboard = [
        [InlineKeyboardButton(get_text("staff_add_doctor", lang), callback_data="staff_add_doctor")],
        [InlineKeyboardButton(get_text("staff_add_secretary", lang), callback_data="staff_add_secretary")],
        [InlineKeyboardButton(get_text("staff_list", lang), callback_data="staff_list")],
        [InlineKeyboardButton(get_text("staff_remove", lang), callback_data="staff_remove")],
        [InlineKeyboardButton(get_text("staff_back", lang), callback_data="staff_back")]
    ]
    return InlineKeyboardMarkup(keyboard)


def staff_cancel_markup(lang: str = "fa"):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(get_text("staff_back", lang), callback_data="staff_cancel_add")
    ]])


async def show_staff_menu(update: Update, context: ContextTypes.DEFAULT_TYPE,
                           clinic_id: int, lang: str = "fa"):
    await update.effective_message.reply_text(
        get_text("staff_management_title", lang),
        reply_markup=staff_menu_markup(lang)
    )


async def cancel_staff_add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = update.effective_user.id
    if get_user_role(user_id) != "owner":
        if query:
            await query.answer()
            await query.edit_message_text("دسترسی مجاز نیست.")
        else:
            await update.effective_message.reply_text("دسترسی مجاز نیست.")
        return ConversationHandler.END

    db = SessionLocal()
    try:
        lang = get_user_language(user_id) or "fa"
    finally:
        db.close()
    context.user_data.pop("new_staff_role", None)
    context.user_data.pop("new_staff_id", None)
    if query:
        await query.answer()
        await query.edit_message_text(
            get_text("staff_management_title", lang),
            reply_markup=staff_menu_markup(lang)
        )
    else:
        await update.effective_message.reply_text(
            get_text("staff_management_title", lang),
            reply_markup=staff_menu_markup(lang)
        )
    return ConversationHandler.END

async def staff_menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    user_id = update.effective_user.id
    if get_user_role(user_id) != "owner":
        await query.edit_message_text("Only clinic owners can manage staff.")
        return ConversationHandler.END
    db = SessionLocal()
    try:
        lang = get_user_language(user_id) or "fa"
    finally:
        db.close()

    if data == "staff_back":
        await query.edit_message_text("...")
        user_id = update.effective_user.id
        db = SessionLocal()
        try:
            role = get_user_role(user_id)
            clinic_id = get_user_clinic_id(user_id)
            lang = get_user_language(user_id) or "fa"
            await send_main_menu(update, context, role, clinic_id, db, user_id, lang)
        finally:
            db.close()
        return

    if data.startswith("staff_add"):
        role = data.split('_')[2]
        context.user_data['new_staff_role'] = role
        if role not in ("doctor", "secretary"):
            await query.edit_message_text("این نقش در سیستم پشتیبانی نمی‌شود.")
            return ConversationHandler.END
        await query.edit_message_text(
            get_text("staff_enter_id", lang).format(role=role),
            reply_markup=staff_cancel_markup(lang)
        )
        return STAFF_ID
    elif data == "staff_list":
        await show_staff_list(update, context, None, lang)
    elif data == "staff_remove":
        await show_remove_staff(update, context, None, lang)

async def add_staff_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    db = SessionLocal()
    try:
        lang = get_user_language(user_id) or "fa"
    finally:
        db.close()

    try:
        new_id = int(update.message.text.strip())
    except ValueError:
        await update.message.reply_text("❌ شناسه باید عدد باشد. دوباره وارد کنید:")
        return STAFF_ID
    context.user_data['new_staff_id'] = new_id
    await update.message.reply_text(
        get_text("staff_confirm_add", lang).format(
            id=new_id, role=context.user_data['new_staff_role']
        ),
        reply_markup=staff_cancel_markup(lang)
    )
    return STAFF_CONFIRM

async def add_staff_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if get_user_role(user_id) != "owner":
        context.user_data.pop("new_staff_role", None)
        context.user_data.pop("new_staff_id", None)
        await update.message.reply_text("Only clinic owners can manage staff.")
        return ConversationHandler.END
    db = SessionLocal()
    try:
        lang = get_user_language(user_id) or "fa"
    finally:
        db.close()

    if update.message.text.lower() not in ['بله', 'yes', 'بلي']:
        context.user_data.pop("new_staff_role", None)
        context.user_data.pop("new_staff_id", None)
        await update.message.reply_text(
            get_text("staff_remove_cancelled", lang),
            reply_markup=staff_menu_markup(lang)
        )
        return ConversationHandler.END

    db = SessionLocal()
    try:
        clinic_id = get_user_clinic_id(user_id)
        if clinic_id is None:
            await update.message.reply_text(
                "Clinic context could not be verified."
            )
            return ConversationHandler.END
        role = context.user_data['new_staff_role']
        if role not in ("doctor", "secretary"):
            await update.message.reply_text("Invalid staff role.")
            return ConversationHandler.END
        new_id = context.user_data['new_staff_id']
        if db.query(Staff).filter(
            Staff.telegram_id == new_id, Staff.clinic_id == clinic_id
        ).first():
            await update.message.reply_text(get_text("staff_already_exists", lang))
            return ConversationHandler.END
        new_staff = Staff(
            clinic_id=clinic_id, telegram_id=new_id,
            name=f"User {new_id}", role=role,
            created_at=datetime.utcnow()
        )
        db.add(new_staff)
        db.commit()
        await update.message.reply_text(
            get_text("staff_added", lang).format(id=new_id, role=role)
        )
    except Exception as e:
        logger.error(f"Add staff error: {e}")
        await update.message.reply_text(get_text("staff_add_error", lang))
    finally:
        db.close()
    context.user_data.pop("new_staff_role", None)
    context.user_data.pop("new_staff_id", None)
    return ConversationHandler.END

async def show_staff_list(update: Update, context: ContextTypes.DEFAULT_TYPE,
                           clinic_id: int, lang: str = "fa"):
    user_id = update.effective_user.id
    db = SessionLocal()
    try:
        if clinic_id is None:
            clinic_id = get_user_clinic_id(user_id)
        staff = db.query(Staff).filter_by(clinic_id=clinic_id).all()
        if not staff:
            await update.message.reply_text(get_text("staff_list_empty", lang))
        else:
            msg = get_text("staff_list_title", lang) + "\n"
            for s in staff:
                msg += get_text("staff_list_item", lang).format(
                    id=s.telegram_id, name=s.name, role=s.role
                ) + "\n"
            await update.message.reply_text(msg, parse_mode='Markdown')
    finally:
        db.close()

async def show_remove_staff(update: Update, context: ContextTypes.DEFAULT_TYPE,
                             clinic_id: int, lang: str = "fa"):
    user_id = update.effective_user.id
    db = SessionLocal()
    try:
        if clinic_id is None:
            clinic_id = get_user_clinic_id(user_id)
        staff = db.query(Staff).filter_by(clinic_id=clinic_id).all()
        if not staff:
            await update.message.reply_text(get_text("staff_list_empty", lang))
            return
        keyboard = [
            [InlineKeyboardButton(f"{s.name} ({s.role})", callback_data=f"remove_staff_{s.id}")]
            for s in staff
        ]
        keyboard.append([InlineKeyboardButton(get_text("staff_back", lang), callback_data="staff_back")])
        await update.message.reply_text(
            get_text("staff_select_remove", lang),
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
    finally:
        db.close()

async def remove_staff_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    user_id = update.effective_user.id
    if get_user_role(user_id) != "owner":
        await query.edit_message_text("Only clinic owners can manage staff.")
        return
    db = SessionLocal()
    try:
        lang = get_user_language(user_id) or "fa"
    finally:
        db.close()

    if data == "staff_back":
        await query.edit_message_text("...")
        user_id = update.effective_user.id
        db = SessionLocal()
        try:
            role = get_user_role(user_id)
            clinic_id = get_user_clinic_id(user_id)
            lang = get_user_language(user_id) or "fa"
            await send_main_menu(update, context, role, clinic_id, db, user_id, lang)
        finally:
            db.close()
        return

    staff_id = int(data.split('_')[2])
    db = SessionLocal()
    try:
        clinic_id = get_user_clinic_id(user_id)
        if clinic_id is None:
            await query.edit_message_text(
                "Clinic context could not be verified."
            )
            return
        staff = db.query(Staff).filter(
            Staff.id == staff_id, Staff.clinic_id == clinic_id
        ).first()
        if not staff:
            await query.edit_message_text(get_text("staff_not_found", lang))
            return

        if staff.role == "owner" or staff.telegram_id == user_id:
            await query.edit_message_text(
                "Owner accounts and your own account cannot be removed through this flow."
            )
            return

        db.delete(staff)
        db.commit()
        await query.edit_message_text(
            get_text("staff_removed", lang).format(name=staff.name)
        )
    finally:
        db.close()

async def followups_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show clinic-scoped pending and failed follow-up tasks to authorized staff."""
    user_id = update.effective_user.id
    role = get_user_role(user_id)
    clinic_id = get_user_clinic_id(user_id)
    if role not in ("owner", "doctor", "secretary") or clinic_id is None:
        await update.message.reply_text("این بخش فقط برای اعضای مجاز تیم کلینیک فعال است.")
        return

    rows = list_followups(clinic_id, status="pending", limit=20)
    failed = list_followups(clinic_id, status="failed", limit=20)
    rows = rows + failed
    if not rows:
        await update.message.reply_text("پیگیری در انتظار یا ناموفق وجود ندارد.")
        return

    db = SessionLocal()
    try:
        lines = ["پیگیری‌های کلینیک (حداکثر ۴۰ مورد):"]
        for item in rows:
            patient = db.query(Patient).filter(
                Patient.id == item["patient_id"],
                Patient.clinic_id == clinic_id,
            ).first()
            patient_name = patient.name if patient else "بیمار نامشخص"
            due = (item["due_at"] or "")[:16].replace("T", " ")
            status_label = "ناموفق" if item["status"] == "failed" else "در انتظار"
            lines.append(
                f'#{item["id"]} | {patient_name} | {due} | {status_label}'
            )
        lines.append("لغو مورد: /cancel_followup شناسه")
        await update.message.reply_text("\n".join(lines))
    finally:
        db.close()


async def cancel_followup_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Cancel a pending follow-up only inside the authenticated staff clinic."""
    user_id = update.effective_user.id
    role = get_user_role(user_id)
    clinic_id = get_user_clinic_id(user_id)
    if role not in ("owner", "doctor", "secretary") or clinic_id is None:
        await update.message.reply_text("دسترسی مجاز نیست.")
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("فرمت صحیح: /cancel_followup شناسه")
        return
    cancelled = cancel_followup(int(context.args[0]), clinic_id)
    await update.message.reply_text(
        "پیگیری لغو شد." if cancelled else
        "پیگیری پیدا نشد، متعلق به کلینیک شما نیست یا قبلاً پردازش شده است."
    )


async def faq_pending_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """List clinic-scoped FAQ drafts for authorized staff review."""
    user_id = update.effective_user.id
    role = get_user_role(user_id)
    clinic_id = get_user_clinic_id(user_id)
    if role not in ("owner", "doctor", "secretary") or clinic_id is None:
        await update.message.reply_text("دسترسی مجاز نیست.")
        return
    db = SessionLocal()
    try:
        items = list_faq_items(db, clinic_id, status="pending", limit=15)
        if not items:
            await update.message.reply_text("پیشنهاد پرسش و پاسخ جدیدی برای بررسی وجود ندارد.")
            return
        lines = ["پرسش‌های پیشنهادی (نیازمند تأیید پزشک/مدیر):"]
        for item in items:
            question = (item["question"] or "").replace("\n", " ")[:180]
            lines.append(
                f'#{item["id"]} | تکرار: {item["source_count"]}\n'
                f'سؤال: {question}\n'
                f'پاسخ پیشنهادی: {(item["answer"] or "")[:300]}'
            )
        lines.append("تأیید: /faq_approve شناسه | رد: /faq_reject شناسه")
        await update.message.reply_text("\n\n".join(lines))
    finally:
        db.close()


async def _review_faq_command(update: Update, context: ContextTypes.DEFAULT_TYPE, action: str):
    user_id = update.effective_user.id
    role = get_user_role(user_id)
    clinic_id = get_user_clinic_id(user_id)
    if role not in ("owner", "doctor") or clinic_id is None:
        await update.message.reply_text("فقط پزشک یا مدیر کلینیک می‌تواند پاسخ را تأیید یا رد کند.")
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("شناسه معتبر وارد کنید.")
        return
    db = SessionLocal()
    try:
        staff = db.query(Staff).filter(
            Staff.telegram_id == user_id,
            Staff.clinic_id == clinic_id,
            Staff.role.in_(("owner", "doctor")),
        ).first()
        if not staff:
            await update.message.reply_text("هویت کارمند قابل تأیید نیست.")
            return
        faq_id = int(context.args[0])
        changed = (
            approve_faq(db, clinic_id, faq_id, staff.id)
            if action == "approve"
            else reject_faq(db, clinic_id, faq_id, staff.id)
        )
        if changed:
            message = "پاسخ تأیید شد و از این پس فقط در صورت تطبیق سؤال قابل استفاده است." if action == "approve" else "پیشنهاد رد شد و در پاسخ‌گویی بیماران استفاده نمی‌شود."
            await update.message.reply_text(message)
        else:
            await update.message.reply_text("مورد پیدا نشد، قبلاً بررسی شده یا متعلق به کلینیک شما نیست.")
    finally:
        db.close()


async def faq_approve_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _review_faq_command(update, context, "approve")


async def faq_reject_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _review_faq_command(update, context, "reject")


async def secretary_briefing_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show a read-only, clinic-scoped work queue for authorized staff."""
    user_id = update.effective_user.id
    role = get_user_role(user_id)
    clinic_id = get_user_clinic_id(user_id)
    if role not in ("owner", "doctor", "secretary") or clinic_id is None:
        await update.message.reply_text("این گزارش فقط برای اعضای مجاز کلینیک فعال است.")
        return
    db = SessionLocal()
    try:
        report = get_secretary_briefing(db, clinic_id, limit=5)
        lines = [
            "گزارش عملیاتی منشی کلینیک",
            f'درخواست نوبت در انتظار: {report["appointment_requests_count"]}',
            f'ارجاع‌های انسانی باز: {report["human_handoffs_count"]}',
            f'پیگیری در انتظار ارسال: {report["followups_pending"]}',
            f'پیگیری ناموفق: {report["followups_failed"]}',
            f'پاسخ FAQ نیازمند تأیید: {report["faq_candidates_pending"]}',
        ]
        if report["appointment_requests"]:
            lines.append("\nدرخواست‌های نوبت:")
            for item in report["appointment_requests"]:
                when = (item["suggested_date"] or "زمان ثبت نشده")[:16].replace("T", " ")
                lines.append(
                    f'#{item["id"]} | {item["patient_name"]} | '
                    f'{item["service"]} | {when}'
                )
        if report["human_handoffs"]:
            lines.append("\nارجاع‌های نیازمند رسیدگی:")
            for item in report["human_handoffs"]:
                lines.append(
                    f'#{item["id"]} | {item["patient_name"]} | {item["reason"]}'
                )
        lines.append("\nاین گزارش فقط وضعیت صف‌ها را نمایش می‌دهد و هیچ موردی را خودکار تأیید یا ارسال نمی‌کند.")
        await update.message.reply_text("\n".join(lines))
    finally:
        db.close()


async def weekly_report_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show a clinic-scoped weekly KPI report to owner/doctor."""
    user_id = update.effective_user.id
    role = get_user_role(user_id)
    clinic_id = get_user_clinic_id(user_id)
    if role not in ("owner", "doctor") or clinic_id is None:
        await update.message.reply_text("گزارش هفتگی فقط برای پزشک یا مدیر کلینیک فعال است.")
        return
    db = SessionLocal()
    try:
        report = build_weekly_report(db, clinic_id)
        current = report["current"]
        trends = report["trends"]

        def trend_text(value):
            if value is None:
                return "داده مقایسه‌ای کافی نیست"
            return f'{value:+.1f}%'

        lines = [
            "گزارش هفتگی کلینیک",
            f'بازه: {report["period_start"]} تا {report["period_end"]}',
            f'روزهای دارای داده: {current["days_with_data"]} از ۷',
            f'پیام‌ها: {current["messages"]}',
            f'سرنخ‌های جدید: {current["leads"]} ({trend_text(trends["leads_percent"])})',
            f'نوبت‌های ثبت‌شده: {current["booked"]} ({trend_text(trends["booked_percent"])})',
            f'نرخ تبدیل: {current["conversion_rate"]}%',
            f'ویزیت‌های تکمیل‌شده: {current["completed"]}',
            f'عدم مراجعه: {current["no_shows"]}',
            f'درآمد ثبت‌شده: {current["revenue"]:,.0f} ({trend_text(trends["revenue_percent"])})',
            f'برآورد درآمد ازدست‌رفته: {current["lost_revenue_estimate"]:,.0f}',
        ]
        if current["top_services"]:
            lines.append("\nخدمات پرتکرار:")
            lines.extend(
                f'• {item["service"]}: {item["count"]}'
                for item in current["top_services"]
            )
        if current["top_objections"]:
            lines.append("\nاعتراض‌های پرتکرار:")
            lines.extend(
                f'• {item["category"]}: {item["count"]}'
                for item in current["top_objections"]
            )
        if current["days_with_data"] < 7:
            lines.append("\nتوجه: گزارش بر اساس داده‌های ثبت‌شده موجود است و روزهای فاقد KPI را صفر فرض نمی‌کند.")
        await update.message.reply_text("\n".join(lines))
    finally:
        db.close()


# ========== Other Feature Handlers ==========
async def show_leads(update: Update, context: ContextTypes.DEFAULT_TYPE,
                      clinic_id: int, lang: str = "fa"):
    db = SessionLocal()
    try:
        leads = db.query(Lead).filter_by(clinic_id=clinic_id, pipeline_stage='new').order_by(Lead.lead_score.desc()).limit(20).all()
        if not leads:
            await update.message.reply_text(get_text("leads_empty", lang))
        else:
            msg = get_text("leads_title", lang) + "\n"
            for l in leads:
                patient = db.query(Patient).filter(
                    Patient.id == l.patient_id,
                    Patient.clinic_id == clinic_id,
                ).first()
                msg += get_text("leads_item", lang).format(
                    name=patient.name if patient else "ناشناس",
                    service=l.service,
                    score=l.lead_score
                ) + "\n"
            await update.message.reply_text(msg, parse_mode='Markdown')
    finally:
        db.close()

async def show_doctor_today(update: Update, context: ContextTypes.DEFAULT_TYPE,
                             clinic_id: int, lang: str = "fa"):
    db = SessionLocal()
    try:
        today_start = datetime.utcnow().replace(hour=0, minute=0, second=0)
        appointments = db.query(Appointment).filter(
            Appointment.clinic_id == clinic_id,
            Appointment.appointment_date >= today_start,
            Appointment.appointment_date < today_start + timedelta(days=1)
        ).all()
        if not appointments:
            await update.message.reply_text(get_text("doctor_today_empty", lang))
        else:
            msg = get_text("doctor_today_title", lang) + "\n"
            for a in appointments:
                patient = db.query(Patient).filter(
                    Patient.id == a.patient_id,
                    Patient.clinic_id == clinic_id,
                ).first()
                msg += get_text("doctor_today_item", lang).format(
                    name=patient.name if patient else "بیمار",
                    service=a.service,
                    time=a.appointment_date.strftime('%H:%M')
                ) + "\n"
            await update.message.reply_text(msg, parse_mode='Markdown')
    finally:
        db.close()

async def show_doctor_escalations(update: Update, context: ContextTypes.DEFAULT_TYPE,
                                   clinic_id: int, lang: str = "fa"):
    db = SessionLocal()
    try:
        escalations = db.query(EscalationLog).filter_by(clinic_id=clinic_id, escalated_to='doctor').order_by(EscalationLog.created_at.desc()).limit(10).all()
        if not escalations:
            await update.message.reply_text(get_text("doctor_escalations_empty", lang))
        else:
            msg = get_text("doctor_escalations_title", lang) + "\n"
            for e in escalations:
                patient = db.query(Patient).filter(
                    Patient.id == e.patient_id,
                    Patient.clinic_id == clinic_id,
                ).first()
                msg += get_text("doctor_escalations_item", lang).format(
                    name=patient.name if patient else e.patient_id,
                    reason=e.reason,
                    time=e.created_at.strftime('%Y-%m-%d %H:%M')
                ) + "\n"
            await update.message.reply_text(msg, parse_mode='Markdown')
    finally:
        db.close()

async def show_secretary_stats(update: Update, context: ContextTypes.DEFAULT_TYPE,
                                clinic_id: int, lang: str = "fa"):
    db = SessionLocal()
    try:
        today = datetime.utcnow().date()
        start = datetime(today.year, today.month, today.day)
        messages = db.query(RawMessage).filter(RawMessage.clinic_id == clinic_id, RawMessage.created_at >= start).count()
        leads = db.query(Lead).filter(Lead.clinic_id == clinic_id, Lead.created_at >= start).count()
        appointments = db.query(Appointment).filter(Appointment.clinic_id == clinic_id, Appointment.appointment_date >= start).count()
        msg = get_text("stats_today_title", lang) + "\n" + \
              get_text("stats_messages", lang).format(messages=messages) + "\n" + \
              get_text("stats_leads", lang).format(leads=leads) + "\n" + \
              get_text("stats_appointments", lang).format(appointments=appointments)
        await update.message.reply_text(msg, parse_mode='Markdown')
    finally:
        db.close()

async def show_appointments(update: Update, context: ContextTypes.DEFAULT_TYPE,
                             clinic_id: int, role: str, lang: str = "fa"):
    db = SessionLocal()
    try:
        today = datetime.utcnow()
        appointments = db.query(Appointment).filter(
            Appointment.clinic_id == clinic_id, Appointment.appointment_date >= today
        ).order_by(Appointment.appointment_date).limit(20).all()
        if not appointments:
            await update.message.reply_text(get_text("appointments_empty", lang))
        else:
            msg = get_text("appointments_title", lang) + "\n"
            for a in appointments:
                patient = db.query(Patient).filter(
                    Patient.id == a.patient_id,
                    Patient.clinic_id == clinic_id,
                ).first()
                msg += get_text("appointments_item", lang).format(
                    name=patient.name if patient else "بیمار",
                    service=a.service,
                    date=a.appointment_date.strftime('%Y-%m-%d %H:%M')
                ) + "\n"
            await update.message.reply_text(msg, parse_mode='Markdown')
    finally:
        db.close()

async def show_patient_appointments(update: Update, context: ContextTypes.DEFAULT_TYPE,
                                     lang: str = "fa"):
    user_id = update.effective_user.id
    db = SessionLocal()
    try:
        patient = get_patient_by_telegram_id(user_id, db)
        if not patient:
            await update.message.reply_text(get_text("patient_appointments_register_first", lang))
            return
        appointments = db.query(Appointment).filter(
            Appointment.patient_id == patient.id,
            Appointment.clinic_id == patient.clinic_id,
        ).order_by(Appointment.appointment_date.desc()).limit(10).all()
        if not appointments:
            await update.message.reply_text(get_text("patient_appointments_empty", lang))
        else:
            msg = get_text("patient_appointments_title", lang) + "\n"
            for a in appointments:
                msg += get_text("patient_appointments_item", lang).format(
                    service=a.service,
                    date=a.appointment_date.strftime('%Y-%m-%d %H:%M'),
                    status=a.status
                ) + "\n"
            await update.message.reply_text(msg, parse_mode='Markdown')
    finally:
        db.close()

async def confirm_appointment_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Confirm a pending appointment request from an authorized clinic staff account."""
    user_id = update.effective_user.id
    role = get_user_role(user_id)
    clinic_id = get_user_clinic_id(user_id)
    if role not in ("owner", "doctor", "secretary") or clinic_id is None:
        await update.effective_message.reply_text(
            "You are not authorized to confirm appointments for this clinic."
        )
        return

    if len(context.args) != 3:
        await update.effective_message.reply_text(
            "Usage: /confirm_appt REQUEST_ID YYYY-MM-DD HH:MM"
        )
        return

    try:
        request_id = int(context.args[0])
        confirmed_date = datetime.strptime(
            f"{context.args[1]} {context.args[2]}", "%Y-%m-%d %H:%M"
        )
    except (TypeError, ValueError):
        await update.effective_message.reply_text(
            "Invalid request. Use: /confirm_appt REQUEST_ID YYYY-MM-DD HH:MM"
        )
        return

    db = SessionLocal()
    try:
        staff = db.query(Staff).filter(
            Staff.telegram_id == user_id,
            Staff.clinic_id == clinic_id,
            Staff.role.in_(("owner", "doctor", "secretary")),
        ).first()
        if not staff:
            await update.effective_message.reply_text(
                "Your clinic staff identity could not be verified."
            )
            return
        staff_id = staff.id
    finally:
        db.close()

    if confirm_appointment(request_id, confirmed_date, staff_id):
        await update.effective_message.reply_text(
            f"Appointment request #{request_id} confirmed successfully."
        )
    else:
        await update.effective_message.reply_text(
            "The request could not be confirmed. It may be expired, already processed, or outside your clinic."
        )


async def cancel_appointment_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Allow verified clinic staff to cancel a scheduled appointment."""
    user_id = update.effective_user.id
    message = update.effective_message
    role = get_user_role(user_id)
    if role not in ("owner", "doctor", "secretary"):
        await message.reply_text("Only authorized clinic staff can cancel appointments.")
        return

    clinic_id = get_user_clinic_id(user_id)
    if clinic_id is None:
        await message.reply_text("Clinic context could not be verified.")
        return

    args = context.args or []
    if not args:
        await message.reply_text(
            "Invalid request. Use: /cancel_appt APPOINTMENT_ID [reason]"
        )
        return
    try:
        appointment_id = int(args[0])
        if appointment_id <= 0:
            raise ValueError
    except (TypeError, ValueError):
        await message.reply_text("Appointment ID must be a positive number.")
        return

    db = SessionLocal()
    try:
        staff = db.query(Staff).filter(
            Staff.telegram_id == user_id,
            Staff.clinic_id == clinic_id,
            Staff.role.in_(("owner", "doctor", "secretary")),
        ).first()
        if not staff:
            await message.reply_text("Your clinic staff identity could not be verified.")
            return
        staff_id = staff.id
    finally:
        db.close()

    reason = " ".join(args[1:]).strip() or None
    if cancel_appointment(
        appointment_id,
        reason=reason,
        staff_id=staff_id,
        clinic_id=clinic_id,
    ):
        await message.reply_text(f"Appointment #{appointment_id} cancelled successfully.")
    else:
        await message.reply_text(
            "The appointment could not be cancelled. It may be unavailable, already processed, or outside your clinic."
        )


async def reschedule_appointment_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Reschedule an existing appointment: /reschedule_appt ID YYYY-MM-DD HH:MM."""
    user_id = update.effective_user.id
    message = update.effective_message
    if get_user_role(user_id) not in ("owner", "doctor", "secretary"):
        await message.reply_text("Only authorized clinic staff can reschedule appointments.")
        return
    clinic_id = get_user_clinic_id(user_id)
    if clinic_id is None:
        await message.reply_text("Clinic context could not be verified.")
        return
    args = context.args or []
    if len(args) != 3:
        await message.reply_text(
            "Usage: /reschedule_appt APPOINTMENT_ID YYYY-MM-DD HH:MM"
        )
        return
    try:
        appointment_id = int(args[0])
        if appointment_id <= 0:
            raise ValueError
        new_date = datetime.strptime(args[1] + " " + args[2], "%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        await message.reply_text("Invalid appointment ID or date/time. Use YYYY-MM-DD HH:MM.")
        return

    db = SessionLocal()
    try:
        staff = db.query(Staff).filter(
            Staff.telegram_id == user_id,
            Staff.clinic_id == clinic_id,
            Staff.role.in_(("owner", "doctor", "secretary")),
        ).first()
        if not staff:
            await message.reply_text("Your clinic staff identity could not be verified.")
            return
        staff_id = staff.id
    finally:
        db.close()

    if reschedule_appointment(appointment_id, new_date, staff_id, clinic_id):
        await message.reply_text(
            f"Appointment #{appointment_id} rescheduled to {new_date:%Y-%m-%d %H:%M}."
        )
    else:
        await message.reply_text(
            "The appointment could not be rescheduled. Check its status, clinic, and requested time."
        )



async def staff_app_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Open the authenticated staff Mini App for verified clinic staff."""
    user_id = update.effective_user.id
    role = get_user_role(user_id)
    clinic_id = get_user_clinic_id(user_id)
    if role not in ("owner", "doctor", "secretary") or clinic_id is None:
        await update.effective_message.reply_text("این بخش فقط برای اعضای مجاز تیم کلینیک فعال است.")
        return
    if not WEBAPP_URL:
        await update.effective_message.reply_text("پنل مدیریتی هنوز پیکربندی نشده است.")
        return
    await update.effective_message.reply_text(
        "برای ورود به پنل عملیات کلینیک، دکمه زیر را انتخاب کنید.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("باز کردن پنل کلینیک", web_app=WebAppInfo(url=WEBAPP_URL))
        ]]),
    )


# ========== Error Handler ==========
async def error_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Unhandled Telegram update error: %s", context.error, exc_info=context.error)
    if not update or not update.effective_message:
        return

    user = update.effective_user
    user_id = user.id if user else None
    lang = "fa"
    if user_id:
        try:
            lang = get_user_language(user_id) or "fa"
        except Exception:
            logger.exception("Could not resolve language for error response")

    try:
        await update.effective_message.reply_text(get_text("error_internal", lang))
    except Exception:
        # A failed Telegram API request must not trigger a second unhandled error
        # while attempting to report the first one to the user.
        logger.warning("Could not deliver the generic error response to Telegram.", exc_info=True)

# ========== Startup Diagnostics ==========
def startup_diagnostics():
    """Verify required production configuration before polling starts."""
    logger.info("=== ClinicOS Startup Diagnostics ===")
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is not configured")
    if not GEMINI_API_KEY:
        logger.warning("GEMINI_API_KEY is not configured; AI replies and facial AI analysis will be unavailable.")
    logger.info("Gemini-only mode active; provider fallback is disabled.")
    logger.info("Facial Analysis module loaded.")

# ========== Main Application ==========
def main():
    init_db()
    startup_diagnostics()

    # Delete webhook with longer delay to avoid conflict
    for attempt in range(5):
        try:
            resp = requests.get(f"https://api.telegram.org/bot{BOT_TOKEN}/deleteWebhook", timeout=10)
            if resp.status_code == 200:
                logger.info(f"Webhook deleted (attempt {attempt+1})")
                time.sleep(5)
                break
            else:
                logger.warning(f"Delete webhook attempt {attempt+1} failed: {resp.text}")
        except Exception as e:
            logger.warning(f"Delete webhook attempt {attempt+1} error: {e}")
        time.sleep(3)
    else:
        logger.error("Could not delete webhook after 5 attempts")

    app = Application.builder().token(BOT_TOKEN).build()

    async def startup(application):
        await asyncio.sleep(3)
        from scheduler import init_scheduler, get_scheduler
        init_scheduler()
        scheduler = get_scheduler()
        if not scheduler.running:
            scheduler.start()
            logger.info("⏰ Scheduler started.")

    app.post_init = startup

    async def shutdown(application):
        from scheduler import stop_scheduler
        stop_scheduler()
        await shutdown_llm_provider()
        logger.info("ClinicOS shutdown cleanup completed.")

    app.post_shutdown = shutdown

    # Register handlers
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("confirm_appt", confirm_appointment_command))
    app.add_handler(CommandHandler("cancel_appt", cancel_appointment_command))
    app.add_handler(CommandHandler("reschedule_appt", reschedule_appointment_command))
    app.add_handler(CommandHandler("followups", followups_command))
    app.add_handler(CommandHandler("cancel_followup", cancel_followup_command))
    app.add_handler(CommandHandler("faq_pending", faq_pending_command))
    app.add_handler(CommandHandler("faq_approve", faq_approve_command))
    app.add_handler(CommandHandler("faq_reject", faq_reject_command))
    app.add_handler(CommandHandler("secretary_briefing", secretary_briefing_command))
    app.add_handler(CommandHandler("weekly_report", weekly_report_command))
    app.add_handler(CommandHandler("staff_app", staff_app_command))
    register_platform_handlers(app)
    app.add_handler(CallbackQueryHandler(language_callback, pattern='^lang_'))
    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(staff_menu_callback, pattern='^staff_add_')],
        states={
            STAFF_ID: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_staff_id)],
            STAFF_CONFIRM: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_staff_confirm)]
        },
        fallbacks=[
            CallbackQueryHandler(cancel_staff_add, pattern=r"^staff_cancel_add$"),
            CommandHandler("cancel", cancel_staff_add),
        ],
    ))
    app.add_handler(CallbackQueryHandler(staff_menu_callback, pattern='^staff_'))
    app.add_handler(CallbackQueryHandler(remove_staff_callback, pattern='^remove_staff_'))
    app.add_handler(ConversationHandler(
        entry_points=[MessageHandler(filters.Regex('^📅 Book Appointment$'), start_appointment_booking)],
        states={
            APPT_SERVICE: [CallbackQueryHandler(appointment_service_callback, pattern='^appt_')],
            APPT_DATE: [MessageHandler(filters.TEXT & ~filters.COMMAND, appointment_date)],
            APPT_TIME: [MessageHandler(filters.TEXT & ~filters.COMMAND, appointment_time)],
            APPT_CONFIRM: [CallbackQueryHandler(appointment_confirm_callback, pattern='^appt_confirm_')],
        },
        fallbacks=[CommandHandler('cancel', lambda u, c: u.message.reply_text("Cancelled"))],
    ))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, main_menu_handler))
    
    # Facial Analysis Conversation Handler
    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(facial_instructions_callback, pattern='^facial_')],
        states={
            FACIAL_INSTRUCTIONS: [CallbackQueryHandler(facial_instructions_callback, pattern='^facial_')],
            FACIAL_GENDER: [CallbackQueryHandler(facial_gender_callback, pattern='^gender_')],
            FACIAL_AGE: [MessageHandler(filters.TEXT & ~filters.COMMAND, facial_age)],
            FACIAL_FRONT_PHOTO: [MessageHandler(filters.PHOTO, facial_front_photo)],
            FACIAL_RIGHT_PHOTO: [MessageHandler(filters.PHOTO, facial_right_photo)],
            FACIAL_LEFT_PHOTO: [MessageHandler(filters.PHOTO, facial_left_photo)],
        },
        fallbacks=[CommandHandler('cancel', lambda u, c: u.message.reply_text("Cancelled"))],
    ))
    
    app.add_error_handler(error_handler)

    logger.info("🚀 ClinicOS bot started with Google Gemini, Facial Analysis, and text-only mode")
    app.run_polling()

if __name__ == "__main__":
    main()