"""Real PostgreSQL integration tests for appointment lifecycle and tenant boundaries.

These tests run only when TEST_DATABASE_URL or DATABASE_URL points to a dedicated
staging database. They create and drop a uniquely named schema, never public tables.
"""
import asyncio
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import scoped_session, sessionmaker

from models import (
    Base, Clinic, Staff, Patient, Lead, AppointmentRequest,
    Appointment, PatientAlias,
)


@pytest.fixture(scope="function")
def pg_sessions():
    database_url = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL")
    if not database_url or not database_url.startswith(("postgresql://", "postgresql+")):
        pytest.skip("PostgreSQL integration tests require TEST_DATABASE_URL or DATABASE_URL")

    schema = "clinicos_it_" + uuid.uuid4().hex[:12]
    root_engine = create_engine(database_url, pool_pre_ping=True)
    with root_engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))

    test_engine = root_engine.execution_options(schema_translate_map={None: schema})
    Base.metadata.create_all(bind=test_engine)
    sessions = scoped_session(sessionmaker(bind=test_engine, expire_on_commit=False))

    try:
        yield sessions
    finally:
        sessions.remove()
        Base.metadata.drop_all(bind=test_engine)
        with root_engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        root_engine.dispose()


@pytest.fixture
def clinic_data(pg_sessions):
    db = pg_sessions()
    clinic_a = Clinic(name="Integration Clinic A", subdomain="it-a-" + uuid.uuid4().hex[:8])
    clinic_b = Clinic(name="Integration Clinic B", subdomain="it-b-" + uuid.uuid4().hex[:8])
    db.add_all([clinic_a, clinic_b])
    db.flush()

    staff = Staff(clinic_id=clinic_a.id, telegram_id=int(uuid.uuid4().int % 2_000_000_000),
                  name="Integration Doctor", role="doctor")
    patient = Patient(clinic_id=clinic_a.id, name="Patient A", phone="it-" + uuid.uuid4().hex[:8])
    other_patient = Patient(clinic_id=clinic_b.id, name="Patient B", phone="it-" + uuid.uuid4().hex[:8])
    db.add_all([staff, patient, other_patient])
    db.flush()

    lead = Lead(clinic_id=clinic_a.id, patient_id=patient.id, service="botox",
                lead_score=8.0, pipeline_stage="new")
    db.add(lead)
    db.commit()

    data = {
        "clinic_a": clinic_a.id, "clinic_b": clinic_b.id,
        "staff": staff.id, "patient": patient.id,
        "other_patient": other_patient.id, "lead": lead.id,
    }
    db.close()
    return data


def _patch_service_db(pg_sessions):
    return patch("appointment_engine.SessionLocal", pg_sessions)


def test_postgres_full_appointment_lifecycle(pg_sessions, clinic_data):
    import appointment_engine as service

    db = pg_sessions()
    lead = db.get(Lead, clinic_data["lead"])
    lead_id = lead.id
    db.close()
    suggested = datetime.utcnow() + timedelta(days=3)
    confirmed = suggested + timedelta(hours=1)
    moved = confirmed + timedelta(days=1)

    with _patch_service_db(pg_sessions):
        request_id = service.create_appointment_request(lead_id, suggested, "PG integration")
        assert request_id is not None
        assert service.confirm_appointment(request_id, confirmed, clinic_data["staff"]) is True

        db = pg_sessions()
        request = db.get(AppointmentRequest, request_id)
        appointment = db.query(Appointment).filter_by(lead_id=lead_id).one()
        assert request.status == "confirmed"
        assert appointment.status == service.APPOINTMENT_SCHEDULED
        assert appointment.clinic_id == clinic_data["clinic_a"]
        appointment_id = appointment.id
        db.close()

        assert service.reschedule_appointment(
            appointment_id, moved, clinic_data["staff"], clinic_data["clinic_a"]
        ) is True
        db = pg_sessions()
        appointment = db.get(Appointment, appointment_id)
        assert appointment.appointment_date == moved
        assert appointment.reminder_sent is False
        db.close()

        assert service.cancel_appointment(
            appointment_id, reason="integration test",
            staff_id=clinic_data["staff"], clinic_id=clinic_data["clinic_a"]
        ) is True
        db = pg_sessions()
        appointment = db.get(Appointment, appointment_id)
        assert appointment.status == service.APPOINTMENT_CANCELLED
        db.close()


