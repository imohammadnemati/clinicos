""" 
Role utilities for Clinicos – shared between bot.py and handlers.
Each function creates its own database session to avoid None errors.
"""

from typing import Optional
from database import SessionLocal
from models import (
    Staff, Patient, PatientAlias, PlatformUser, ClinicMembership, Clinic,
)


def get_user_role(user_id: int) -> str:
    """Resolve staff role first, then one unambiguous active clinic membership."""
    db = SessionLocal()
    try:
        staff = db.query(Staff).filter_by(telegram_id=user_id).first()
        if staff:
            return staff.role

        memberships = (
            db.query(ClinicMembership.role)
            .join(PlatformUser, PlatformUser.id == ClinicMembership.platform_user_id)
            .join(Clinic, Clinic.id == ClinicMembership.clinic_id)
            .filter(
                PlatformUser.telegram_id == user_id,
                PlatformUser.status == "active",
                ClinicMembership.status == "active",
                Clinic.status == "active",
            )
            .distinct()
            .all()
        )
        roles = {row[0] for row in memberships if row[0]}
        return next(iter(roles)) if len(roles) == 1 else "patient"
    finally:
        db.close()


def get_user_language(user_id: int) -> str:
    """
    Resolve preferred language from the authenticated identity.

    Staff Telegram IDs are globally unique and authoritative. For patients,
    language is accepted only when the Telegram alias resolves to exactly one
    clinic and exactly one non-null preferred language. Ambiguous identity
    fails closed to Persian.
    """
    db = SessionLocal()
    try:
        staff = db.query(Staff).filter_by(telegram_id=user_id).first()
        if staff and staff.language:
            return staff.language

        rows = (
            db.query(Patient.clinic_id, Patient.preferred_language)
            .join(PatientAlias, PatientAlias.patient_id == Patient.id)
            .filter(
                PatientAlias.platform == "telegram",
                PatientAlias.external_user_id == str(user_id),
                Patient.clinic_id.isnot(None),
                Patient.preferred_language.isnot(None),
            )
            .distinct()
            .all()
        )

        clinic_ids = {row[0] for row in rows if row[0] is not None}
        languages = {row[1] for row in rows if row[1]}

        if len(clinic_ids) == 1 and len(languages) == 1:
            return next(iter(languages))
        return "fa"
    finally:
        db.close()


def get_user_clinic_id(user_id: int) -> Optional[int]:
    """
    Resolve the authenticated user's clinic without unsafe cross-tenant fallback.

    Staff membership is authoritative. Otherwise, an explicit active
    PlatformUser/ClinicMembership relationship is accepted only when it points
    to exactly one active clinic. Patient Telegram aliases are the final
    identity link and must also resolve to exactly one clinic.
    """
    db = SessionLocal()
    try:
        staff = db.query(Staff).filter_by(telegram_id=user_id).first()
        if staff and staff.clinic_id:
            active_clinic = db.query(Clinic.id).filter(
                Clinic.id == staff.clinic_id,
                Clinic.status == "active",
            ).first()
            if active_clinic:
                return staff.clinic_id

        membership_clinics = (
            db.query(ClinicMembership.clinic_id)
            .join(PlatformUser, PlatformUser.id == ClinicMembership.platform_user_id)
            .join(Clinic, Clinic.id == ClinicMembership.clinic_id)
            .filter(
                PlatformUser.telegram_id == user_id,
                PlatformUser.status == "active",
                ClinicMembership.status == "active",
                Clinic.status == "active",
            )
            .distinct()
            .all()
        )
        resolved_memberships = {row[0] for row in membership_clinics if row[0] is not None}
        if len(resolved_memberships) == 1:
            return next(iter(resolved_memberships))
        if len(resolved_memberships) > 1:
            return None

        clinic_ids = (
            db.query(Patient.clinic_id)
            .join(PatientAlias, PatientAlias.patient_id == Patient.id)
            .join(Clinic, Clinic.id == Patient.clinic_id)
            .filter(
                PatientAlias.platform == "telegram",
                PatientAlias.external_user_id == str(user_id),
                Patient.clinic_id.isnot(None),
                Clinic.status == "active",
            )
            .distinct()
            .all()
        )
        resolved = {row[0] for row in clinic_ids if row[0] is not None}
        if len(resolved) == 1:
            return next(iter(resolved))
        return None
    finally:
        db.close()
