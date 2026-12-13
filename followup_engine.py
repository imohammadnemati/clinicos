"""Clinic-scoped follow-up queue.

Messages are sent only to Telegram aliases with an explicit, active patient
consent record. The queue is deliberately separate from clinical advice.
"""
from datetime import datetime, timedelta
import logging
from typing import Optional

from database import SessionLocal
from models import Clinic, FollowupTask, Patient, PatientAlias, DataConsent

logger = logging.getLogger(__name__)
MAX_MESSAGE_LENGTH = 2000


def schedule_followup(
    clinic_id: int,
    patient_id: int,
    due_at: datetime,
    message_text: str,
    lead_id: Optional[int] = None,
) -> Optional[int]:
    """Persist a follow-up only when patient, clinic and optional lead agree."""
    if not clinic_id or not patient_id or not isinstance(due_at, datetime):
        return None
    message = (message_text or "").strip()
    if not message or len(message) > MAX_MESSAGE_LENGTH:
        return None
    db = SessionLocal()
    try:
        clinic = db.query(Clinic).filter(
            Clinic.id == clinic_id,
            Clinic.status == "active",
        ).first()
        if not clinic:
            return None
        patient = db.query(Patient).filter(
            Patient.id == patient_id,
            Patient.clinic_id == clinic_id,
            Patient.status == "active",
        ).first()
        if not patient:
            return None
        if lead_id is not None:
            from models import Lead
            lead = db.query(Lead).filter(
                Lead.id == lead_id,
                Lead.patient_id == patient_id,
                Lead.clinic_id == clinic_id,
            ).first()
            if not lead:
                return None
        task = FollowupTask(
            clinic_id=clinic_id,
            patient_id=patient_id,
            lead_id=lead_id,
            due_at=due_at,
            message_text=message,
            status="pending",
            attempts=0,
            created_at=datetime.utcnow(),
        )
        db.add(task)
        db.commit()
        return task.id
    except Exception:
        db.rollback()
        logger.exception("Could not schedule follow-up for clinic %s", clinic_id)
        return None
    finally:
        db.close()


def cancel_followup(task_id: int, clinic_id: int) -> bool:
    """Cancel only a pending task belonging to the caller's clinic."""
    if not task_id or not clinic_id:
        return False
    db = SessionLocal()
    try:
        task = db.query(FollowupTask).filter(
            FollowupTask.id == task_id,
            FollowupTask.clinic_id == clinic_id,
            FollowupTask.status == "pending",
        ).with_for_update().first()
        if not task:
            return False
        task.status = "cancelled"
        db.commit()
        return True
    except Exception:
        db.rollback()
        logger.exception("Could not cancel follow-up task %s", task_id)
        return False
    finally:
        db.close()


async def process_due_followups(now: Optional[datetime] = None, limit: int = 50) -> dict:
    """Deliver due, consented Telegram follow-ups; skip locked rows across workers."""
    now = now or datetime.utcnow()
    limit = max(1, min(int(limit), 200))
    db = SessionLocal()
    result = {"sent": 0, "cancelled": 0, "failed": 0, "skipped": 0}
    try:
        tasks = db.query(FollowupTask).join(
            Clinic, Clinic.id == FollowupTask.clinic_id
        ).filter(
            FollowupTask.status == "pending",
            FollowupTask.due_at <= now,
            Clinic.status == "active",
        ).order_by(FollowupTask.due_at, FollowupTask.id).with_for_update(
            skip_locked=True
        ).limit(limit).all()

        if not tasks:
            return result

        # Import lazily so queue management can be used without Telegram runtime.
        from appointment_engine import send_telegram_message

        for task in tasks:
            patient = db.query(Patient).filter(
                Patient.id == task.patient_id,
                Patient.clinic_id == task.clinic_id,
                Patient.status == "active",
            ).first()
            alias = db.query(PatientAlias).filter(
                PatientAlias.patient_id == task.patient_id,
                PatientAlias.platform == "telegram",
                PatientAlias.external_user_id.isnot(None),
            ).first() if patient else None
            # Evaluate the latest consent record, including revocations and expiry.
            consent = db.query(DataConsent).filter(
                DataConsent.patient_id == task.patient_id,
            ).order_by(DataConsent.created_at.desc(), DataConsent.id.desc()).first() if patient else None
            consent_active = bool(
                consent
                and consent.consent_given
                and (consent.expires_at is None or consent.expires_at > now)
            )

            if not patient or not alias or not consent_active:
                task.status = "cancelled"
                task.last_error = "Patient, Telegram alias, or active consent unavailable."
                result["cancelled"] += 1
                continue

            try:
                delivered = await send_telegram_message(
                    int(alias.external_user_id), task.message_text
                )
            except (TypeError, ValueError):
                delivered = False

            task.attempts = (task.attempts or 0) + 1
            if delivered:
                task.status = "sent"
                task.sent_at = now
                task.last_error = None
                result["sent"] += 1
            else:
                task.status = "failed"
                task.last_error = "Telegram delivery failed; manual review required."
                result["failed"] += 1

        db.commit()
        return result
    except Exception:
        db.rollback()
        logger.exception("Due follow-up processing failed")
        result["failed"] += 1
        return result
    finally:
        db.close()



