"""
ClinicOS – Database Models (SQLAlchemy)
All tables for CRM, patients, staff, leads, appointments, escalations, etc.
Includes models for Facial Analysis feature.
"""

from sqlalchemy import Column, Integer, BigInteger, String, Float, Boolean, DateTime, ForeignKey, Text, JSON, Index, Time
from sqlalchemy.orm import declarative_base, relationship
from datetime import datetime

Base = declarative_base()


class Clinic(Base):
    __tablename__ = 'clinics'
    id = Column(Integer, primary_key=True)
    name = Column(String(200))
    subdomain = Column(String(100), unique=True)
    status = Column(String(20), nullable=False, default='active', server_default='active', index=True)
    deleted_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class PlatformUser(Base):
    """Platform-level identity; deliberately separate from clinic Staff membership."""
    __tablename__ = 'platform_users'
    id = Column(Integer, primary_key=True)
    telegram_id = Column(BigInteger, nullable=False, unique=True, index=True)
    role = Column(String(30), nullable=False, default='clinic_user', server_default='clinic_user')
    status = Column(String(20), nullable=False, default='active')
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ClinicMembership(Base):
    """A person's explicit membership in a clinic; one person may belong to many clinics."""
    __tablename__ = 'clinic_memberships'
    id = Column(Integer, primary_key=True)
    platform_user_id = Column(Integer, ForeignKey('platform_users.id'), nullable=False, index=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'), nullable=False, index=True)
    role = Column(String(30), nullable=False)
    status = Column(String(20), nullable=False, default='active')
    invited_by_platform_user_id = Column(Integer, ForeignKey('platform_users.id'), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    __table_args__ = (
        Index('uq_clinic_membership_user_clinic', 'platform_user_id', 'clinic_id', unique=True),
    )


class ClinicBot(Base):
    """One dedicated Telegram bot identity per clinic; credentials are encrypted at rest."""
    __tablename__ = 'clinic_bots'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'), nullable=False, unique=True, index=True)
    telegram_bot_id = Column(BigInteger, nullable=False, unique=True, index=True)
    username = Column(String(100), nullable=False)
    display_name = Column(String(200), nullable=True)
    token_ciphertext = Column(Text, nullable=False)
    webhook_secret_ciphertext = Column(Text, nullable=True)
    webhook_secret_hash = Column(String(64), nullable=True)
    webhook_route_id = Column(String(64), nullable=True, unique=True, index=True)
    encryption_key_version = Column(Integer, nullable=False, default=1)
    status = Column(String(20), nullable=False, default='pending')
    last_verified_at = Column(DateTime, nullable=True)
    last_error_code = Column(String(80), nullable=True)
    created_by_platform_user_id = Column(Integer, ForeignKey('platform_users.id'), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class TelegramUpdateReceipt(Base):
    """Durable, deduplicated inbound update receipt for a tenant bot."""
    __tablename__ = 'telegram_update_receipts'
    id = Column(Integer, primary_key=True)
    clinic_bot_id = Column(Integer, ForeignKey('clinic_bots.id'), nullable=False, index=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'), nullable=False, index=True)
    update_id = Column(BigInteger, nullable=False)
    payload = Column(JSON, nullable=False)
    status = Column(String(20), nullable=False, default='pending', index=True)
    attempts = Column(Integer, nullable=False, default=0)
    last_error_code = Column(String(80), nullable=True)
    received_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    processing_started_at = Column(DateTime, nullable=True)
    processed_at = Column(DateTime, nullable=True)
    __table_args__ = (
        Index('uq_telegram_update_bot_update', 'clinic_bot_id', 'update_id', unique=True),
    )


class PlatformAuditLog(Base):
    """Append-only audit record for platform-level and cross-tenant actions."""
    __tablename__ = 'platform_audit_logs'
    id = Column(Integer, primary_key=True)
    actor_platform_user_id = Column(Integer, ForeignKey('platform_users.id'), nullable=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'), nullable=True, index=True)
    action = Column(String(100), nullable=False)
    target_type = Column(String(50), nullable=False)
    target_id = Column(String(100), nullable=True)
    request_id = Column(String(100), nullable=True)
    metadata_json = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)


class Staff(Base):
    __tablename__ = 'staff'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    telegram_id = Column(Integer, unique=True)
    name = Column(String(200))
    role = Column(String(50))   # owner, doctor, secretary
    language = Column(String(10), default='fa')   # preferred language for UI
    invited_by = Column(Integer, ForeignKey('staff.id'), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class Patient(Base):
    __tablename__ = 'patients'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    master_patient_id = Column(Integer, ForeignKey('patients.id'), nullable=True)
    name = Column(String(200))
    phone = Column(String(50))
    status = Column(String(20), default='active')
    memory_purged = Column(Boolean, default=False)
    summary_data = Column(JSON, nullable=True)
    preferred_language = Column(String(10), default='fa')
    first_seen = Column(DateTime, default=datetime.utcnow)
    last_seen = Column(DateTime, default=datetime.utcnow)
    created_at = Column(DateTime, default=datetime.utcnow)


class PatientAlias(Base):
    __tablename__ = 'patient_aliases'
    id = Column(Integer, primary_key=True)
    patient_id = Column(Integer, ForeignKey('patients.id'))
    platform = Column(String(50))
    external_user_id = Column(String(200), nullable=True)
    username = Column(String(200), nullable=True)
    display_name = Column(String(200), nullable=True)
    phone = Column(String(50), nullable=True)
    confidence = Column(Float, default=1.0)
    created_at = Column(DateTime, default=datetime.utcnow)
    __table_args__ = (
        Index('idx_platform_phone', 'platform', 'phone'),
        Index('idx_platform_uid', 'platform', 'external_user_id'),
        Index('idx_platform_username', 'platform', 'username'),
    )


class Session(Base):
    __tablename__ = 'sessions'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    patient_id = Column(Integer, ForeignKey('patients.id'))
    start_time = Column(DateTime, default=datetime.utcnow)
    end_time = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True)
    requires_human = Column(Boolean, default=False)
    conversation_status = Column(String(20), default='active')
    last_activity = Column(DateTime, default=datetime.utcnow)


class RawMessage(Base):
    __tablename__ = 'raw_messages'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    patient_id = Column(Integer, ForeignKey('patients.id'))
    session_id = Column(Integer, ForeignKey('sessions.id'))
    platform = Column(String(50))
    external_user_id = Column(String(200))
    message_text = Column(Text)
    media_url = Column(Text, nullable=True)
    media_type = Column(String(20), nullable=True)
    voice_duration = Column(Integer, nullable=True)
    transcript = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    __table_args__ = (
        Index('idx_raw_patient', 'patient_id'),
        Index('idx_raw_session', 'session_id'),
        Index('idx_raw_created', 'created_at'),
    )


class Event(Base):
    __tablename__ = 'events'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    raw_message_id = Column(Integer, ForeignKey('raw_messages.id'))
    session_id = Column(Integer, ForeignKey('sessions.id'))
    patient_id = Column(Integer, ForeignKey('patients.id'))
    intent_type = Column(String(50))
    objection_category = Column(String(50), nullable=True)
    service = Column(String(50))
    extracted_question = Column(Text)
    lead_score = Column(Float)
    created_at = Column(DateTime, default=datetime.utcnow)
    __table_args__ = (
        Index('idx_event_patient', 'patient_id'),
        Index('idx_event_session', 'session_id'),
        Index('idx_event_created', 'created_at'),
    )


class PatientProfile(Base):
    __tablename__ = 'patient_profiles'
    id = Column(Integer, primary_key=True)
    patient_id = Column(Integer, ForeignKey('patients.id'), unique=True)
    fear_level = Column(Integer, default=0)
    trust_level = Column(Integer, default=5)
    price_sensitivity = Column(Integer, default=5)
    moving_avg_fear = Column(Float, default=0.0)
    moving_avg_trust = Column(Float, default=5.0)
    moving_avg_price_sensitivity = Column(Float, default=5.0)
    conversation_count = Column(Integer, default=0)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PatientMemory(Base):
    __tablename__ = 'patient_memories'
    id = Column(Integer, primary_key=True)
    patient_id = Column(Integer, ForeignKey('patients.id'))
    memory_type = Column(String(50))
    memory_text = Column(Text)
    importance_score = Column(Integer, default=5)
    mention_count = Column(Integer, default=1)
    confidence = Column(Float, default=0.0)
    source = Column(String(50), default='llm')
    embedding_blob = Column(Text, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    __table_args__ = (
        Index('idx_memory_patient', 'patient_id'),
        Index('idx_memory_importance', 'importance_score'),
    )


class ConversationState(Base):
    __tablename__ = 'conversation_states'
    id = Column(Integer, primary_key=True)
    session_id = Column(Integer, ForeignKey('sessions.id'))
    current_goal = Column(String(50))
    missing_information = Column(JSON)
    conversation_stage = Column(String(50))
    next_best_question = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow)


class Lead(Base):
    __tablename__ = 'leads'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    patient_id = Column(Integer, ForeignKey('patients.id'))
    event_id = Column(Integer, ForeignKey('events.id'))
    service = Column(String(50))
    lead_score = Column(Float)
    pipeline_stage = Column(String(50), default='new')
    objection_category = Column(String(50), nullable=True)
    recovery_attempts = Column(Integer, default=0)
    last_followup = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    __table_args__ = (
        Index('idx_lead_patient', 'patient_id'),
        Index('idx_lead_stage', 'pipeline_stage'),
    )


class PipelineHistory(Base):
    __tablename__ = 'pipeline_history'
    id = Column(Integer, primary_key=True)
    lead_id = Column(Integer, ForeignKey('leads.id'))
    stage = Column(String(50))
    changed_at = Column(DateTime, default=datetime.utcnow)
    changed_by = Column(Integer, ForeignKey('staff.id'), nullable=True)


class Appointment(Base):
    __tablename__ = 'appointments'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    lead_id = Column(Integer, ForeignKey('leads.id'))
    patient_id = Column(Integer, ForeignKey('patients.id'))
    service = Column(String(50))
    appointment_date = Column(DateTime)
    status = Column(String(50))
    revenue = Column(Float, nullable=True)
    reminder_sent = Column(Boolean, default=False)
    no_show = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    __table_args__ = (
        Index('idx_appointment_date', 'appointment_date'),
        Index('idx_appointment_status', 'status'),
    )


class AppointmentRequest(Base):
    __tablename__ = 'appointment_requests'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    lead_id = Column(Integer, ForeignKey('leads.id'))
    suggested_date = Column(DateTime)
    status = Column(String(20), default='pending')
    confirmed_date = Column(DateTime, nullable=True)
    confirmed_by = Column(Integer, ForeignKey('staff.id'), nullable=True)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class ServicePrice(Base):
    __tablename__ = 'service_prices'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    service = Column(String(50))
    price = Column(Float)
    effective_date = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=True)


class KnowledgeItem(Base):
    __tablename__ = 'knowledge_items'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    question_text = Column(Text)
    answer_text = Column(Text)
    service = Column(String(50))
    version = Column(Integer, default=1)
    effective_date = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=True)
    usage_count = Column(Integer, default=0)
    success_rate = Column(Float, default=0.0)
    created_at = Column(DateTime, default=datetime.utcnow)
    approved_by = Column(Integer, ForeignKey('staff.id'), nullable=True)
    # AI-created knowledge remains pending until an authorized staff member approves it.
    status = Column(String(20), nullable=False, default='pending', server_default='pending', index=True)
    source_count = Column(Integer, nullable=False, default=1, server_default='1')
    last_seen_at = Column(DateTime, nullable=True)
    language = Column(String(10), nullable=False, default='fa', server_default='fa')


class DoctorEdit(Base):
    __tablename__ = 'doctor_edits'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    original_answer = Column(Text)
    edited_answer = Column(Text)
    question_text = Column(Text)
    staff_id = Column(Integer, ForeignKey('staff.id'))
    created_at = Column(DateTime, default=datetime.utcnow)


class OutcomePattern(Base):
    __tablename__ = 'outcome_patterns'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    answer_pattern_hash = Column(String(64))
    booking_count = Column(Integer, default=0)
    total_count = Column(Integer, default=0)
    conversion_rate = Column(Float, default=0.0)
    updated_at = Column(DateTime, default=datetime.utcnow)


class DailyKPI(Base):
    __tablename__ = 'daily_kpi'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    date = Column(DateTime)
    messages_count = Column(Integer, default=0)
    leads_count = Column(Integer, default=0)
    booked_count = Column(Integer, default=0)
    completed_count = Column(Integer, default=0)
    lost_count = Column(Integer, default=0)
    no_show_count = Column(Integer, default=0)
    revenue = Column(Float, default=0.0)
    lost_revenue = Column(Float, default=0.0)
    top_objections = Column(Text)
    top_services = Column(Text)
    conversion_rate = Column(Float, default=0.0)
    created_at = Column(DateTime, default=datetime.utcnow)


class EscalationLog(Base):
    __tablename__ = 'escalation_logs'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    patient_id = Column(Integer, ForeignKey('patients.id'))
    session_id = Column(Integer, ForeignKey('sessions.id'))
    reason = Column(String(100))
    trigger = Column(String(200))
    message_id = Column(Integer, ForeignKey('raw_messages.id'), nullable=True)
    escalated_to = Column(String(50))
    created_at = Column(DateTime, default=datetime.utcnow)


class HumanCorrection(Base):
    __tablename__ = 'human_corrections'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    patient_id = Column(Integer, ForeignKey('patients.id'))
    staff_id = Column(Integer, ForeignKey('staff.id'))
    field_name = Column(String(50))
    original_value = Column(Text)
    corrected_value = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)


class SystemMetric(Base):
    __tablename__ = 'system_metrics'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'), nullable=True)
    date = Column(DateTime)
    total_messages = Column(Integer, default=0)
    llm_calls = Column(Integer, default=0)
    llm_cost = Column(Float, default=0.0)
    human_handoffs = Column(Integer, default=0)
    medical_flags = Column(Integer, default=0)
    bookings = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)


