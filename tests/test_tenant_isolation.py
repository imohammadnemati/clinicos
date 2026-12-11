import pytest
from unittest.mock import MagicMock, patch

from bot import get_or_create_patient_by_telegram, get_patient_by_telegram_id
from utils.role_utils import get_user_clinic_id, get_user_language
from models import Patient, PatientAlias


def test_unknown_user_has_no_tenant():
    db = MagicMock()
    db.query.return_value.filter_by.return_value.first.return_value = None

    with patch("utils.role_utils.SessionLocal", return_value=db):
        assert get_user_clinic_id(999999) is None


def test_ambiguous_patient_tenant_has_no_tenant():
    db = MagicMock()
    staff_query = db.query.return_value
    staff_query.filter_by.return_value.first.return_value = None
    staff_query.join.return_value.filter.return_value.distinct.return_value.all.return_value = [
        (10,),
        (20,),
    ]

    with patch("utils.role_utils.SessionLocal", return_value=db):
        assert get_user_clinic_id(999999) is None


def test_unknown_user_cannot_create_patient():
    with patch("bot.get_user_clinic_id", return_value=None):
        with pytest.raises(ValueError):
            get_or_create_patient_by_telegram(999999, "Test User", MagicMock())


def test_patient_lookup_is_scoped_to_trusted_clinic():
    db = MagicMock()
    query = db.query.return_value
    query.join.return_value.filter.return_value.first.return_value = None

    with patch("bot.get_user_clinic_id", return_value=20):
        assert get_patient_by_telegram_id(12345, db) is None

    query.join.return_value.filter.assert_called_once()


def test_patient_language_uses_telegram_alias_not_patient_telegram_id():
    db = MagicMock()
    staff_query = db.query.return_value
    staff_query.filter_by.return_value.first.return_value = None
    staff_query.join.return_value.filter.return_value.distinct.return_value.all.return_value = [(10, "en")]

    with patch("utils.role_utils.SessionLocal", return_value=db):
        assert get_user_language(12345) == "en"

    assert any(
        call.args[0] is Patient.clinic_id and call.args[1] is Patient.preferred_language
        for call in db.query.call_args_list
    )


def test_ambiguous_patient_language_fails_closed():
    db = MagicMock()
    staff_query = db.query.return_value
    staff_query.filter_by.return_value.first.return_value = None
    staff_query.join.return_value.filter.return_value.distinct.return_value.all.return_value = [
        (10, "en"),
        (20, "fa"),
    ]

    with patch("utils.role_utils.SessionLocal", return_value=db):
        assert get_user_language(12345) == "fa"


def test_identity_resolution_is_clinic_scoped():
    db = MagicMock()
    q = db.query.return_value.join.return_value.filter.return_value
    q.filter_by.return_value.with_entities.return_value.distinct.return_value.all.return_value = [(42,)]

    with patch("identity_resolution.SessionLocal", return_value=db):
        from identity_resolution import find_patient_by_alias
        assert find_patient_by_alias(7, "telegram", external_user_id="123") == 42

    db.query.assert_called_once_with(PatientAlias)


def test_patient_aliases_fail_closed_without_clinic():
    from identity_resolution import get_patient_aliases
    with patch("identity_resolution.SessionLocal") as session:
        assert get_patient_aliases(123) == []
        session.assert_not_called()


def test_patient_aliases_are_clinic_scoped():
    from identity_resolution import get_patient_aliases
    db = MagicMock()
    db.query.return_value.join.return_value.filter.return_value.all.return_value = []
    with patch("identity_resolution.SessionLocal", return_value=db):
        assert get_patient_aliases(123, clinic_id=7) == []
    db.query.assert_called_once_with(PatientAlias)


def test_working_hours_session_check_is_clinic_scoped():
    from working_hours import is_active_conversation
    db = MagicMock()
    db.query.return_value.filter.return_value.filter.return_value.first.return_value = None
    assert is_active_conversation(55, db, clinic_id=7) is False


def test_identity_merge_refuses_cross_clinic_patients():
    from identity_resolution import merge_patients
    master = MagicMock(id=10, clinic_id=1)
    slave = MagicMock(id=20, clinic_id=2)
    db = MagicMock()
    db.query.return_value.filter.return_value.all.return_value = [master, slave]
    with patch("identity_resolution.SessionLocal", return_value=db):
        assert merge_patients(10, 20) is False
        db.commit.assert_not_called()



