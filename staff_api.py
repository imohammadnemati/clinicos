"""Authenticated Telegram Mini App API for clinic staff."""
import hashlib
import hmac
import json
import logging
import os
import time
from pathlib import Path
from urllib.parse import parse_qsl

from aiohttp import web
from config import BOT_TOKEN
from database import SessionLocal
from models import Staff
from faq_engine import list_faq_items, approve_faq, reject_faq
from followup_engine import list_followups, cancel_followup
from secretary_copilot import get_secretary_briefing
from weekly_report import build_weekly_report

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent
INIT_DATA_MAX_AGE_SECONDS = 3600
STAFF_ROLES = {"owner", "doctor", "secretary"}


class AuthenticationError(ValueError):
    pass


def validate_telegram_init_data(init_data: str, bot_token: str, now=None) -> dict:
    if not init_data or not bot_token:
        raise AuthenticationError("Missing Telegram authentication data")
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
        if len({key for key, _ in pairs}) != len(pairs):
            raise AuthenticationError("Duplicate initData fields")
        values = dict(pairs)
        received_hash = values.pop("hash")
        auth_date = int(values["auth_date"])
        user = json.loads(values["user"])
        user_id = int(user["id"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise AuthenticationError("Malformed Telegram authentication data")
    if len(received_hash) != 64:
        raise AuthenticationError("Invalid Telegram signature")
    check = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
    secret = hmac.new(bot_token.encode("utf-8"), b"WebAppData", hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received_hash):
        raise AuthenticationError("Invalid Telegram signature")
    current = int(time.time() if now is None else now)
    age = current - auth_date
    if age < -30 or age > INIT_DATA_MAX_AGE_SECONDS or user_id <= 0:
        raise AuthenticationError("Expired or invalid Telegram identity")
    return {"user_id": user_id, "user": user, "auth_date": auth_date}


@web.middleware
async def security_and_auth_middleware(request, handler):
    response = None
    if request.path.startswith("/api/"):
        header = request.headers.get("Authorization", "")
        if not header.startswith("tma "):
            response = web.json_response({"error": "unauthorized"}, status=401)
        else:
            try:
                identity = validate_telegram_init_data(header[4:], BOT_TOKEN)
                db = SessionLocal()
                try:
                    staff = db.query(Staff).filter(Staff.telegram_id == identity["user_id"]).first()
                    if not staff or not staff.clinic_id or staff.role not in STAFF_ROLES:
                        raise AuthenticationError("Staff membership required")
                    request["actor_id"] = staff.id
                    request["telegram_id"] = staff.telegram_id
                    request["clinic_id"] = staff.clinic_id
                    request["role"] = staff.role
                finally:
                    db.close()
            except AuthenticationError:
                response = web.json_response({"error": "unauthorized"}, status=401)
            except Exception:
                logger.exception("Staff API authentication failed")
                response = web.json_response({"error": "authentication_failed"}, status=503)
    if response is None:
        try:
            response = await handler(request)
        except web.HTTPException:
            raise
        except Exception:
            logger.exception("Staff API request failed")
            response = web.json_response({"error": "internal_error"}, status=500)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"
    return response


def require_roles(request, allowed):
    if request.get("role") not in allowed:
        raise web.HTTPForbidden(text="Insufficient permissions")


async def health(_request):
    return web.json_response({"status": "ok"})


async def dashboard(request):
    require_roles(request, STAFF_ROLES)
    db = SessionLocal()
    try:
        return web.json_response({
            "briefing": get_secretary_briefing(db, request["clinic_id"], limit=8),
            "weekly_report": build_weekly_report(db, request["clinic_id"]),
            "role": request["role"],
        })
    finally:
        db.close()


async def followups(request):
    require_roles(request, STAFF_ROLES)
    status = request.query.get("status", "pending")
    if status not in {"pending", "failed", "sent", "cancelled"}:
        raise web.HTTPBadRequest(text="Unsupported follow-up status")
    return web.json_response({"items": list_followups(request["clinic_id"], status=status, limit=100)})


async def cancel_followup_endpoint(request):
    require_roles(request, STAFF_ROLES)
    try:
        task_id = int(request.match_info["task_id"])
    except ValueError:
        raise web.HTTPBadRequest(text="Invalid follow-up ID")
    if not cancel_followup(task_id, request["clinic_id"]):
        raise web.HTTPConflict(text="Follow-up unavailable or no longer pending")
    return web.json_response({"cancelled": True})


async def faqs(request):
    require_roles(request, STAFF_ROLES)
    status = request.query.get("status", "pending")
    if status not in {"pending", "approved", "rejected"}:
        raise web.HTTPBadRequest(text="Unsupported FAQ status")
    db = SessionLocal()
    try:
        return web.json_response({"items": list_faq_items(db, request["clinic_id"], status=status, limit=100)})
    finally:
        db.close()


async def faq_decision(request):
    require_roles(request, {"owner", "doctor"})
    try:
        faq_id = int(request.match_info["faq_id"])
    except ValueError:
        raise web.HTTPBadRequest(text="Invalid FAQ ID")
    db = SessionLocal()
    try:
        action = request.match_info["action"]
        if action == "approve":
            changed = approve_faq(db, request["clinic_id"], faq_id, request["actor_id"])
        elif action == "reject":
            changed = reject_faq(db, request["clinic_id"], faq_id, request["actor_id"])
        else:
            raise web.HTTPNotFound()
        if not changed:
            raise web.HTTPConflict(text="FAQ unavailable or no longer pending")
        return web.json_response({"success": True, "action": action})
    finally:
        db.close()


def create_app():
    app = web.Application(middlewares=[security_and_auth_middleware], client_max_size=16 * 1024)
    app.router.add_get("/health", health)
    app.router.add_get("/", lambda _request: web.FileResponse(ROOT / "staff_dashboard.html"))
    app.router.add_get("/api/v1/dashboard", dashboard)
    app.router.add_get("/api/v1/followups", followups)
    app.router.add_post("/api/v1/followups/{task_id}/cancel", cancel_followup_endpoint)
    app.router.add_get("/api/v1/faqs", faqs)
    app.router.add_post("/api/v1/faqs/{faq_id}/{action:approve|reject}", faq_decision)
    return app


if __name__ == "__main__":
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is required to verify Telegram Mini App sessions")
    web.run_app(create_app(), host=os.getenv("WEBAPP_HOST", "0.0.0.0"),
                port=int(os.getenv("PORT", os.getenv("WEBAPP_PORT", "8080"))))