class ClinicWorkingHours(Base):
    __tablename__ = 'clinic_working_hours'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    start_time = Column(Time)
    end_time = Column(Time)
    active_timeout_minutes = Column(Integer, default=30)


class FollowupTask(Base):
    """Clinic-scoped, auditable patient follow-up queue item."""
    __tablename__ = 'followup_tasks'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'), nullable=False, index=True)
    patient_id = Column(Integer, ForeignKey('patients.id'), nullable=False, index=True)
    lead_id = Column(Integer, ForeignKey('leads.id'), nullable=True, index=True)
    due_at = Column(DateTime, nullable=False, index=True)
    message_text = Column(Text, nullable=False)
    status = Column(String(20), nullable=False, default='pending', index=True)
    attempts = Column(Integer, nullable=False, default=0)
    last_error = Column(Text, nullable=True)
    sent_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class FollowupWindow(Base):
    __tablename__ = 'followup_windows'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    service = Column(String(50))
    days_after = Column(Integer)
    created_at = Column(DateTime, default=datetime.utcnow)


class RetentionPolicy(Base):
    __tablename__ = 'retention_policies'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    data_type = Column(String(50))
    retention_days = Column(Integer)
    created_at = Column(DateTime, default=datetime.utcnow)


class DataConsent(Base):
    __tablename__ = 'data_consents'
    id = Column(Integer, primary_key=True)
    patient_id = Column(Integer, ForeignKey('patients.id'))
    consent_given = Column(Boolean, default=True)
    expires_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class FeatureFlag(Base):
    __tablename__ = 'feature_flags'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    feature_name = Column(String(100))
    is_active = Column(Boolean, default=False)
    mode = Column(String(20), default='disabled')