def test_kpi_summary_scopes_all_periods_to_requested_clinic():
    from kpi_engine import get_kpi_summary
    from models import DailyKPI

    db = MagicMock()
    query = db.query.return_value
    query.filter.return_value.all.return_value = []
    query.filter_by.return_value.first.return_value = None

    with patch("kpi_engine.SessionLocal", return_value=db):
        result = get_kpi_summary(77)

    assert result["today"]["leads"] == 0
    filters = query.filter.call_args_list
    assert len(filters) == 3
    for call in filters:
        rendered = " ".join(str(arg) for arg in call.args)
        assert "daily_kpi.clinic_id" in rendered



def test_manual_recovery_requires_explicit_clinic_scope():
    from lost_lead_recovery import recover_specific_lead, reset_recovery_attempts

    with patch("lost_lead_recovery.SessionLocal") as session:
        assert reset_recovery_attempts(123, None) is False
        session.assert_not_called()

    with patch("lost_lead_recovery.SessionLocal") as session:
        import asyncio
        assert asyncio.run(recover_specific_lead(123, None)) is False
        session.assert_not_called()


def test_reset_recovery_attempts_filters_by_clinic():
    from lost_lead_recovery import reset_recovery_attempts

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None
    with patch("lost_lead_recovery.SessionLocal", return_value=db):
        assert reset_recovery_attempts(123, 77) is False

    db.query.assert_called_once_with(__import__("models").Lead)
    db.query.return_value.filter.assert_called_once()
    rendered = " ".join(str(arg) for arg in db.query.return_value.filter.call_args.args)
    assert "leads.clinic_id" in rendered



def test_patient_message_rejects_missing_trusted_clinic_before_db_access():
    import asyncio
    from patient_agent import process_patient_message

    with patch("patient_agent.SessionLocal") as session:
        result = asyncio.run(
            process_patient_message(
                update=None,
                context=None,
                clinic_id=None,
                platform="telegram",
                external_user_id="123",
                raw_text="سلام",
                db=None,
            )
        )
        assert result is None
        session.assert_not_called()

def test_non_owner_cannot_open_staff_management_callbacks():
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from telegram.ext import ConversationHandler
    from bot import staff_menu_callback, remove_staff_callback

    for handler in (staff_menu_callback, remove_staff_callback):
        query = MagicMock(data="staff_add_doctor")
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        update = MagicMock(callback_query=query, effective_user=MagicMock(id=123))
        context = MagicMock()
        with patch("bot.get_user_role", return_value="secretary"):
            result = asyncio.run(handler(update, context))
        assert result in (None, ConversationHandler.END)
        query.edit_message_text.assert_awaited_once()
        context.user_data.__setitem__.assert_not_called()


def test_non_owner_cannot_confirm_staff_creation():
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from telegram.ext import ConversationHandler
    from bot import add_staff_confirm

    message = MagicMock(text="yes")
    message.reply_text = AsyncMock()
    update = MagicMock(message=message, effective_user=MagicMock(id=456))
    context = MagicMock()
    context.user_data = {"new_staff_role": "doctor", "new_staff_id": 789}
    with patch("bot.get_user_role", return_value="secretary"):
        result = asyncio.run(add_staff_confirm(update, context))
    assert result == ConversationHandler.END
    message.reply_text.assert_awaited_once()
    assert "new_staff_role" not in context.user_data

def test_owner_account_cannot_be_removed_by_staff_callback():
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from bot import remove_staff_callback

    query = MagicMock(data="remove_staff_99")
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update = MagicMock(callback_query=query, effective_user=MagicMock(id=123))
    context = MagicMock()
    owner_record = MagicMock(id=99, telegram_id=456, role="owner", name="Clinic Owner")
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = owner_record

    with patch("bot.get_user_role", return_value="owner"), \
         patch("bot.get_user_language", return_value="fa"), \
         patch("bot.get_user_clinic_id", return_value=7), \
         patch("bot.SessionLocal", return_value=db):
        asyncio.run(remove_staff_callback(update, context))

    db.delete.assert_not_called()
    db.commit.assert_not_called()
    query.edit_message_text.assert_awaited_once()

def test_unauthorized_user_cannot_confirm_appointment_request():
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from bot import confirm_appointment_command

    message = MagicMock()
    message.reply_text = AsyncMock()
    update = MagicMock(effective_user=MagicMock(id=555), effective_message=message)
    context = MagicMock(args=["12", "2030-01-01", "10:00"])

    with patch("bot.get_user_role", return_value="patient"), \
         patch("bot.get_user_clinic_id", return_value=7), \
         patch("bot.SessionLocal") as session, \
         patch("bot.confirm_appointment") as confirm:
        asyncio.run(confirm_appointment_command(update, context))

    session.assert_not_called()
    confirm.assert_not_called()
    message.reply_text.assert_awaited_once()


