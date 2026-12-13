"""Tenant isolation tests for the Secretary Copilot briefing."""
from datetime import datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import (
    Base, Clinic, Patient, Lead, AppointmentRequest,
    Session as ConversationSession, EscalationLog,
    FollowupTask, KnowledgeItem,
)
from secretary_copilot import get_secretary_briefing


def test_secretary_briefing_is_read_only_and_tenant_scoped():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, expire_on_commit=False)()

    clinic_a = Clinic(name="Clinic A", subdomain="brief-a")
    clinic_b = Clinic(name="Clinic B", subdomain="brief-b")
    db.add_all([clinic_a, clinic_b])
    db.flush()
    patient_a = Patient(clinic_id=clinic_a.id, name="Patient A")
    patient_b = Patient(clinic_id=clinic_b.id, name="Patient B")
    db.add_all([patient_a, patient_b])
    db.flush()
    lead_a = Lead(clinic_id=clinic_a.id, patient_id=patient_a.id, service="filler")
    lead_b = Lead(clinic_id=clinic_b.id, patient_id=patient_b.id, service="botox")
    db.add_all([lead_a, lead_b])
    db.flush()
    request_a = AppointmentRequest(
        clinic_id=clinic_a.id, lead_id=lead_a.id,
        suggested_date=datetime.utcnow() + timedelta(days=2), status="pending",
    )
    request_b = AppointmentRequest(
        clinic_id=clinic_b.id, lead_id=lead_b.id,
        suggested_date=datetime.utcnow() + timedelta(days=3), status="pending",
    )
    session_a = ConversationSession(
        clinic_id=clinic_a.id, patient_id=patient_a.id, requires_human=True,
    )
    session_b = ConversationSession(
        clinic_id=clinic_b.id, patient_id=patient_b.id, requires_human=True,
    )
    db.add_all([request_a, request_b, session_a, session_b])
    db.flush()
    db.add_all([
        EscalationLog(
            clinic_id=clinic_a.id, patient_id=patient_a.id,
            session_id=session_a.id, reason="medical_risk",
            trigger="review", escalated_to="doctor",
        ),
        EscalationLog(
            clinic_id=clinic_b.id, patient_id=patient_b.id,
            session_id=session_b.id, reason="complaint",
            trigger="review", escalated_to="doctor",
        ),
        FollowupTask(
            clinic_id=clinic_a.id, patient_id=patient_a.id,
            due_at=datetime.utcnow(), message_text="follow-up", status="pending",
        ),
        FollowupTask(
            clinic_id=clinic_b.id, patient_id=patient_b.id,
            due_at=datetime.utcnow(), message_text="follow-up", status="failed",
        ),
        KnowledgeItem(
            clinic_id=clinic_a.id, question_text="FAQ A", answer_text="A",
            status="pending",
        ),
        KnowledgeItem(
            clinic_id=clinic_b.id, question_text="FAQ B", answer_text="B",
            status="pending",
        ),
    ])
    db.commit()

    before = db.query(AppointmentRequest).count()
    report = get_secretary_briefing(db, clinic_a.id)
    after = db.query(AppointmentRequest).count()

    assert report["appointment_requests_count"] == 1
    assert report["appointment_requests"][0]["patient_name"] == "Patient A"
    assert report["human_handoffs_count"] == 1
    assert report["human_handoffs"][0]["patient_name"] == "Patient A"
    assert report["followups_pending"] == 1
    assert report["followups_failed"] == 0
    assert report["faq_candidates_pending"] == 1
    assert before == after
    db.close()
    engine.dispose()
