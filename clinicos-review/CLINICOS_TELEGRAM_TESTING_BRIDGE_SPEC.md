# Clinicos Telegram Testing Bridge

Status: implementation in progress; staging-only, read-only.

## Purpose

Provide a narrowly scoped MCP interface for ChatGPT to exercise the existing Clinicos Telegram command handlers without connecting to a personal Telegram account, reading private chats, or competing with the production bot's long-polling process.

## Architecture

- A dedicated Railway staging service runs `python telegram_testing_bridge.py` as a Streamable-HTTP MCP server. Configure this as that service's Start Command; do not add it as a production Procfile process.
- The MCP server uses a high-entropy bearer secret and exposes only three tools: bot identity verification, the fixed test-command catalog, and read-only command simulation.
- `telegram_test_harness.py` creates a python-telegram-bot Application with the same production handler functions but does not start polling or call `getUpdates`.
- Test commands are represented as synthetic private-chat Updates using only Telegram IDs in `TELEGRAM_BRIDGE_TEST_USER_IDS` (the configured `OWNER_TELEGRAM_ID` is always included).
- Bot `sendMessage` replies are captured in memory and returned to the MCP caller. No messages are sent to Telegram.
- The harness registers only the fixed allowlisted read-only command handlers. It does not register free-text handlers, callbacks, patient booking flows, or write commands.

## Initial command allowlist

- `/start`
- `/followups`
- `/faq_pending`
- `/secretary_briefing`
- `/weekly_report`
- `/staff_app`

The command allowlist is intentionally narrower than the production bot. Mutation commands such as FAQ approval/rejection, appointment confirmation/cancellation, staff management, and free-text patient conversations are excluded.

## Required environment

Configure only on the dedicated Railway Staging bridge service:

- `TELEGRAM_BRIDGE_BOT_TOKEN`: Railway variable reference to the dedicated Staging bot service's token. The bridge maps this value to the application's `BOT_TOKEN` before importing Clinicos handlers; never paste or log the value. Production bot tokens are forbidden.
- `OWNER_TELEGRAM_ID`: same owner identity configured for Staging.
- `DATABASE_URL`: Railway reference to the Staging PostgreSQL service only. Startup rejects missing or SQLite URLs.
- `TELEGRAM_BRIDGE_READ_ONLY=true`: mandatory fail-closed safety switch.
- `TELEGRAM_BRIDGE_TEST_USER_IDS`: comma-separated allowlisted Telegram IDs; defaults to the owner ID plus any explicitly added IDs.
- `MCP_BRIDGE_ACCESS_TOKEN`: independent random secret of at least 32 characters, stored only as a Railway secret.
- `PORT`: supplied by Railway.

Never point the bridge at Production. Do not copy the bot token or MCP access token into source control, ChatGPT messages, or logs.

## Important protocol boundary

Telegram Bot API cannot make a bot send an incoming user message or read a user's private chat history. The bridge therefore simulates inbound Updates inside the real Clinicos handler stack and captures outbound handler replies. This avoids a user-account/MTProto session and avoids a second `getUpdates` poller.

The initial tools are command-level simulations, not a general-purpose Telegram client. Mini App browser interactions, callback-query flows, and arbitrary patient conversations require separate explicit test fixtures and are not enabled in this first stage.

## Connection and deployment

The MCP endpoint is `https://<staging-bridge-domain>/mcp` and uses Streamable HTTP with bearer authentication. The bearer token is not the Telegram bot token.

ChatGPT custom MCP server creation currently requires a supported ChatGPT web workspace/account; mobile clients do not provide the custom-server setup flow. A compatible MCP client that supports Streamable HTTP bearer authentication can also connect. Do not enable anonymous access to work around client limitations.

## Verification checklist

- Unit tests cover allowlist parsing, command allowlisting, and bearer authentication.
- CI must pass before merging.
- Deploy only to Railway Staging, using Staging database and bot-token variable references.
- Verify `get_bot_identity`, `list_test_commands`, and one read-only command simulation.
- Confirm that no `getUpdates` request is made and no real Telegram message is sent.
- Keep the bridge disabled in Production.