def test_staff_confirmation_uses_verified_clinic_staff_id():
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from bot import confirm_appointment_command

    message = MagicMock()
    message.reply_text = AsyncMock()
    update = MagicMock(effective_user=MagicMock(id=555), effective_message=message)
    context = MagicMock(args=["12", "2030-01-01", "10:00"])
    staff = MagicMock(id=44)
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = staff

    with patch("bot.get_user_role", return_value="doctor"), \
         patch("bot.get_user_clinic_id", return_value=7), \
         patch("bot.SessionLocal", return_value=db), \
         patch("bot.confirm_appointment", return_value=True) as confirm:
        asyncio.run(confirm_appointment_command(update, context))

    confirm.assert_called_once()
    assert confirm.call_args.args[0] == 12
    assert confirm.call_args.args[2] == 44
    message.reply_text.assert_awaited_once()



def test_confirmation_rejects_staff_without_allowed_role():
    from appointment_engine import confirm_appointment
    from models import AppointmentRequest, Lead, Patient, Staff
    from datetime import datetime, timedelta

    request = MagicMock(id=12, status="pending", clinic_id=7, lead_id=30)
    lead = MagicMock(id=30, clinic_id=7, patient_id=40, service="filler")
    patient = MagicMock(id=40, clinic_id=7)
    db = MagicMock()
    request_query = MagicMock()
    request_query.filter_by.return_value.with_for_update.return_value.first.return_value = request
    lead_query = MagicMock()
    lead_query.filter_by.return_value.first.return_value = lead
    staff_query = MagicMock()
    staff_query.filter.return_value.first.return_value = None
    patient_query = MagicMock()
    patient_query.filter.return_value.with_for_update.return_value.first.return_value = patient
    db.query.side_effect = lambda model: {
        AppointmentRequest: request_query,
        Lead: lead_query,
        Staff: staff_query,
        Patient: patient_query,
    }[model]

    with patch("appointment_engine.SessionLocal", return_value=db):
        assert confirm_appointment(12, datetime.utcnow() + timedelta(days=2), 99) is False

    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_cancellation_rejects_staff_without_allowed_role():
    from appointment_engine import cancel_appointment
    from models import Appointment, Staff

    appointment = MagicMock(
        id=15, clinic_id=7, status="scheduled", lead_id=30,
        patient_id=40, service="botox"
    )
    db = MagicMock()
    appointment_query = MagicMock()
    appointment_query.filter_by.return_value.with_for_update.return_value.first.return_value = appointment
    staff_query = MagicMock()
    staff_query.filter.return_value.first.return_value = None
    db.query.side_effect = lambda model: {
        Appointment: appointment_query,
        Staff: staff_query,
    }[model]

    with patch("appointment_engine.SessionLocal", return_value=db):
        assert cancel_appointment(15, staff_id=99, clinic_id=7) is False

    assert appointment.status == "scheduled"
    db.commit.assert_not_called()


def test_cancellation_rejects_non_scheduled_appointment():
    from appointment_engine import cancel_appointment
    from models import Appointment

    appointment = MagicMock(id=15, clinic_id=7, status="completed")
    db = MagicMock()
    db.query.return_value.filter_by.return_value.with_for_update.return_value.first.return_value = appointment

    with patch("appointment_engine.SessionLocal", return_value=db):
        assert cancel_appointment(15, clinic_id=7) is False

    db.commit.assert_not_called()


def test_cancellation_requires_verified_staff_identity_even_with_clinic_id():
    from appointment_engine import cancel_appointment
    from models import Appointment

    appointment = MagicMock(
        id=15, clinic_id=7, status="scheduled", lead_id=30,
        patient_id=40, service="botox"
    )
    db = MagicMock()
    db.query.return_value.filter_by.return_value.with_for_update.return_value.first.return_value = appointment

    with patch("appointment_engine.SessionLocal", return_value=db):
        assert cancel_appointment(15, clinic_id=7) is False

    assert appointment.status == "scheduled"
    db.commit.assert_not_called()