def test_postgres_concurrent_confirmations_for_same_patient_and_time(pg_sessions, clinic_data):
    import appointment_engine as service

    db = pg_sessions()
    patient_id = clinic_data["patient"]
    clinic_id = clinic_data["clinic_a"]
    staff_id = clinic_data["staff"]
    leads = [
        Lead(clinic_id=clinic_id, patient_id=patient_id, service="filler",
             lead_score=7.5, pipeline_stage="new"),
        Lead(clinic_id=clinic_id, patient_id=patient_id, service="mesotherapy",
             lead_score=7.0, pipeline_stage="new"),
    ]
    db.add_all(leads)
    db.flush()
    requests = [
        AppointmentRequest(clinic_id=clinic_id, lead_id=lead.id,
                           suggested_date=datetime.utcnow() + timedelta(days=5),
                           status="pending")
        for lead in leads
    ]
    db.add_all(requests)
    db.commit()
    request_ids = [r.id for r in requests]
    confirmed_at = datetime.utcnow() + timedelta(days=6)
    db.close()

    barrier = threading.Barrier(2)

    def confirm(request_id):
        barrier.wait(timeout=10)
        with _patch_service_db(pg_sessions):
            return service.confirm_appointment(request_id, confirmed_at, staff_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(confirm, request_ids))

    assert sorted(results) == [False, True]
    db = pg_sessions()
    appointments = db.query(Appointment).filter(
        Appointment.clinic_id == clinic_id,
        Appointment.patient_id == patient_id,
        Appointment.appointment_date == confirmed_at,
    ).all()
    assert len(appointments) == 1
    db.close()


@pytest.mark.parametrize("delivery_success,expected_flag", [(True, True), (False, False)])
def test_postgres_reminder_flag_tracks_actual_delivery(
    pg_sessions, clinic_data, delivery_success, expected_flag
):
    import appointment_engine as service

    db = pg_sessions()
    patient = db.get(Patient, clinic_data["patient"])
    alias = PatientAlias(
        patient_id=patient.id, platform="telegram",
        external_user_id=str(700000000 + int(uuid.uuid4().int % 100000000)),
    )
    appointment = Appointment(
        clinic_id=clinic_data["clinic_a"], lead_id=clinic_data["lead"],
        patient_id=patient.id, service="botox",
        appointment_date=datetime.utcnow() + timedelta(hours=2),
        status="scheduled", reminder_sent=False, no_show=False,
    )
    db.add_all([alias, appointment])
    db.commit()
    appointment_id = appointment.id
    db.close()

    async def fake_send(*args, **kwargs):
        return delivery_success

    with _patch_service_db(pg_sessions), \
         patch.object(service, "send_telegram_message", side_effect=fake_send), \
         patch.object(service.asyncio, "sleep", return_value=None):
        asyncio.run(service.send_reminders())

    db = pg_sessions()
    persisted = db.get(Appointment, appointment_id)
    assert persisted.reminder_sent is expected_flag
    db.close()


def test_postgres_no_show_skips_cross_tenant_patient_and_updates_valid_patient(
    pg_sessions, clinic_data
):
    import appointment_engine as service

    db = pg_sessions()
    past = datetime.utcnow() - timedelta(hours=4)
    invalid = Appointment(
        clinic_id=clinic_data["clinic_a"], lead_id=clinic_data["lead"],
        patient_id=clinic_data["other_patient"], service="botox",
        appointment_date=past, status="scheduled", reminder_sent=False, no_show=False,
    )
    valid = Appointment(
        clinic_id=clinic_data["clinic_a"], lead_id=clinic_data["lead"],
        patient_id=clinic_data["patient"], service="filler",
        appointment_date=past, status="scheduled", reminder_sent=False, no_show=False,
    )
    db.add_all([invalid, valid])
    db.commit()
    invalid_id, valid_id = invalid.id, valid.id
    db.close()

    with _patch_service_db(pg_sessions):
        asyncio.run(service.check_no_shows())

    db = pg_sessions()
    invalid = db.get(Appointment, invalid_id)
    valid = db.get(Appointment, valid_id)
    assert invalid.status == "scheduled"
    assert invalid.no_show is False
    assert valid.status == service.APPOINTMENT_NO_SHOW
    assert valid.no_show is True
    db.close()



