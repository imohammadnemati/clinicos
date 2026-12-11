"""
Appointment Engine – Handles appointment requests, confirmations, reminders, and no‑show tracking.
Integrates with lead pipeline and Telegram notifications.
"""

from datetime import datetime, timedelta
from typing import Optional, List, Dict
from database import SessionLocal
from models import (
    Appointment, AppointmentRequest, Lead, PipelineHistory,
    PatientAlias, Staff, Clinic, Patient
)
from config import BOT_TOKEN, DEFAULT_REMINDER_HOURS
import requests
import asyncio
import logging

logger = logging.getLogger(__name__)

# ========== Constants ==========
APPOINTMENT_SCHEDULED = "scheduled"
APPOINTMENT_COMPLETED = "completed"
APPOINTMENT_CANCELLED = "cancelled"
APPOINTMENT_NO_SHOW = "no_show"

APPOINTMENT_REQUEST_PENDING = "pending"
APPOINTMENT_REQUEST_CONFIRMED = "confirmed"
APPOINTMENT_REQUEST_CANCELLED = "cancelled"

MAX_RESCHEDULE_ATTEMPTS = 3

# ========== Helper Functions ==========
async def send_telegram_message(chat_id: int, text: str) -> bool:
    """Send a message to a Telegram user via bot API."""
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        resp = await asyncio.to_thread(
            requests.post, url, json={"chat_id": chat_id, "text": text, "parse_mode": "Markdown"}, timeout=10
        )
        return resp.status_code == 200
    except Exception as e:
        logger.error(f"Failed to send Telegram message to {chat_id}: {e}")
        return False

def _is_future_date(date: datetime) -> bool:
    """Check if date is in the future (with a 5‑minute buffer)."""
    return date > (datetime.utcnow() + timedelta(minutes=5))

async def _run_notification_safely(coro, operation: str) -> None:
    """Consume and log notification failures so background tasks never leak exceptions."""
    try:
        await coro
    except Exception:
        logger.exception("Background notification failed for %s", operation)


def _schedule_background_notification(coro, operation: str) -> bool:
    """Schedule a best-effort coroutine without changing a committed operation's result."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        coro.close()
        logger.warning(
            "%s committed; notification skipped because no event loop is running.",
            operation,
        )
        return False
    try:
        loop.create_task(_run_notification_safely(coro, operation))
        return True
    except Exception:
        coro.close()
        logger.exception("Could not schedule notification for %s", operation)
        return False

def _get_existing_appointment(
    db,
    clinic_id: int,
    patient_id: int,
    appointment_date: datetime,
) -> Optional[Appointment]:
    """Check duplicates inside the caller's transaction and clinic."""
    return db.query(Appointment).filter(
        Appointment.clinic_id == clinic_id,
        Appointment.patient_id == patient_id,
        Appointment.appointment_date == appointment_date,
        Appointment.status.in_([APPOINTMENT_SCHEDULED, APPOINTMENT_COMPLETED])
    ).first()

# ========== Core Functions ==========
def create_appointment_request(lead_id: int, suggested_date: datetime, notes: Optional[str] = None) -> Optional[int]:
    """
    Create an appointment request linked to a lead.
    Returns request_id if successful, None otherwise.
    """
    if not _is_future_date(suggested_date):
        logger.warning("Appointment request date must be in the future.")
        return None

    db = SessionLocal()
    try:
        lead = db.query(Lead).filter_by(id=lead_id).with_for_update().first()
        if not lead or not lead.clinic_id:
            logger.error("Lead %s not found or has no clinic.", lead_id)
            return None

        patient = db.query(Patient).filter(
            Patient.id == lead.patient_id,
            Patient.clinic_id == lead.clinic_id,
        ).first()
        if not patient:
            logger.error("Appointment request denied: patient/clinic mismatch for lead %s.", lead_id)
            return None

        # Check for pending request already
        existing = db.query(AppointmentRequest).filter(
            AppointmentRequest.lead_id == lead_id,
            AppointmentRequest.clinic_id == lead.clinic_id,
            AppointmentRequest.status == APPOINTMENT_REQUEST_PENDING
        ).first()
        if existing:
            logger.warning(f"Pending request already exists for lead {lead_id}")
            return existing.id

        request = AppointmentRequest(
            clinic_id=lead.clinic_id,
            lead_id=lead_id,
            suggested_date=suggested_date,
            status=APPOINTMENT_REQUEST_PENDING,
            notes=notes,
            created_at=datetime.utcnow()
        )
        db.add(request)
        lead.pipeline_stage = "consultation"
        ph = PipelineHistory(lead_id=lead.id, stage="consultation", changed_at=datetime.utcnow())
        db.add(ph)
        db.commit()

        # Notify secretaries (async)
        _schedule_background_notification(
            _notify_staff_of_request(lead.clinic_id, request.id),
            f"appointment request {request.id}",
        )
        return request.id
    except Exception as e:
        logger.error(f"Create appointment request error: {e}")
        db.rollback()
        return None
    finally:
        db.close()

