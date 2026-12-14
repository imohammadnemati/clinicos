"""Authenticated Streamable-HTTP MCP server for the Clinicos read-only Telegram test harness."""
import hmac
import os

# The bridge must use a dedicated Staging bot token, never the production bot token.
_bridge_bot_token = os.getenv("TELEGRAM_BRIDGE_BOT_TOKEN", "").strip()
if _bridge_bot_token:
    os.environ["BOT_TOKEN"] = _bridge_bot_token

import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.responses import JSONResponse

from telegram_test_harness import SAFE_COMMAND_HANDLERS, get_harness, validate_readonly_command

mcp = FastMCP(
    "Clinicos Telegram Testing Bridge",
    instructions=(
        "Use this server only to inspect the Clinicos bot identity and simulate "
        "the explicitly allowlisted read-only Telegram commands. Simulations run "
        "inside the staging bot handler stack. They do not read Telegram chats, "
        "poll updates, or send messages to Telegram."
    ),
)


def _required_secret():
    token = os.getenv("MCP_BRIDGE_ACCESS_TOKEN", "").strip()
    if len(token) < 32:
        raise RuntimeError("MCP_BRIDGE_ACCESS_TOKEN must be a high-entropy secret of at least 32 characters")
    return token


def _startup_checks():
    from config import BOT_TOKEN, OWNER_TELEGRAM_ID
    from telegram_test_harness import parse_allowed_user_ids

    if os.getenv("CLINICOS_ENVIRONMENT", "").lower() != "staging":
        raise RuntimeError("The Telegram testing bridge can run only when CLINICOS_ENVIRONMENT=staging")
    if not os.getenv("TELEGRAM_BRIDGE_BOT_TOKEN", "").strip() or not BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BRIDGE_BOT_TOKEN must reference the dedicated Staging bot token")
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url or database_url.lower().startswith("sqlite:"):
        raise RuntimeError("DATABASE_URL must explicitly reference the Staging PostgreSQL database")
    if OWNER_TELEGRAM_ID <= 0:
        raise RuntimeError("OWNER_TELEGRAM_ID must be configured")
    if not parse_allowed_user_ids():
        raise RuntimeError("At least one allowlisted Telegram test user is required")
    if os.getenv("TELEGRAM_BRIDGE_READ_ONLY", "").lower() != "true":
        raise RuntimeError("TELEGRAM_BRIDGE_READ_ONLY=true is required; the bridge fails closed")
    _required_secret()


@mcp.tool()
async def get_bot_identity() -> dict:
    """Verify the configured Clinicos Telegram bot through Bot API getMe."""
    identity = await get_harness().get_bot_identity()
    return {"status": "connected", "bot": identity}


@mcp.tool()
async def list_test_commands() -> dict:
    """List the fixed read-only commands available for synthetic testing."""
    return {
        "commands": [f"/{name}" for name in SAFE_COMMAND_HANDLERS],
        "free_text_enabled": False,
        "write_commands_enabled": False,
        "telegram_chat_access": False,
    }


@mcp.tool()
async def run_readonly_command(command: str, user_id: int | None = None) -> dict:
    """Simulate one allowlisted read-only bot command as an explicitly allowlisted Telegram user."""
    normalized = validate_readonly_command(command)
    return await get_harness().run_readonly_command(normalized, user_id=user_id)


@mcp.custom_route("/health", methods=["GET"])
async def health(_request):
    return JSONResponse({
        "status": "ok",
        "component": "clinicos-telegram-testing-bridge",
        "read_only": os.getenv("TELEGRAM_BRIDGE_READ_ONLY", "").lower() == "true",
    })


class BearerAuthMiddleware:
    """Require a constant-time-checked bearer token for every MCP HTTP request."""

    def __init__(self, app, token):
        self.app = app
        self.token = token.encode("utf-8")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path", "").rstrip("/") != "/mcp":
            return await self.app(scope, receive, send)

        headers = dict(scope.get("headers", []))
        authorization = headers.get(b"authorization", b"").decode("latin-1")
        scheme, _, supplied = authorization.partition(" ")
        valid = (
            scheme.lower() == "bearer"
            and bool(supplied)
            and hmac.compare_digest(supplied.encode("utf-8"), self.token)
        )
        if valid:
            return await self.app(scope, receive, send)

        body = b'{"error":"unauthorized"}'
        await send({
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"cache-control", b"no-store"),
                (b"www-authenticate", b"Bearer"),
            ],
        })
        await send({"type": "http.response.body", "body": body})


def create_app():
    _startup_checks()
    token = _required_secret()
    mcp_app = mcp.streamable_http_app(host="0.0.0.0", stateless_http=True)
    return BearerAuthMiddleware(mcp_app, token)


if __name__ == "__main__":
    app = create_app()
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=int(os.getenv("PORT", "8000")),
        log_level=os.getenv("LOG_LEVEL", "info").lower(),
    )
