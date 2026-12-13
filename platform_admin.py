"""Platform Owner-only clinic administration services.

This module exposes tenant metadata and aggregate counts only. It does not
return patient-identifiable data to cross-tenant platform views.
"""
import re
from datetime import datetime

from sqlalchemy import and_, delete, or_, select, update

from models import (
    Base, Appointment, AppointmentRequest, Clinic, ClinicBot, ClinicMembership,
    FollowupTask, KnowledgeItem, Lead, Patient, PlatformAuditLog,
    PlatformUser, Staff,
)


class PlatformAuthorizationError(PermissionError):
    pass


class PlatformAdminValidationError(ValueError):
    pass


def _require_platform_owner(db, telegram_id: int) -> PlatformUser:
    if not isinstance(telegram_id, int) or telegram_id <= 0:
        raise PlatformAuthorizationError("Platform Owner access is required.")
    actor = db.query(PlatformUser).filter(
        PlatformUser.telegram_id == telegram_id,
        PlatformUser.role == "platform_owner",
        PlatformUser.status == "active",
    ).first()
    if not actor:
        raise PlatformAuthorizationError("Platform Owner access is required.")
    return actor


def _clinic_counts(db, clinic_id: int) -> dict:
    return {
        "staff_count": db.query(Staff).filter(Staff.clinic_id == clinic_id).count(),
        "patient_count": db.query(Patient).filter(Patient.clinic_id == clinic_id).count(),
        "lead_count": db.query(Lead).filter(Lead.clinic_id == clinic_id).count(),
        "appointment_count": db.query(Appointment).filter(Appointment.clinic_id == clinic_id).count(),
        "pending_appointment_requests": db.query(AppointmentRequest).filter(
            AppointmentRequest.clinic_id == clinic_id,
            AppointmentRequest.status == "pending",
        ).count(),
        "pending_followups": db.query(FollowupTask).filter(
            FollowupTask.clinic_id == clinic_id,
            FollowupTask.status == "pending",
        ).count(),
        "pending_faqs": db.query(KnowledgeItem).filter(
            KnowledgeItem.clinic_id == clinic_id,
            KnowledgeItem.status == "pending",
        ).count(),
    }


def list_clinics(db, actor_telegram_id: int) -> list[dict]:
    """List clinic metadata and non-identifying operational counts."""
    _require_platform_owner(db, actor_telegram_id)
    clinics = db.query(Clinic).order_by(Clinic.id.asc()).all()
    results = []
    for clinic in clinics:
        bot = db.query(ClinicBot).filter(ClinicBot.clinic_id == clinic.id).first()
        results.append({
            "clinic_id": clinic.id,
            "name": clinic.name,
            "subdomain": clinic.subdomain,
            "status": clinic.status,
            "bot_status": bot.status if bot else "not_connected",
            "bot_username": bot.username if bot else None,
            **_clinic_counts(db, clinic.id),
        })
    return results


def get_clinic_overview(db, actor_telegram_id: int, clinic_id: int) -> dict:
    """Return one clinic's aggregate operational overview; never returns patient records."""
    actor = _require_platform_owner(db, actor_telegram_id)
    clinic = db.query(Clinic).filter(Clinic.id == clinic_id).first()
    if not clinic:
        raise PlatformAdminValidationError("Clinic was not found.")
    bot = db.query(ClinicBot).filter(ClinicBot.clinic_id == clinic_id).first()
    owner_memberships = db.query(ClinicMembership).filter(
        ClinicMembership.clinic_id == clinic_id,
        ClinicMembership.role == "owner",
        ClinicMembership.status == "active",
    ).count()
    now = datetime.utcnow()
    db.add(PlatformAuditLog(
        actor_platform_user_id=actor.id,
        clinic_id=clinic_id,
        action="platform.clinic.overview_viewed",
        target_type="clinic",
        target_id=str(clinic_id),
        metadata_json={"view": "aggregate_overview"},
        created_at=now,
    ))
    db.commit()
    return {
        "clinic_id": clinic.id,
        "name": clinic.name,
        "subdomain": clinic.subdomain,
        "status": clinic.status,
        "deleted_at": clinic.deleted_at.isoformat() if clinic.deleted_at else None,
        "owner_membership_count": owner_memberships,
        "bot": {
            "status": bot.status,
            "username": bot.username,
            "telegram_bot_id": bot.telegram_bot_id,
            "last_verified_at": bot.last_verified_at.isoformat() if bot.last_verified_at else None,
        } if bot else {"status": "not_connected", "username": None, "telegram_bot_id": None, "last_verified_at": None},
        **_clinic_counts(db, clinic_id),
    }