def confirm_appointment(request_id: int, confirmed_date: datetime, staff_id: int) -> bool:
    """
    Confirm a pending appointment request, creating a confirmed appointment.
    """
    if not _is_future_date(confirmed_date):
        logger.error("Confirmed date must be in the future")
        return False

    db = SessionLocal()
    try:
        req = db.query(AppointmentRequest).filter_by(id=request_id).with_for_update().first()
        if not req or req.status != APPOINTMENT_REQUEST_PENDING:
            logger.error(f"Request {request_id} not found or not pending")
            return False

        lead = db.query(Lead).filter_by(id=req.lead_id).first()
        if not lead or lead.clinic_id != req.clinic_id:
            logger.error(f"Lead not found for request {request_id}")
            return False

        staff = db.query(Staff).filter(
            Staff.id == staff_id,
            Staff.clinic_id == req.clinic_id,
            Staff.role.in_(['owner', 'doctor', 'secretary']),
        ).first()
        if not staff:
            logger.error("Appointment confirmation denied: staff/clinic mismatch")
            return False

        # Lock the patient row so concurrent confirmations for this patient
        # serialize before checking/creating an appointment in this clinic.
        patient = db.query(Patient).filter(
            Patient.id == lead.patient_id,
            Patient.clinic_id == req.clinic_id,
        ).with_for_update().first()
        if not patient:
            logger.error("Appointment confirmation denied: patient/clinic mismatch")
            return False

        # Check duplicate
        existing = _get_existing_appointment(db, req.clinic_id, lead.patient_id, confirmed_date)
        if existing:
            logger.warning(f"Duplicate appointment for patient {lead.patient_id} on {confirmed_date}")
            return False

        req.status = APPOINTMENT_REQUEST_CONFIRMED
        req.confirmed_date = confirmed_date
        req.confirmed_by = staff_id

        appointment = Appointment(
            clinic_id=req.clinic_id,
            lead_id=req.lead_id,
            patient_id=lead.patient_id,
            service=lead.service,
            appointment_date=confirmed_date,
            status=APPOINTMENT_SCHEDULED,
            reminder_sent=False,
            no_show=False,
            created_at=datetime.utcnow()
        )
        db.add(appointment)
        lead.pipeline_stage = "booked"
        ph = PipelineHistory(lead_id=lead.id, stage="booked", changed_at=datetime.utcnow(), changed_by=staff_id)
        db.add(ph)
        db.commit()

        _schedule_background_notification(
            _notify_patient_confirmed(lead.patient_id, confirmed_date, lead.service),
            f"appointment confirmation {request_id}",
        )
        return True
    except Exception as e:
        logger.error(f"Confirm appointment error: {e}")
        db.rollback()
        return False
    finally:
        db.close()

