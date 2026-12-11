"""Governed, clinic-scoped FAQ lifecycle.

AI-generated Q&A is only a candidate. Patient-facing retrieval is limited to
approved, unexpired entries and never supplies dynamic prices or availability.
"""
import re
from datetime import datetime
from typing import Optional

from models import KnowledgeItem, Staff


_STOPWORDS = {
    "از", "به", "در", "با", "برای", "که", "و", "را", "این", "اون", "آن",
    "چی", "چیه", "چطور", "چگونه", "آیا", "لطفا", "میشه", "می‌شود", "است",
    "the", "a", "an", "is", "are", "to", "for", "of", "and", "what", "how",
}
_DYNAMIC_TERMS = (
    "قیمت", "هزینه", "تعرفه", "موجود", "ظرفیت", "نوبت خالی", "ساعت خالی",
    "رزرو", "وقت", "price", "cost", "availability", "available", "appointment",
    "booking", "slot",
)


def normalize_question(value: str) -> str:
    value = (value or "").strip().lower()
    value = re.sub(r"[\u064B-\u065F\u0670]", "", value)
    value = value.replace("ي", "ی").replace("ك", "ک")
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    return " ".join(value.split())


def _tokens(value: str) -> set:
    return {
        token for token in normalize_question(value).split()
        if len(token) > 1 and token not in _STOPWORDS
    }


def record_faq_candidate(
    db,
    clinic_id: int,
    question: str,
    answer: str,
    service: str = "general",
    language: str = "fa",
) -> Optional[int]:
    """Record a draft or increase its evidence count; never auto-approve it."""
    question = (question or "").strip()[:500]
    answer = (answer or "").strip()[:2000]
    if not clinic_id or len(question) < 4 or len(answer) < 2:
        return None

    normalized = normalize_question(question)
    candidates = db.query(KnowledgeItem).filter(
        KnowledgeItem.clinic_id == clinic_id
    ).order_by(KnowledgeItem.id.desc()).limit(500).all()
    existing = next(
        (item for item in candidates
         if normalize_question(item.question_text or "") == normalized),
        None,
    )
    now = datetime.utcnow()
    if existing:
        existing.source_count = (existing.source_count or 1) + 1
        existing.usage_count = (existing.usage_count or 0) + 1
        existing.last_seen_at = now
        # Approved content is immutable through automated ingestion.
        db.flush()
        return existing.id

    item = KnowledgeItem(
        clinic_id=clinic_id,
        question_text=question,
        answer_text=answer,
        service=(service or "general")[:50],
        version=1,
        effective_date=now,
        usage_count=1,
        success_rate=0.0,
        source_count=1,
        last_seen_at=now,
        language=(language or "fa")[:10],
        status="pending",
        approved_by=None,
        created_at=now,
    )
    db.add(item)
    db.flush()
    return item.id


def list_faq_items(db, clinic_id: int, status: str = "pending", limit: int = 30) -> list:
    if status not in {"pending", "approved", "rejected"}:
        raise ValueError("Unsupported FAQ status")
    rows = db.query(KnowledgeItem).filter(
        KnowledgeItem.clinic_id == clinic_id,
        KnowledgeItem.status == status,
    ).order_by(
        KnowledgeItem.source_count.desc(),
        KnowledgeItem.last_seen_at.desc(),
        KnowledgeItem.id.desc(),
    ).limit(max(1, min(int(limit), 100))).all()
    return [{
        "id": row.id,
        "question": row.question_text,
        "answer": row.answer_text,
        "service": row.service,
        "language": row.language or "fa",
        "source_count": row.source_count or 1,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    } for row in rows]


def approve_faq(db, clinic_id: int, knowledge_id: int, staff_id: int) -> bool:
    staff = db.query(Staff).filter(
        Staff.id == staff_id,
        Staff.clinic_id == clinic_id,
        Staff.role.in_(("owner", "doctor")),
    ).first()
    if not staff:
        return False
    item = db.query(KnowledgeItem).filter(
        KnowledgeItem.id == knowledge_id,
        KnowledgeItem.clinic_id == clinic_id,
        KnowledgeItem.status == "pending",
    ).with_for_update().first()
    if not item:
        return False
    item.status = "approved"
    item.approved_by = staff.id
    item.effective_date = datetime.utcnow()
    item.expires_at = None
    db.commit()
    return True


def reject_faq(db, clinic_id: int, knowledge_id: int, staff_id: int) -> bool:
    staff = db.query(Staff).filter(
        Staff.id == staff_id,
        Staff.clinic_id == clinic_id,
        Staff.role.in_(("owner", "doctor")),
    ).first()
    if not staff:
        return False
    item = db.query(KnowledgeItem).filter(
        KnowledgeItem.id == knowledge_id,
        KnowledgeItem.clinic_id == clinic_id,
        KnowledgeItem.status == "pending",
    ).with_for_update().first()
    if not item:
        return False
    item.status = "rejected"
    item.approved_by = None
    item.expires_at = datetime.utcnow()
    db.commit()
    return True


def find_approved_faq(db, clinic_id: int, question: str, language: str = "fa") -> Optional[str]:
    """Conservative lexical match; dynamic facts are always resolved elsewhere."""
    normalized = normalize_question(question)
    if not normalized or any(term in normalized for term in _DYNAMIC_TERMS):
        return None

    query_tokens = _tokens(normalized)
    if not query_tokens:
        return None
    rows = db.query(KnowledgeItem).filter(
        KnowledgeItem.clinic_id == clinic_id,
        KnowledgeItem.status == "approved",
        KnowledgeItem.approved_by.isnot(None),
        KnowledgeItem.effective_date <= datetime.utcnow(),
        (KnowledgeItem.expires_at.is_(None) | (KnowledgeItem.expires_at > datetime.utcnow())),
        KnowledgeItem.language == (language or "fa"),
    ).order_by(KnowledgeItem.version.desc()).limit(200).all()

    best = None
    best_score = 0.0
    for item in rows:
        candidate_tokens = _tokens(item.question_text or "")
        if not candidate_tokens:
            continue
        overlap = len(query_tokens & candidate_tokens)
        score = overlap / max(len(query_tokens), len(candidate_tokens))
        if normalized in normalize_question(item.question_text or ""):
            score = max(score, 0.95)
        if score > best_score:
            best, best_score = item, score

    if best is None or best_score < 0.82:
        return None
    best.usage_count = (best.usage_count or 0) + 1
    db.flush()
    return best.answer_text
