import asyncio

import pytest

from telegram_test_harness import parse_allowed_user_ids, validate_readonly_command
from telegram_testing_bridge import BearerAuthMiddleware


def test_allowlist_always_includes_configured_owner():
    assert parse_allowed_user_ids("123,456", owner_id=99) == frozenset({99, 123, 456})


def test_allowlist_rejects_non_numeric_values():
    with pytest.raises(ValueError):
        parse_allowed_user_ids("123,not-a-number", owner_id=99)


def test_allowlist_rejects_non_positive_values():
    with pytest.raises(ValueError):
        parse_allowed_user_ids("0", owner_id=99)


@pytest.mark.parametrize("command", ["start", "/start", "weekly_report", "/weekly_report"])
def test_readonly_command_accepts_only_fixed_command_names(command):
    assert validate_readonly_command(command) in {"start", "weekly_report"}


@pytest.mark.parametrize("command", ["", "/cancel_followup 123", "faq_approve", "unknown", "start extra"])
def test_readonly_command_rejects_arguments_and_mutating_commands(command):
    with pytest.raises(ValueError):
        validate_readonly_command(command)


@pytest.mark.asyncio
async def test_mcp_endpoint_rejects_missing_or_invalid_bearer_token():
    async def app(_scope, _receive, _send):
        raise AssertionError("Protected MCP app must not be called")

    middleware = BearerAuthMiddleware(app, "a" * 40)
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    await middleware(
        {"type": "http", "path": "/mcp", "headers": []},
        receive,
        send,
    )
    assert sent[0]["status"] == 401


@pytest.mark.asyncio
async def test_mcp_endpoint_accepts_valid_bearer_token():
    called = []

    async def app(_scope, _receive, _send):
        called.append(True)

    middleware = BearerAuthMiddleware(app, "b" * 40)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(_message):
        pass

    await middleware(
        {
            "type": "http",
            "path": "/mcp",
            "headers": [(b"authorization", b"Bearer " + b"b" * 40)],
        },
        receive,
        send,
    )
    assert called == [True]
