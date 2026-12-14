"""Regression tests for clinic identity resolution through explicit memberships."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import Base, Clinic, ClinicMembership, PlatformUser, Staff
from utils import role_utils


@pytest.fixture
def identity_db(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    db = factory()

    owner = PlatformUser(telegram_id=2002, role="clinic_user", status="active")
    clinic_a = Clinic(id=1, name="Clinic A", subdomain="clinic-a", status="active")
    clinic_b = Clinic(id=2, name="Clinic B", subdomain="clinic-b", status="active")
    inactive_clinic = Clinic(id=3, name="Clinic C", subdomain="clinic-c", status="suspended")
    db.add_all([owner, clinic_a, clinic_b, inactive_clinic])
    db.flush()
    db.add(ClinicMembership(
        platform_user_id=owner.id, clinic_id=1, role="owner", status="active"
    ))
    db.commit()

    monkeypatch.setattr(role_utils, "SessionLocal", factory)
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def test_clinic_owner_resolves_through_active_membership(identity_db):
    assert role_utils.get_user_clinic_id(2002) == 1
    assert role_utils.get_user_role(2002) == "owner"


def test_inactive_clinic_membership_does_not_resolve(identity_db):
    membership = identity_db.query(ClinicMembership).one()
    membership.status = "suspended"
    identity_db.commit()

    assert role_utils.get_user_clinic_id(2002) is None
    assert role_utils.get_user_role(2002) == "patient"


def test_ambiguous_active_memberships_fail_closed(identity_db):
    owner = identity_db.query(PlatformUser).filter_by(telegram_id=2002).one()
    identity_db.add(ClinicMembership(
        platform_user_id=owner.id, clinic_id=2, role="owner", status="active"
    ))
    identity_db.commit()

    assert role_utils.get_user_clinic_id(2002) is None
    assert role_utils.get_user_role(2002) == "owner"


def test_membership_in_suspended_clinic_is_not_authoritative(identity_db):
    owner = identity_db.query(PlatformUser).filter_by(telegram_id=2002).one()
    identity_db.add(ClinicMembership(
        platform_user_id=owner.id, clinic_id=3, role="doctor", status="active"
    ))
    identity_db.commit()

    assert role_utils.get_user_clinic_id(2002) == 1
    assert role_utils.get_user_role(2002) == "owner"


def test_legacy_staff_identity_keeps_precedence(identity_db):
    identity_db.add(Staff(
        clinic_id=2, telegram_id=2002, name="Legacy Staff", role="doctor"
    ))
    identity_db.commit()

    assert role_utils.get_user_clinic_id(2002) == 2
    assert role_utils.get_user_role(2002) == "doctor"