class ClinicPersona(Base):
    __tablename__ = 'clinic_personas'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    tone = Column(String(50), default='friendly')
    emoji_level = Column(Integer, default=2)
    formality = Column(String(50), default='semi-formal')
    receptionist_name = Column(String(100), default='سارا')
    created_at = Column(DateTime, default=datetime.utcnow)


class ConversationStyle(Base):
    __tablename__ = 'conversation_styles'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    style_name = Column(String(50), default='friendly')
    created_at = Column(DateTime, default=datetime.utcnow)


class ObjectionLog(Base):
    __tablename__ = 'objection_logs'
    id = Column(Integer, primary_key=True)
    event_id = Column(Integer, ForeignKey('events.id'))
    category = Column(String(50))
    created_at = Column(DateTime, default=datetime.utcnow)


# Content Brain tables (optional, for future use)
class ContentAsset(Base):
    __tablename__ = 'content_assets'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    asset_type = Column(String(50))
    source = Column(String(50))
    file_url = Column(Text)
    tags = Column(JSON)
    approved_by = Column(Integer, ForeignKey('staff.id'), nullable=True)
    usage_count = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)


class BrandProfile(Base):
    __tablename__ = 'brand_profiles'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    tone = Column(String(50))
    cta_style = Column(String(50))
    emoji_usage = Column(String(20))
    formality = Column(Float)
    hook_style = Column(String(50))
    colors = Column(JSON)
    fonts = Column(JSON)
    trained_at = Column(DateTime)


