"""FAQ governance and retrieval tests."""
from datetime import datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import Base, Clinic, Staff, KnowledgeItem
from faq_engine import (
    approve_faq,
    find_approved_faq,
    list_faq_items,
    record_faq_candidate,
    reject_faq,
)


def _db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


def test_generated_faq_is_pending_and_repeat_questions_increase_evidence():
    db = _db()
    clinic = Clinic(name="Clinic A", subdomain="faq-a")
    db.add(clinic)
    db.commit()

    first_id = record_faq_candidate(
        db, clinic.id, "بوتاکس چیست؟", "پاسخ پیشنهادی", language="fa"
    )
    second_id = record_faq_candidate(
        db, clinic.id, "  بوتاکس چیست  ", "پاسخ متفاوت", language="fa"
    )
    db.commit()

    item = db.query(KnowledgeItem).filter_by(id=first_id).one()
    assert second_id == first_id
    assert item.status == "pending"
    assert item.approved_by is None
    assert item.source_count == 2
    assert item.answer_text == "پاسخ پیشنهادی"
    assert len(list_faq_items(db, clinic.id, status="pending")) == 1
    assert find_approved_faq(db, clinic.id, "بوتاکس چیست", "fa") is None
    db.close()


def test_only_owner_or_doctor_can_approve_and_retrieval_is_tenant_scoped():
    db = _db()
    clinic_a = Clinic(name="Clinic A", subdomain="faq-a")
    clinic_b = Clinic(name="Clinic B", subdomain="faq-b")
    db.add_all([clinic_a, clinic_b])
    db.flush()
    doctor = Staff(
        clinic_id=clinic_a.id, telegram_id=101, name="Doctor", role="doctor"
    )
    secretary = Staff(
        clinic_id=clinic_a.id, telegram_id=102, name="Secretary", role="secretary"
    )
    other_doctor = Staff(
        clinic_id=clinic_b.id, telegram_id=103, name="Other Doctor", role="doctor"
    )
    db.add_all([doctor, secretary, other_doctor])
    db.flush()
    faq_id = record_faq_candidate(
        db, clinic_a.id, "بوتاکس چیست؟", "پاسخ تأییدشده", language="fa"
    )
    db.commit()

    assert not approve_faq(db, clinic_a.id, faq_id, secretary.id)
    assert not approve_faq(db, clinic_b.id, faq_id, other_doctor.id)
    assert approve_faq(db, clinic_a.id, faq_id, doctor.id)
    assert find_approved_faq(db, clinic_a.id, "بوتاکس چیست", "fa") == "پاسخ تأییدشده"
    assert find_approved_faq(db, clinic_b.id, "بوتاکس چیست", "fa") is None
    db.close()


def test_rejected_expired_wrong_language_and_dynamic_faqs_are_not_retrieved():
    db = _db()
    clinic = Clinic(name="Clinic A", subdomain="faq-a")
    db.add(clinic)
    db.flush()
    doctor = Staff(
        clinic_id=clinic.id, telegram_id=104, name="Doctor", role="owner"
    )
    db.add(doctor)
    db.flush()

    rejected_id = record_faq_candidate(
        db, clinic.id, "مراقبت بعد بوتاکس", "پاسخ ردشده", language="fa"
    )
    expired_id = record_faq_candidate(
        db, clinic.id, "مراقبت بعد فیلر", "پاسخ منقضی", language="fa"
    )
    wrong_language_id = record_faq_candidate(
        db, clinic.id, "What is botox", "English answer", language="en"
    )
    db.commit()
    assert reject_faq(db, clinic.id, rejected_id, doctor.id)
    assert approve_faq(db, clinic.id, expired_id, doctor.id)
    assert approve_faq(db, clinic.id, wrong_language_id, doctor.id)

    expired = db.query(KnowledgeItem).filter_by(id=expired_id).one()
    expired.expires_at = datetime.utcnow() - timedelta(seconds=1)
    db.commit()

    assert find_approved_faq(db, clinic.id, "مراقبت بعد بوتاکس", "fa") is None
    assert find_approved_faq(db, clinic.id, "مراقبت بعد فیلر", "fa") is None
    assert find_approved_faq(db, clinic.id, "What is botox", "fa") is None
    assert find_approved_faq(db, clinic.id, "قیمت بوتاکس چقدر است؟", "fa") is None
    db.close()
