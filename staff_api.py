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
from platform_admin import authorize_clinic_bot_management, PlatformAuthorizationError
from bot_registry import register_clinic_bot, BotRegistryError
from faq_engine import list_faq_items, approve_faq, reject_faq
from followup_engine import list_followups, cancel_followup
from secretary_copilot import get_secretary_briefing
from weekly_report import build_weekly_report

logger = logging.getLogger(__name__)
logger.warning("central_bot_token_fingerprint service=staff_api sha256=%s configured=%s", hashlib.sha256(BOT_TOKEN.encode()).hexdigest()[:12] if BOT_TOKEN else "missing", bool(BOT_TOKEN))
ROOT = Path(__file__).resolve().parent
INIT_DATA_MAX_AGE_SECONDS = 3600
STAFF_ROLES = {"owner", "doctor", "secretary"}


class AuthenticationError(ValueError):
    def __init__(self, message, code="invalid_authentication_data"):
        super().__init__(message)
        self.code = code


def validate_telegram_init_data(init_data: str, bot_token: str, now=None) -> dict:
    if not init_data:
        raise AuthenticationError("Missing Telegram authentication data", "missing_init_data")
    if not bot_token:
        raise AuthenticationError("Missing Telegram authentication data", "missing_central_bot_token")
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
        if len({key for key, _ in pairs}) != len(pairs):
            raise AuthenticationError("Duplicate initData fields", "duplicate_init_data_fields")
        values = dict(pairs)
        received_hash = values.pop("hash")
        auth_date = int(values["auth_date"])
        user = json.loads(values["user"])
        user_id = int(user["id"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise AuthenticationError("Malformed Telegram authentication data", "malformed_init_data")
    if len(received_hash) != 64:
        raise AuthenticationError("Invalid Telegram signature", "invalid_signature_format")
    secret = hmac.new(bot_token.encode("utf-8"), b"WebAppData", hashlib.sha256).digest()
    check = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
    expected = hmac.new(secret, check.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received_hash):
        # Telegram may include the independent third-party Ed25519 "signature"
        # field in initData. It is not part of the bot-token HMAC payload on
        # clients following the third-party validation format. Accept either
        # canonical representation; every identity-bearing field remains HMAC-bound.
        signature_excluded_match = False
        if "signature" in values:
            hmac_values = {key: value for key, value in values.items() if key != "signature"}
            alternate_check = "\n".join(f"{key}={value}" for key, value in sorted(hmac_values.items()))
            alternate = hmac.new(secret, alternate_check.encode("utf-8"), hashlib.sha256).hexdigest()
            signature_excluded_match = hmac.compare_digest(alternate, received_hash)
        logger.warning(
            "telegram_initdata_hmac_mismatch signature_field_present=%s signature_excluded_match=%s fields=%s",
            "signature" in values, signature_excluded_match, ",".join(sorted(values.keys()))
        )
        if not signature_excluded_match:
            raise AuthenticationError("Invalid Telegram signature", "invalid_init_data_signature")
    current = int(time.time() if now is None else now)
    age = current - auth_date
    if age < -30:
        raise AuthenticationError("Expired or invalid Telegram identity", "future_auth_date")
    if age > INIT_DATA_MAX_AGE_SECONDS:
        raise AuthenticationError("Expired or invalid Telegram identity", "stale_auth_date")
    if user_id <= 0:
        raise AuthenticationError("Expired or invalid Telegram identity", "invalid_telegram_user_id")
    return {"user_id": user_id, "user": user, "auth_date": auth_date}


@web.middleware
async def security_and_auth_middleware(request, handler):
    response = None
    if request.path.startswith("/api/"):
        header = request.headers.get("Authorization", "")
        if not header.startswith("tma "):
            logger.warning("auth_denied code=missing_or_invalid_authorization_header path=%s", request.path)
            response = web.json_response({"error": "unauthorized"}, status=401)
        else:
            try:
                identity = validate_telegram_init_data(header[4:], BOT_TOKEN)
                db = SessionLocal()
                try:
                    if request.path.startswith("/api/v1/platform/clinics/") and request.path.endswith("/bot"):
                        try:
                            clinic_id = int(request.match_info.get("clinic_id", ""))
                        except (TypeError, ValueError):
                            raise AuthenticationError("Invalid clinic identifier", "invalid_clinic_identifier")
                        try:
                            platform_user = authorize_clinic_bot_management(db, identity["user_id"], clinic_id)
                        except PlatformAuthorizationError:
                            logger.warning("auth_denied code=platform_user_or_clinic_owner_membership_denied clinic_id=%s", clinic_id)
                            raise
                        request["platform_user_id"] = platform_user.id
                        request["telegram_id"] = identity["user_id"]
                        request["clinic_id"] = clinic_id
                        request["platform_access"] = True
                    else:
                        staff = db.query(Staff).filter(Staff.telegram_id == identity["user_id"]).first()
                        if not staff or not staff.clinic_id or staff.role not in STAFF_ROLES:
                            raise AuthenticationError("Staff membership required", "staff_membership_denied")
                        request["actor_id"] = staff.id
                        request["telegram_id"] = staff.telegram_id
                        request["clinic_id"] = staff.clinic_id
                        request["role"] = staff.role
                finally:
                    db.close()
            except AuthenticationError as exc:
                logger.warning("auth_denied code=%s path=%s", exc.code, request.path)
                response = web.json_response({"error": "unauthorized"}, status=401)
            except PlatformAuthorizationError:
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
    if request.path != "/connect-bot":
        response.headers["X-Frame-Options"] = "DENY"
    else:
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self' https://telegram.org 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors https://web.telegram.org https://*.telegram.org https://telegram.org"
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



async def connect_clinic_bot(request):
    """Accept a bot token only over authenticated HTTPS Mini App POST; never echo or log it."""
    if not request.get("platform_access"):
        raise web.HTTPUnauthorized()
    try:
        payload = await request.json()
    except (ValueError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Invalid request body")
    token = payload.get("token") if isinstance(payload, dict) else None
    if not isinstance(token, str) or not token.strip() or len(token) > 256:
        raise web.HTTPBadRequest(text="A valid Telegram bot token is required")
    db = SessionLocal()
    try:
        result = register_clinic_bot(
            db,
            request["clinic_id"],
            token.strip(),
            actor_platform_user_id=request["platform_user_id"],
        )
        return web.json_response({
            "status": result["status"],
            "clinic_id": result["clinic_id"],
            "bot_username": result["username"],
            "telegram_bot_id": result["telegram_bot_id"],
            "last_verified_at": result["last_verified_at"],
            "activation": "pending_webhook_gateway",
        }, status=201)
    except BotRegistryError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    finally:
        db.close()


async def dashboard_page(_request):
    return web.FileResponse(ROOT / "staff_dashboard.html", headers={"Cache-Control": "no-store"})


async def connect_bot_page(_request):
    return web.FileResponse(ROOT / "connect_bot.html", headers={"Cache-Control": "no-store"})


def create_app():
    app = web.Application(middlewares=[security_and_auth_middleware], client_max_size=16 * 1024)
    app.router.add_get("/health", health)
    app.router.add_get("/", dashboard_page)
    app.router.add_get("/connect-bot", connect_bot_page)
    app.router.add_get("/api/v1/dashboard", dashboard)
    app.router.add_post("/api/v1/platform/clinics/{clinic_id}/bot", connect_clinic_bot)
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
