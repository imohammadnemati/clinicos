"""HTTP-level tests for authenticated, clinic-scoped bot token onboarding."""
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import staff_api
import webhook_gateway
from models import Base, Clinic, PlatformUser, ClinicMembership


def signed_init_data(user_id, token):
    values = {
        "auth_date": str(int(time.time())),
        "query_id": "AAE-platform-test",
        "user": json.dumps({"id": user_id, "first_name": "Doctor"}, separators=(",", ":")),
    }
    check = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    values["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(values)


def test_telegram_official_init_data_vector():
    raw = (
        "query_id=AAHdF6IQAAAAAN0XohDhrOrc"
        "&user=%7B%22id%22%3A279058397%2C%22first_name%22%3A%22Vladislav%22%2C%22last_name%22%3A%22Kibenko%22%2C%22username%22%3A%22vdkfrost%22%2C%22language_code%22%3A%22ru%22%2C%22is_premium%22%3Atrue%7D"
        "&auth_date=1662771648"
        "&hash=c501b71e775f74ce10e377dea85a7ea24ecd640b223ea86dfe453e0eaed2e2b2"
    )
    identity = staff_api.validate_telegram_init_data(
        raw,
        "5768337691:AAH5YkoiEuPk8-FZa32hStHTqXiLPtAEhx8",
        now=1662771648,
    )
    assert identity["user_id"] == 279058397


@pytest.fixture
def database(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    owner = PlatformUser(telegram_id=101, role="platform_owner", status="active")
    clinic_owner = PlatformUser(telegram_id=202, role="clinic_user", status="active")
    other_owner = PlatformUser(telegram_id=303, role="clinic_user", status="active")
    clinic_a = Clinic(id=1, name="Clinic A", subdomain="clinic-a")
    clinic_b = Clinic(id=2, name="Clinic B", subdomain="clinic-b")
    session.add_all([owner, clinic_owner, other_owner, clinic_a, clinic_b])
    session.flush()
    session.add_all([
        ClinicMembership(platform_user_id=clinic_owner.id, clinic_id=1, role="owner", status="active"),
        ClinicMembership(platform_user_id=other_owner.id, clinic_id=2, role="owner", status="active"),
    ])
    session.commit()
    monkeypatch.setattr(staff_api, "SessionLocal", lambda: session)
    monkeypatch.setattr(staff_api, "BOT_TOKEN", "central-test-token")
    yield session
    session.close()
    engine.dispose()


@pytest.mark.asyncio
async def test_clinic_owner_can_submit_token_but_token_is_never_returned(database, monkeypatch):
    seen = {}
    def fake_register(db, clinic_id, token, actor_platform_user_id=None):
        seen.update(clinic_id=clinic_id, token=token, actor_id=actor_platform_user_id)
        return {
            "status": "pending", "clinic_id": clinic_id, "username": "ClinicAHelper",
            "telegram_bot_id": 555001, "last_verified_at": "2026-12-11T00:00:00Z",
        }
    monkeypatch.setattr(staff_api, "register_clinic_bot", fake_register)
    client = TestClient(TestServer(staff_api.create_app()))
    await client.start_server()
    secret_token = "555001:super-secret-test-token"
    try:
        response = await client.post(
            "/api/v1/platform/clinics/1/bot",
            headers={"Authorization": "tma " + signed_init_data(202, "central-test-token")},
            json={"token": secret_token},
        )
        payload = await response.json()
        assert response.status == 201
        assert payload["bot_username"] == "ClinicAHelper"
        assert secret_token not in json.dumps(payload)
        assert seen["token"] == secret_token
        assert seen["clinic_id"] == 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_clinic_owner_cannot_submit_token_for_another_clinic(database, monkeypatch):
    called = []
    monkeypatch.setattr(staff_api, "register_clinic_bot", lambda *a, **k: called.append(True))
    client = TestClient(TestServer(staff_api.create_app()))
    await client.start_server()
    try:
        response = await client.post(
            "/api/v1/platform/clinics/2/bot",
            headers={"Authorization": "tma " + signed_init_data(202, "central-test-token")},
            json={"token": "555001:secret"},
        )
        assert response.status == 401
        assert called == []
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_platform_owner_can_manage_any_clinic_but_invalid_initdata_is_denied(database, monkeypatch):
    monkeypatch.setattr(staff_api, "register_clinic_bot", lambda db, clinic_id, token, actor_platform_user_id=None: {
        "status": "pending", "clinic_id": clinic_id, "username": "CentralManagedBot",
        "telegram_bot_id": 555002, "last_verified_at": "2026-12-11T00:00:00Z",
    })
    client = TestClient(TestServer(staff_api.create_app()))
    await client.start_server()
    try:
        response = await client.post(
            "/api/v1/platform/clinics/2/bot",
            headers={"Authorization": "tma " + signed_init_data(101, "central-test-token")},
            json={"token": "555002:secret"},
        )
        assert response.status == 201
        bad = await client.post(
            "/api/v1/platform/clinics/2/bot",
            headers={"Authorization": "tma forged"},
            json={"token": "555002:secret"},
        )
        assert bad.status == 401
    finally:
        await client.close()



@pytest.mark.asyncio
async def test_connect_bot_page_is_uncached_and_allows_only_telegram_web_origins(database):
    client = TestClient(TestServer(staff_api.create_app()))
    await client.start_server()
    try:
        response = await client.get("/connect-bot?clinic_id=1")
        body = await response.text()
        assert response.status == 200
        assert "type=\"password\"" in body
        assert response.headers["Cache-Control"] == "no-store"
        policy = response.headers["Content-Security-Policy"]
        assert "frame-ancestors https://web.telegram.org" in policy
        assert "https://*.telegram.org" in policy
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_staff_api_exposes_telegram_webhook_route_without_mini_app_auth(database, monkeypatch):
    monkeypatch.setattr(webhook_gateway, "SessionLocal", lambda: database)
    client = TestClient(TestServer(staff_api.create_app()))
    await client.start_server()
    try:
        response = await client.post(
            "/telegram/" + "A" * 32,
            json={"update_id": 9001},
            headers={"X-Telegram-Bot-Api-Secret-Token": "not-a-valid-secret"},
        )
        # The request reaches the gateway's route lookup (404 for an unknown route),
        # rather than being intercepted by Telegram Mini App authorization (401).
        assert response.status == 404
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_staff_api_runs_and_cleans_up_receipt_recovery(database):
    app = staff_api.create_app()
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        task = app[webhook_gateway.RECEIPT_RECOVERY_TASK]
        assert task is not None
        assert not task.done()
    finally:
        await client.close()
    assert task.done()