def test_postgres_reminder_window_uses_runtime_configuration(pg_sessions, clinic_data, monkeypatch):
    import appointment_engine as service

    db = pg_sessions()
    appointment = Appointment(
        clinic_id=clinic_data["clinic_a"], lead_id=clinic_data["lead"],
        patient_id=clinic_data["patient"], service="botox",
        appointment_date=datetime.utcnow() + timedelta(hours=2),
        status="scheduled", reminder_sent=False, no_show=False,
    )
    db.add(appointment)
    db.commit()
    appointment_id = appointment.id
    db.close()

    async def unexpected_send(*args, **kwargs):
        pytest.fail("Reminder outside configured window must not be sent")

    monkeypatch.setattr(service, "DEFAULT_REMINDER_HOURS", 1)
    with _patch_service_db(pg_sessions), \
         patch.object(service, "send_telegram_message", side_effect=unexpected_send):
        asyncio.run(service.send_reminders())

    db = pg_sessions()
    assert db.get(Appointment, appointment_id).reminder_sent is False
    db.close()


def test_postgres_reminder_never_sends_to_cross_tenant_patient(pg_sessions, clinic_data):
    import appointment_engine as service

    db = pg_sessions()
    other_patient = db.get(Patient, clinic_data["other_patient"])
    alias = PatientAlias(
        patient_id=other_patient.id, platform="telegram",
        external_user_id=str(800000000 + int(uuid.uuid4().int % 100000000)),
    )
    appointment = Appointment(
        clinic_id=clinic_data["clinic_a"], lead_id=clinic_data["lead"],
        patient_id=other_patient.id, service="filler",
        appointment_date=datetime.utcnow() + timedelta(hours=2),
        status="scheduled", reminder_sent=False, no_show=False,
    )
    db.add_all([alias, appointment])
    db.commit()
    appointment_id = appointment.id
    db.close()

    async def unexpected_send(*args, **kwargs):
        pytest.fail("Cross-tenant appointment must never trigger a Telegram message")

    with _patch_service_db(pg_sessions), \
         patch.object(service, "send_telegram_message", side_effect=unexpected_send):
        asyncio.run(service.send_reminders())

    db = pg_sessions()
    persisted = db.get(Appointment, appointment_id)
    assert persisted.reminder_sent is False
    db.close()



def test_postgres_concurrent_reminder_jobs_do_not_double_send(
    pg_sessions, clinic_data, monkeypatch
):
    import appointment_engine as service

    db = pg_sessions()
    patient = db.get(Patient, clinic_data["patient"])
    alias = PatientAlias(
        patient_id=patient.id, platform="telegram",
        external_user_id=str(900000000 + int(uuid.uuid4().int % 90000000)),
    )
    appointment = Appointment(
        clinic_id=clinic_data["clinic_a"], lead_id=clinic_data["lead"],
        patient_id=patient.id, service="botox",
        appointment_date=datetime.utcnow() + timedelta(hours=2),
        status="scheduled", reminder_sent=False, no_show=False,
    )
    db.add_all([alias, appointment])
    db.commit()
    appointment_id = appointment.id
    db.close()

    monkeypatch.setattr(service, "SessionLocal", pg_sessions)
    first_send_started = threading.Event()
    release_first_send = threading.Event()
    count_lock = threading.Lock()
    send_count = 0

    async def controlled_send(*args, **kwargs):
        nonlocal send_count
        with count_lock:
            send_count += 1
        first_send_started.set()
        await asyncio.to_thread(release_first_send.wait, 10)
        return True

    monkeypatch.setattr(service, "send_telegram_message", controlled_send)

    def run_job():
        return asyncio.run(service.send_reminders())

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(run_job)
        assert first_send_started.wait(timeout=10), "First reminder job did not reach delivery"
        second = pool.submit(run_job)
        try:
            second.result(timeout=10)
        finally:
            release_first_send.set()
        first.result(timeout=10)

    assert send_count == 1
    db = pg_sessions()
    assert db.get(Appointment, appointment_id).reminder_sent is True
    db.close()