def generate_policy_followups(now: Optional[datetime] = None, limit: int = 500) -> dict:
    """Create idempotent follow-ups from completed appointments and clinic windows.

    FollowupWindow.days_after is measured from the appointment's scheduled date.
    Existing tasks (including cancelled ones) are not recreated, preventing a
    nightly job from resurrecting a task that staff deliberately cancelled.
    """
    from models import Appointment, FollowupWindow

    now = now or datetime.utcnow()
    limit = max(1, min(int(limit), 2000))
    db = SessionLocal()
    result = {"created": 0, "skipped": 0}
    try:
        candidates = (
            db.query(Appointment, FollowupWindow)
            .join(
                FollowupWindow,
                (FollowupWindow.clinic_id == Appointment.clinic_id)
                & (FollowupWindow.service == Appointment.service),
            )
            .join(Clinic, Clinic.id == Appointment.clinic_id)
            .filter(
                Clinic.status == "active",
                Appointment.status == "completed",
                Appointment.appointment_date.isnot(None),
                FollowupWindow.days_after >= 0,
            )
            .order_by(Appointment.id, FollowupWindow.id)
            .limit(limit)
            .all()
        )
        for appointment, window in candidates:
            due_at = appointment.appointment_date + timedelta(days=window.days_after)
            message = (
                f"سلام، برای پیگیری وضعیت خدمت {appointment.service} "
                "از کلینیک پیام می‌دهیم. اگر مایل هستید، پاسخ دهید تا همکاران "
                "کلینیک راهنمایی‌تان کنند."
            )
            duplicate_query = db.query(FollowupTask).filter(
                FollowupTask.clinic_id == appointment.clinic_id,
                FollowupTask.patient_id == appointment.patient_id,
                FollowupTask.due_at == due_at,
                FollowupTask.message_text == message,
            )
            if appointment.lead_id is None:
                duplicate_query = duplicate_query.filter(FollowupTask.lead_id.is_(None))
            else:
                duplicate_query = duplicate_query.filter(
                    FollowupTask.lead_id == appointment.lead_id
                )
            if duplicate_query.first():
                result["skipped"] += 1
                continue
            patient = db.query(Patient).filter(
                Patient.id == appointment.patient_id,
                Patient.clinic_id == appointment.clinic_id,
                Patient.status == "active",
            ).first()
            if not patient:
                result["skipped"] += 1
                continue
            db.add(FollowupTask(
                clinic_id=appointment.clinic_id,
                patient_id=appointment.patient_id,
                lead_id=appointment.lead_id,
                due_at=due_at,
                message_text=message,
                status="pending",
                attempts=0,
            ))
            result["created"] += 1
        db.commit()
        return result
    except Exception:
        db.rollback()
        logger.exception("Policy-based follow-up generation failed")
        return result
    finally:
        db.close()

def list_followups(clinic_id: int, status: Optional[str] = None, limit: int = 100):
    """List metadata for a clinic's queue; message bodies are intentionally omitted."""
    if not clinic_id:
        return []
    db = SessionLocal()
    try:
        query = db.query(FollowupTask).filter(FollowupTask.clinic_id == clinic_id)
        if status:
            query = query.filter(FollowupTask.status == status)
        rows = query.order_by(FollowupTask.due_at).limit(max(1, min(limit, 200))).all()
        return [{
            "id": row.id,
            "patient_id": row.patient_id,
            "lead_id": row.lead_id,
            "due_at": row.due_at.isoformat() if row.due_at else None,
            "status": row.status,
            "attempts": row.attempts,
            "sent_at": row.sent_at.isoformat() if row.sent_at else None,
        } for row in rows]
    finally:
        db.close()