def test_cancellation_rejects_patient_from_different_clinic():
    from appointment_engine import cancel_appointment
    from models import Appointment, Patient, Staff

    appointment = MagicMock(
        id=15, clinic_id=7, status="scheduled", lead_id=30,
        patient_id=40, service="botox"
    )
    staff = MagicMock(id=99, clinic_id=7, role="doctor")
    db = MagicMock()
    appointment_query = MagicMock()
    appointment_query.filter_by.return_value.with_for_update.return_value.first.return_value = appointment
    staff_query = MagicMock()
    staff_query.filter.return_value.first.return_value = staff
    patient_query = MagicMock()
    patient_query.filter.return_value.first.return_value = None
    db.query.side_effect = lambda model: {
        Appointment: appointment_query,
        Staff: staff_query,
        Patient: patient_query,
    }[model]

    with patch("appointment_engine.SessionLocal", return_value=db):
        assert cancel_appointment(15, staff_id=99, clinic_id=7) is False

    assert appointment.status == "scheduled"
    db.commit.assert_not_called()



def test_unauthorized_user_cannot_cancel_appointment_command():
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from bot import cancel_appointment_command

    message = MagicMock()
    message.reply_text = AsyncMock()
    update = MagicMock(effective_user=MagicMock(id=555), effective_message=message)
    context = MagicMock(args=["15", "patient requested"])

    with patch("bot.get_user_role", return_value="patient"), \
         patch("bot.SessionLocal") as session, \
         patch("bot.cancel_appointment") as cancel:
        asyncio.run(cancel_appointment_command(update, context))

    session.assert_not_called()
    cancel.assert_not_called()
    message.reply_text.assert_awaited_once()


def test_cancel_command_uses_verified_clinic_staff_identity():
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from bot import cancel_appointment_command

    message = MagicMock()
    message.reply_text = AsyncMock()
    update = MagicMock(effective_user=MagicMock(id=555), effective_message=message)
    context = MagicMock(args=["15", "patient", "requested", "cancellation"])
    staff = MagicMock(id=44)
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = staff

    with patch("bot.get_user_role", return_value="doctor"), \
         patch("bot.get_user_clinic_id", return_value=7), \
         patch("bot.SessionLocal", return_value=db), \
         patch("bot.cancel_appointment", return_value=True) as cancel:
        asyncio.run(cancel_appointment_command(update, context))

    cancel.assert_called_once_with(
        15,
        reason="patient requested cancellation",
        staff_id=44,
        clinic_id=7,
    )
    message.reply_text.assert_awaited_once()


def test_cancel_command_rejects_missing_or_invalid_appointment_id():
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from bot import cancel_appointment_command

    for args in ([], ["not-a-number"], ["0"]):
        message = MagicMock()
        message.reply_text = AsyncMock()
        update = MagicMock(effective_user=MagicMock(id=555), effective_message=message)
        context = MagicMock(args=args)
        with patch("bot.get_user_role", return_value="secretary"), \
             patch("bot.get_user_clinic_id", return_value=7), \
             patch("bot.SessionLocal") as session, \
             patch("bot.cancel_appointment") as cancel:
            asyncio.run(cancel_appointment_command(update, context))
        session.assert_not_called()
        cancel.assert_not_called()
        message.reply_text.assert_awaited_once()



def test_reschedule_rejects_staff_from_another_clinic():
    from datetime import datetime, timedelta
    from appointment_engine import reschedule_appointment
    from models import Appointment, Staff

    appt = MagicMock(id=15, clinic_id=7, status="scheduled", patient_id=40)
    db = MagicMock()
    appt_query = MagicMock()
    appt_query.filter_by.return_value.with_for_update.return_value.first.return_value = appt
    staff_query = MagicMock()
    staff_query.filter.return_value.first.return_value = None
    db.query.side_effect = lambda model: {
        Appointment: appt_query,
        Staff: staff_query,
    }[model]
    with patch("appointment_engine.SessionLocal", return_value=db):
        assert reschedule_appointment(15, datetime.utcnow() + timedelta(days=2), 99, 7) is False
    db.commit.assert_not_called()


def test_reschedule_rejects_non_future_date():
    from datetime import datetime, timedelta
    from appointment_engine import reschedule_appointment
    with patch("appointment_engine.SessionLocal") as session:
        assert reschedule_appointment(15, datetime.utcnow() - timedelta(days=1), 99, 7) is False
    session.assert_not_called()