def test_postgres_concurrent_requests_for_same_lead_are_idempotent(
    pg_sessions, clinic_data, monkeypatch
):
    import appointment_engine as service

    monkeypatch.setattr(service, "SessionLocal", pg_sessions)
    barrier = threading.Barrier(2)
    suggested = datetime.utcnow() + timedelta(days=7)

    def create_request():
        barrier.wait(timeout=10)
        return service.create_appointment_request(
            clinic_data["lead"], suggested, "concurrent request integration"
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: create_request(), range(2)))

    assert results[0] is not None
    assert results[0] == results[1]
    db = pg_sessions()
    assert db.query(AppointmentRequest).filter_by(
        clinic_id=clinic_data["clinic_a"], lead_id=clinic_data["lead"],
        status="pending",
    ).count() == 1
    db.close()


def test_postgres_concurrent_reschedules_for_same_patient_and_time_serialize(
    pg_sessions, clinic_data, monkeypatch
):
    import appointment_engine as service

    db = pg_sessions()
    second_lead = Lead(
        clinic_id=clinic_data["clinic_a"], patient_id=clinic_data["patient"],
        service="filler", lead_score=7.0, pipeline_stage="new",
    )
    db.add(second_lead)
    db.flush()
    target = datetime.utcnow() + timedelta(days=8)
    appointments = [
        Appointment(
            clinic_id=clinic_data["clinic_a"], lead_id=clinic_data["lead"],
            patient_id=clinic_data["patient"], service="botox",
            appointment_date=target - timedelta(days=2),
            status="scheduled", reminder_sent=False, no_show=False,
        ),
        Appointment(
            clinic_id=clinic_data["clinic_a"], lead_id=second_lead.id,
            patient_id=clinic_data["patient"], service="filler",
            appointment_date=target - timedelta(days=1),
            status="scheduled", reminder_sent=False, no_show=False,
        ),
    ]
    db.add_all(appointments)
    db.commit()
    appointment_ids = [a.id for a in appointments]
    db.close()

    monkeypatch.setattr(service, "SessionLocal", pg_sessions)
    barrier = threading.Barrier(2)

    def reschedule(appointment_id):
        barrier.wait(timeout=10)
        return service.reschedule_appointment(
            appointment_id, target, clinic_data["staff"], clinic_data["clinic_a"]
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reschedule, appointment_ids))

    assert sorted(results) == [False, True]
    db = pg_sessions()
    matching = db.query(Appointment).filter(
        Appointment.clinic_id == clinic_data["clinic_a"],
        Appointment.patient_id == clinic_data["patient"],
        Appointment.appointment_date == target,
        Appointment.status == "scheduled",
    ).all()
    assert len(matching) == 1
    db.close()


def test_followup_schedule_and_cancel_are_clinic_scoped(pg_sessions, clinic_data):
    import followup_engine as service

    with patch("followup_engine.SessionLocal", pg_sessions):
        task_id = service.schedule_followup(
            clinic_data["clinic_a"], clinic_data["patient"],
            datetime.utcnow() - timedelta(minutes=1),
            "یادآوری پیگیری نوبت",
            lead_id=clinic_data["lead"],
        )
        assert task_id is not None
        assert service.cancel_followup(task_id, clinic_data["clinic_b"]) is False
        assert service.cancel_followup(task_id, clinic_data["clinic_a"]) is True

    db = pg_sessions()
    task = db.get(__import__("models").FollowupTask, task_id)
    assert task.status == "cancelled"
    db.close()


def test_followup_delivery_requires_explicit_active_consent(pg_sessions, clinic_data):
    import followup_engine as service
    from models import DataConsent, FollowupTask

    db = pg_sessions()
    patient_id = clinic_data["patient"]
    clinic_id = clinic_data["clinic_a"]
    alias = PatientAlias(
        patient_id=patient_id, platform="telegram",
        external_user_id=str(710000000 + int(uuid.uuid4().int % 100000000)),
    )
    task = FollowupTask(
        clinic_id=clinic_id, patient_id=patient_id,
        due_at=datetime.utcnow() - timedelta(minutes=1),
        message_text="یادآوری پیگیری",
        status="pending", attempts=0,
    )
    db.add_all([alias, task])
    db.commit()
    task_id = task.id
    db.close()

    async def fake_send(*args, **kwargs):
        raise AssertionError("A message must never be sent without explicit consent")

    with patch("followup_engine.SessionLocal", pg_sessions), patch("appointment_engine.send_telegram_message", side_effect=fake_send):
        result = asyncio.run(service.process_due_followups())
    assert result["cancelled"] == 1
    assert result["sent"] == 0

    db = pg_sessions()
    assert db.get(FollowupTask, task_id).status == "cancelled"
    db.close()


