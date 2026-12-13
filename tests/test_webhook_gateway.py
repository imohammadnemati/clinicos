"""Security and idempotency tests for the tenant webhook ingress."""
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import webhook_gateway
from models import Base, Clinic, ClinicBot, TelegramUpdateReceipt


@pytest.fixture
def gateway_db(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    session.add_all([
        Clinic(id=1, name="Clinic A", subdomain="clinic-a"),
        Clinic(id=2, name="Clinic B", subdomain="clinic-b"),
    ])
    session.flush()
    session.add_all([
        ClinicBot(
            id=11, clinic_id=1, telegram_bot_id=111, username="ClinicA",
            token_ciphertext="cipher", webhook_secret_ciphertext="secret-cipher",
            webhook_secret_hash=__import__("hashlib").sha256(b"clinic-a-secret").hexdigest(),
            webhook_route_id="A" * 32, encryption_key_version=1, status="active",
        ),
        ClinicBot(
            id=22, clinic_id=2, telegram_bot_id=222, username="ClinicB",
            token_ciphertext="cipher", webhook_secret_ciphertext="secret-cipher",
            webhook_secret_hash=__import__("hashlib").sha256(b"clinic-b-secret").hexdigest(),
            webhook_route_id="B" * 32, encryption_key_version=1, status="pending",
        ),
    ])
    session.commit()
    monkeypatch.setattr(webhook_gateway, "SessionLocal", lambda: session)
    monkeypatch.setattr(webhook_gateway, "schedule_receipt_processing", lambda receipt_id: None)
    monkeypatch.setattr(
        webhook_gateway, "decrypt_bot_secret",
        lambda ciphertext, version: "clinic-a-secret" if ciphertext == "secret-cipher" else "clinic-b-secret",
    )
    yield session
    session.close()
    engine.dispose()


@pytest.mark.asyncio
async def test_active_bot_update_is_persisted_with_trusted_clinic_and_deduplicated(gateway_db):
    client = TestClient(TestServer(webhook_gateway.create_app()))
    await client.start_server()
    payload = {"update_id": 7001, "message": {"text": "hello", "chat": {"id": 900}}}
    headers = {"X-Telegram-Bot-Api-Secret-Token": "clinic-a-secret"}
    try:
        first = await client.post("/telegram/" + "A" * 32, json=payload, headers=headers)
        second = await client.post("/telegram/" + "A" * 32, json=payload, headers=headers)
        assert first.status == 200
        assert await first.json() == {"ok": True, "accepted": True}
        assert second.status == 200
        assert await second.json() == {"ok": True, "duplicate": True}
        receipt = gateway_db.query(TelegramUpdateReceipt).one()
        assert receipt.clinic_id == 1
        assert receipt.clinic_bot_id == 11
        assert receipt.update_id == 7001
        assert receipt.status == "pending"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_wrong_secret_is_rejected_without_persisting(gateway_db):
    client = TestClient(TestServer(webhook_gateway.create_app()))
    await client.start_server()
    try:
        response = await client.post(
            "/telegram/" + "A" * 32,
            json={"update_id": 7002, "message": {"text": "private"}},
            headers={"X-Telegram-Bot-Api-Secret-Token": "wrong-secret"},
        )
        assert response.status == 403
        assert gateway_db.query(TelegramUpdateReceipt).count() == 0
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_pending_bot_cannot_deliver_updates(gateway_db):
    client = TestClient(TestServer(webhook_gateway.create_app()))
    await client.start_server()
    try:
        response = await client.post(
            "/telegram/" + "B" * 32,
            json={"update_id": 7003},
            headers={"X-Telegram-Bot-Api-Secret-Token": "clinic-b-secret"},
        )
        assert response.status == 404
        assert gateway_db.query(TelegramUpdateReceipt).count() == 0
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_invalid_update_payload_is_rejected(gateway_db):
    client = TestClient(TestServer(webhook_gateway.create_app()))
    await client.start_server()
    try:
        response = await client.post(
            "/telegram/" + "A" * 32,
            data=json.dumps({"message": {"text": "missing update id"}}),
            headers={"Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "clinic-a-secret"},
        )
        assert response.status == 400
        assert gateway_db.query(TelegramUpdateReceipt).count() == 0
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_active_bot_is_rejected_when_its_clinic_is_suspended(gateway_db):
    gateway_db.query(Clinic).filter(Clinic.id == 1).update({"status": "suspended"})
    gateway_db.commit()
    client = TestClient(TestServer(webhook_gateway.create_app()))
    await client.start_server()
    try:
        response = await client.post(
            "/telegram/" + "A" * 32,
            json={"update_id": 7004, "message": {"text": "should not enter"}},
            headers={"X-Telegram-Bot-Api-Secret-Token": "clinic-a-secret"},
        )
        assert response.status == 404
        assert gateway_db.query(TelegramUpdateReceipt).count() == 0
    finally:
        await client.close()