def test_reschedule_command_requires_staff_identity():
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from bot import reschedule_appointment_command

    message = MagicMock()
    message.reply_text = AsyncMock()
    update = MagicMock(effective_user=MagicMock(id=555), effective_message=message)
    context = MagicMock(args=["15", "2027-01-20", "14:30"])
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None
    with patch("bot.get_user_role", return_value="doctor"), \
         patch("bot.get_user_clinic_id", return_value=7), \
         patch("bot.SessionLocal", return_value=db), \
         patch("bot.reschedule_appointment") as reschedule:
        asyncio.run(reschedule_appointment_command(update, context))
    reschedule.assert_not_called()
    message.reply_text.assert_awaited_once()

def test_reschedule_commits_success_without_running_event_loop():
    from datetime import datetime, timedelta
    from appointment_engine import reschedule_appointment
    from models import Appointment, Patient, Staff

    new_date = datetime.utcnow() + timedelta(days=3)
    appt = MagicMock(
        id=15, clinic_id=7, status="scheduled", patient_id=40,
        service="botox", appointment_date=datetime.utcnow(), reminder_sent=True,
    )
    staff = MagicMock(id=99, clinic_id=7, role="doctor")
    patient = MagicMock(id=40, clinic_id=7)
    appt_query = MagicMock()
    appt_query.filter_by.return_value.with_for_update.return_value.first.return_value = appt
    duplicate_query = MagicMock()
    duplicate_query.filter.return_value.first.return_value = None
    staff_query = MagicMock()
    staff_query.filter.return_value.first.return_value = staff
    patient_query = MagicMock()
    patient_query.filter.return_value.with_for_update.return_value.first.return_value = patient
    db = MagicMock()
    appointment_queries = iter([appt_query, duplicate_query])
    db.query.side_effect = lambda model: (
        next(appointment_queries) if model is Appointment else
        staff_query if model is Staff else patient_query
    )

    with patch("appointment_engine.SessionLocal", return_value=db):
        assert reschedule_appointment(15, new_date, 99, 7) is True

    assert appt.appointment_date == new_date
    assert appt.reminder_sent is False
    db.commit.assert_called_once()


def test_reschedule_rejects_duplicate_scheduled_appointment():
    from datetime import datetime, timedelta
    from appointment_engine import reschedule_appointment
    from models import Appointment, Patient, Staff

    new_date = datetime.utcnow() + timedelta(days=3)
    appt = MagicMock(id=15, clinic_id=7, status="scheduled", patient_id=40, service="botox")
    duplicate = MagicMock(id=16)
    staff = MagicMock(id=99, clinic_id=7, role="doctor")
    patient = MagicMock(id=40, clinic_id=7)
    appt_query = MagicMock()
    appt_query.filter_by.return_value.with_for_update.return_value.first.return_value = appt
    duplicate_query = MagicMock()
    duplicate_query.filter.return_value.first.return_value = duplicate
    staff_query = MagicMock()
    staff_query.filter.return_value.first.return_value = staff
    patient_query = MagicMock()
    patient_query.filter.return_value.with_for_update.return_value.first.return_value = patient
    db = MagicMock()
    appointment_queries = iter([appt_query, duplicate_query])
    db.query.side_effect = lambda model: (
        next(appointment_queries) if model is Appointment else
        staff_query if model is Staff else patient_query
    )

    with patch("appointment_engine.SessionLocal", return_value=db):
        assert reschedule_appointment(15, new_date, 99, 7) is False

    db.commit.assert_not_called()

def test_notification_scheduler_skips_and_closes_coroutine_without_event_loop():
    import asyncio
    from appointment_engine import _schedule_background_notification

    async def notification():
        return None

    coro = notification()
    with patch("appointment_engine.asyncio.get_running_loop", side_effect=RuntimeError):
        assert _schedule_background_notification(coro, "test operation") is False
    assert coro.cr_frame is None

def test_notification_scheduler_consumes_background_exception(caplog):
    import asyncio
    import logging
    from appointment_engine import _schedule_background_notification

    async def failing_notification():
        raise RuntimeError("simulated Telegram failure")

    async def run():
        assert _schedule_background_notification(
            failing_notification(), "test notification"
        ) is True
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    with caplog.at_level(logging.ERROR, logger="appointment_engine"):
        asyncio.run(run())

    assert "Background notification failed for test notification" in caplog.text

