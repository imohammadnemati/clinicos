"""Authorization tests for secure per-clinic Telegram bot onboarding."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import Base, Clinic, PlatformUser, ClinicMembership
from platform_admin import authorize_clinic_bot_management, PlatformAuthorizationError
from bot import _is_active_platform_owner, get_main_keyboard, PLATFORM_CLINICS_BUTTON


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    owner = PlatformUser(telegram_id=1001, role="platform_owner", status="active")
    clinic_owner = PlatformUser(telegram_id=2002, role="clinic_user", status="active")
    doctor = PlatformUser(telegram_id=3003, role="clinic_user", status="active")
    clinic_a = Clinic(id=1, name="Clinic A", subdomain="clinic-a")
    clinic_b = Clinic(id=2, name="Clinic B", subdomain="clinic-b")
    session.add_all([owner, clinic_owner, doctor, clinic_a, clinic_b])
    session.flush()
    session.add_all([
        ClinicMembership(platform_user_id=clinic_owner.id, clinic_id=1, role="owner", status="active"),
        ClinicMembership(platform_user_id=doctor.id, clinic_id=1, role="doctor", status="active"),
    ])
    session.commit()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def test_platform_owner_can_manage_any_clinic_bot(db):
    assert authorize_clinic_bot_management(db, 1001, 2).role == "platform_owner"


def test_clinic_owner_can_manage_only_their_own_clinic_bot(db):
    assert authorize_clinic_bot_management(db, 2002, 1).telegram_id == 2002
    with pytest.raises(PlatformAuthorizationError):
        authorize_clinic_bot_management(db, 2002, 2)


def test_doctor_membership_cannot_replace_clinic_bot(db):
    with pytest.raises(PlatformAuthorizationError):
        authorize_clinic_bot_management(db, 3003, 1)


def test_inactive_or_unknown_identity_is_denied(db):
    user = db.query(PlatformUser).filter_by(telegram_id=2002).one()
    user.status = "disabled"
    db.commit()
    with pytest.raises(PlatformAuthorizationError):
        authorize_clinic_bot_management(db, 2002, 1)
    with pytest.raises(PlatformAuthorizationError):
        authorize_clinic_bot_management(db, 9999, 1)


def test_platform_owner_is_recognized_without_clinic_membership(db):
    assert _is_active_platform_owner(db, 1001) is True
    assert _is_active_platform_owner(db, 2002) is False
    assert _is_active_platform_owner(db, 9999) is False


def test_inactive_platform_owner_is_not_recognized(db):
    owner = db.query(PlatformUser).filter_by(telegram_id=1001).one()
    owner.status = "disabled"
    db.commit()
    assert _is_active_platform_owner(db, 1001) is False


def test_platform_owner_menu_preserves_owner_options_and_adds_platform_management():
    keyboard = get_main_keyboard("owner", "fa", platform_owner=True)
    labels = {button for row in keyboard.keyboard for button in row}
    assert PLATFORM_CLINICS_BUTTON in labels
    assert "📊 داشبورد" in labels or any("داشبورد" in button for button in labels)
    assert any("کارمندان" in button or "پرسنل" in button for button in labels)
    assert any("تغییر زبان" in button for button in labels)
    assert any("تحلیل چهره" in button for button in labels)