class VisualMemory(Base):
    __tablename__ = 'visual_memory'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    image_url = Column(Text)
    image_embedding_blob = Column(Text)
    location_type = Column(String(50))
    tags = Column(JSON)
    created_at = Column(DateTime, default=datetime.utcnow)


class BeforeAfter(Base):
    __tablename__ = 'before_after'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    before_image_url = Column(Text)
    after_image_url = Column(Text)
    service = Column(String(50))
    is_simulation = Column(Boolean, default=False)
    approved = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class DoctorVoice(Base):
    __tablename__ = 'doctor_voice'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    video_url = Column(Text)
    transcript = Column(Text)
    voice_embedding_blob = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)


class ContentIdea(Base):
    __tablename__ = 'content_ideas'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    topic = Column(String(200))
    content_type = Column(String(50))
    generated_text = Column(Text)
    status = Column(String(20), default='pending')
    created_at = Column(DateTime, default=datetime.utcnow)


class ContentWorkflow(Base):
    __tablename__ = 'content_workflow'
    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    content_idea_id = Column(Integer, ForeignKey('content_ideas.id'))
    status = Column(String(20))
    reviewer_id = Column(Integer, ForeignKey('staff.id'), nullable=True)
    published_url = Column(Text)
    performance_notes = Column(Text)
    updated_at = Column(DateTime, default=datetime.utcnow)


