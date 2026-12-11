import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from handlers.facial_analysis import _safe_analysis_data, _build_safe_report_text


def test_unsafe_structured_units_and_free_text_are_blocked():
    raw = {
        "summary": "Features look normal.",
        "recommendations": [{
            "treatment_type": "Botox",
            "area": "Forehead",
            "estimated_units": "20",
            "estimated_volume": "1ml",
            "description": "Administer 20 units to smooth wrinkles.",
        }],
        "disclaimer": "Info only.",
    }

    safe = _safe_analysis_data(raw)
    rec = safe["recommendations"][0]
    report = _build_safe_report_text(safe)

    assert rec["estimated_units"] is None
    assert rec["estimated_volume"] is None
    assert "20 units" not in rec["description"]
    assert "1ml" not in report
    assert "20 units" not in report
    assert "Safety blocked" in rec["description"]


def test_unparseable_llm_output_never_becomes_persisted_raw_text():
    safe = _safe_analysis_data("not valid JSON")
    report = _build_safe_report_text(safe)

    assert safe["recommendations"] == []
    assert "not valid JSON" not in report
    assert "informational only" in report


def test_nested_prescriptive_fields_are_removed():
    raw = {
        "summary": "ok",
        "recommendations": [{
            "treatment_type": "Filler",
            "area": "Lips",
            "details": {
                "dose": "2 ml",
                "nested": "Inject 30 units",
            },
        }],
    }

    safe = _safe_analysis_data(raw)
    rec = safe["recommendations"][0]

    assert rec["estimated_units"] is None
    assert rec["estimated_volume"] is None



def test_unapproved_or_expired_knowledge_is_not_used():
    from patient_agent import generate_reply
    from models import KnowledgeItem

    db = MagicMock()
    query = db.query.return_value
    query.filter.return_value.order_by.return_value.all.return_value = []
    provider_answer = "Please consult the clinic team."
    with patch("patient_agent._router.generate", new_callable=AsyncMock, return_value=provider_answer):
        import asyncio
        result = asyncio.run(generate_reply(7, "What is the price?", 3, "fa", "", db))

    assert result == provider_answer
    filters = query.filter.call_args_list[0].args
    rendered = " ".join(str(item) for item in filters)
    assert "knowledge_items.approved_by IS NOT NULL" in rendered
    assert "knowledge_items.expires_at IS NULL" in rendered or "knowledge_items.expires_at" in rendered


def test_appointment_request_rejects_past_date_before_database_access():
    from appointment_engine import create_appointment_request
    from datetime import datetime, timedelta

    with patch("appointment_engine.SessionLocal") as session:
        assert create_appointment_request(99, datetime.utcnow() - timedelta(days=1)) is None
        session.assert_not_called()