def create_clinic(
    db,
    actor_telegram_id: int,
    name: str,
    subdomain: str,
    owner_telegram_id: int,
) -> dict:
    """Create a clinic and its first owner membership under Platform Owner authority."""
    actor = _require_platform_owner(db, actor_telegram_id)
    name = name.strip() if isinstance(name, str) else ""
    subdomain = subdomain.strip().lower() if isinstance(subdomain, str) else ""
    if not 2 <= len(name) <= 200:
        raise PlatformAdminValidationError("Clinic name must contain 2 to 200 characters.")
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", subdomain):
        raise PlatformAdminValidationError("Subdomain must use lowercase letters, numbers, and internal hyphens.")
    if not isinstance(owner_telegram_id, int) or owner_telegram_id <= 0:
        raise PlatformAdminValidationError("A valid clinic owner Telegram ID is required.")
    if db.query(Clinic).filter(Clinic.subdomain == subdomain).first():
        raise PlatformAdminValidationError("This subdomain is already in use.")

    now = datetime.utcnow()
    try:
        clinic = Clinic(name=name, subdomain=subdomain, status="pending", created_at=now)
        db.add(clinic)
        db.flush()
        owner = db.query(PlatformUser).filter(
            PlatformUser.telegram_id == owner_telegram_id
        ).first()
        if owner is None:
            owner = PlatformUser(
                telegram_id=owner_telegram_id,
                role="clinic_user",
                status="active",
                created_at=now,
                updated_at=now,
            )
            db.add(owner)
            db.flush()
        membership = ClinicMembership(
            platform_user_id=owner.id,
            clinic_id=clinic.id,
            role="owner",
            status="active",
            invited_by_platform_user_id=actor.id,
            created_at=now,
        )
        db.add(membership)
        db.add(PlatformAuditLog(
            actor_platform_user_id=actor.id,
            clinic_id=clinic.id,
            action="platform.clinic.created",
            target_type="clinic",
            target_id=str(clinic.id),
            metadata_json={"subdomain": subdomain, "owner_telegram_id": owner_telegram_id},
            created_at=now,
        ))
        db.commit()
        return {
            "clinic_id": clinic.id,
            "name": clinic.name,
            "subdomain": clinic.subdomain,
            "owner_telegram_id": owner_telegram_id,
            "status": "created",
        }
    except Exception:
        db.rollback()
        raise



def authorize_clinic_bot_management(db, telegram_id: int, clinic_id: int) -> PlatformUser:
    """Authorize a Platform Owner or the active owner of exactly this clinic."""
    if not isinstance(telegram_id, int) or telegram_id <= 0 or not isinstance(clinic_id, int) or clinic_id <= 0:
        raise PlatformAuthorizationError("Clinic bot management access is required.")
    user = db.query(PlatformUser).filter(
        PlatformUser.telegram_id == telegram_id,
        PlatformUser.status == "active",
    ).first()
    if not user:
        raise PlatformAuthorizationError("Clinic bot management access is required.")
    if user.role == "platform_owner":
        return user
    membership = db.query(ClinicMembership).filter(
        ClinicMembership.platform_user_id == user.id,
        ClinicMembership.clinic_id == clinic_id,
        ClinicMembership.role == "owner",
        ClinicMembership.status == "active",
    ).first()
    if not membership:
        raise PlatformAuthorizationError("Clinic bot management access is required.")
    return user


def update_clinic_lifecycle(db, actor_telegram_id: int, clinic_id: int, action: str) -> dict:
    """Platform Owner-only clinic lifecycle control; deletion is a reversible-data soft archive."""
    actor = _require_platform_owner(db, actor_telegram_id)
    clinic = db.query(Clinic).filter(Clinic.id == clinic_id).with_for_update().first()
    if not clinic:
        raise PlatformAdminValidationError("Clinic was not found.")
    now = datetime.utcnow()
    transitions = {
        "activate": {"pending", "suspended"},
        "suspend": {"pending", "active"},
        "delete": {"pending", "active", "suspended"},
    }
    if action not in transitions:
        raise PlatformAdminValidationError("Unsupported clinic lifecycle action.")
    if clinic.status not in transitions[action]:
        raise PlatformAdminValidationError("This clinic cannot perform the requested status transition.")
    if action == "activate":
        clinic.status = "active"
        clinic.deleted_at = None
        audit_action = "platform.clinic.activated"
    elif action == "suspend":
        clinic.status = "suspended"
        audit_action = "platform.clinic.suspended"
    else:
        clinic.status = "deleted"
        clinic.deleted_at = now
        audit_action = "platform.clinic.soft_deleted"
    db.add(PlatformAuditLog(
        actor_platform_user_id=actor.id,
        clinic_id=clinic.id,
        action=audit_action,
        target_type="clinic",
        target_id=str(clinic.id),
        metadata_json={"status": clinic.status, "data_retained": True},
        created_at=now,
    ))
    db.commit()
    return {"clinic_id": clinic.id, "name": clinic.name, "status": clinic.status}


