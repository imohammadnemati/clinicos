"""Read-only, clinic-scoped operational briefing for front-desk staff."""
from datetime import datetime

from models import (
    AppointmentRequest,
    Lead,
    Patient,
    Session as ConversationSession,
    EscalationLog,
    FollowupTask,
    KnowledgeItem,
)


def get_secretary_briefing(db, clinic_id: int, limit: int = 5) -> dict:
    """Return actionable queue counts and small worklists without mutating state."""
    if not clinic_id:
        raise ValueError("A trusted clinic_id is required")
    limit = max(1, min(int(limit), 20))

    appointment_count = db.query(AppointmentRequest).join(
        Lead, Lead.id == AppointmentRequest.lead_id
    ).join(
        Patient, Patient.id == Lead.patient_id
    ).filter(
        AppointmentRequest.clinic_id == clinic_id,
        AppointmentRequest.status == "pending",
        Lead.clinic_id == clinic_id,
        Patient.clinic_id == clinic_id,
    ).count()

    appointment_rows = db.query(
        AppointmentRequest.id,
        AppointmentRequest.suggested_date,
        Patient.name,
        Lead.service,
    ).join(
        Lead, Lead.id == AppointmentRequest.lead_id
    ).join(
        Patient, Patient.id == Lead.patient_id
    ).filter(
        AppointmentRequest.clinic_id == clinic_id,
        AppointmentRequest.status == "pending",
        Lead.clinic_id == clinic_id,
        Patient.clinic_id == clinic_id,
    ).order_by(
        AppointmentRequest.created_at.asc(),
        AppointmentRequest.id.asc(),
    ).limit(limit).all()

    human_session_ids = [
        row[0] for row in db.query(ConversationSession.id).filter(
            ConversationSession.clinic_id == clinic_id,
            ConversationSession.requires_human.is_(True),
        ).all()
    ]
    escalation_rows = []
    if human_session_ids:
        escalation_rows = db.query(
            EscalationLog.id,
            EscalationLog.reason,
            EscalationLog.trigger,
            EscalationLog.created_at,
            Patient.name,
        ).join(
            Patient, Patient.id == EscalationLog.patient_id
        ).filter(
            EscalationLog.clinic_id == clinic_id,
            EscalationLog.session_id.in_(human_session_ids),
            Patient.clinic_id == clinic_id,
        ).order_by(
            EscalationLog.created_at.desc(),
            EscalationLog.id.desc(),
        ).limit(limit).all()

    followup_pending = db.query(FollowupTask).filter(
        FollowupTask.clinic_id == clinic_id,
        FollowupTask.status == "pending",
    ).count()
    followup_failed = db.query(FollowupTask).filter(
        FollowupTask.clinic_id == clinic_id,
        FollowupTask.status == "failed",
    ).count()
    faq_pending = db.query(KnowledgeItem).filter(
        KnowledgeItem.clinic_id == clinic_id,
        KnowledgeItem.status == "pending",
    ).count()

    return {
        "generated_at": datetime.utcnow().isoformat(),
        "appointment_requests_count": appointment_count,
        "appointment_requests": [{
            "id": row[0],
            "suggested_date": row[1].isoformat() if row[1] else None,
            "patient_name": row[2] or "نامشخص",
            "service": row[3] or "نامشخص",
        } for row in appointment_rows],
        "human_handoffs_count": len(human_session_ids),
        "human_handoffs": [{
            "id": row[0],
            "reason": row[1] or "نیازمند بررسی",
            "trigger": row[2] or "",
            "created_at": row[3].isoformat() if row[3] else None,
            "patient_name": row[4] or "نامشخص",
        } for row in escalation_rows],
        "followups_pending": followup_pending,
        "followups_failed": followup_failed,
        "faq_candidates_pending": faq_pending,
    }
