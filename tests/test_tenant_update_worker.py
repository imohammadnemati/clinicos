"""Tenant webhook receipt worker tests."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import tenant_update_worker as worker
from models import Base, Clinic, ClinicBot, TelegramUpdateReceipt


@pytest.fixture
def worker_db(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    session.add(Clinic(id=1, name="Tenant A", subdomain="tenant-a"))
    session.flush()
    session.add(ClinicBot(
        id=11, clinic_id=1, telegram_bot_id=111, username="TenantABot",
        token_ciphertext="encrypted-token", webhook_secret_ciphertext="encrypted-secret",
        webhook_route_id="A" * 32, encryption_key_version=1, status="active",
    ))
    session.add(TelegramUpdateReceipt(
        id=101, clinic_bot_id=11, clinic_id=1, update_id=9001,
        payload={"update_id": 9001, "message": {"text": "سلام"}},
        status="pending", attempts=0, received_at=datetime.utcnow(),
    ))
    session.commit()
    monkeypatch.setattr(worker, "SessionLocal", lambda: session)
    monkeypatch.setattr(worker, "get_bot_runtime_credentials", lambda db, bot_id: {
        "token": "test-token", "webhook_secret": "not-used", "clinic_id": 1,
    })
    yield session
    session.close()
    engine.dispose()


@pytest.mark.asyncio
async def test_worker_processes_text_in_trusted_clinic_context(worker_db, monkeypatch):
    calls = []

    class FakeBot:
        def __init__(self, token):
            assert token == "test-token"
        async def initialize(self):
            pass
        async def shutdown(self):
            pass

    user = SimpleNamespace(id=777, is_bot=False, username="patient", full_name="Patient")
    message = SimpleNamespace(text="سلام", chat=SimpleNamespace(type="private"))
    update = SimpleNamespace(message=message, effective_user=user)

    monkeypatch.setattr(worker, "Bot", FakeBot)
    monkeypatch.setattr(worker.Update, "de_json", staticmethod(lambda payload, bot: update))

    async def fake_process(update_arg, context, clinic_id, platform, external_id, raw_text, **kwargs):
        calls.append((clinic_id, platform, external_id, raw_text, kwargs.get("db")))

    monkeypatch.setattr(worker, "process_patient_message", fake_process)
    result = await worker.process_receipt(101)

    assert result == "processed"
    assert calls == [(1, "telegram", "777", "سلام", None)]
    receipt = worker_db.query(TelegramUpdateReceipt).filter_by(id=101).one()
    refreshed = worker_db.query(TelegramUpdateReceipt).filter_by(id=101).one()
    assert refreshed.status == "processed"
    assert refreshed.attempts == 1
    assert receipt.processing_started_at is None
    assert receipt.processed_at is not None


@pytest.mark.asyncio
async def test_worker_ignores_group_messages(worker_db, monkeypatch):
    class FakeBot:
        def __init__(self, token):
            pass
        async def initialize(self):
            pass
        async def shutdown(self):
            pass

    user = SimpleNamespace(id=777, is_bot=False)
    message = SimpleNamespace(text="سلام", chat=SimpleNamespace(type="group"))
    update = SimpleNamespace(message=message, effective_user=user)
    monkeypatch.setattr(worker, "Bot", FakeBot)
    monkeypatch.setattr(worker.Update, "de_json", staticmethod(lambda payload, bot: update))

    async def should_not_process(*args, **kwargs):
        raise AssertionError("Group messages must not enter patient processing")

    monkeypatch.setattr(worker, "process_patient_message", should_not_process)
    assert await worker.process_receipt(101) == "ignored"
    receipt = worker_db.query(TelegramUpdateReceipt).filter_by(id=101).one()
    assert receipt.status == "ignored"


@pytest.mark.asyncio
async def test_worker_reclaims_expired_processing_lease(worker_db, monkeypatch):
    receipt = worker_db.query(TelegramUpdateReceipt).filter_by(id=101).one()
    receipt.status = "processing"
    receipt.processing_started_at = datetime.utcnow() - timedelta(minutes=10)
    worker_db.commit()

    class FakeBot:
        def __init__(self, token):
            pass
        async def initialize(self):
            pass
        async def shutdown(self):
            pass

    user = SimpleNamespace(id=777, is_bot=False)
    message = SimpleNamespace(text="/start", chat=SimpleNamespace(type="private"))
    update = SimpleNamespace(message=message, effective_user=user)
    monkeypatch.setattr(worker, "Bot", FakeBot)
    monkeypatch.setattr(worker.Update, "de_json", staticmethod(lambda payload, bot: update))

    async def fake_process(*args, **kwargs):
        return None

    monkeypatch.setattr(worker, "process_patient_message", fake_process)
    assert await worker.process_receipt(101) == "processed"
    refreshed = worker_db.query(TelegramUpdateReceipt).filter_by(id=101).one()
    assert refreshed.status == "processed"
    assert refreshed.attempts == 1