def test_appointment_request_rejects_patient_from_another_clinic():
    from datetime import datetime, timedelta
    from appointment_engine import create_appointment_request
    from models import Lead, Patient

    lead = MagicMock(id=30, clinic_id=7, patient_id=40)
    lead_query = MagicMock()
    lead_query.filter_by.return_value.with_for_update.return_value.first.return_value = lead
    patient_query = MagicMock()
    patient_query.filter.return_value.first.return_value = None
    db = MagicMock()
    db.query.side_effect = lambda model: {
        Lead: lead_query,
        Patient: patient_query,
    }[model]

    with patch("appointment_engine._is_future_date", return_value=True), \
         patch("appointment_engine.SessionLocal", return_value=db):
        result = create_appointment_request(
            30, datetime.utcnow() + timedelta(days=2)
        )

    assert result is None
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_appointment_request_returns_existing_pending_request_idempotently():
    from datetime import datetime, timedelta
    from appointment_engine import create_appointment_request
    from models import AppointmentRequest, Lead, Patient

    lead = MagicMock(id=30, clinic_id=7, patient_id=40)
    patient = MagicMock(id=40, clinic_id=7)
    existing = MagicMock(id=91)
    lead_query = MagicMock()
    lead_query.filter_by.return_value.with_for_update.return_value.first.return_value = lead
    patient_query = MagicMock()
    patient_query.filter.return_value.first.return_value = patient
    request_query = MagicMock()
    request_query.filter.return_value.first.return_value = existing
    db = MagicMock()
    db.query.side_effect = lambda model: {
        Lead: lead_query,
        Patient: patient_query,
        AppointmentRequest: request_query,
    }[model]

    with patch("appointment_engine._is_future_date", return_value=True), \
         patch("appointment_engine.SessionLocal", return_value=db):
        result = create_appointment_request(
            30, datetime.utcnow() + timedelta(days=2)
        )

    assert result == 91
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_appointment_request_persists_before_best_effort_notification():
    from datetime import datetime, timedelta
    from appointment_engine import create_appointment_request
    from models import AppointmentRequest, Lead, Patient

    lead = MagicMock(id=30, clinic_id=7, patient_id=40, pipeline_stage="new")
    patient = MagicMock(id=40, clinic_id=7)
    lead_query = MagicMock()
    lead_query.filter_by.return_value.with_for_update.return_value.first.return_value = lead
    patient_query = MagicMock()
    patient_query.filter.return_value.first.return_value = patient
    request_query = MagicMock()
    request_query.filter.return_value.first.return_value = None
    db = MagicMock()
    db.query.side_effect = lambda model: {
        Lead: lead_query,
        Patient: patient_query,
        AppointmentRequest: request_query,
    }[model]

    def assign_request_id(instance):
        if isinstance(instance, AppointmentRequest):
            instance.id = 92

    db.add.side_effect = assign_request_id
    with patch("appointment_engine._is_future_date", return_value=True), \
         patch("appointment_engine.SessionLocal", return_value=db):
        result = create_appointment_request(
            30, datetime.utcnow() + timedelta(days=2), notes="integration test"
        )

    assert result == 92
    assert lead.pipeline_stage == "consultation"
    db.commit.assert_called_once()
    assert db.add.call_count == 2

def test_confirmation_locks_patient_and_checks_duplicates_in_same_transaction():
    from datetime import datetime, timedelta
    from appointment_engine import confirm_appointment
    from models import Appointment, AppointmentRequest, Lead, Patient, Staff

    confirmed_date = datetime.utcnow() + timedelta(days=4)
    request = MagicMock(id=12, status="pending", clinic_id=7, lead_id=30)
    lead = MagicMock(id=30, clinic_id=7, patient_id=40, service="filler")
    staff = MagicMock(id=44, clinic_id=7, role="doctor")
    patient = MagicMock(id=40, clinic_id=7)
    request_query = MagicMock()
    request_query.filter_by.return_value.with_for_update.return_value.first.return_value = request
    lead_query = MagicMock()
    lead_query.filter_by.return_value.first.return_value = lead
    staff_query = MagicMock()
    staff_query.filter.return_value.first.return_value = staff
    patient_query = MagicMock()
    patient_query.filter.return_value.with_for_update.return_value.first.return_value = patient
    duplicate_query = MagicMock()
    duplicate_query.filter.return_value.first.return_value = None

    db = MagicMock()
    db.query.side_effect = lambda model: {
        AppointmentRequest: request_query,
        Lead: lead_query,
        Staff: staff_query,
        Patient: patient_query,
        Appointment: duplicate_query,
    }[model]

    with patch("appointment_engine.SessionLocal", return_value=db):
        assert confirm_appointment(12, confirmed_date, 44) is True

    patient_query.filter.return_value.with_for_update.assert_called_once()
    duplicate_query.filter.assert_called_once()
    db.commit.assert_called_once()
    assert request.status == "confirmed"
