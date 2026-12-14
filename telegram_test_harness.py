"""Safe, read-only simulation harness for the Clinicos Telegram command handlers.

This process does not call getUpdates, start polling, or read Telegram chats.
It builds synthetic private-chat Updates for explicitly allowlisted test users
and captures bot replies instead of sending them to Telegram.
"""
import asyncio
import os
import time
from contextvars import ContextVar
from datetime import datetime, timezone

from telegram import Bot, Chat, Message, Update, User
from telegram.ext import Application, CommandHandler

from config import BOT_TOKEN, OWNER_TELEGRAM_ID
import bot as clinicos_bot


SAFE_COMMAND_HANDLERS = {
    "start": clinicos_bot.start,
    "followups": clinicos_bot.followups_command,
    "faq_pending": clinicos_bot.faq_pending_command,
    "secretary_briefing": clinicos_bot.secretary_briefing_command,
    "weekly_report": clinicos_bot.weekly_report_command,
    "staff_app": clinicos_bot.staff_app_command,
}
_ACTIVE_CAPTURE = ContextVar("clinicos_telegram_test_capture", default=None)


def parse_allowed_user_ids(raw=None, owner_id=None):
    """Return positive Telegram IDs explicitly allowed to act in test simulations."""
    owner_id = OWNER_TELEGRAM_ID if owner_id is None else int(owner_id)
    values = {owner_id} if owner_id > 0 else set()
    raw = os.getenv("TELEGRAM_BRIDGE_TEST_USER_IDS", "") if raw is None else raw
    for part in str(raw).split(","):
        part = part.strip()
        if not part:
            continue
        try:
            user_id = int(part)
        except ValueError as exc:
            raise ValueError("TELEGRAM_BRIDGE_TEST_USER_IDS must contain comma-separated integers") from exc
        if user_id <= 0:
            raise ValueError("Telegram test user IDs must be positive")
        values.add(user_id)
    return frozenset(values)


def validate_readonly_command(command):
    """Normalize and validate a command name; arguments and free text are forbidden."""
    if not isinstance(command, str):
        raise ValueError("A command name is required")
    normalized = command.strip().lower().removeprefix("/")
    if not normalized or any(ch.isspace() for ch in normalized):
        raise ValueError("Pass one command name without arguments")
    if normalized not in SAFE_COMMAND_HANDLERS:
        raise ValueError("This command is not enabled in the read-only testing bridge")
    return normalized


class RecordingBot(Bot):
    """A Bot that captures sendMessage replies and never sends them to Telegram."""

    async def send_message(self, chat_id, text, *args, **kwargs):
        capture = _ACTIVE_CAPTURE.get()
        if capture is None:
            raise RuntimeError("Outbound Telegram messages are disabled outside a test simulation")
        allowed_chat_id, replies = capture
        try:
            normalized_chat_id = int(chat_id)
        except (TypeError, ValueError):
            raise PermissionError("The testing bridge only permits private test chats")
        if normalized_chat_id != allowed_chat_id:
            raise PermissionError("The testing bridge cannot send to another Telegram chat")
        rendered = str(text)
        reply = {
            "chat_id": normalized_chat_id,
            "text": rendered,
            "message_id": len(replies) + 1,
        }
        replies.append(reply)
        message = Message(
            message_id=reply["message_id"],
            date=datetime.now(timezone.utc),
            chat=Chat(id=normalized_chat_id, type=Chat.PRIVATE),
            text=rendered,
        )
        message.set_bot(self)
        return message


class TelegramTestHarness:
    def __init__(self):
        self.allowed_user_ids = parse_allowed_user_ids()
        self._application = None
        self._lock = asyncio.Lock()

    def _build_application(self):
        if not BOT_TOKEN:
            raise RuntimeError("BOT_TOKEN is not configured")
        if not self.allowed_user_ids:
            raise RuntimeError("No Telegram test user IDs are allowlisted")
        application = Application.builder().bot(RecordingBot(BOT_TOKEN)).build()
        for command, callback in SAFE_COMMAND_HANDLERS.items():
            application.add_handler(CommandHandler(command, callback))
        return application

    async def _get_application(self):
        if self._application is None:
            self._application = self._build_application()
            await self._application.initialize()
            await self._application.start()
        return self._application

    async def get_bot_identity(self):
        async with self._lock:
            application = await self._get_application()
            me = await application.bot.get_me()
            return {
                "id": me.id,
                "username": me.username,
                "first_name": me.first_name,
                "is_bot": me.is_bot,
            }

    async def run_readonly_command(self, command, user_id=None):
        normalized = validate_readonly_command(command)
        if user_id is None:
            user_id = OWNER_TELEGRAM_ID
        if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
            raise ValueError("A valid positive Telegram user ID is required")
        if user_id not in self.allowed_user_ids:
            raise PermissionError("This Telegram user is not allowlisted for testing")

        async with self._lock:
            application = await self._get_application()
            replies = []
            message_text = f"/{normalized}"
            update_payload = {
                "update_id": int(time.time_ns() % 2_000_000_000),
                "message": {
                    "message_id": 1,
                    "date": int(time.time()),
                    "chat": {
                        "id": user_id,
                        "type": "private",
                        "first_name": "Clinicos Test User",
                    },
                    "from": {
                        "id": user_id,
                        "is_bot": False,
                        "first_name": "Clinicos Test User",
                        "language_code": "fa",
                    },
                    "text": message_text,
                    "entities": [{
                        "type": "bot_command",
                        "offset": 0,
                        "length": len(message_text),
                    }],
                },
            }
            update = Update.de_json(update_payload, application.bot)
            capture_token = _ACTIVE_CAPTURE.set((user_id, replies))
            try:
                await application.process_update(update)
            finally:
                _ACTIVE_CAPTURE.reset(capture_token)

            return {
                "command": f"/{normalized}",
                "simulated_user_id": user_id,
                "simulation_only": True,
                "telegram_message_sent": False,
                "reply_count": len(replies),
                "replies": replies,
            }

    async def close(self):
        async with self._lock:
            if self._application is not None:
                await self._application.stop()
                await self._application.shutdown()
                self._application = None


_harness = None


def get_harness():
    global _harness
    if _harness is None:
        _harness = TelegramTestHarness()
    return _harness