def purge_clinic_data(db, actor_telegram_id: int, clinic_id: int, confirmation_name: str) -> dict:
    """Irreversibly remove a soft-deleted clinic and every clinic-owned dependent row.

    PlatformUser identities are global and are deliberately retained; only this
    clinic's memberships are removed. A minimal, non-clinic-linked purge audit
    event is kept without clinic name, bot identity, patient data, or message data.
    """
    actor = _require_platform_owner(db, actor_telegram_id)
    clinic = db.query(Clinic).filter(Clinic.id == clinic_id).with_for_update().first()
    if not clinic:
        raise PlatformAdminValidationError("Clinic was not found.")
    if clinic.status != "deleted":
        raise PlatformAdminValidationError("Soft-delete the clinic before permanent purge.")
    if not isinstance(confirmation_name, str) or confirmation_name.strip() != clinic.name:
        raise PlatformAdminValidationError("Clinic name confirmation did not match.")

    # Find all tenant-scoped tables plus every table that depends on them.
    tables = list(Base.metadata.tables.values())
    scoped = {table.name for table in tables if table.name == "clinics" or "clinic_id" in table.c}
    scoped.discard("platform_users")  # Platform identities may be shared by multiple clinics.
    changed = True
    while changed:
        changed = False
        for table in tables:
            if table.name in scoped or table.name == "platform_users":
                continue
            if any(
                fk.column.table.name in scoped
                for column in table.columns
                for fk in column.foreign_keys
            ):
                scoped.add(table.name)
                changed = True

    def scope_predicate(table, trail=None):
        trail = set() if trail is None else set(trail)
        if table.name in trail:
            return None
        trail.add(table.name)
        if table.name == "clinics":
            return table.c.id == clinic_id
        if "clinic_id" in table.c:
            return table.c.clinic_id == clinic_id
        predicates = []
        for column in table.columns:
            for fk in column.foreign_keys:
                parent = fk.column.table
                if parent.name not in scoped or parent.name == table.name:
                    continue
                parent_pk = next(iter(parent.primary_key.columns))
                parent_scope = scope_predicate(parent, trail)
                if parent_scope is not None:
                    references_target = column.in_(select(parent_pk).where(parent_scope))
                    predicates.append(or_(column.is_(None), references_target) if column.nullable else references_target)
        return and_(*predicates) if predicates else None

    removed = {}
    try:
        # Break the two self-references in tenant-owned rows before deleting them.
        for table_name, self_fk in (("patients", "master_patient_id"), ("staff", "invited_by")):
            table = Base.metadata.tables.get(table_name)
            if table is not None and "clinic_id" in table.c and self_fk in table.c:
                db.execute(
                    update(table).where(table.c.clinic_id == clinic_id).values({self_fk: None})
                )

        # SQLAlchemy's dependency order is parent-first; reverse it so children go first.
        for table in reversed(Base.metadata.sorted_tables):
            if table.name not in scoped:
                continue
            if table.name == "clinics":
                predicate = table.c.id == clinic_id
            elif "clinic_id" in table.c:
                predicate = table.c.clinic_id == clinic_id
            else:
                predicates = []
                for column in table.columns:
                    for fk in column.foreign_keys:
                        parent = fk.column.table
                        if parent.name not in scoped or parent.name == table.name:
                            continue
                        parent_pk = next(iter(parent.primary_key.columns))
                        parent_scope = scope_predicate(parent)
                        if parent_scope is not None:
                            references_target = column.in_(select(parent_pk).where(parent_scope))
                            predicates.append(or_(column.is_(None), references_target) if column.nullable else references_target)
                predicate = and_(*predicates) if predicates else None
            if predicate is not None:
                result = db.execute(delete(table).where(predicate))
                if result.rowcount:
                    removed[table.name] = int(result.rowcount)

        db.add(PlatformAuditLog(
            actor_platform_user_id=actor.id,
            clinic_id=None,
            action="platform.clinic.purged",
            target_type="clinic_purge",
            target_id=str(clinic_id),
            metadata_json={"removed_record_counts": removed},
            created_at=datetime.utcnow(),
        ))
        db.commit()
    except Exception:
        db.rollback()
        raise

    return {"clinic_id": clinic_id, "removed_record_counts": removed}