def cancel_appointment(
    appointment_id: int,
    reason: Optional[str] = None,
    staff_id: Optional[int] = None,
    clinic_id: Optional[int] = None,
) -> bool:
    """Cancel a scheduled appointment and update lead pipeline."""
    db = SessionLocal()
    try:
        appt = db.query(Appointment).filter_by(id=appointment_id).with_for_update().first()
        if not appt or appt.status != APPOINTMENT_SCHEDULED:
            return False
        # Cancellation is a privileged mutation: a clinic id alone is not
        # proof of staff authorization. Always resolve the staff identity.
        if staff_id is None:
            logger.error("Appointment cancellation denied: missing staff identity")
            return False
        staff = db.query(Staff).filter(
            Staff.id == staff_id,
            Staff.clinic_id == appt.clinic_id,
            Staff.role.in_(['owner', 'doctor', 'secretary']),
        ).first()
        if not staff:
            logger.error("Appointment cancellation denied: staff/clinic mismatch")
            return False
        if clinic_id is not None and appt.clinic_id != clinic_id:
            logger.error("Appointment cancellation denied: clinic mismatch")
            return False
        patient = db.query(Patient).filter(
            Patient.id == appt.patient_id,
            Patient.clinic_id == appt.clinic_id,
        ).first()
        if not patient:
            logger.error("Appointment cancellation denied: patient/clinic mismatch")
            return False
        appt.status = APPOINTMENT_CANCELLED
        lead = db.query(Lead).filter_by(
            id=appt.lead_id, clinic_id=appt.clinic_id
        ).first()
        if lead:
            lead.pipeline_stage = "lost"
            ph = PipelineHistory(lead_id=lead.id, stage="lost", changed_at=datetime.utcnow(), changed_by=staff_id)
            db.add(ph)
        db.commit()
        _schedule_background_notification(
            _notify_patient_cancellation(appt.patient_id, appt.service, reason),
            f"appointment cancellation {appointment_id}",
        )
        return True
    except Exception as e:
        logger.error(f"Cancel appointment error: {e}")
        db.rollback()
        return False
    finally:
        db.close()

def reschedule_appointment(
    appointment_id: int,
    new_date: datetime,
    staff_id: int,
    clinic_id: int,
) -> bool:
    """Reschedule a scheduled appointment after verifying staff, clinic and patient."""
    if clinic_id is None or not _is_future_date(new_date):
        return False
    db = SessionLocal()
    try:
        appt = db.query(Appointment).filter_by(
            id=appointment_id, clinic_id=clinic_id
        ).with_for_update().first()
        if not appt or appt.status != APPOINTMENT_SCHEDULED:
            return False
        staff = db.query(Staff).filter(
            Staff.id == staff_id,
            Staff.clinic_id == clinic_id,
            Staff.role.in_(["owner", "doctor", "secretary"]),
        ).first()
        if not staff:
            return False
        patient = db.query(Patient).filter(
            Patient.id == appt.patient_id,
            Patient.clinic_id == clinic_id,
        ).with_for_update().first()
        if not patient:
            return False
        duplicate = db.query(Appointment).filter(
            Appointment.clinic_id == clinic_id,
            Appointment.patient_id == appt.patient_id,
            Appointment.appointment_date == new_date,
            Appointment.status == APPOINTMENT_SCHEDULED,
            Appointment.id != appointment_id,
        ).first()
        if duplicate:
            return False
        appt.appointment_date = new_date
        appt.reminder_sent = False
        # Persist the reschedule independently from best-effort notification delivery.
        # This service is synchronous and may be called without a running event loop.
        patient_id = appt.patient_id
        service = appt.service
        db.commit()
        _schedule_background_notification(
            _notify_patient_confirmed(patient_id, new_date, service),
            f"appointment reschedule {appointment_id}",
        )
        return True
    except Exception as e:
        logger.error("Reschedule appointment error: %s", e)
        db.rollback()
        return False
    finally:
        db.close()


def complete_appointment(
    appointment_id: int,
    revenue: Optional[float] = None,
    clinic_id: Optional[int] = None,
) -> bool:
    """Mark appointment as completed and optionally record revenue."""
    db = SessionLocal()
    try:
        appt = db.query(Appointment).filter_by(id=appointment_id).with_for_update().first()
        if not appt or appt.status != APPOINTMENT_SCHEDULED:
            return False
        if clinic_id is None or appt.clinic_id != clinic_id:
            logger.error("Appointment completion denied: clinic mismatch")
            return False
        appt.status = APPOINTMENT_COMPLETED
        if revenue is not None:
            appt.revenue = revenue
        lead = db.query(Lead).filter_by(
            id=appt.lead_id, clinic_id=appt.clinic_id
        ).first()
        if lead:
            lead.pipeline_stage = "completed"
            ph = PipelineHistory(lead_id=lead.id, stage="completed", changed_at=datetime.utcnow())
            db.add(ph)
        db.commit()
        return True
    except Exception as e:
        logger.error(f"Complete appointment error: {e}")
        db.rollback()
        return False
    finally:
        db.close()

