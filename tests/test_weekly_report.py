"""Weekly report aggregation and tenant isolation tests."""
import json
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import Base, Clinic, DailyKPI
from weekly_report import build_weekly_report


def test_weekly_report_aggregates_periods_and_is_tenant_scoped():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, expire_on_commit=False)()

    clinic_a = Clinic(name="Clinic A", subdomain="weekly-a")
    clinic_b = Clinic(name="Clinic B", subdomain="weekly-b")
    db.add_all([clinic_a, clinic_b])
    db.flush()

    db.add_all([
        DailyKPI(
            clinic_id=clinic_a.id, date=datetime(2026, 12, 10),
            messages_count=30, leads_count=10, booked_count=4,
            completed_count=3, lost_count=1, no_show_count=1,
            revenue=100, lost_revenue=20, conversion_rate=40,
            top_objections=json.dumps([{"category": "price", "count": 3}]),
            top_services=json.dumps([{"service": "filler", "count": 5}]),
        ),
        DailyKPI(
            clinic_id=clinic_a.id, date=datetime(2026, 11, 30),
            messages_count=10, leads_count=5, booked_count=1,
            completed_count=1, revenue=50, lost_revenue=10,
            conversion_rate=20,
            top_objections=json.dumps([{"category": "fear", "count": 2}]),
            top_services=json.dumps([{"service": "botox", "count": 2}]),
        ),
        DailyKPI(
            clinic_id=clinic_b.id, date=datetime(2026, 12, 10),
            messages_count=999, leads_count=999, booked_count=999,
            revenue=99999, conversion_rate=100,
        ),
    ])
    db.commit()

    report = build_weekly_report(db, clinic_a.id, datetime(2026, 12, 11, 12))
    current = report["current"]

    assert report["period_start"] == "2026-12-05"
    assert report["period_end"] == "2026-12-11"
    assert current["days_with_data"] == 1
    assert current["messages"] == 30
    assert current["leads"] == 10
    assert current["booked"] == 4
    assert current["conversion_rate"] == 40
    assert current["revenue"] == 100
    assert report["trends"]["leads_percent"] == 100
    assert report["trends"]["revenue_percent"] == 100
    assert current["top_services"] == [{"service": "filler", "count": 5}]
    assert current["top_objections"] == [{"category": "price", "count": 3}]
    db.close()
    engine.dispose()


def test_weekly_report_handles_missing_previous_period_and_bad_category_json():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    clinic = Clinic(name="Clinic", subdomain="weekly-c")
    db.add(clinic)
    db.flush()
    db.add(DailyKPI(
        clinic_id=clinic.id, date=datetime(2026, 12, 10),
        leads_count=2, booked_count=1, top_services="not-json",
        top_objections='{"not": "a list"}',
    ))
    db.commit()

    report = build_weekly_report(db, clinic.id, datetime(2026, 12, 11, 12))
    assert report["trends"]["leads_percent"] is None
    assert report["current"]["top_services"] == []
    assert report["current"]["top_objections"] == []
    db.close()
    engine.dispose()