def test_followup_delivery_sends_only_with_active_consent(pg_sessions, clinic_data):
    import followup_engine as service
    from models import DataConsent, FollowupTask

    db = pg_sessions()
    patient_id = clinic_data["patient"]
    clinic_id = clinic_data["clinic_a"]
    alias = PatientAlias(
        patient_id=patient_id, platform="telegram",
        external_user_id=str(720000000 + int(uuid.uuid4().int % 100000000)),
    )
    consent = DataConsent(patient_id=patient_id, consent_given=True)
    task = FollowupTask(
        clinic_id=clinic_id, patient_id=patient_id,
        due_at=datetime.utcnow() - timedelta(minutes=1),
        message_text="یادآوری پیگیری",
        status="pending", attempts=0,
    )
    db.add_all([alias, consent, task])
    db.commit()
    task_id = task.id
    db.close()

    async def fake_send(chat_id, message):
        assert message == "یادآوری پیگیری"
        return True

    with (
        patch("followup_engine.SessionLocal", pg_sessions),
        patch("appointment_engine.send_telegram_message", side_effect=fake_send),
    ):
        result = asyncio.run(service.process_due_followups())
    assert result["sent"] == 1

    db = pg_sessions()
    persisted = db.get(FollowupTask, task_id)
    assert persisted.status == "sent"
    assert persisted.sent_at is not None
    db.close()


def test_followup_respects_latest_consent_revocation(pg_sessions, clinic_data):
    import followup_engine as service
    from models import DataConsent, FollowupTask

    db = pg_sessions()
    patient_id = clinic_data["patient"]
    alias = PatientAlias(
        patient_id=patient_id, platform="telegram",
        external_user_id=str(730000000 + int(uuid.uuid4().int % 100000000)),
    )
    granted = DataConsent(
        patient_id=patient_id, consent_given=True,
        created_at=datetime.utcnow() - timedelta(days=1),
    )
    revoked = DataConsent(
        patient_id=patient_id, consent_given=False,
        created_at=datetime.utcnow(),
    )
    task = FollowupTask(
        clinic_id=clinic_data["clinic_a"], patient_id=patient_id,
        due_at=datetime.utcnow() - timedelta(minutes=1),
        message_text="یادآوری پیگیری", status="pending", attempts=0,
    )
    db.add_all([alias, granted, revoked, task])
    db.commit()
    task_id = task.id
    db.close()

    async def never_send(*args, **kwargs):
        raise AssertionError("Revoked consent must prevent delivery")

    with patch("followup_engine.SessionLocal", pg_sessions), patch(
        "appointment_engine.send_telegram_message", side_effect=never_send
    ):
        result = asyncio.run(service.process_due_followups())

    assert result["cancelled"] == 1
    db = pg_sessions()
    assert db.get(FollowupTask, task_id).status == "cancelled"
    db.close()


def test_policy_followups_generate_once_for_completed_appointments(pg_sessions, clinic_data):
    import followup_engine as service
    from models import Appointment, FollowupTask, FollowupWindow

    db = pg_sessions()
    appointment_date = datetime.utcnow() - timedelta(days=3)
    db.add(FollowupWindow(
        clinic_id=clinic_data["clinic_a"], service="filler", days_after=2
    ))
    db.add_all([
        Appointment(
            clinic_id=clinic_data["clinic_a"], lead_id=clinic_data["lead"],
            patient_id=clinic_data["patient"], service="filler",
            appointment_date=appointment_date, status="completed",
        ),
        Appointment(
            clinic_id=clinic_data["clinic_a"], lead_id=clinic_data["lead"],
            patient_id=clinic_data["patient"], service="filler",
            appointment_date=appointment_date, status="scheduled",
        ),
    ])
    db.commit()
    db.close()

    with patch("followup_engine.SessionLocal", pg_sessions):
        first = service.generate_policy_followups()
        second = service.generate_policy_followups()

    assert first == {"created": 1, "skipped": 0}
    assert second == {"created": 0, "skipped": 1}
    db = pg_sessions()
    tasks = db.query(FollowupTask).filter(
        FollowupTask.clinic_id == clinic_data["clinic_a"],
        FollowupTask.patient_id == clinic_data["patient"],
    ).all()
    assert len(tasks) == 1
    assert tasks[0].status == "pending"
    assert tasks[0].due_at.date() == (appointment_date + timedelta(days=2)).date()
    db.close()