async def send_reminders():
    """Send reminders within the configured window, without duplicate concurrent delivery."""
    logger.info("Sending appointment reminders...")
    db = SessionLocal()
    sent = 0
    try:
        now = datetime.utcnow()
        reminder_time = now + timedelta(hours=DEFAULT_REMINDER_HOURS)

        # Lock selected rows until delivery state is committed. A second scheduler
        # skips rows already being processed instead of sending duplicate reminders.
        appointments = db.query(Appointment).filter(
            Appointment.status == APPOINTMENT_SCHEDULED,
            Appointment.reminder_sent == False,
            Appointment.appointment_date <= reminder_time,
            Appointment.appointment_date > now
        ).with_for_update(skip_locked=True).all()

        for appt in appointments:
            patient = db.query(Patient).filter(
                Patient.id == appt.patient_id,
                Patient.clinic_id == appt.clinic_id,
            ).first()
            alias = db.query(PatientAlias).filter_by(
                patient_id=appt.patient_id, platform='telegram'
            ).first() if patient else None
            if not alias or not alias.external_user_id:
                continue

            hours_left = int((appt.appointment_date - now).total_seconds() / 3600)
            date_str = appt.appointment_date.strftime("%Y/%m/%d %H:%M")
            message = (
                f"🔔 *Appointment Reminder*\\n\\nService: {appt.service}"
                f"\\nDate & Time: {date_str}\\n⏰ In {hours_left} hours"
            )
            delivered = await send_telegram_message(int(alias.external_user_id), message)
            if delivered:
                appt.reminder_sent = True
                sent += 1
                await asyncio.sleep(0.5)
            else:
                logger.warning(
                    "Reminder delivery failed for appointment %s; it remains eligible for retry.",
                    appt.id,
                )

        db.commit()
        logger.info("Sent %s reminders.", sent)
    except Exception:
        db.rollback()
        logger.exception("Appointment reminder processing failed; delivery states were rolled back.")
        raise
    finally:
        db.close()

async def check_no_shows():
    """Mark appointments as no‑show if they passed without completion."""
    logger.info("Checking no‑shows...")
    db = SessionLocal()
    try:
        now = datetime.utcnow()
        check_time = now - timedelta(hours=2)
        past_appointments = db.query(Appointment).filter(
            Appointment.status == APPOINTMENT_SCHEDULED,
            Appointment.appointment_date <= check_time,
            Appointment.no_show == False
        ).with_for_update(skip_locked=True).all()

        marked_count = 0
        for appt in past_appointments:
            patient = db.query(Patient).filter(
                Patient.id == appt.patient_id,
                Patient.clinic_id == appt.clinic_id,
            ).first()
            if not patient:
                logger.error("Skipping no-show transition for appointment %s: patient tenant mismatch.", appt.id)
                continue
            appt.status = APPOINTMENT_NO_SHOW
            appt.no_show = True
            marked_count += 1
            lead = db.query(Lead).filter(
                Lead.id == appt.lead_id,
                Lead.clinic_id == appt.clinic_id,
            ).first()
            if lead:
                lead.pipeline_stage = "no_show"
                ph = PipelineHistory(lead_id=lead.id, stage="no_show", changed_at=datetime.utcnow())
                db.add(ph)
        db.commit()
        logger.info("Marked %s no-shows.", marked_count)
    except Exception:
        db.rollback()
        logger.exception("No-show processing failed.")
        raise
    finally:
        db.close()

