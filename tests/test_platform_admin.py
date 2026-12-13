"""Authorization and tenant-safe aggregate tests for Platform Admin services."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import Base, Clinic, PlatformAuditLog, PlatformUser, ClinicMembership, Patient
from platform_admin import (
    PlatformAuthorizationError,
    PlatformAdminValidationError,
    create_clinic,
    get_clinic_overview,
    list_clinics,
    update_clinic_lifecycle,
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
