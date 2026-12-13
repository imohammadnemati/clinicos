"""Authorization and tenant-safe aggregate tests for Platform Admin services."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import (
    Base, Clinic, PlatformAuditLog, PlatformUser, ClinicMembership, Patient,
    Staff, PatientAlias, PatientProfile, PatientMemory, Session, ConversationState,
    RawMessage, Event, Lead, PipelineHistory, Appointment, ClinicBot,
    TelegramUpdateReceipt, FacialAnalysis, FacialLandmarks,
)
from platform_admin import (
    PlatformAuthorizationError,
    PlatformAdminValidationError,
    create_clinic,
    get_clinic_overview,
    list_clinics,
    update_clinic_lifecycle,
    purge_clinic_data,
)


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.add_all([
        PlatformUser(telegram_id=1001, role="platform_owner", status="active"),
        PlatformUser(telegram_id=2002, role="clinic_user", status="active"),
        Clinic(id=1, name="Default Clinic", subdomain="default"),
    ])
    session.commit()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def test_platform_owner_can_list_clinics_with_aggregate_counts_only(db):
    db.add(Patient(clinic_id=1, name="Synthetic Patient"))
    db.commit()
    result = list_clinics(db, 1001)
    assert len(result) == 1
    assert result[0]["name"] == "Default Clinic"
    assert result[0]["patient_count"] == 1
    assert "patients" not in result[0]


def test_clinic_user_cannot_access_platform_directory(db):
    with pytest.raises(PlatformAuthorizationError):
        list_clinics(db, 2002)


def test_create_clinic_assigns_owner_membership_and_audit(db):
    result = create_clinic(db, 1001, "Clinic A", "clinic-a", 3003)
    assert result["status"] == "created"
    owner = db.query(PlatformUser).filter_by(telegram_id=3003).one()
    membership = db.query(ClinicMembership).filter_by(
        platform_user_id=owner.id, clinic_id=result["clinic_id"]
    ).one()
    assert owner.role == "clinic_user"
    assert membership.role == "owner"
    assert db.query(PlatformAuditLog).filter_by(action="platform.clinic.created").count() == 1


def test_platform_owner_can_open_aggregate_clinic_overview_and_access_is_audited(db):
    overview = get_clinic_overview(db, 1001, 1)
    assert overview["clinic_id"] == 1
    assert overview["bot"]["status"] == "not_connected"
    assert db.query(PlatformAuditLog).filter_by(
        action="platform.clinic.overview_viewed"
    ).count() == 1


def test_create_clinic_rejects_duplicate_or_unsafe_subdomain(db):
    with pytest.raises(PlatformAdminValidationError):
        create_clinic(db, 1001, "Another Clinic", "default", 3003)
    with pytest.raises(PlatformAdminValidationError):
        create_clinic(db, 1001, "Another Clinic", "Bad Slug", 3003)


def test_new_clinic_starts_pending_and_can_be_activated_suspended_and_soft_deleted(db):
    result = create_clinic(db, 1001, "Clinic Lifecycle", "clinic-lifecycle", 3004)
    clinic = db.query(Clinic).filter_by(id=result["clinic_id"]).one()
    assert clinic.status == "pending"

    activated = update_clinic_lifecycle(db, 1001, clinic.id, "activate")
    assert activated["status"] == "active"
    suspended = update_clinic_lifecycle(db, 1001, clinic.id, "suspend")
    assert suspended["status"] == "suspended"
    deleted = update_clinic_lifecycle(db, 1001, clinic.id, "delete")
    assert deleted["status"] == "deleted"
    assert clinic.deleted_at is not None
    assert db.query(Clinic).filter_by(id=clinic.id).count() == 1
    assert db.query(PlatformAuditLog).filter(
        PlatformAuditLog.clinic_id == clinic.id,
        PlatformAuditLog.action == "platform.clinic.soft_deleted",
    ).count() == 1


def test_deleted_clinic_cannot_be_reactivated(db):
    create_clinic(db, 1001, "Clinic Archived", "clinic-archived", 3005)
    clinic = db.query(Clinic).filter_by(subdomain="clinic-archived").one()
    update_clinic_lifecycle(db, 1001, clinic.id, "delete")
    with pytest.raises(PlatformAdminValidationError):
        update_clinic_lifecycle(db, 1001, clinic.id, "activate")



def test_permanent_purge_removes_clinic_data_and_dependents_but_preserves_shared_users(db):
    db.add(Clinic(id=2, name="Other Clinic", subdomain="other"))
    shared_user = db.query(PlatformUser).filter_by(telegram_id=2002).one()
    owner = db.query(PlatformUser).filter_by(telegram_id=1001).one()
    db.add_all([
        ClinicMembership(platform_user_id=shared_user.id, clinic_id=1, role="owner", status="active"),
        ClinicMembership(platform_user_id=shared_user.id, clinic_id=2, role="owner", status="active"),
        Staff(id=10, clinic_id=1, telegram_id=1010, name="Clinic Staff", role="doctor"),
        Patient(id=10, clinic_id=1, name="Clinic Patient"),
        Patient(id=20, clinic_id=2, name="Other Patient"),
    ])
    db.flush()
    patient = db.query(Patient).filter_by(id=10).one()
    staff = db.query(Staff).filter_by(id=10).one()
    session = Session(id=10, clinic_id=1, patient_id=patient.id)
    bot = ClinicBot(
        id=10, clinic_id=1, telegram_bot_id=90010, username="clinic_test_bot",
        token_ciphertext="encrypted-token", status="active",
    )
    db.add_all([
        PatientAlias(patient_id=patient.id, platform="telegram", external_user_id="123"),
        PatientProfile(patient_id=patient.id),
        PatientMemory(patient_id=patient.id, memory_type="preference", memory_text="synthetic"),
        session,
        bot,
    ])
    db.flush()
    db.add_all([
        ConversationState(session_id=session.id, current_goal="inquiry"),
        RawMessage(id=10, clinic_id=1, patient_id=patient.id, session_id=session.id,
                   platform="telegram", external_user_id="123", message_text="synthetic"),
        FacialAnalysis(id=10, patient_id=patient.id, clinic_id=1, performed_by=staff.id),
        TelegramUpdateReceipt(
            id=10, clinic_bot_id=bot.id, clinic_id=1, update_id=90010,
            payload={"message": {"text": "synthetic"}}, status="processed",
        ),
    ])
    db.flush()
    db.add(FacialLandmarks(analysis_id=10, view="front", landmarks=[]))
    db.add(Event(
        id=10, clinic_id=1, raw_message_id=10, session_id=session.id,
        patient_id=patient.id, intent_type="inquiry",
    ))
    db.flush()
    db.add(Lead(id=10, clinic_id=1, patient_id=patient.id, event_id=10, service="test"))
    db.flush()
    db.add_all([
        PipelineHistory(lead_id=10, stage="new", changed_by=staff.id),
        Appointment(clinic_id=1, lead_id=10, patient_id=patient.id, service="test"),
    ])
    db.commit()

    update_clinic_lifecycle(db, 1001, 1, "delete")
    result = purge_clinic_data(db, 1001, 1, "Default Clinic")

    assert db.query(Clinic).filter_by(id=1).count() == 0
    assert db.query(ClinicBot).filter_by(clinic_id=1).count() == 0
    assert db.query(TelegramUpdateReceipt).filter_by(clinic_id=1).count() == 0
    assert db.query(Patient).filter_by(clinic_id=1).count() == 0
    assert db.query(PatientAlias).count() == 0
    assert db.query(PatientProfile).count() == 0
    assert db.query(PatientMemory).count() == 0
    assert db.query(Session).filter_by(clinic_id=1).count() == 0
    assert db.query(ConversationState).count() == 0
    assert db.query(RawMessage).filter_by(clinic_id=1).count() == 0
    assert db.query(Event).filter_by(clinic_id=1).count() == 0
    assert db.query(Lead).filter_by(clinic_id=1).count() == 0
    assert db.query(PipelineHistory).count() == 0
    assert db.query(Appointment).filter_by(clinic_id=1).count() == 0
    assert db.query(FacialAnalysis).filter_by(clinic_id=1).count() == 0
    assert db.query(FacialLandmarks).count() == 0
    assert db.query(Staff).filter_by(clinic_id=1).count() == 0
    assert db.query(ClinicMembership).filter_by(clinic_id=1).count() == 0

    # A tenant's purge must not remove another clinic or a shared platform identity.
    assert db.query(Clinic).filter_by(id=2).count() == 1
    assert db.query(Patient).filter_by(id=20, clinic_id=2).count() == 1
    assert db.query(PlatformUser).filter_by(id=shared_user.id).count() == 1
    audit = db.query(PlatformAuditLog).filter_by(action="platform.clinic.purged").one()
    assert audit.clinic_id is None
    assert audit.metadata_json["removed_record_counts"]
    assert result["removed_record_counts"]["clinics"] == 1


def test_permanent_purge_requires_soft_deleted_clinic_and_exact_name(db):
    with pytest.raises(PlatformAdminValidationError):
        purge_clinic_data(db, 1001, 1, "Default Clinic")
    update_clinic_lifecycle(db, 1001, 1, "delete")
    with pytest.raises(PlatformAdminValidationError):
        purge_clinic_data(db, 1001, 1, "wrong name")
    assert db.query(Clinic).filter_by(id=1).count() == 1