# ========== Internal Notification Helpers ==========
async def _notify_staff_of_request(clinic_id: int, request_id: int):
    """Notify all secretaries and doctors about a new appointment request."""
    db = SessionLocal()
    try:
        staff = db.query(Staff).filter(
            Staff.clinic_id == clinic_id,
            Staff.role.in_(['owner', 'doctor', 'secretary'])
        ).all()
        req = db.query(AppointmentRequest).filter_by(id=request_id).first()
        if not req:
            return
        lead = db.query(Lead).filter(
            Lead.id == req.lead_id,
            Lead.clinic_id == req.clinic_id,
        ).first()
        patient = (
            db.query(Patient).filter(
                Patient.id == lead.patient_id,
                Patient.clinic_id == req.clinic_id,
            ).first()
            if lead else None
        )
        message = (
            f"📅 *New Appointment Request*\n\n"
            f"Patient: {patient.name if patient else 'Unknown'}\n"
            f"Service: {lead.service if lead else 'Unknown'}\n"
            f"Suggested: {req.suggested_date}\n"
            f"Request ID: `{request_id}`\n"
            f"To confirm: `/confirm_appt {request_id} YYYY-MM-DD HH:MM`"
        )
        for s in staff:
            await send_telegram_message(s.telegram_id, message)
            await asyncio.sleep(0.5)
    finally:
        db.close()

async def _notify_patient_confirmed(patient_id: int, appointment_date: datetime, service: str):
    """Notify patient that their appointment has been confirmed."""
    db = SessionLocal()
    try:
        alias = db.query(PatientAlias).filter_by(patient_id=patient_id, platform='telegram').first()
        if alias and alias.external_user_id:
            date_str = appointment_date.strftime("%Y/%m/%d %H:%M")
            message = f"✅ *Appointment Confirmed*\n\nService: {service}\nDate & Time: {date_str}\n\n📍 Please arrive 15 minutes early."
            await send_telegram_message(int(alias.external_user_id), message)
    finally:
        db.close()

async def _notify_patient_cancellation(patient_id: int, service: str, reason: Optional[str] = None):
    """Notify patient of cancellation."""
    db = SessionLocal()
    try:
        alias = db.query(PatientAlias).filter_by(patient_id=patient_id, platform='telegram').first()
        if alias and alias.external_user_id:
            message = f"❌ *Appointment Cancelled*\n\nService: {service}"
            if reason:
                message += f"\nReason: {reason}"
            message += "\n\nPlease contact the clinic to reschedule."
            await send_telegram_message(int(alias.external_user_id), message)
    finally:
        db.close()

# ========== Query Functions ==========
def get_upcoming_appointments(clinic_id: int, days: int = 7) -> List[Dict]:
    """List upcoming appointments (next `days` days)."""
    db = SessionLocal()
    now = datetime.utcnow()
    future = now + timedelta(days=days)
    appointments = db.query(Appointment, Patient).join(
        Patient, Patient.id == Appointment.patient_id
    ).filter(
        Appointment.clinic_id == clinic_id,
        Patient.clinic_id == clinic_id,
        Appointment.status == APPOINTMENT_SCHEDULED,
        Appointment.appointment_date > now,
        Appointment.appointment_date <= future
    ).order_by(Appointment.appointment_date).all()
    result = [{"id": a.id, "patient_name": p.name, "service": a.service, "date": a.appointment_date.isoformat()} for a, p in appointments]
    db.close()
    return result

def get_today_appointments(clinic_id: int) -> List[Dict]:
    """List appointments scheduled for today."""
    db = SessionLocal()
    now = datetime.utcnow()
    start = datetime(now.year, now.month, now.day)
    end = start + timedelta(days=1)
    appointments = db.query(Appointment, Patient).join(Patient).filter(
        Appointment.clinic_id == clinic_id,
        Patient.clinic_id == clinic_id,
        Appointment.status == APPOINTMENT_SCHEDULED,
        Appointment.appointment_date >= start,
        Appointment.appointment_date < end
    ).order_by(Appointment.appointment_date).all()
    result = [{"id": a.id, "patient_name": p.name, "service": a.service, "time": a.appointment_date.strftime("%H:%M")} for a, p in appointments]
    db.close()
    return result