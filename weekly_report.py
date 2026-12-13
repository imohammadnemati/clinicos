"""Deterministic weekly clinic report built only from persisted daily KPIs."""
import json
from collections import Counter
from datetime import datetime, timedelta

from models import DailyKPI


def _decode_list(value):
    if not value:
        return []
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError):
        return []


def _safe_count(value):
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _aggregate(rows):
    totals = {
        "messages": 0,
        "leads": 0,
        "booked": 0,
        "completed": 0,
        "lost": 0,
        "no_shows": 0,
        "revenue": 0.0,
        "lost_revenue_estimate": 0.0,
    }
    objections = Counter()
    services = Counter()
    daily = []
    for row in rows:
        totals["messages"] += row.messages_count or 0
        totals["leads"] += row.leads_count or 0
        totals["booked"] += row.booked_count or 0
        totals["completed"] += row.completed_count or 0
        totals["lost"] += row.lost_count or 0
        totals["no_shows"] += row.no_show_count or 0
        totals["revenue"] += row.revenue or 0
        totals["lost_revenue_estimate"] += row.lost_revenue or 0
        for item in _decode_list(row.top_objections):
            if isinstance(item, dict) and item.get("category"):
                objections[str(item["category"])] += _safe_count(item.get("count", 1))
        for item in _decode_list(row.top_services):
            if isinstance(item, dict) and item.get("service"):
                services[str(item["service"])] += max(0, int(item.get("count", 1) or 0))
        daily.append({
            "date": row.date.strftime("%Y-%m-%d"),
            "messages": row.messages_count or 0,
            "leads": row.leads_count or 0,
            "booked": row.booked_count or 0,
            "completed": row.completed_count or 0,
            "revenue": row.revenue or 0,
        })
    totals["conversion_rate"] = round(
        totals["booked"] / totals["leads"] * 100, 2
    ) if totals["leads"] else 0.0
    totals["top_objections"] = [
        {"category": key, "count": value}
        for key, value in objections.most_common(5)
    ]
    totals["top_services"] = [
        {"service": key, "count": value}
        for key, value in services.most_common(5)
    ]
    totals["daily"] = daily
    totals["days_with_data"] = len(rows)
    return totals


def build_weekly_report(db, clinic_id: int, end_date: datetime = None) -> dict:
    """Compare the latest seven-day window with the preceding seven days."""
    if not clinic_id:
        raise ValueError("A trusted clinic_id is required")
    end_date = end_date or datetime.utcnow()
    end_day = datetime(end_date.year, end_date.month, end_date.day) + timedelta(days=1)
    current_start = end_day - timedelta(days=7)
    previous_start = current_start - timedelta(days=7)

    current_rows = db.query(DailyKPI).filter(
        DailyKPI.clinic_id == clinic_id,
        DailyKPI.date >= current_start,
        DailyKPI.date < end_day,
    ).order_by(DailyKPI.date.asc()).all()
    previous_rows = db.query(DailyKPI).filter(
        DailyKPI.clinic_id == clinic_id,
        DailyKPI.date >= previous_start,
        DailyKPI.date < current_start,
    ).all()

    current = _aggregate(current_rows)
    previous = _aggregate(previous_rows)

    def percent_change(current_value, previous_value):
        if not previous_value:
            return None
        return round((current_value - previous_value) / abs(previous_value) * 100, 1)

    return {
        "clinic_id": clinic_id,
        "period_start": current_start.date().isoformat(),
        "period_end": (end_day - timedelta(days=1)).date().isoformat(),
        "generated_at": datetime.utcnow().isoformat(),
        "current": current,
        "previous": {
            "leads": previous["leads"],
            "booked": previous["booked"],
            "revenue": previous["revenue"],
            "days_with_data": previous["days_with_data"],
        },
        "trends": {
            "leads_percent": percent_change(current["leads"], previous["leads"]),
            "revenue_percent": percent_change(current["revenue"], previous["revenue"]),
            "booked_percent": percent_change(current["booked"], previous["booked"]),
        },
    }