# ============================================================
# Facial Analysis Models (NEW)
# ============================================================

class FacialAnalysis(Base):
    __tablename__ = 'facial_analyses'
    id = Column(Integer, primary_key=True)
    patient_id = Column(Integer, ForeignKey('patients.id'))
    clinic_id = Column(Integer, ForeignKey('clinics.id'))
    performed_by = Column(Integer, ForeignKey('staff.id'), nullable=True)
    gender = Column(String(10))
    age = Column(Integer)
    overall_beauty_score = Column(Float)
    symmetry_score = Column(Float)
    skin_quality_score = Column(Float)
    youthfulness_score = Column(Float)
    volume_balance_score = Column(Float)
    facial_harmony_score = Column(Float)
    estimated_apparent_age = Column(Integer)
    report_text = Column(Text)
    report_pdf_url = Column(String(500), nullable=True)
    status = Column(String(20), default='completed')
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    patient = relationship('Patient', foreign_keys=[patient_id])
    clinic = relationship('Clinic', foreign_keys=[clinic_id])
    performer = relationship('Staff', foreign_keys=[performed_by])


class FacialLandmarks(Base):
    __tablename__ = 'facial_landmarks'
    id = Column(Integer, primary_key=True)
    analysis_id = Column(Integer, ForeignKey('facial_analyses.id'))
    view = Column(String(10))  # 'front', 'right', 'left'
    landmarks = Column(JSON)  # list of [x, y] for 468 points
    confidence = Column(Float)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    # Relationship
    analysis = relationship('FacialAnalysis', foreign_keys=[analysis_id])


class FacialMetrics(Base):
    __tablename__ = 'facial_metrics'
    id = Column(Integer, primary_key=True)
    analysis_id = Column(Integer, ForeignKey('facial_analyses.id'))
    metric_name = Column(String(50))
    value = Column(Float)
    confidence = Column(Float)
    category = Column(String(30))  # symmetry, skin, volume, etc.
    created_at = Column(DateTime, default=datetime.utcnow)
    
    # Relationship
    analysis = relationship('FacialAnalysis', foreign_keys=[analysis_id])


class TreatmentRecommendation(Base):
    __tablename__ = 'treatment_recommendations'
    id = Column(Integer, primary_key=True)
    analysis_id = Column(Integer, ForeignKey('facial_analyses.id'))
    treatment_type = Column(String(30))  # botox, filler, mesotherapy, etc.
    area = Column(String(50))
    estimated_units = Column(String(20), nullable=True)  # e.g., "20-30"
    estimated_volume = Column(String(20), nullable=True)  # e.g., "1-2 cc"
    confidence = Column(Float)
    priority = Column(Integer)  # 1 = highest
    description = Column(Text)
    price_estimate = Column(Float, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    # Relationship
    analysis = relationship('FacialAnalysis', foreign_keys=[analysis_id])


class FacialBeforeAfter(Base):
    """
    Before/After comparison for facial analysis.
    Uses analysis IDs to compare results.
    """
    __tablename__ = 'facial_before_after'
    id = Column(Integer, primary_key=True)
    patient_id = Column(Integer, ForeignKey('patients.id'))
    before_analysis_id = Column(Integer, ForeignKey('facial_analyses.id'))
    after_analysis_id = Column(Integer, ForeignKey('facial_analyses.id'))
    treatment_done = Column(JSON)  # list of treatments performed
    improvement_symmetry = Column(Float)
    improvement_skin = Column(Float)
    improvement_volume = Column(Float)
    improvement_overall = Column(Float)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    # Relationships
    patient = relationship('Patient', foreign_keys=[patient_id])
    before_analysis = relationship('FacialAnalysis', foreign_keys=[before_analysis_id])
    after_analysis = relationship('FacialAnalysis', foreign_keys=[after_analysis_id])


class FacialAnalysisUsage(Base):
    __tablename__ = 'facial_analysis_usage'
    id = Column(Integer, primary_key=True)
    patient_id = Column(Integer, ForeignKey('patients.id'), unique=True)
    analysis_used = Column(Boolean, default=False)
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    # Relationship
    patient = relationship('Patient', foreign_keys=[patient_id])
